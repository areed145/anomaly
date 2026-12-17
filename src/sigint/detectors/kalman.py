"""Kalman-filter detectors: state estimation for irregular data and sensor fusion.

* :class:`KalmanDetector` - local-level or local-linear-trend model for one
  tag. Uses the true time gap between samples (process noise grows with dt),
  so it is native to irregular / compressed historian data and to gaps.
  The score is the normalised innovation |y - y_pred| / sqrt(S). It also
  works as a denoiser (:meth:`KalmanDetector.filter`).
* :class:`SensorFusionKalman` - several redundant or related sensors that
  measure the same underlying quantity (two pressure transmitters on a
  header, meter vs. allocated flow, redundant temperature elements). Learns
  each sensor's offset/gain/noise, fuses them into one best estimate, and
  scores *each sensor* against the fused estimate, so you can tell which
  instrument is drifting or failed. Sensors may report asynchronously.

Noise variances are estimated automatically (method of moments on warm-up
data, or maximum likelihood in ``fit``) unless given explicitly. ``q`` is per
second when timestamps are available, else per sample.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from ..base import StreamingDetector, to_seconds
from ..utils import as_frame, as_series, robust_location_scale


def estimate_noise(values: np.ndarray, times: np.ndarray | None = None) -> tuple[float, float]:
    """Method-of-moments (q, r) for a random walk + white noise.

    For y_t = x_t + e_t, x a random walk: Var(dy) = q*dt + 2r and
    Cov(dy_t, dy_{t-1}) = -r. Robustified with winsorised differences.
    """
    y = np.asarray(values, dtype=float)
    ok = np.isfinite(y)
    y = y[ok]
    if len(y) < 5:
        return 1e-6, 1e-6
    if times is not None:
        t = np.asarray(times, dtype=float)[ok]
        dt = np.diff(t)
        dt = np.where(dt > 0, dt, np.nan)
        mdt = float(np.nanmedian(dt)) if np.isfinite(dt).any() else 1.0
    else:
        mdt = 1.0
    d = np.diff(y)
    med, sc = robust_location_scale(d)
    d = np.clip(d, med - 5 * sc, med + 5 * sc) - med
    var = float(np.mean(d * d))
    cov1 = float(np.mean(d[1:] * d[:-1])) if len(d) > 2 else 0.0
    yv = float(np.var(y)) or 1.0
    r = max(-cov1, 1e-6 * var, 1e-12 * yv, 1e-12)
    q = max((var - 2 * r) / mdt, 1e-4 * r / mdt, 1e-12)
    return q, r


class KalmanDetector(StreamingDetector):
    """Univariate Kalman filter (local level, or level + trend) with innovation scoring.

    Parameters
    ----------
    trend:       add a slope state (ramps, decline curves, slow drift).
    q, r:        process (level random-walk) / measurement noise variance.
                 ``None`` = estimate.
    slope_timescale: with ``trend``, roughly how long a slope persists
                 (duration or samples); sets the slope noise. Default 50
                 median sample intervals.
    warmup:      samples used to estimate q and r when not given or fitted.
    gate:        innovations beyond this many sigmas are not used to update
                 the state (outlier rejection) ...
    max_reject:  ... unless that many in a row are rejected, which is treated
                 as a genuine level shift and the filter re-converges.
    """

    name = "kalman"
    default_threshold = 5.0

    def __init__(self, trend: bool = False, q: float | None = None, r: float | None = None,
                 warmup: int = 50, gate: float = 6.0, max_reject: int = 5, direction: str = "both",
                 slope_timescale: Any = None):
        self.trend = trend
        self.slope_timescale = slope_timescale
        self.q = q
        self.r = r
        self.warmup = warmup
        self.gate = gate
        self.max_reject = max_reject
        self.direction = direction
        self.reset()

    def reset(self) -> None:
        self._s_x = None  # [level, slope]
        self._s_P = None  # [p00, p01, p11]
        self._s_t = None
        self._s_q = self.q
        self._s_r = self.r
        self._s_buf: list = []
        self._s_rej = 0
        self._s_n = 0
        self._s_qs = None  # slope noise
        self._s_yvar = None

    # ------------------------------------------------------------------ core
    def _tau(self, dt: float, timed: bool) -> float:
        ts = self.slope_timescale
        if ts is None:
            return 50.0 * max(dt, 1e-9)
        if isinstance(ts, (int, float)):
            return float(ts) * (max(dt, 1e-9) if timed else 1.0)
        return pd.Timedelta(ts).total_seconds() if timed else 50.0

    def _init_from(self, y: float, t: float | None) -> None:
        self._s_x = [y, 0.0]
        self._s_P = [self._s_r, 0.0, 0.0]
        self._s_t = t

    def update(self, x: Any, t: Any = None) -> float:
        y = float(x) if x is not None else math.nan
        t = to_seconds(t)
        if not math.isfinite(y):
            return math.nan
        if self._s_q is None or self._s_r is None:
            self._s_buf.append((t if t is not None else float(len(self._s_buf)), y))
            if len(self._s_buf) < self.warmup:
                return math.nan
            arr = np.asarray(self._s_buf, dtype=float)
            q, r = estimate_noise(arr[:, 1], arr[:, 0] if t is not None else None)
            self._s_q = self.q if self.q is not None else q
            self._s_r = self.r if self.r is not None else r
            self._s_yvar = float(np.var(arr[:, 1]))
            self._s_buf = []
            # replay the warm-up so the state reflects it
            for tt, yy in arr:
                self._step(yy, tt if t is not None else None)
            return math.nan
        return self._step(y, t)

    def _step(self, y: float, t: float | None) -> float:
        if self._s_x is None:
            self._init_from(y, t)
            self._s_n = 1
            return math.nan
        dt = 1.0 if (t is None or self._s_t is None) else max(t - self._s_t, 0.0)
        l, b = self._s_x
        p00, p01, p11 = self._s_P
        q, r = self._s_q, self._s_r
        if self.trend:
            if self._s_qs is None and dt > 0:  # first interval seen: set slope noise + prior
                tau = self._tau(dt, t is not None)
                self._s_qs = q / tau**2
                yv = self._s_yvar if self._s_yvar else max(r, q * dt) * 10
                p11 = yv / tau**2
            qs = self._s_qs or 0.0
            l = l + b * dt
            p00, p01, p11 = (p00 + 2 * dt * p01 + dt * dt * p11 + q * dt + qs * dt**3 / 3.0,
                             p01 + dt * p11 + qs * dt * dt / 2.0,
                             p11 + qs * dt)
        else:
            p00 = p00 + q * dt
        S = p00 + r
        v = y - l
        z = v / math.sqrt(S)
        self._last_nll = 0.5 * (math.log(2 * math.pi * S) + v * v / S)
        score = (abs(z) if self.direction == "both" else (max(z, 0) if self.direction == "up" else max(-z, 0)))
        if self._s_n < 3:
            score = math.nan
        accept = abs(z) <= self.gate
        if not accept:
            self._s_rej += 1
            if self._s_rej >= self.max_reject:  # persistent: treat as a real shift
                accept = True
                p00 = max(p00, v * v)
                S = p00 + r
        if accept:
            self._s_rej = 0
            k0 = p00 / S
            k1 = p01 / S
            l, b = l + k0 * v, b + k1 * v
            p00, p01, p11 = p00 - k0 * p00, p01 - k0 * p01, p11 - k1 * p01
        self._s_x = [l, b if self.trend else 0.0]
        self._s_P = [p00, p01, p11]
        self._s_t = t
        self._s_n += 1
        return score

    # ------------------------------------------------------------------ extras
    @property
    def level(self) -> float | None:
        return None if self._s_x is None else self._s_x[0]

    def fit(self, X) -> KalmanDetector:
        """Maximum-likelihood q, r on (up to the last 5000 points of) ``X``, then warm the state."""
        from scipy.optimize import minimize

        s = as_series(X).dropna()
        tail = s.iloc[-5000:]
        y = tail.to_numpy()
        tt = tail.index.as_unit("ns").asi8 / 1e9 if isinstance(tail.index, pd.DatetimeIndex) else np.arange(len(y), dtype=float)
        q0, r0 = estimate_noise(y, tt)

        def nll(p):
            q, r = math.exp(p[0]), math.exp(p[1])
            return _nll(y, tt, q, r, self.trend, self.slope_timescale)

        res = minimize(nll, x0=[math.log(q0), math.log(r0)], method="Nelder-Mead",
                       options={"maxiter": 200, "xatol": 1e-3, "fatol": 1e-3})
        q, r = (math.exp(res.x[0]), math.exp(res.x[1])) if res.success or np.isfinite(res.fun) else (q0, r0)
        self.reset()
        self._s_q = self.q if self.q is not None else q
        self._s_r = self.r if self.r is not None else r
        self._s_yvar = float(np.var(y))
        self.score(s)
        self._fitted = True
        return self

    def filter(self, X) -> pd.DataFrame:
        """Run the filter and return the estimate, innovation score and raw value."""
        s = as_series(X)
        est, scores = [], []
        times = s.index.as_unit("ns").asi8 / 1e9 if isinstance(s.index, pd.DatetimeIndex) else [None] * len(s)
        for v, t in zip(s.to_numpy(dtype=float), times, strict=True):
            scores.append(self.update(v, t))
            est.append(self.level if self.level is not None else math.nan)
        return pd.DataFrame({"value": s.to_numpy(), "estimate": est, "score": scores}, index=s.index)


def _nll(y: np.ndarray, tt: np.ndarray, q: float, r: float, trend: bool, slope_timescale: Any = None) -> float:
    """Negative log-likelihood of the innovations (no outlier gating)."""
    det = KalmanDetector(trend=trend, q=q, r=r, gate=1e18, slope_timescale=slope_timescale)
    det._s_yvar = float(np.var(y))
    total = 0.0
    for i in range(len(y)):
        if det._s_x is None:
            det._step(y[i], tt[i])
            continue
        det._step(y[i], tt[i])
        total += det._last_nll
    return total


class SensorFusionKalman(StreamingDetector):
    """Fuse redundant sensors into one estimate and score each sensor against it.

    Model: one latent process ``x`` (random walk in time) observed by each
    sensor ``i`` as ``y_i = a_i + b_i * x + noise_i``. ``reference`` fixes the
    units of ``x`` (default: first column). ``fit`` learns a, b and the noise
    of every sensor robustly; without ``fit`` this happens automatically after
    ``warmup`` rows. Each update scores sensors against the *prediction* made
    before seeing them, then updates with the sensors that pass the gate, so a
    failed sensor cannot drag the fused estimate.

    ``score`` returns the worst sensor score per row; per-sensor scores and the
    fused estimate are available from :meth:`score_sensors` and are attached to
    ``detect(...).details``.
    """

    name = "sensor_fusion"
    multivariate = True
    default_threshold = 5.0

    def __init__(self, columns: list[str] | None = None, reference: str | None = None, q: float | None = None,
                 warmup: int = 200, gate: float = 5.0, max_reject: int = 10):
        self.columns = columns
        self.reference = reference
        self.q = q
        self.warmup = warmup
        self.gate = gate
        self.max_reject = max_reject
        self.reset()

    def reset(self) -> None:
        self._s_a = None
        self._s_b = None
        self._s_r = None
        self._s_q = self.q
        self._s_x = None
        self._s_P = None
        self._s_t = None
        self._s_rej = 0
        self._s_buf: list = []
        self._s_z = None

    # ------------------------------------------------------------------ calibration
    def _calibrate(self, df: pd.DataFrame) -> None:
        cols = list(df.columns)
        ref = self.reference if self.reference in cols else cols[0]
        a = np.zeros(len(cols))
        b = np.ones(len(cols))
        Y = df.to_numpy(dtype=float)
        x = Y[:, cols.index(ref)].copy()
        for _ in range(3):
            for i, c in enumerate(cols):
                if c == ref:
                    continue
                m = np.isfinite(Y[:, i]) & np.isfinite(x)
                if m.sum() < 5:
                    continue
                xi, yi = x[m], Y[m, i]
                keep = np.ones(len(xi), bool)
                for _ in range(2):
                    if np.ptp(xi[keep]) > 0:
                        bi, ai = np.polyfit(xi[keep], yi[keep], 1)
                    else:
                        bi, ai = 1.0, float(np.median(yi[keep] - xi[keep]))
                    res = yi - (ai + bi * xi)
                    med, sc = robust_location_scale(res[keep])
                    keep = np.abs(res - med) < 4 * sc
                a[i], b[i] = ai, (bi if abs(bi) > 1e-9 else 1.0)
            X = (Y - a) / b
            x = np.nanmedian(np.where(np.isfinite(X), X, np.nan), axis=1)
        # noise of sensor i from its residual against the *other* sensors' consensus
        r = np.empty(len(cols))
        X = (Y - a) / b
        for i in range(len(cols)):
            others = np.delete(X, i, axis=1)
            ref_i = np.nanmedian(others, axis=1) if others.shape[1] else x
            res = Y[:, i] - (a[i] + b[i] * ref_i)
            r[i] = max(robust_location_scale(res)[1] ** 2, 1e-12)
        if len(cols) > 1:  # residual vs others includes the others' noise; split it
            tot = r.copy()
            others_mean = np.array([np.mean(np.delete(tot, i)) for i in range(len(cols))])
            r = np.maximum(tot - others_mean / max(len(cols) - 1, 1) * 0.5, tot * 0.25)
        times = df.index.as_unit("ns").asi8 / 1e9 if isinstance(df.index, pd.DatetimeIndex) else None
        # process noise: plain (non-winsorised) variance of increments, so real process
        # moves (setpoint changes, trips) are not mistaken for sensor faults
        dx = np.diff(x[np.isfinite(x)])
        mdt = float(np.nanmedian(np.diff(times))) if times is not None and len(times) > 1 else 1.0
        q = max(float(np.var(dx)) / max(mdt, 1e-9), 1e-12) if len(dx) > 2 else estimate_noise(x, times)[0]
        self.columns = cols
        self._s_a, self._s_b, self._s_r = a.tolist(), b.tolist(), r.tolist()
        if self.q is None:
            self._s_q = q
        else:
            self._s_q = self.q

    def fit(self, X) -> SensorFusionKalman:
        df = as_frame(X)
        if self.columns:
            df = df[list(self.columns)]
        self.reset()
        self._calibrate(df)
        self.score(df)
        self._fitted = True
        return self

    # ------------------------------------------------------------------ online
    def update(self, x: Any, t: Any = None) -> float:
        y = self._vector(x)
        t = to_seconds(t)
        if self._s_a is None:
            self._s_buf.append([t if t is not None else float(len(self._s_buf))] + y.tolist())
            if len(self._s_buf) < self.warmup:
                return math.nan
            arr = np.asarray(self._s_buf, dtype=float)
            cols = self.columns or [f"s{i}" for i in range(arr.shape[1] - 1)]
            idx = pd.to_datetime(arr[:, 0], unit="s") if t is not None else pd.RangeIndex(len(arr))
            self._calibrate(pd.DataFrame(arr[:, 1:], index=idx, columns=cols))
            self._s_buf = []
            for row in arr:
                self._step(row[1:], row[0] if t is not None else None)
            return math.nan
        return self._step(y, t)

    def _step(self, y: np.ndarray, t: float | None) -> float:
        a, b, r = np.asarray(self._s_a), np.asarray(self._s_b), np.asarray(self._s_r)
        obs = np.isfinite(y)
        if not obs.any():
            return math.nan
        if self._s_x is None:
            est = (y[obs] - a[obs]) / b[obs]
            self._s_x, self._s_P, self._s_t = float(np.median(est)), float(np.min(r[obs] / b[obs] ** 2)), t
            self._s_z = [math.nan] * len(y)
            return math.nan
        dt = 1.0 if (t is None or self._s_t is None) else max(t - self._s_t, 0.0)
        xh = self._s_x
        P = self._s_P + self._s_q * dt
        # each sensor as a direct measurement of x: m_i with variance v_i
        m = np.where(obs, (y - a) / b, 0.0)
        v = r / (b * b)
        w = np.where(obs, 1.0 / v, 0.0)
        z = self._loo_z(xh, P, m, v, w, obs)
        absz = np.abs(z)
        ok = obs & (absz <= self.gate)
        if not ok.any():
            self._s_rej += 1
            if self._s_rej >= self.max_reject:  # every sensor disagrees with history: real process move
                ok = obs
                P = max(P, float(np.median((m[obs] - xh) ** 2)))
                self._s_rej = 0
        else:
            self._s_rej = 0
        wk = np.where(ok, w, 0.0)
        prec = 1.0 / P + wk.sum()
        xh = (xh / P + (wk * m).sum()) / prec
        self._s_x, self._s_P, self._s_t = float(xh), float(1.0 / prec), t
        self._s_z = absz.tolist()
        return float(np.nanmax(absz))

    @staticmethod
    def _loo_z(xh, P, m, v, w, obs):
        """Leave-one-out z: each sensor vs. the prior fused with all *other* sensors.

        With 3+ sensors this isolates the bad one; with 2 it measures their
        disagreement (plus agreement with recent history).
        """
        tot_w = w.sum()
        tot_wm = (w * m).sum()
        prec_o = 1.0 / P + (tot_w - w)
        mu_o = (xh / P + (tot_wm - w * m)) / prec_o
        return np.where(obs, (m - mu_o) / np.sqrt(v + 1.0 / prec_o), np.nan)

    def score_sensors(self, X) -> pd.DataFrame:
        """Per-sensor scores plus the fused estimate (``fused``) for every row."""
        df = as_frame(X)
        if self.columns:
            df = df.reindex(columns=list(self.columns))
        times = df.index.as_unit("ns").asi8 / 1e9 if isinstance(df.index, pd.DatetimeIndex) else [None] * len(df)
        vals = df.to_numpy(dtype=float)
        rows, fused = [], []
        for i in range(len(df)):
            self.update(vals[i], times[i])
            rows.append(self._s_z if self._s_z is not None else [math.nan] * vals.shape[1])
            fused.append(self._s_x if self._s_x is not None else math.nan)
        out = pd.DataFrame(rows, index=df.index, columns=list(df.columns))
        out["fused"] = fused
        return out

    def score(self, X) -> pd.Series:
        sens = self.score_sensors(X)
        self._last_details = sens
        return sens.drop(columns="fused").max(axis=1).rename("score")

    @property
    def calibration(self) -> pd.DataFrame:
        return pd.DataFrame({"offset": self._s_a, "gain": self._s_b, "noise_sd": np.sqrt(self._s_r)},
                            index=self.columns)
