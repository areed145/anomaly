"""Online detectors: constant work per sample, explicit state, irregular-time aware.

Time-based parameters (``halflife="30min"``) make the adaptation rate depend
on *elapsed time*, not sample count, so a tag that reports once an hour and
one that reports every second behave consistently. Pass ``t`` (datetime or
epoch seconds) to ``update``; without ``t`` each sample counts as one step.

Each ``update`` scores the sample against the state *before* learning from it.
Large outliers are winsorised before they enter the baseline so a spike does
not inflate the variance and hide the next one.
"""

from __future__ import annotations

import bisect
import math
from collections import deque
from typing import Any

import numpy as np
import pandas as pd

from ..base import StreamingDetector, to_seconds
from ..utils import is_time_window


def _steps(halflife: Any, dt: float | None) -> float:
    """Half-life expressed in 'steps' of the current interval -> smoothing alpha."""
    if is_time_window(halflife):
        hl = pd.Timedelta(halflife).total_seconds()
        dt = 1.0 if dt is None else max(dt, 0.0)
        # first sample after a long outage: fully trust the new information
        return 1.0 - 0.5 ** (dt / hl)
    return 1.0 - 0.5 ** (1.0 / float(halflife))


def _dir(z: float, direction: str) -> float:
    if direction == "up":
        return max(z, 0.0)
    if direction == "down":
        return max(-z, 0.0)
    return abs(z)


class StreamingEWMA(StreamingDetector):
    """Online EWMA mean/variance control chart with time-based half-life."""

    name = "streaming_ewma"
    default_threshold = 5.0

    def __init__(self, halflife: Any = 50, warmup: int = 20, direction: str = "both",
                 clip: float = 5.0, scale_floor: float = 0.05):
        self.halflife = halflife
        self.warmup = warmup
        self.direction = direction
        self.clip = clip
        self.scale_floor = scale_floor
        self.reset()

    def reset(self) -> None:
        self._s_mean = None
        self._s_var = 0.0
        self._s_slow_var = 0.0
        self._s_n = 0
        self._s_t = None

    def update(self, x: Any, t: Any = None) -> float:
        x = float(x) if x is not None else math.nan
        t = to_seconds(t)
        if not math.isfinite(x):
            return math.nan
        if self._s_mean is None:
            self._s_mean, self._s_n, self._s_t = x, 1, t
            return math.nan
        dt = (t - self._s_t) if (t is not None and self._s_t is not None) else None
        a = _steps(self.halflife, dt)
        if self._s_n < self.warmup:  # plain running mean/variance until warmed up
            a = max(a, 1.0 / (self._s_n + 1))
        a_slow = 1.0 - (1.0 - a) ** 0.1  # 10x longer half-life
        if self._s_n < self.warmup:
            a_slow = a
        resid = x - self._s_mean
        floor = self.scale_floor * math.sqrt(self._s_slow_var) if self._s_slow_var > 0 else 0.0
        sd = max(math.sqrt(self._s_var), floor, 1e-12)
        z = resid / sd
        score = _dir(z, self.direction) if self._s_n >= self.warmup else math.nan
        r = resid if self._s_n < self.warmup else max(-self.clip * sd, min(self.clip * sd, resid))
        self._s_mean += a * r
        self._s_var = (1 - a) * (self._s_var + a * r * r)
        self._s_slow_var = (1 - a_slow) * (self._s_slow_var + a_slow * r * r)
        self._s_n += 1
        self._s_t = t
        return score


class StreamingRobustZ(StreamingDetector):
    """Online rolling median / IQR z-score over the last ``window`` samples (O(window) per update)."""

    name = "streaming_robust_z"
    default_threshold = 5.0

    def __init__(self, window: int = 100, min_periods: int = 20, direction: str = "both", scale_floor: float = 1e-9):
        self.window = window
        self.min_periods = min_periods
        self.direction = direction
        self.scale_floor = scale_floor
        self.reset()

    def reset(self) -> None:
        self._s_buf: deque = deque()
        self._s_sorted: list = []

    def set_state(self, state: dict) -> None:
        self._s_buf = deque(float(v) for v in state.get("_s_buf", []))
        self._s_sorted = sorted(self._s_buf)

    def _q(self, q: float) -> float:
        s = self._s_sorted
        pos = q * (len(s) - 1)
        lo = int(math.floor(pos))
        hi = min(lo + 1, len(s) - 1)
        return s[lo] + (s[hi] - s[lo]) * (pos - lo)

    def update(self, x: Any, t: Any = None) -> float:
        x = float(x) if x is not None else math.nan
        if not math.isfinite(x):
            return math.nan
        score = math.nan
        if len(self._s_buf) >= self.min_periods:
            med = self._q(0.5)
            sig = max((self._q(0.75) - self._q(0.25)) / 1.349, self.scale_floor)
            score = _dir((x - med) / sig, self.direction)
        self._s_buf.append(x)
        bisect.insort(self._s_sorted, x)
        if len(self._s_buf) > self.window:
            old = self._s_buf.popleft()
            del self._s_sorted[bisect.bisect_left(self._s_sorted, old)]
        return score


