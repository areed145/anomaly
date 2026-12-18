"""A configurable preprocessing -> detector -> threshold -> events pipeline."""

from __future__ import annotations

import copy
from typing import Any

import numpy as np
import pandas as pd

from .base import BaseDetector, DetectionResult, StreamingDetector, resolve_threshold
from .preprocessing import clean_pi_values, operating_mask, resample
from .registry import create_detector
from .thresholds import AlertRateThreshold, make_threshold
from .utils import as_frame

#: default alert budget for a fitted pipeline: about one alert per week per monitor on normal data
DEFAULT_ALERTS_PER_DAY = 1.0 / 7


def fit_with_calibration_scores(detector: BaseDetector, X: pd.Series | pd.DataFrame, holdout: float = 0.3,
                                min_holdout_rows: int = 200) -> pd.Series:
    """Fit ``detector`` on ``X`` and return scores of ``X`` fit for calibrating a threshold.

    Detectors that learn a model (``requires_fit``) score their own training data
    too kindly, so a copy is fitted on the first ``1 - holdout`` of ``X`` and the
    rest is scored out of sample; the detector itself is then fitted on all of
    ``X``. Streaming detectors return the scores from their warm-up pass, and
    causal rolling detectors score ``X`` directly.
    """
    if isinstance(detector, StreamingDetector):
        detector.reset()
        sc = detector.score(X)
        detector._fitted = True
    elif detector.requires_fit and len(X) * holdout >= min_holdout_rows:
        cut = int(len(X) * (1 - holdout))
        probe = detector.clone().fit(X.iloc[:cut])
        sc = probe.score(X).iloc[cut:]
        detector.fit(X)
    else:
        detector.fit(X)
        sc = detector.score(X)
        sc = _drop_warmup(detector, sc)
    return sc.max(axis=1) if isinstance(sc, pd.DataFrame) else sc


