"""Threshold strategies that turn scores into flags.

All expose ``compute(scores) -> float``. Pass an instance anywhere a numeric
threshold is accepted (``detector.detect(X, threshold=POTThreshold())``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .utils import robust_location_scale, to_events


@dataclass
class StaticThreshold:
    value: float

    def compute(self, scores: np.ndarray) -> float:
        return float(self.value)


@dataclass
class QuantileThreshold:
    """Flag the top ``1 - q`` fraction of scores (use when a contamination rate is known)."""

    q: float = 0.99

    def compute(self, scores: np.ndarray) -> float:
        s = scores[np.isfinite(scores)]
        return float(np.quantile(s, self.q)) if s.size else np.inf


@dataclass
class RobustThreshold:
    """median + k * MAD-sigma of the scores themselves."""

    k: float = 5.0

    def compute(self, scores: np.ndarray) -> float:
        med, sc = robust_location_scale(scores)
        return med + self.k * sc


@dataclass
class POTThreshold:
    """Peaks-over-threshold (extreme value theory, as in SPOT, Siffer et al. 2017).

    Fits a generalised Pareto distribution to the exceedances above the
    ``level`` quantile and returns the score whose exceedance probability is
    ``risk``. Adapts to heavy-tailed score distributions without a hand-tuned k.
    """

    risk: float = 1e-4
    level: float = 0.98

    def compute(self, scores: np.ndarray) -> float:
        from scipy.stats import genpareto

        s = scores[np.isfinite(scores)]
        if s.size < 50:
            return RobustThreshold().compute(s)
        t = float(np.quantile(s, self.level))
        exc = s[s > t] - t
        if exc.size < 10:
            return float(s.max())
        gamma, _, sigma = genpareto.fit(exc, floc=0.0)
        n, nt = s.size, exc.size
        r = self.risk * n / nt
        if abs(gamma) < 1e-6:
            return t - sigma * np.log(r)
        return float(t + sigma / gamma * (r ** (-gamma) - 1.0))


@dataclass
class AlertRateThreshold:
    """Threshold set from an alert budget: about ``per_day`` alerts per day on normal data.

    The default for a fitted :class:`~sigint.pipeline.Pipeline`. Call
    :meth:`calibrate` with scores from known-good history (the pipeline does
    this in ``fit``); the threshold is then fixed until the next calibration.

    How: exceedances of a low base level (the ``base_quantile`` of the scores)
    are grouped into events the same way alerts are (``merge_gap``,
    ``min_duration``), giving one peak per excursion and a base rate of
    excursions per day. If the history holds at least ``min_events`` excursions
    above the budget, the threshold is read off the sorted peaks; otherwise a
    generalised Pareto tail is fitted to the peaks (declustered
    peaks-over-threshold) and extrapolated. ``floor`` stops calibration on a
    very quiet history from producing a hair-trigger threshold.

    Without a DatetimeIndex, ``samples_per_day`` says how many samples make a day.
    """

    per_day: float = 1.0 / 7
    merge_gap: Any = None
    min_duration: Any = None
    base_quantile: float = 0.95
    min_events: int = 5
    floor: float | None = None
    samples_per_day: float | None = None
    min_days: float = 7.0
    value_: float | None = None
    info_: dict = field(default_factory=dict)

    def _days(self, s: pd.Series) -> float:
        idx = s.index
        if isinstance(idx, pd.DatetimeIndex) and len(idx) > 1:
            return max((idx[-1] - idx[0]) / pd.Timedelta("1D"), 1e-9)
        if self.samples_per_day:
            return len(s) / float(self.samples_per_day)
        raise ValueError("AlertRateThreshold needs a DatetimeIndex or samples_per_day")

    def calibrate(self, scores: pd.Series | pd.DataFrame) -> float:
        s = scores.max(axis=1) if isinstance(scores, pd.DataFrame) else scores
        s = pd.Series(np.asarray(s, dtype=float), index=s.index)
        fin = s[np.isfinite(s.to_numpy())]
        if len(fin) < 20:
            raise ValueError("need at least 20 finite scores to calibrate an alert rate")
        days = self._days(fin)
        u0 = float(np.quantile(fin, self.base_quantile))
        ev = to_events(s > u0, s.fillna(-np.inf), merge_gap=self.merge_gap, min_duration=self.min_duration)
        peaks = np.sort(ev["peak_score"].to_numpy(dtype=float))[::-1] if len(ev) else np.array([])
        allowed = self.per_day * days  # alerts the budget allows over this history
        method = "empirical"
        if len(peaks) == 0:
            thr, method = float(fin.max()), "max"
        elif allowed >= len(peaks):
            thr = u0
        elif allowed >= self.min_events or len(peaks) < 10:
            k = int(np.floor(allowed))
            thr = float(peaks[k]) if k < len(peaks) else u0
            if len(peaks) < 10 and allowed < self.min_events:
                method = "max"
                thr = float(peaks[0])
        else:
            from scipy.stats import genpareto

            exc = peaks - u0
            xi, _, sigma = genpareto.fit(exc, floc=0.0)
            xi = float(np.clip(xi, -0.5, 0.5))  # keep extrapolation sane on short histories
            ratio = len(peaks) / allowed  # need P(peak > u) = allowed / n_peaks
            thr = u0 + (sigma * np.log(ratio) if abs(xi) < 1e-6 else sigma / xi * (ratio ** xi - 1.0))
            if xi < 0:  # bounded tail: never beyond its end point
                thr = min(thr, u0 - sigma / xi)
            thr = max(float(thr), float(peaks[0]) if allowed < 1 else float(peaks[int(allowed)]))
            method = "gpd"
        if self.floor is not None:
            thr = max(thr, float(self.floor))
        self.value_ = float(thr)
        self.info_ = {"method": method, "days": float(days), "base_level": u0, "excursions": int(len(peaks)),
                      "budget_alerts": float(allowed), "threshold": self.value_,
                      "provisional": bool(days < self.min_days)}
        return self.value_

    @property
    def provisional(self) -> bool:
        return bool((self.info_ or {}).get("provisional"))

    def compute(self, scores: np.ndarray) -> float:
        if self.value_ is None:
            raise RuntimeError("AlertRateThreshold is not calibrated; call calibrate(scores) or Pipeline.fit()")
        return self.value_


def make_threshold(spec) -> object:
    """Build from a number or a dict like ``{"type": "pot", "risk": 1e-4}``."""
    if spec is None or isinstance(spec, (int, float)):
        return spec
    if hasattr(spec, "compute"):
        return spec
    spec = dict(spec)
    kind = spec.pop("type", "static").lower()
    if kind in ("alert_rate", "rate") and "per_week" in spec:
        spec["per_day"] = float(spec.pop("per_week")) / 7.0
    table = {"static": StaticThreshold, "quantile": QuantileThreshold, "robust": RobustThreshold,
             "pot": POTThreshold, "evt": POTThreshold, "alert_rate": AlertRateThreshold,
             "rate": AlertRateThreshold}
    return table[kind](**spec)
