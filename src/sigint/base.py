"""Core abstractions shared by every detector.

Conventions
-----------
* Input is a ``pd.Series`` (univariate) or ``pd.DataFrame`` (multivariate, one
  column per tag). A ``DatetimeIndex`` is strongly recommended; irregular
  spacing is fine and is handled explicitly by time-aware detectors.
* ``score`` returns an anomaly score aligned to the input index. Higher means
  more anomalous. Scores are roughly "z-like" (about 0-3 normal) unless the
  detector documents otherwise; each detector exposes ``default_threshold``.
* ``detect`` = ``score`` + threshold -> :class:`DetectionResult`.
* Every detector can be saved (``save``/``load``, in the versioned pickle-free
  format of :mod:`sigint.serialization`) so fitted models and online state
  survive across runs. Streaming detectors additionally expose a
  JSON-friendly ``get_state``/``set_state``.
"""

from __future__ import annotations

import copy
import inspect
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .utils import as_frame, as_series, to_events

Data = pd.Series | pd.DataFrame


@dataclass
class DetectionResult:
    """Output of :meth:`BaseDetector.detect`."""

    scores: pd.Series | pd.DataFrame
    flags: pd.Series | pd.DataFrame
    threshold: float | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def any_flag(self) -> pd.Series:
        """Boolean series: True where any column is flagged."""
        if isinstance(self.flags, pd.DataFrame):
            return self.flags.any(axis=1)
        return self.flags

    @property
    def max_score(self) -> pd.Series:
        if isinstance(self.scores, pd.DataFrame):
            return self.scores.max(axis=1)
        return self.scores

    def events(self, merge_gap: Any = None, min_duration: Any = None) -> pd.DataFrame:
        """Collapse flagged points into events (start, end, peak score...)."""
        return to_events(self.any_flag, self.max_score, merge_gap=merge_gap, min_duration=min_duration)

    def to_frame(self) -> pd.DataFrame:
        if isinstance(self.scores, pd.DataFrame):
            out = self.scores.add_suffix("_score")
            out = out.join(self.flags.add_suffix("_flag"))
            out["anomaly"] = self.any_flag
            return out
        return pd.DataFrame({"score": self.scores, "anomaly": self.flags})


class BaseDetector:
    """Base class for all detectors."""

    #: registry name (set on subclasses)
    name: str = "base"
    #: True if the detector models several columns jointly
    multivariate: bool = False
    #: True if ``fit`` must be called before ``score``
    requires_fit: bool = False
    #: threshold used by ``detect`` when none is given
    default_threshold: float = 4.0

    # ------------------------------------------------------------------ params
    def get_params(self) -> dict[str, Any]:
        sig = inspect.signature(self.__class__.__init__)
        return {
            k: getattr(self, k)
            for k in sig.parameters
            if k != "self" and hasattr(self, k) and sig.parameters[k].kind not in (
                inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL)
        }

    def clone(self) -> BaseDetector:
        return self.__class__(**copy.deepcopy(self.get_params()))

    def __repr__(self) -> str:
        params = ", ".join(f"{k}={v!r}" for k, v in self.get_params().items())
        return f"{self.__class__.__name__}({params})"

    # ------------------------------------------------------------------ api
    @property
    def is_fitted(self) -> bool:
        return getattr(self, "_fitted", False)

    def fit(self, X: Data) -> BaseDetector:
        """Learn a baseline from (mostly) normal data. Default: no-op."""
        self._fitted = True
        return self

    def score(self, X: Data) -> pd.Series | pd.DataFrame:
        if self.requires_fit and not self.is_fitted:
            raise RuntimeError(f"{self.__class__.__name__} must be fit before score()")
        if self.multivariate:
            return self._score_frame(as_frame(X))
        if isinstance(X, pd.DataFrame):
            if X.shape[1] == 1:
                return self._score_series(as_series(X.iloc[:, 0])).rename(X.columns[0])
            return pd.DataFrame({c: self._score_series(as_series(X[c])) for c in X.columns})
        return self._score_series(as_series(X))

    def fit_score(self, X: Data) -> pd.Series | pd.DataFrame:
        return self.fit(X).score(X)

    def detect(self, X: Data, threshold: Any = None) -> DetectionResult:
        scores = self.score(X)
        thr = resolve_threshold(threshold if threshold is not None else self.default_threshold, scores)
        flags = scores > thr
        details = {}
        if getattr(self, "_last_details", None) is not None:
            details["explain"] = self._last_details
        elif hasattr(self, "explain") and not isinstance(self, StreamingDetector):
            try:
                details["explain"] = self.explain(X)
            except Exception:  # explain is best-effort
                pass
        return DetectionResult(scores=scores, flags=flags, threshold=thr, details=details)

    # subclasses implement one of these
    def _score_series(self, s: pd.Series) -> pd.Series:  # pragma: no cover - abstract
        raise NotImplementedError

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:  # pragma: no cover - abstract
        raise NotImplementedError

    # ------------------------------------------------------------------ persistence
    def save(self, path: str | Path) -> None:
        from .serialization import dumps

        Path(path).write_bytes(dumps(self))

    @staticmethod
    def load(path: str | Path, allow_pickle: bool | None = None) -> BaseDetector:
        """Load a saved detector. Legacy pickles need ``allow_pickle=True`` (trusted files only)."""
        from .serialization import loads

        return loads(Path(path).read_bytes(), allow_pickle=allow_pickle)