def _drop_warmup(detector: BaseDetector, sc: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
    """Leave out the first window of a rolling detector's scores: with only a few points in the window the
    scale estimate is tiny and the scores spike, which would set the threshold from an artefact."""
    w = getattr(detector, "window", None)
    if w is None or not len(sc):
        return sc
    try:
        if isinstance(w, (int, np.integer)):
            out = sc.iloc[int(w):]
        elif isinstance(sc.index, pd.DatetimeIndex):
            out = sc[sc.index >= sc.index[0] + pd.Timedelta(w)]
        else:
            return sc
    except (ValueError, TypeError):
        return sc
    return out if len(out) >= 0.5 * len(sc) else sc


def screen_history(scores: pd.Series, floor: float, z: float = 4.0, max_share: float = 0.05,
                   merge_gap: Any = None, base_quantile: float = 0.95, pad: float = 0.25) -> tuple[pd.Series, dict]:
    """Find the excursions in training scores that look like faults rather than normal behaviour.

    Excursions are runs above the ``base_quantile`` of the scores (as in alert-rate calibration). One is a
    fault when its peak is above ``floor`` (the detector's own default threshold) and its size (the area
    above the base level, so height and duration both count) is an outlier among all excursions: more than
    ``z`` robust standard deviations above the median on a log scale. The largest are marked for exclusion,
    each padded by ``pad`` of its length either side, until ``max_share`` of the history is excluded.
    Returns ``(keep, info)``: a boolean mask over ``scores.index`` and what was excluded.
    """
    from .utils import robust_location_scale, to_events

    s = pd.Series(np.asarray(scores, dtype=float), index=scores.index)
    keep = pd.Series(True, index=s.index)
    fin = s[np.isfinite(s.to_numpy())]
    info: dict[str, Any] = {"excluded": [], "excluded_share": 0.0}
    if len(fin) < 50:
        return keep, info
    u0 = float(np.quantile(fin, base_quantile))
    over = (s - u0).clip(lower=0).fillna(0.0)
    ev = to_events(s > u0, s.fillna(-np.inf), merge_gap=merge_gap)
    if len(ev) < 5:
        return keep, info
    pos = pd.Series(np.arange(len(s)), index=s.index)
    spans = [(int(pos.loc[a]), int(pos.loc[b])) for a, b in zip(ev["start"], ev["end"])]
    area = np.array([float(over.iloc[a:b + 1].sum()) for a, b in spans]) + 1e-12
    la = np.log(area)
    med, sc = robust_location_scale(la)
    zs = (la - med) / sc
    info.update(base_level=u0, excursions=int(len(ev)))
    budget = int(max_share * len(s))
    used = 0
    for i in np.argsort(-zs):
        if zs[i] < z or float(ev["peak_score"].iloc[i]) <= floor:
            continue
        a, b = spans[i]
        p = max(1, int((b - a + 1) * pad))
        a, b = max(0, a - p), min(len(s) - 1, b + p)
        n = int(keep.iloc[a:b + 1].sum())
        if used + n > budget:
            continue
        keep.iloc[a:b + 1] = False
        used += n
        info["excluded"].append({"start": str(s.index[a]), "end": str(s.index[b]),
                                 "peak": float(ev["peak_score"].iloc[i]), "z": float(zs[i])})
    info["excluded_share"] = used / len(s)
    return keep, info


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
                 clean: bool = True, suppress: list[dict] | None = None, detrend: Any = None,
                 alerts_per_day: float | None = DEFAULT_ALERTS_PER_DAY, screen: bool = True,
                 min_history_days: float = 7.0):
        self.detector: BaseDetector = create_detector(detector)
        self.alerts_per_day = alerts_per_day
        self.calibrated_threshold: AlertRateThreshold | None = None
        self.resample = resample
        self.columns = columns
        self.operating = operating
        self.threshold = make_threshold(threshold)
        self.events = events or {}
        self.clean = clean
        self.suppress = suppress or []
        self.detrend = detrend
        self.screen = screen
        self.min_history_days = min_history_days
        self.screen_info: dict | None = None
        self._config = {"detector": detector if isinstance(detector, (str, dict)) else None, "resample": resample,
                        "columns": columns, "operating": operating, "threshold": threshold, "events": events,
                        "clean": clean, "suppress": suppress, "detrend": detrend, "alerts_per_day": alerts_per_day,
                        "screen": screen, "min_history_days": min_history_days}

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
        """Fit the detector on known-good history and, unless a threshold was given, set the
        threshold from the alert budget (``alerts_per_day``, default one a week) on that history.

        The detector's ``default_threshold`` is the floor, so calibration only raises thresholds.

        With less than ``min_history_days`` (default 7) of history the calibrated threshold is provisional: a
        monitor records events but raises no alerts until it has seen that much live data, then recalibrates on
        it. Pass ``min_history_days=0`` to alert straight away on a short history.

        With ``screen`` (the default) excursions in the history that look like faults (far above the rest of
        the scores, at most 5% of the time) are left out: the detector is refitted without them and they don't
        set the threshold. ``screen_info`` lists what was left out."""
        df = self.preprocess(X)
        mask = operating_mask(df, self.operating)
        inputs = self._inputs(df[mask])
        auto = self.threshold is None and self.alerts_per_day
        if not auto and not isinstance(self.threshold, AlertRateThreshold):
            self.detector.fit(inputs)
            return self
        sc = fit_with_calibration_scores(self.detector, inputs)
        self.screen_info = None
        if getattr(self, "screen", True) and len(sc):
            # don't learn faults in the history as normal, or let them set the alert threshold
            screen_sc = sc
            if self.detector.requires_fit and len(sc) < len(inputs):  # holdout scores miss most of the history
                full = self.detector.score(inputs)
                screen_sc = full.max(axis=1) if isinstance(full, pd.DataFrame) else full
            keep, info = screen_history(screen_sc, floor=float(self.detector.default_threshold),
                                        merge_gap=self.events.get("merge_gap"))
            self.screen_info = info
            if not keep.all():
                if self.detector.requires_fit or isinstance(self.detector, StreamingDetector):
                    clean = inputs.loc[keep.reindex(inputs.index, fill_value=True).to_numpy()]
                    sc = fit_with_calibration_scores(self.detector, clean)
                else:
                    sc = sc[keep.reindex(sc.index, fill_value=True).to_numpy()]
        thr = self.threshold if isinstance(self.threshold, AlertRateThreshold) else AlertRateThreshold(
            per_day=float(self.alerts_per_day), merge_gap=self.events.get("merge_gap"),
            min_duration=self.events.get("min_duration"), floor=float(self.detector.default_threshold),
            min_days=float(getattr(self, "min_history_days", 7.0)))
        if self.suppress:
            sc = self._apply_suppress(sc)
        try:
            thr.calibrate(sc)
            self.calibrated_threshold = thr
        except ValueError:  # too little or no time-indexed history: keep the detector default
            self.calibrated_threshold = None
        return self

    @property
    def provisional(self) -> bool:
        """True while the threshold was calibrated on too little history to trust (see ``AlertRateThreshold``)."""
        cal = getattr(self, "calibrated_threshold", None)
        if self.threshold is not None and self.threshold is not cal:
            return False
        return bool(cal is not None and cal.provisional)

    @property
    def current_threshold(self) -> Any:
        """What ``detect`` will use: an explicit threshold, else the calibrated one, else the detector default."""
        if self.threshold is not None and not isinstance(self.threshold, AlertRateThreshold):
            return self.threshold
        cal = getattr(self, "calibrated_threshold", None)
        if cal is not None and cal.value_ is not None:
            return cal.value_
        return self.detector.default_threshold

    def _apply_suppress(self, scores: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
        for w in self.suppress or []:  # maintenance / known-outage windows
            idx = scores.index
            if not isinstance(idx, pd.DatetimeIndex):
                continue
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

    def score_preprocessed(self, df: pd.DataFrame) -> pd.Series | pd.DataFrame:
        scores = self.detector.score(self._inputs(df))
        if self.operating:
            mask = operating_mask(df, self.operating)
            scores = scores.where(mask.reindex(scores.index).to_numpy() if isinstance(scores, pd.Series)
                                  else mask.reindex(scores.index), 0.0)
        return self._apply_suppress(scores)

    def detect_preprocessed(self, df: pd.DataFrame) -> DetectionResult:
        scores = self.score_preprocessed(df)
        thr = resolve_threshold(self.current_threshold, scores)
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
        for attr in ("window", "window_", "detrend_window"):
            w = getattr(d, attr, None)
            if w is not None:
                if isinstance(w, (int, np.integer)):
                    return int(w) * 2
                return pd.Timedelta(w) * 2
        if hasattr(d, "m"):
            return int(d.m) * 20
        return 500
