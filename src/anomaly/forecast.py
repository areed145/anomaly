"""Forecast developing issues: when will a tag reach its alarm setpoint?

Most plants alarm on fixed setpoints (HI / HIHI / LO / LOLO). By the time a
slowly developing problem (fouling, bearing wear, filter plugging, declining
suction, rising water cut) trips the alarm it is often late. The
:class:`SetpointForecaster` tracks level *and* trend with a Kalman filter that
respects irregular sampling, then estimates

* ``eta_*``  - expected time until each setpoint is crossed at the current trend,
* ``p_*``    - probability of crossing within ``horizon`` (accounts for noise
  and trend uncertainty),

for every configured setpoint. As a detector its score is the highest
crossing probability (0..1), so ``detect`` flags "developing" excursions
before the alarm would fire; :meth:`SetpointForecaster.forecast` returns a
human/agent-readable status for the latest state.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import norm

from .base import to_seconds
from .detectors.kalman import KalmanDetector


class SetpointForecaster(KalmanDetector):
    """Probability that a tag crosses its alarm setpoints within ``horizon``.

    Parameters
    ----------
    high, high_high, low, low_low:  alarm setpoints (any subset).
    horizon:   look-ahead (duration on time-indexed data, else samples).
    q, r:      Kalman noise (estimated if ``None``).
    slope_timescale: how long a trend is expected to persist (default: the
               horizon). Shorter = the slope reacts faster but noisier.
    """

    name = "setpoint_forecast"
    default_threshold = 0.5

    def __init__(self, high: float | None = None, high_high: float | None = None, low: float | None = None,
                 low_low: float | None = None, horizon: Any = "24h", q: float | None = None, r: float | None = None,
                 warmup: int = 50, gate: float = 6.0, max_reject: int = 5, n_eval: int = 12,
                 slope_timescale: Any = None):
        self.high = high
        self.high_high = high_high
        self.low = low
        self.low_low = low_low
        self.horizon = horizon
        self.n_eval = n_eval
        super().__init__(trend=True, q=q, r=r, warmup=warmup, gate=gate, max_reject=max_reject,
                         slope_timescale=slope_timescale if slope_timescale is not None else horizon)

    def get_params(self) -> dict[str, Any]:
        p = super().get_params()
        p.pop("trend", None)
        p.pop("direction", None)
        return p

    def _h(self, t: float | None) -> float:
        if isinstance(self.horizon, (int, float)):
            return float(self.horizon)
        return pd.Timedelta(self.horizon).total_seconds() if t is not None else float(self.n_eval)

    def _setpoints(self) -> dict[str, tuple[float, int]]:
        sp = {}
        for name, sign in (("high", 1), ("high_high", 1), ("low", -1), ("low_low", -1)):
            v = getattr(self, name)
            if v is not None:
                sp[name] = (float(v), sign)
        return sp

    def _crossing(self, H: float) -> dict[str, dict[str, float]]:
        l, b = self._s_x
        p00, p01, p11 = self._s_P
        q, r = self._s_q, self._s_r
        hs = np.linspace(H / self.n_eval, H, self.n_eval)
        mean = l + b * hs
        qs = self._s_qs or 0.0
        var = p00 + 2 * hs * p01 + hs * hs * p11 + q * hs + qs * hs**3 / 3.0 + r
        sd = np.sqrt(np.maximum(var, 1e-18))
        out = {}
        for name, (v, sign) in self._setpoints().items():
            z = (v - mean) / sd if sign > 0 else (mean - v) / sd
            prob = float(np.max(norm.sf(z)))
            already = (l >= v) if sign > 0 else (l <= v)
            rate_toward = b * sign
            eta = 0.0 if already else ((v - l) * sign / rate_toward if rate_toward > 0 else math.inf)
            out[name] = {"setpoint": v, "p_within_horizon": 1.0 if already else prob, "eta_seconds": eta}
        return out

    def update(self, x: Any, t: Any = None) -> float:
        t_s = to_seconds(t)
        super().update(x, t_s)
        if self._s_x is None or self._s_q is None:
            return math.nan
        cr = self._crossing(self._h(t_s))
        return max((c["p_within_horizon"] for c in cr.values()), default=math.nan)

    def forecast(self, X: pd.Series | None = None) -> dict[str, Any]:
        """Status from the current state (optionally after consuming ``X``)."""
        if X is not None:
            self.score(X)
        if self._s_x is None:
            return {"status": "insufficient_data"}
        t = self._s_t
        H = self._h(t)
        l, b = self._s_x
        cr = self._crossing(H)
        per_hour = 3600.0 if t is not None else 1.0
        for c in cr.values():
            eta = c["eta_seconds"]
            far = t is not None and eta > 100 * 365 * 86400  # beyond any useful horizon
            c["eta"] = (None if not math.isfinite(eta) or far else
                        (pd.Timestamp(t + eta, unit="s", tz="UTC").isoformat() if t is not None else eta))
        worst = max(cr.values(), key=lambda c: c["p_within_horizon"], default=None)
        if worst is None:
            status = "no_setpoints"
        elif any(c["eta_seconds"] == 0.0 for c in cr.values()):
            status = "in_alarm"
        elif worst["p_within_horizon"] >= 0.5:
            status = "developing"
        elif worst["p_within_horizon"] >= 0.1:
            status = "watch"
        else:
            status = "ok"
        return {
            "status": status,
            "level": l,
            "slope_per_hour" if t is not None else "slope_per_sample": b * per_hour,
            "as_of": pd.Timestamp(t, unit="s", tz="UTC").isoformat() if t is not None else None,
            "horizon": str(self.horizon),
            "setpoints": cr,
        }

    def predict_path(self, steps: int = 24, every: Any = "1h") -> pd.DataFrame:
        """Forecast mean and 90% band going forward from the current state."""
        l, b = self._s_x
        p00, p01, p11 = self._s_P
        if self._s_t is not None:
            dt = pd.Timedelta(every).total_seconds()
        else:
            dt = float(every) if isinstance(every, (int, float)) else 1.0
        hs = np.arange(1, steps + 1) * dt
        mean = l + b * hs
        qs = self._s_qs or 0.0
        sd = np.sqrt(p00 + 2 * hs * p01 + hs * hs * p11 + self._s_q * hs + qs * hs**3 / 3 + self._s_r)
        idx = (pd.to_datetime(self._s_t + hs, unit="s", utc=True) if self._s_t is not None else pd.RangeIndex(steps))
        return pd.DataFrame({"mean": mean, "lo90": mean - 1.645 * sd, "hi90": mean + 1.645 * sd}, index=idx)
