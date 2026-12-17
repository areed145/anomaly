"""A configurable preprocessing -> detector -> threshold -> events pipeline."""

from __future__ import annotations

import copy
from typing import Any

import numpy as np
import pandas as pd

from .base import BaseDetector, DetectionResult, resolve_threshold
from .preprocessing import clean_pi_values, operating_mask, resample
from .registry import create_detector
from .thresholds import make_threshold
from .utils import as_frame


class Pipeline:
    """End-to-end recipe, buildable from a plain dict so it can live in YAML/JSON or travel over HTTP.

    ``detrend`` (e.g. ``"7D"``) subtracts a trailing rolling median from the detector inputs so slow,
    expected drift (reservoir depletion, gradual fouling, seasons) doesn't keep a model in alarm; pair it
    with a drift monitor / forecast if the slow trend itself matters.

    Example config::

        {
          "resample": {"freq": "1min", "method": "time_weighted", "max_gap": "15min"},
          "columns": ["suction_p", "discharge_p", "speed"],
          "operating": "speed > 300",          # suppress alarms when the unit is down
          "detector": {"name": "pca", "params": {"n_components": 0.9}},
          "threshold": {"type": "static", "value": 1.0},
          "events": {"merge_gap": "10min", "min_duration": "2min"},
          "suppress": [{"start": "2026-03-01T06:00", "end": "2026-03-01T18:00", "note": "PM"}]
        }
    """

    def __init__(self, detector: Any, resample: dict | None = None, columns: list[str] | None = None,
                 operating: str | None = None, threshold: Any = None, events: dict | None = None,
                 clean: bool = True, suppress: list[dict] | None = None, detrend: Any = None):
        self.detector: BaseDetector = create_detector(detector)
        self.resample = resample
        self.columns = columns
        self.operating = operating
        self.threshold = make_threshold(threshold)
        self.events = events or {}
        self.clean = clean
        self.suppress = suppress or []
        self.detrend = detrend
        self._config = {"detector": detector if isinstance(detector, (str, dict)) else None, "resample": resample,
                        "columns": columns, "operating": operating, "threshold": threshold, "events": events,
                        "clean": clean, "suppress": suppress, "detrend": detrend}

    # ------------------------------------------------------------------ config
    @classmethod
    def from_config(cls, config: dict) -> Pipeline:
        return cls(**copy.deepcopy(config))

    def to_config(self) -> dict:
        return copy.deepcopy(self._config)

    # ------------------------------------------------------------------ stages
    def preprocess(self, X: pd.Series | pd.DataFrame) -> pd.DataFrame:
        df = X.to_frame(X.name or "value") if isinstance(X, pd.Series) else X.copy()
        if self.clean:
            df = clean_pi_values(df)
        if self.resample:
            df = resample(df, **self.resample)
        return as_frame(df)

    def _inputs(self, df: pd.DataFrame) -> pd.DataFrame | pd.Series:
        sub = df[self.columns] if self.columns else df
        if self.detrend:  # remove slow drift (depletion, fouling, seasons): trailing rolling median per column
            w = self.detrend
            base = sub.rolling(w, min_periods=1).median() if not isinstance(w, (int, np.integer)) else \
                sub.rolling(int(w), min_periods=1).median()
            sub = sub - base.shift(1).bfill()
        if not self.detector.multivariate and sub.shape[1] == 1:
            return sub.iloc[:, 0]
        return sub

    def fit(self, X: pd.Series | pd.DataFrame) -> Pipeline:
        df = self.preprocess(X)
        mask = operating_mask(df, self.operating)
        self.detector.fit(self._inputs(df[mask]))
        return self

    def score_preprocessed(self, df: pd.DataFrame) -> pd.Series | pd.DataFrame:
        scores = self.detector.score(self._inputs(df))
        if self.operating:
            mask = operating_mask(df, self.operating)
            scores = scores.where(mask.reindex(scores.index).to_numpy() if isinstance(scores, pd.Series)
                                  else mask.reindex(scores.index), 0.0)
        for w in self.suppress or []:  # maintenance / known-outage windows
            idx = scores.index
            tz = getattr(idx, "tz", None)
            a, b = pd.Timestamp(w["start"]), pd.Timestamp(w["end"])
            if tz is not None:
                a = a.tz_localize(tz) if a.tzinfo is None else a
                b = b.tz_localize(tz) if b.tzinfo is None else b
            m = (idx >= a) & (idx <= b)
            if m.any():
                scores = scores.copy()
                scores.loc[m] = 0.0
        return scores

    def detect_preprocessed(self, df: pd.DataFrame) -> DetectionResult:
        scores = self.score_preprocessed(df)
        thr_spec = self.threshold if self.threshold is not None else self.detector.default_threshold
        thr = resolve_threshold(thr_spec, scores)
        res = DetectionResult(scores=scores, flags=scores > thr, threshold=thr)
        last = getattr(self.detector, "_last_details", None)
        if last is not None:
            res.details["explain"] = last
        elif hasattr(self.detector, "explain") and not hasattr(self.detector, "update"):
            try:
                res.details["explain"] = self.detector.explain(self._inputs(df))
            except Exception:
                pass
        res.details["events"] = res.events(**self.events)
        return res

    def detect(self, X: pd.Series | pd.DataFrame) -> DetectionResult:
        return self.detect_preprocessed(self.preprocess(X))

    def score(self, X):
        return self.score_preprocessed(self.preprocess(X))

    def fit_detect(self, X) -> DetectionResult:
        return self.fit(X).detect(X)

    @property
    def lookback(self) -> Any:
        """How much raw history a batch detector needs as context when run incrementally."""
        if self.detrend is not None:
            base = self._detector_lookback()
            dt = int(self.detrend) * 2 if isinstance(self.detrend, (int, np.integer)) else pd.Timedelta(self.detrend) * 1.5
            if isinstance(base, type(dt)):
                return max(base, dt)
            return dt
        return self._detector_lookback()

    def _detector_lookback(self) -> Any:
        d = self.detector
        for attr in ("window", "detrend_window"):
            w = getattr(d, attr, None)
            if w is not None:
                if isinstance(w, (int, np.integer)):
                    return int(w) * 2
                return pd.Timedelta(w) * 2
        if hasattr(d, "m"):
            return int(d.m) * 20
        return 500