class StreamingCUSUM(StreamingDetector):
    """Online two-sided CUSUM against a reference learned during ``warmup`` (or ``fit``)."""

    name = "streaming_cusum"

    def __init__(self, k: float = 0.5, h: float = 8.0, warmup: int = 100, reset_on_alarm: bool = True):
        self.k = k
        self.h = h
        self.warmup = warmup
        self.reset_on_alarm = reset_on_alarm
        self.reset()

    @property
    def default_threshold(self) -> float:  # type: ignore[override]
        return self.h

    def reset(self) -> None:
        self._s_ref: list = []
        self._s_loc = None
        self._s_scale = None
        self._s_sp = 0.0
        self._s_sn = 0.0

    def update(self, x: Any, t: Any = None) -> float:
        x = float(x) if x is not None else math.nan
        if not math.isfinite(x):
            return math.nan
        if self._s_loc is None:
            self._s_ref.append(x)
            if len(self._s_ref) >= self.warmup:
                arr = np.asarray(self._s_ref)
                self._s_loc = float(np.median(arr))
                mad = float(np.median(np.abs(arr - self._s_loc))) * 1.4826
                self._s_scale = mad if mad > 0 else float(np.std(arr)) or 1.0
                self._s_ref = []
            return math.nan
        z = (x - self._s_loc) / self._s_scale
        self._s_sp = max(0.0, self._s_sp + z - self.k)
        self._s_sn = max(0.0, self._s_sn - z - self.k)
        s = max(self._s_sp, self._s_sn)
        if self.reset_on_alarm and s > self.h:
            self._s_sp = self._s_sn = 0.0
        return s


class StreamingFlatline(StreamingDetector):
    """Online stuck-sensor detector. Score = time (or samples) since the value last changed / min_duration."""

    name = "streaming_flatline"
    default_threshold = 1.0

    def __init__(self, min_duration: Any = "2h", tolerance: float = 0.0):
        self.min_duration = min_duration
        self.tolerance = tolerance
        self.reset()

    def reset(self) -> None:
        self._s_last = None
        self._s_since = None
        self._s_count = 0

    def update(self, x: Any, t: Any = None) -> float:
        x = float(x) if x is not None else math.nan
        t = to_seconds(t)
        if not math.isfinite(x):
            return math.nan
        if self._s_last is None or abs(x - self._s_last) > self.tolerance:
            self._s_last, self._s_since, self._s_count = x, t, 1
            return 0.0
        self._s_count += 1
        if is_time_window(self.min_duration) and t is not None and self._s_since is not None:
            return (t - self._s_since) / pd.Timedelta(self.min_duration).total_seconds()
        return self._s_count / float(self.min_duration if not is_time_window(self.min_duration) else 1e18)


class StreamingMahalanobis(StreamingDetector):
    """Online multivariate detector: exponentially weighted mean and covariance.

    Captures correlation breaks in streams (a pair of pressures that normally
    move together diverging). Missing tags in a sample are handled by using the
    observed sub-vector. The score is converted to a z-like value via the
    chi-square tail probability so its scale does not depend on the number of
    tags (threshold ~5 regardless of dimension).
    """

    name = "streaming_mahalanobis"
    multivariate = True
    default_threshold = 5.0

    def __init__(self, halflife: Any = 200, warmup: int = 50, columns: list[str] | None = None,
                 clip: float = 6.0, ridge: float = 1e-6):
        self.halflife = halflife
        self.warmup = warmup
        self.columns = columns
        self.clip = clip
        self.ridge = ridge
        self.reset()

    def reset(self) -> None:
        self._s_mean = None
        self._s_cov = None
        self._s_n = 0
        self._s_t = None

    def update(self, x: Any, t: Any = None) -> float:
        from scipy.stats import chi2, norm

        v = self._vector(x)
        t = to_seconds(t)
        obs = np.isfinite(v)
        if not obs.any():
            return math.nan
        if self._s_mean is None:
            self._s_mean = np.where(obs, v, 0.0)
            self._s_cov = np.eye(len(v)) * 0.0
            self._s_n, self._s_t = 1, t
            return math.nan
        mean = np.asarray(self._s_mean, dtype=float)
        cov = np.asarray(self._s_cov, dtype=float)
        dt = (t - self._s_t) if (t is not None and self._s_t is not None) else None
        a = _steps(self.halflife, dt) if self._s_n >= self.warmup else 1.0 / (self._s_n + 1)
        d = np.where(obs, v - mean, 0.0)
        score = math.nan
        if self._s_n >= self.warmup:
            idx = np.flatnonzero(obs)
            sub = cov[np.ix_(idx, idx)]
            sub = sub + np.eye(len(idx)) * (self.ridge * (np.trace(sub) / len(idx) + 1e-12))
            try:
                d2 = float(d[idx] @ np.linalg.solve(sub, d[idx]))
            except np.linalg.LinAlgError:
                d2 = float(d[idx] @ np.linalg.pinv(sub) @ d[idx])
            p = len(idx)
            sf = chi2.sf(d2, p)
            score = float(norm.isf(sf / 2)) if sf > 0 else math.sqrt(max(d2, 0.0))
            if math.isfinite(score) and score > self.clip:
                d = d * (self.clip / score)  # winsorise the update
        mean = mean + a * d
        cov = (1 - a) * (cov + a * np.outer(d, d))
        self._s_mean, self._s_cov = mean, cov
        self._s_n += 1
        self._s_t = t
        return score
