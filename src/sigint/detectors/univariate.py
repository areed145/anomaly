"""Univariate (per-tag) batch detectors.

All are vectorised with pandas/numpy. Windows may be a number of samples
(``window=120``) or, on a DatetimeIndex, a duration (``window="2h"``); duration
windows are the right choice for irregularly sampled historian data.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..base import BaseDetector
from ..utils import (
    IQR_TO_SIGMA,
    check_window,
    estimate_period,
    is_time_window,
    njit,
    robust_location_scale,
    sliding_mean_std,
)


def _direction(z: pd.Series | np.ndarray, direction: str):
    if direction == "up":
        return np.maximum(z, 0) if isinstance(z, np.ndarray) else z.clip(lower=0)
    if direction == "down":
        return np.maximum(-z, 0) if isinstance(z, np.ndarray) else (-z).clip(lower=0)
    return np.abs(z)


class RollingRobustZ(BaseDetector):
    """Deviation from a rolling median in units of rolling robust sigma (IQR).

    Causal by default: each point is compared with the window *before* it, so
    it is usable for monitoring. ``center=True`` gives an offline, two-sided
    window. Robust to outliers in the window and to irregular sampling (use a
    duration window).
    """

    name = "robust_z"
    default_threshold = 5.0

    def __init__(self, window: Any = 100, min_periods: int | None = None, center: bool = False,
                 direction: str = "both", scale_floor: float = 0.05):
        self.window = window
        self.min_periods = min_periods
        self.center = center
        self.direction = direction
        self.scale_floor = scale_floor

    def fit(self, X):
        s = X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X
        self._global_scale = robust_location_scale(pd.to_numeric(s, errors="coerce").to_numpy())[1]
        self._fitted = True
        return self

    def _score_series(self, s: pd.Series) -> pd.Series:
        w = check_window(self.window, s.index)
        mp = self.min_periods or (5 if is_time_window(w) else max(5, int(w) // 4))
        valid = s.dropna()
        if self.center:
            r = valid.rolling(w, min_periods=mp, center=True)
        else:
            r = valid.rolling(w, min_periods=mp, closed="left")
        med = r.median()
        sig = (r.quantile(0.75) - r.quantile(0.25)) * IQR_TO_SIGMA
        gscale = getattr(self, "_global_scale", None) or robust_location_scale(valid.to_numpy())[1]
        sig = sig.clip(lower=max(self.scale_floor * gscale, 1e-12))
        z = (valid - med) / sig
        return _direction(z, self.direction).reindex(s.index).rename(s.name)


class EWMAControl(BaseDetector):
    """Time-aware EWMA control chart.

    Mean and variance are exponentially weighted with a *half-life in time*
    (``halflife="30min"``) when the index is datetime, so irregular samples are
    weighted by elapsed time rather than by count. Score = |x - mean| / std.
    """

    name = "ewma"
    default_threshold = 5.0

    def __init__(self, halflife: Any = 50, direction: str = "both", min_periods: int = 10,
                 scale_floor: float = 0.05):
        self.halflife = halflife
        self.direction = direction
        self.min_periods = min_periods
        self.scale_floor = scale_floor

    def _score_series(self, s: pd.Series) -> pd.Series:
        v = s.dropna()
        if is_time_window(self.halflife):
            check_window(self.halflife, v.index)
            kw = {"halflife": pd.Timedelta(self.halflife), "times": v.index}
        else:
            kw = {"halflife": float(self.halflife)}
        mu = v.ewm(**kw).mean().shift(1)
        resid = v - mu
        var = (resid ** 2).ewm(**kw).mean().shift(1)
        gscale = robust_location_scale(np.diff(v.to_numpy()))[1] if len(v) > 2 else 1.0
        sd = np.sqrt(var).clip(lower=max(self.scale_floor * gscale, 1e-12))
        z = resid / sd
        z.iloc[: self.min_periods] = np.nan
        return _direction(z, self.direction).reindex(s.index).rename(s.name)


@njit(cache=False)
def _cusum(z: np.ndarray, k: float, h: float, reset: bool) -> np.ndarray:
    n = z.shape[0]
    out = np.zeros(n)
    sp = 0.0
    sn = 0.0
    for i in range(n):
        zi = z[i]
        if zi != zi:  # NaN
            out[i] = max(sp, sn)
            continue
        sp = max(0.0, sp + zi - k)
        sn = max(0.0, sn - zi - k)
        out[i] = max(sp, sn)
        if reset and out[i] > h:
            sp = 0.0
            sn = 0.0
    return out


class CUSUM(BaseDetector):
    """Two-sided tabular CUSUM for small persistent shifts and drifts.

    Good at catching slow sensor drift and fouling that spike detectors miss.
    The in-control mean/sigma come from ``fit`` data (recommended) or the
    first ``warmup`` samples. ``k`` is the allowance (in sigmas), ``h`` the
    decision interval; the score is the CUSUM statistic, so the default
    threshold equals ``h``.
    """

    name = "cusum"

    def __init__(self, k: float = 0.5, h: float = 8.0, warmup: int | float = 0.2, reset: bool = True):
        self.k = k
        self.h = h
        self.warmup = warmup
        self.reset = reset

    @property
    def default_threshold(self) -> float:  # type: ignore[override]
        return self.h

    def fit(self, X):
        s = X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X
        self._loc, self._scale = robust_location_scale(pd.to_numeric(s, errors="coerce").to_numpy())
        self._fitted = True
        return self

    def _score_series(self, s: pd.Series) -> pd.Series:
        x = s.to_numpy(dtype=float)
        if getattr(self, "_fitted", False):
            loc, scale = self._loc, self._scale
        else:
            n = int(self.warmup * len(x)) if isinstance(self.warmup, float) else int(self.warmup)
            loc, scale = robust_location_scale(x[: max(n, 10)])
        z = (x - loc) / scale
        return pd.Series(_cusum(z, float(self.k), float(self.h), bool(self.reset)), index=s.index, name=s.name)


class SeasonalProfile(BaseDetector):
    """Compare each point with the typical value for its phase in a cycle.

    For daily patterns (ambient-temperature-driven compressor load, plunger
    lift cycles, gas-lift schedules) use ``period="1D", bucket="30min"``; for
    weekly use ``period="7D"``. The profile (median + MAD per bucket) is
    learned in ``fit`` or from the scored data itself. ``detrend_window``
    additionally removes slow level changes from the residual.
    """

    name = "seasonal"
    default_threshold = 5.0

    def __init__(self, period: Any = "1D", bucket: Any = "1h", detrend_window: Any = None,
                 direction: str = "both", scale_floor: float = 0.1):
        self.period = period
        self.bucket = bucket
        self.detrend_window = detrend_window
        self.direction = direction
        self.scale_floor = scale_floor

    def _phase(self, index: pd.Index) -> np.ndarray:
        if isinstance(index, pd.DatetimeIndex):
            idx = index.tz_localize(None) if index.tz is not None else index  # wall-clock time
            secs = idx.as_unit("ns").asi8 // 10**9
            per = int(pd.Timedelta(self.period).total_seconds())
            b = int(pd.Timedelta(self.bucket).total_seconds())
            return ((secs % per) // b).astype(int)
        return (np.arange(len(index)) % int(self.period)) // int(self.bucket if not isinstance(self.bucket, str) else 1)

    def fit(self, X):
        s = (X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X).astype(float)
        self._profile = self._build(s)
        self._fitted = True
        return self

    def _build(self, s: pd.Series):
        ph = self._phase(s.index)
        g = pd.DataFrame({"v": s.to_numpy(), "p": ph}).dropna().groupby("p")["v"]
        med = g.median()
        mad = g.apply(lambda v: np.median(np.abs(v - np.median(v))) * 1.4826)
        floor = max(self.scale_floor * float(mad.median() if len(mad) else 1.0), 1e-12)
        return med, mad.clip(lower=floor)

    def _score_series(self, s: pd.Series) -> pd.Series:
        med, mad = self._profile if getattr(self, "_fitted", False) else self._build(s)
        ph = self._phase(s.index)
        expected = pd.Series(ph).map(med).to_numpy()
        scale = pd.Series(ph).map(mad).to_numpy()
        resid = pd.Series(s.to_numpy() - expected, index=s.index)
        if self.detrend_window is not None:
            resid = resid - resid.rolling(self.detrend_window, min_periods=1).median().shift(1).fillna(0)
        z = resid / np.where(np.isfinite(scale), scale, np.nanmedian(scale))
        return _direction(z, self.direction).rename(s.name)

    def expected(self, index: pd.Index) -> pd.Series:
        med, _ = self._profile
        return pd.Series(pd.Series(self._phase(index)).map(med).to_numpy(), index=index)


class RateOfChange(BaseDetector):
    """Spikes / steps: robust z-score of the rate of change (per second on a DatetimeIndex)."""

    name = "rate_of_change"
    default_threshold = 6.0

    def __init__(self, per_time: bool = True, window: Any = None, direction: str = "both"):
        self.per_time = per_time
        self.window = window
        self.direction = direction

    def fit(self, X):
        s = (X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X).astype(float)
        self._loc, self._scale = robust_location_scale(self._rate(s).to_numpy())
        self._fitted = True
        return self

    def _rate(self, s: pd.Series) -> pd.Series:
        v = s.dropna()
        d = v.diff()
        if self.per_time and isinstance(v.index, pd.DatetimeIndex):
            dt = pd.Series(np.diff(v.index.as_unit("ns").asi8, prepend=v.index.as_unit("ns").asi8[0]) / 1e9, index=v.index)
            d = d / dt.where(dt > 0)
        return d

    def _score_series(self, s: pd.Series) -> pd.Series:
        rate = self._rate(s)
        if self.window is not None:
            r = rate.rolling(self.window, min_periods=5, closed="left")
            loc = r.median()
            sc = ((r.quantile(0.75) - r.quantile(0.25)) * IQR_TO_SIGMA)
            sc = sc.clip(lower=robust_location_scale(rate.to_numpy())[1] * 0.05)
        elif getattr(self, "_fitted", False):
            loc, sc = self._loc, self._scale
        else:
            loc, sc = robust_location_scale(rate.to_numpy())
        z = (rate - loc) / sc
        return _direction(z, self.direction).reindex(s.index).rename(s.name)


class Flatline(BaseDetector):
    """Stuck / frozen sensor: value unchanged (within ``tolerance``) for too long.

    The classic PI failure mode: an interface drops and the archive repeats
    the last good value, or a transmitter freezes. Score = elapsed time of the
    current flat run / ``min_duration`` (so the default threshold is 1).
    ``min_duration`` is a duration on a DatetimeIndex, otherwise a sample count.
    """

    name = "flatline"
    default_threshold = 1.0

    def __init__(self, min_duration: Any = "2h", tolerance: float = 0.0, relative: bool = False):
        self.min_duration = min_duration
        self.tolerance = tolerance
        self.relative = relative

    def _score_series(self, s: pd.Series) -> pd.Series:
        v = s.dropna()
        if v.empty:
            return pd.Series(np.nan, index=s.index, name=s.name)
        x = v.to_numpy()
        tol = self.tolerance * (np.nanmedian(np.abs(x)) if self.relative else 1.0)
        changed = np.concatenate([[True], np.abs(np.diff(x)) > tol])
        run = np.cumsum(changed)
        if is_time_window(self.min_duration) and isinstance(v.index, pd.DatetimeIndex):
            t = v.index.as_unit("ns").asi8 / 1e9
            start = pd.Series(t).groupby(run).transform("first").to_numpy()
            elapsed = t - start
            score = elapsed / pd.Timedelta(self.min_duration).total_seconds()
        else:
            pos = np.arange(len(x))
            start = pd.Series(pos).groupby(run).transform("first").to_numpy()
            score = (pos - start + 1) / float(self.min_duration)
        # when a run qualifies, mark the whole run (back-fill to its start)
        sc = pd.Series(score, index=v.index)
        run_max = sc.groupby(run).transform("max").to_numpy()
        sc = pd.Series(np.where(run_max >= 1.0, np.maximum(run_max, 1.0), score), index=v.index)
        return sc.reindex(s.index).ffill().rename(s.name)


class RangeCheck(BaseDetector):
    """Engineering limits: hard low/high bounds and a maximum rate of change (units/second).

    Score is 0 inside the envelope and > 1 outside; default threshold 0.5. Use
    for physically impossible readings (negative absolute pressure, valve
    position > 100 %, flow above meter range).
    """

    name = "range"
    default_threshold = 0.5

    def __init__(self, low: float | None = None, high: float | None = None, max_rate: float | None = None):
        self.low = low
        self.high = high
        self.max_rate = max_rate

    def _score_series(self, s: pd.Series) -> pd.Series:
        x = s.to_numpy(dtype=float)
        span = (self.high - self.low) if (self.low is not None and self.high is not None) else None
        score = np.zeros_like(x)
        if self.high is not None:
            ex = x - self.high
            norm = span or max(abs(self.high), 1.0)
            score = np.where(ex > 0, np.maximum(score, 1 + ex / norm), score)
        if self.low is not None:
            ex = self.low - x
            norm = span or max(abs(self.low), 1.0)
            score = np.where(ex > 0, np.maximum(score, 1 + ex / norm), score)
        if self.max_rate is not None:
            rate = RateOfChange(per_time=True)._rate(s).reindex(s.index).abs().to_numpy()
            r = np.where(np.isfinite(rate), rate / self.max_rate, 0)
            score = np.where(r > 1, np.maximum(score, r), score)
        score[np.isnan(x)] = np.nan
        return pd.Series(score, index=s.index, name=s.name)


def matrix_profile(T: np.ndarray, m: int) -> np.ndarray:
    """Self-join z-normalised matrix profile (STOMP). Uses ``stumpy`` when installed."""
    T = np.asarray(T, dtype=float)
    try:  # pragma: no cover - optional dependency
        import stumpy

        return stumpy.stump(T, m)[:, 0].astype(float)
    except ImportError:
        pass
    n = len(T)
    l = n - m + 1
    mu, sig = sliding_mean_std(T, m)
    sig = np.maximum(sig, 1e-8 * max(np.std(T), 1e-12))
    qt_first = np.convolve(T, T[:m][::-1], mode="valid")  # QT[i, 0] == QT[0, i]
    excl = max(1, m // 4)
    P = np.full(l, np.inf)
    QT = qt_first.copy()
    for i in range(l):
        if i > 0:
            QT[1:] = QT[:-1] - T[: l - 1] * T[i - 1] + T[m : m + l - 1] * T[i + m - 1]
            QT[0] = qt_first[i]
        D = 2.0 * m * (1.0 - (QT - m * mu[i] * mu) / (m * sig[i] * sig))
        D[max(0, i - excl) : i + excl + 1] = np.inf
        P[i] = np.sqrt(max(D.min(), 0.0))
    return P


class MatrixProfileDiscord(BaseDetector):
    """Shape anomalies (discords): subsequences unlike anything else in the series.

    Catches abnormal *patterns* with normal amplitude: a pump stroke with a
    different shape, an irregular plunger cycle, a compressor start-up that
    looks unusual. Needs regularly sampled data (resample first). O(n^2) - fine
    for tens of thousands of points; install ``stumpy`` for larger series.
    Score is the robust z of the matrix-profile distance, spread over each
    subsequence.
    """

    name = "matrix_profile"
    default_threshold = 5.0

    def __init__(self, m: int | None = 50):
        self.m = m

    def _score_series(self, s: pd.Series) -> pd.Series:
        x = s.interpolate(limit_direction="both").to_numpy(dtype=float)
        m = int(self.m) if self.m else estimate_period(x)  # None: the series' dominant period
        if len(x) < 3 * m or not np.isfinite(x).all():
            return pd.Series(np.nan, index=s.index, name=s.name)
        P = matrix_profile(x, m)
        P[~np.isfinite(P)] = np.nan
        med, sc = robust_location_scale(P)
        z = (P - med) / sc
        # point score = max z of subsequences covering it
        out = pd.Series(np.concatenate([z, np.full(m - 1, np.nan)])).rolling(m, min_periods=1).max()
        return pd.Series(out.to_numpy(), index=s.index, name=s.name)