class StreamingDetector(BaseDetector):
    """Online detector: O(1) work per sample, explicit serialisable state.

    ``update`` scores a new observation *before* learning from it, so a point
    never masks itself. Time-aware detectors use the gap since the previous
    sample (``t``) so irregular / exception-reported PI data is handled
    correctly. Batch ``score`` simply replays ``update`` over the data and
    *continues from the current state*, so batch and streaming runs can be
    chained across invocations.
    """

    def reset(self) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def update(self, x: Any, t: Any = None) -> float:  # pragma: no cover - abstract
        raise NotImplementedError

    def get_state(self) -> dict[str, Any]:
        """JSON-friendly snapshot of the online state (plus column order for multivariate)."""
        state = {k: v for k, v in self.__dict__.items() if k.startswith("_s_")}
        if getattr(self, "columns", None):
            state["columns"] = list(self.columns)
        return _jsonable(state)

    def set_state(self, state: dict[str, Any]) -> None:
        for k, v in state.items():
            cur = getattr(self, k, None)
            if isinstance(cur, np.ndarray) and isinstance(v, list):
                v = np.asarray(v, dtype=float)
            elif isinstance(cur, deque) and isinstance(v, list):
                v = deque(v)
            setattr(self, k, v)

    def fit(self, X: Data) -> StreamingDetector:
        """Warm up the online state on historical data."""
        self.reset()
        self.score(X)
        self._fitted = True
        return self

    def _vector(self, x: Any) -> np.ndarray:
        """Accept a dict {tag: value} (ordered by ``self.columns``) or a sequence."""
        if isinstance(x, dict):
            cols = getattr(self, "columns", None)
            if not cols:
                self.columns = cols = list(x)
            return np.array([_num(x.get(c)) for c in cols], dtype=float)
        if isinstance(x, pd.Series):
            return self._vector(x.to_dict())
        return np.asarray(x, dtype=float).ravel()

    def update_many(self, values: Any, times: Any = None) -> np.ndarray:
        values = list(values)
        times = list(times) if times is not None else [None] * len(values)
        return np.array([self.update(v, t) for v, t in zip(values, times, strict=True)], dtype=float)

    def score(self, X: Data) -> pd.Series:
        if self.multivariate:
            df = as_frame(X)
            cols = getattr(self, "columns", None)
            if cols:
                df = df.reindex(columns=list(cols))
            elif hasattr(self, "columns"):
                self.columns = list(df.columns)
            times = _times(df.index)
            vals = df.to_numpy(dtype=float)
            out = np.array([self.update(vals[i], times[i]) for i in range(len(df))], dtype=float)
            return pd.Series(out, index=df.index, name="score")
        if isinstance(X, pd.DataFrame):
            if X.shape[1] != 1:
                raise ValueError(f"{self.__class__.__name__} is univariate; give one column")
            X = X.iloc[:, 0]
        s = as_series(X)
        times = _times(s.index)
        vals = s.to_numpy(dtype=float)
        out = np.array([self.update(vals[i], times[i]) for i in range(len(s))], dtype=float)
        return pd.Series(out, index=s.index, name=s.name)


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return np.nan


def _times(index: pd.Index) -> list:
    if isinstance(index, pd.DatetimeIndex):
        return list(index.as_unit("ns").asi8 / 1e9)  # epoch seconds
    return [None] * len(index)


def to_seconds(t: Any) -> float | None:
    """Coerce timestamps of various flavours to epoch seconds."""
    if t is None:
        return None
    if isinstance(t, (int, float, np.integer, np.floating)):
        return float(t)
    return pd.Timestamp(t).value / 1e9


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (np.floating, np.integer)):
        return obj.item()
    if hasattr(obj, "__iter__") and not isinstance(obj, (str, bytes)):
        return [_jsonable(v) for v in obj]
    return obj


def resolve_threshold(threshold: Any, scores: pd.Series | pd.DataFrame) -> float:
    """Turn a number or a threshold object into a float."""
    if threshold is None:
        return np.inf
    if hasattr(threshold, "compute"):
        vals = scores.to_numpy().ravel()
        return float(threshold.compute(vals))
    return float(threshold)
