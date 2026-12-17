"""Multivariate batch detectors (one score per timestamp across several tags).

Inputs should be aligned on a common index (see :func:`anomaly.preprocessing.resample`).
Missing values are tolerated: a missing tag contributes nothing for that row.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd

from ..base import BaseDetector
from ..utils import as_frame, check_window, is_time_window, robust_location_scale


def _robust_center_scale(df: pd.DataFrame, robust: bool = True) -> tuple[np.ndarray, np.ndarray]:
    if robust:
        cs = [robust_location_scale(df[c].to_numpy()) for c in df.columns]
        c = np.array([a for a, _ in cs])
        s = np.array([b for _, b in cs])
    else:
        c = df.mean().to_numpy()
        s = df.std().replace(0, 1).fillna(1).to_numpy()
    return c, s


class _LimitScaled:
    """Mixin: map raw statistic -> 0 at training median, 1 at training ``limit_quantile``."""

    limit_quantile: float

    def _set_limits(self, raw: np.ndarray) -> None:
        raw = raw[np.isfinite(raw)]
        self._med = float(np.median(raw)) if raw.size else 0.0
        self._lim = float(np.quantile(raw, self.limit_quantile)) if raw.size else 1.0
        if self._lim <= self._med:
            self._lim = self._med + 1e-9

    def _scale(self, raw: np.ndarray) -> np.ndarray:
        return (raw - self._med) / (self._lim - self._med)


class PCADetector(BaseDetector):
    """PCA process monitoring with Hotelling T^2 and SPE (Q) statistics.

    The workhorse of multivariate statistical process control: learns the
    normal correlation structure of a unit (e.g. compressor suction/discharge
    pressure, temperatures, speed, flow) and flags rows that either move
    unusually far within it (T^2) or break it (SPE). Score = max of the two
    statistics divided by their training ``limit_quantile`` limits, so 1.0 is
    the default threshold. ``statistic="spe"`` ignores T^2 - useful when the
    process legitimately moves to operating points not seen in training. :meth:`contributions` attributes SPE to tags.
    """

    name = "pca"
    multivariate = True
    requires_fit = True
    default_threshold = 1.0

    def __init__(self, n_components: float | int = 0.9, limit_quantile: float = 0.995, robust: bool = True,
                 statistic: str = "both"):
        self.n_components = n_components
        self.limit_quantile = limit_quantile
        self.robust = robust
        self.statistic = statistic

    def fit(self, X):
        df = as_frame(X)
        self.columns_ = list(df.columns)
        self._c, self._s = _robust_center_scale(df, self.robust)
        Z = ((df - self._c) / self._s).dropna().to_numpy()
        if len(Z) < 5:
            raise ValueError("PCA needs at least 5 complete rows to fit")
        _, S, Vt = np.linalg.svd(Z - Z.mean(0), full_matrices=False)
        var = S**2 / max(len(Z) - 1, 1)
        if isinstance(self.n_components, float) and self.n_components < 1:
            k = int(np.searchsorted(np.cumsum(var) / var.sum(), self.n_components) + 1)
        else:
            k = int(self.n_components)
        k = max(1, min(k, Z.shape[1] - 1 if Z.shape[1] > 1 else 1))
        self._P = Vt[:k].T
        self._lam = np.maximum(var[:k], 1e-12)
        self._mean = Z.mean(0)
        t2, spe = self._stats(Z)
        self._t2_lim = float(np.quantile(t2, self.limit_quantile))
        self._spe_lim = max(float(np.quantile(spe, self.limit_quantile)), 1e-9)
        self.n_components_ = k
        self._fitted = True
        return self

    def _z(self, df: pd.DataFrame) -> np.ndarray:
        Z = ((df[self.columns_] - self._c) / self._s).to_numpy() - self._mean
        return np.where(np.isfinite(Z), Z, 0.0)

    def _stats(self, Z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        T = Z @ self._P
        t2 = (T**2 / self._lam).sum(1)
        R = Z - T @ self._P.T
        return t2, (R**2).sum(1)

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        t2, spe = self._stats(self._z(df))
        if self.statistic == "spe":
            score = spe / self._spe_lim
        elif self.statistic == "t2":
            score = t2 / self._t2_lim
        else:
            score = np.maximum(t2 / self._t2_lim, spe / self._spe_lim)
        score[df[self.columns_].isna().all(axis=1).to_numpy()] = np.nan
        return pd.Series(score, index=df.index, name="score")

    def statistics(self, X) -> pd.DataFrame:
        df = as_frame(X)
        t2, spe = self._stats(self._z(df))
        return pd.DataFrame({"T2": t2, "SPE": spe, "T2_limit": self._t2_lim, "SPE_limit": self._spe_lim},
                            index=df.index)

    def contributions(self, X) -> pd.DataFrame:
        """Per-tag share of the SPE residual (which sensors broke the pattern)."""
        df = as_frame(X)
        Z = self._z(df)
        R = Z - (Z @ self._P) @ self._P.T
        return pd.DataFrame(R**2 / self._spe_lim, index=df.index, columns=self.columns_)

    explain = contributions


class MahalanobisDetector(BaseDetector, _LimitScaled):
    """Robust Mahalanobis distance (Minimum Covariance Determinant).

    Score is distance scaled so that the training ``limit_quantile`` is 1.
    """

    name = "mahalanobis"
    multivariate = True
    requires_fit = True
    default_threshold = 1.0

    def __init__(self, robust: bool = True, limit_quantile: float = 0.995, support_fraction: float | None = None):
        self.robust = robust
        self.limit_quantile = limit_quantile
        self.support_fraction = support_fraction

    def fit(self, X):
        df = as_frame(X).dropna()
        self.columns_ = list(df.columns)
        A = df.to_numpy()
        if self.robust:
            from sklearn.covariance import MinCovDet

            mcd = MinCovDet(support_fraction=self.support_fraction, random_state=0).fit(A)
            self._loc, cov = mcd.location_, mcd.covariance_
        else:
            self._loc, cov = A.mean(0), np.cov(A, rowvar=False)
        cov = np.atleast_2d(cov) + np.eye(A.shape[1]) * 1e-9 * np.trace(np.atleast_2d(cov))
        self._prec = np.linalg.pinv(cov)
        self._set_limits(self._raw(A))
        self._fitted = True
        return self

    def _raw(self, A: np.ndarray) -> np.ndarray:
        D = A - self._loc
        D = np.where(np.isfinite(D), D, 0.0)
        return np.sqrt(np.einsum("ij,jk,ik->i", D, self._prec, D))

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        s = self._scale(self._raw(df[self.columns_].to_numpy()))
        return pd.Series(s, index=df.index, name="score")


class IsolationForestDetector(BaseDetector, _LimitScaled):
    """Isolation Forest on the tags (optionally plus lagged copies for temporal context)."""

    name = "isolation_forest"
    multivariate = True
    requires_fit = True
    default_threshold = 1.0

    def __init__(self, n_estimators: int = 200, lags: int = 0, limit_quantile: float = 0.995,
                 max_samples: Any = "auto", random_state: int = 0):
        self.n_estimators = n_estimators
        self.lags = lags
        self.limit_quantile = limit_quantile
        self.max_samples = max_samples
        self.random_state = random_state

    def _features(self, df: pd.DataFrame) -> pd.DataFrame:
        feats = [df]
        for k in range(1, self.lags + 1):
            feats.append(df.shift(k).add_suffix(f"_lag{k}"))
        return pd.concat(feats, axis=1)

    def fit(self, X):
        from sklearn.ensemble import IsolationForest

        df = as_frame(X)
        self.columns_ = list(df.columns)
        F = self._features(df).dropna()
        self._model = IsolationForest(n_estimators=self.n_estimators, max_samples=self.max_samples,
                                      random_state=self.random_state).fit(F.to_numpy())
        self._fill = F.median()
        self._set_limits(-self._model.score_samples(F.to_numpy()))
        self._fitted = True
        return self

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        F = self._features(df[self.columns_]).fillna(self._fill)
        return pd.Series(self._scale(-self._model.score_samples(F.to_numpy())), index=df.index, name="score")


class CorrelationBreak(BaseDetector):
    """Detect when tags that normally move together stop doing so.

    For every monitored pair, the rolling correlation over ``window`` is
    Fisher-transformed and compared with its *typical rolling value in the
    training data* (median and robust spread of the same rolling statistic),
    so trends and slow drifts that inflate a global correlation do not cause
    false alarms. Only pairs whose typical rolling |correlation| >=
    ``min_abs_corr`` are monitored (e.g. suction vs discharge pressure,
    upstream vs downstream pipeline pressure, tubing vs casing pressure), and
    a window only counts when both tags actually moved (rolling std at least
    ``min_rel_std`` x their typical rolling std). Only a *loss* of the normal
    relationship scores. ``explain`` returns per-pair scores so you can see
    *which* relationship broke.
    """

    name = "correlation_break"
    multivariate = True
    default_threshold = 5.0

    def __init__(self, window: Any = 60, min_abs_corr: float = 0.5, min_periods: int | None = None,
                 pairs: list[tuple[str, str]] | None = None, min_rel_std: float = 0.2):
        self.window = window
        self.min_abs_corr = min_abs_corr
        self.min_periods = min_periods
        self.pairs = pairs
        self.min_rel_std = min_rel_std

    def _mp(self, w):
        return self.min_periods or (10 if is_time_window(w) else max(10, int(w) // 2))

    def _rolling(self, df: pd.DataFrame, a: str, b: str):
        w = check_window(self.window, df.index)
        pair = df[[a, b]].dropna()
        ra = pair[a].rolling(w, min_periods=self._mp(w))
        r = ra.corr(pair[b]).clip(-0.999, 0.999)
        z = np.arctanh(r)
        sa = ra.std()
        sb = pair[b].rolling(w, min_periods=self._mp(w)).std()
        return z, sa, sb

    def _base(self, df: pd.DataFrame) -> dict:
        pairs = self.pairs or list(combinations(df.columns, 2))
        base = {}
        for a, b in pairs:
            z, sa, sb = self._rolling(df, a, b)
            zv = z.dropna().to_numpy()
            if len(zv) < 10:
                continue
            med, sc = robust_location_scale(zv)
            if abs(np.tanh(med)) < self.min_abs_corr:
                continue
            base[(a, b)] = {"z": med, "scale": max(sc, 0.05), "sa": float(np.nanmedian(sa)),
                            "sb": float(np.nanmedian(sb))}
        return base

    def fit(self, X):
        self._baseline = self._base(as_frame(X))
        self._fitted = True
        return self

    def pair_scores(self, X) -> pd.DataFrame:
        df = as_frame(X)
        base = self._baseline if self.is_fitted else self._base(df)
        out = {}
        for (a, b), bs in base.items():
            z, sa, sb = self._rolling(df, a, b)
            sc = np.sign(bs["z"]) * (bs["z"] - z) / bs["scale"]  # loss of |correlation| only
            sc = sc.clip(lower=0)
            if self.min_rel_std:
                moved = (sa >= self.min_rel_std * max(bs["sa"], 1e-12)) & (sb >= self.min_rel_std * max(bs["sb"], 1e-12))
                sc = sc.where(moved, 0.0)
            out[f"{a}~{b}"] = sc.reindex(df.index)
        return pd.DataFrame(out, index=df.index)

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        ps = self.pair_scores(df)
        if ps.empty:
            return pd.Series(np.nan, index=df.index, name="score")
        return ps.max(axis=1).rename("score")

    explain = pair_scores
