"""Spectral (cycle) change detection for irregular, sparsely polled cyclic processes.

Gas-lift casing/tubing pressure heading, plunger-lift cycles, intermitters,
pump-off controllers, compressor recycle hunting, slugging: the *cycle*
(period, amplitude, regularity) carries the information, and the data are
often polled irregularly or slowly. FFTs need regular samples; the
Lomb-Scargle periodogram does not. :class:`SpectralChange` computes it over
rolling time windows and compares each window with a learned baseline:

* dominant period and its power fraction (how cyclic the signal is)
* cycle amplitude
* spectral distance (Jensen-Shannon) from the baseline spectrum

Score = the largest of: JS distance / ``js_scale``, relative change in
dominant period / ``period_tol``, relative amplitude change / ``amp_tol``
(so 1.0 = threshold). :meth:`SpectralChange.features` returns the per-window
features, and ``aliasing_risk`` flags windows whose median sample spacing is
too coarse for the periods searched (Nyquist).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .base import BaseDetector


def lomb_scargle(t: np.ndarray, y: np.ndarray, periods: np.ndarray) -> np.ndarray:
    """Normalised Lomb-Scargle power at ``periods`` (same units as ``t``)."""
    from scipy.signal import lombscargle

    ok = np.isfinite(y) & np.isfinite(t)
    t, y = t[ok], y[ok]
    if len(y) < 8 or np.std(y) == 0:
        return np.zeros(len(periods))
    w = 2 * np.pi / periods
    p = lombscargle(t - t[0], y - y.mean(), w, normalize=True)
    return np.nan_to_num(p)


def _js(p: np.ndarray, q: np.ndarray) -> float:
    p = p / p.sum() if p.sum() > 0 else np.full_like(p, 1 / len(p))
    q = q / q.sum() if q.sum() > 0 else np.full_like(q, 1 / len(q))
    m = 0.5 * (p + q)
    with np.errstate(divide="ignore", invalid="ignore"):
        kl = lambda a, b: np.nansum(np.where(a > 0, a * np.log(a / b), 0.0))  # noqa: E731
        return float(np.sqrt(max(0.5 * kl(p, m) + 0.5 * kl(q, m), 0.0) / np.log(2)))


class SpectralChange(BaseDetector):
    """Detect changes in a signal's cycle structure, on irregular timestamps.

    Parameters
    ----------
    window:      analysis window (duration), e.g. ``"12h"`` - should hold several cycles.
    step:        hop between windows, e.g. ``"1h"``.
    min_period, max_period: band of periods to search (durations).
    n_periods:   number of log-spaced trial periods.
    """

    name = "spectral"
    default_threshold = 1.0

    def __init__(self, window: str = "12h", step: str = "1h", min_period: str = "5min", max_period: str = "4h",
                 n_periods: int = 200, js_scale: float = 0.5, period_tol: float = 0.3, amp_tol: float = 0.5,
                 min_points: int = 20):
        self.window = window
        self.step = step
        self.min_period = min_period
        self.max_period = max_period
        self.n_periods = n_periods
        self.js_scale = js_scale
        self.period_tol = period_tol
        self.amp_tol = amp_tol
        self.min_points = min_points

    def _periods(self) -> np.ndarray:
        lo = pd.Timedelta(self.min_period).total_seconds()
        hi = pd.Timedelta(self.max_period).total_seconds()
        return np.geomspace(lo, hi, self.n_periods)

    def features(self, s: pd.Series) -> pd.DataFrame:
        """Per-window spectrum features (indexed by window end)."""
        s = s.dropna()
        if not isinstance(s.index, pd.DatetimeIndex):
            raise ValueError("SpectralChange needs a DatetimeIndex")
        per = self._periods()
        t_all = s.index.as_unit("ns").asi8 / 1e9
        y_all = s.to_numpy(dtype=float)
        w = pd.Timedelta(self.window).total_seconds()
        st = pd.Timedelta(self.step).total_seconds()
        if len(t_all) == 0:
            return pd.DataFrame()
        ends = np.arange(t_all[0] + w, t_all[-1] + st, st)
        rows, specs = [], []
        for e in ends:
            a, b = np.searchsorted(t_all, [e - w, e])
            t, y = t_all[a:b], y_all[a:b]
            if len(y) < self.min_points:
                rows.append({"end": e, "n": len(y)})
                specs.append(None)
                continue
            p = lomb_scargle(t, y, per)
            k = int(np.argmax(p))
            med_dt = float(np.median(np.diff(t))) if len(t) > 1 else np.inf
            rows.append({"end": e, "n": len(y), "dominant_period_s": float(per[k]),
                         "peak_power": float(p[k]), "power_fraction": float(p[k] / p.sum()) if p.sum() else 0.0,
                         "amplitude": float(np.percentile(y, 95) - np.percentile(y, 5)) / 2,
                         "median_dt_s": med_dt, "aliasing_risk": bool(med_dt > per[k] / 2)})
            specs.append(p)
        self._specs = specs
        if not rows:  # series shorter than one window
            return pd.DataFrame(index=s.index[:0])
        df = pd.DataFrame(rows)
        df.index = pd.to_datetime(df.pop("end"), unit="s", utc=s.index.tz is not None)
        if s.index.tz is not None:
            df.index = df.index.tz_convert(s.index.tz)
        self._specs = specs
        return df

    def fit(self, X):
        s = X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X
        f = self.features(s)
        good = [sp for sp in self._specs if sp is not None]
        if not good:
            raise ValueError("not enough data in any window to learn a baseline spectrum")
        self._base_spec = np.median(np.vstack(good), axis=0)
        self._base_period = float(np.nanmedian(f["dominant_period_s"]))
        self._base_amp = float(np.nanmedian(f["amplitude"]))
        self._fitted = True
        return self

    def window_scores(self, s: pd.Series) -> pd.DataFrame:
        if not self.is_fitted:
            self.fit(s)
        f = self.features(s)
        js, dp, da = [], [], []
        for sp, row in zip(self._specs, f.itertuples(), strict=True):
            if sp is None:
                js.append(np.nan), dp.append(np.nan), da.append(np.nan)
                continue
            js.append(_js(sp, self._base_spec))
            dp.append(abs(np.log(row.dominant_period_s / self._base_period)))
            da.append(abs(row.amplitude - self._base_amp) / max(self._base_amp, 1e-12))
        f["js_distance"] = js
        f["period_change"] = dp
        f["amplitude_change"] = da
        f["score"] = np.nanmax(np.vstack([f["js_distance"] / self.js_scale, f["period_change"] / self.period_tol,
                                          f["amplitude_change"] / self.amp_tol]), axis=0)
        return f

    def _score_series(self, s: pd.Series) -> pd.Series:
        ws = self.window_scores(s)
        if ws.empty:
            return pd.Series(np.nan, index=s.index, name=s.name)
        # assign each sample the score of the latest window ending at/after it
        out = ws["score"].reindex(s.index.union(ws.index)).bfill().reindex(s.index)
        return out.rename(s.name)

    def explain(self, X) -> pd.DataFrame:
        s = X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X
        return self.window_scores(s)
