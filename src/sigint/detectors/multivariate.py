"""Multivariate batch detectors (one score per timestamp across several tags).

Inputs should be aligned on a common index (see :func:`sigint.preprocessing.resample`).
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

            try:
                mcd = MinCovDet(support_fraction=self.support_fraction, random_state=0).fit(A)
                self._loc, cov = mcd.location_, mcd.covariance_
            except ValueError:  # MCD support collapses on mostly constant / binary channels
                self._loc, cov = A.mean(0), np.cov(A, rowvar=False)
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
    """Detect when tags that normally move together stop doing so (or start to).

    For every monitored pair, the rolling correlation over ``window`` is
    Fisher-transformed and compared with its *typical rolling value in the
    training data* (median and robust spread of the same rolling statistic),
    so trends and slow drifts that inflate a global correlation do not cause
    false alarms. Pairs are monitored when their typical rolling |correlation|
    is at least ``min_abs_corr`` (e.g. suction vs discharge pressure, upstream
    vs downstream pipeline pressure, tubing vs casing pressure); a window only
    counts when both tags actually moved (rolling std at least ``min_rel_std``
    x their typical rolling std).

    ``direction="both"`` (default) scores a weakening of the normal
    relationship and new coupling (an oscillation spreading between loops, a
    bypass opening); ``"loss"`` scores only the weakening. On the tuning half
    of SKAB and Tennessee Eastman, ``"both"`` raised VUS-PR on TEP and left
    SKAB unchanged. ``diff=True`` correlates sample-to-sample
    changes instead of levels, which removes shared slow trends and sharpens
    the test on fast processes.

    ``combine`` turns pair scores into one score: ``"max"`` (one broken pair
    is enough, best for a single failed sensor or relationship) or ``"top"``
    (the mean of the ``top_frac`` most deviant pairs, which catches faults
    that bend many relationships a little, as in Tennessee Eastman). The
    combined score is put on a robust z scale of its own training
    distribution, so the default threshold of 5 means the same for both.

    Rolling statistics for all pairs are computed together from rolling sums,
    so hundreds of pairs cost about the same as one. With more than
    ``max_pairs`` candidate pairs, only the most correlated in training are kept.
    ``explain`` returns per-pair scores so you can see *which* relationship broke.
    """

    name = "correlation_break"
    multivariate = True
    default_threshold = 5.0

    def __init__(self, window: Any = 60, min_abs_corr: float = 0.5, min_periods: int | None = None,
                 pairs: list[tuple[str, str]] | None = None, min_rel_std: float = 0.2, direction: str = "both",
                 diff: bool = False, combine: str = "max", top_frac: float = 0.1, max_pairs: int = 2000):
        self.window = window
        self.min_abs_corr = min_abs_corr
        self.min_periods = min_periods
        self.pairs = pairs
        self.min_rel_std = min_rel_std
        self.direction = direction
        self.diff = diff
        self.combine = combine
        self.top_frac = top_frac
        self.max_pairs = max_pairs

    def _mp(self, w):
        return self.min_periods or (10 if is_time_window(w) else max(10, int(w) // 2))

    def _prep(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.apply(pd.to_numeric, errors="coerce").astype(float)
        return df.diff() if self.diff else df

    def _rolling_pairs(self, df: pd.DataFrame, pairs: list[tuple[str, str]], center: dict | None = None):
        """Fisher z of rolling correlation and both rolling stds, for many pairs at once (n x P arrays)."""
        w = check_window(self.window, df.index)
        mp = self._mp(w)
        cols = list(df.columns)
        pos = {c: i for i, c in enumerate(cols)}
        X = df.to_numpy(dtype=float)
        mu = np.array([center.get(c, 0.0) for c in cols]) if center else np.nanmean(X, axis=0)
        X = X - np.nan_to_num(mu)
        ia = np.array([pos[a] for a, _ in pairs], dtype=int)
        ib = np.array([pos[b] for _, b in pairs], dtype=int)
        A, B = X[:, ia], X[:, ib]
        m = np.isfinite(A) & np.isfinite(B)
        A0, B0 = np.where(m, A, 0.0), np.where(m, B, 0.0)
        P = len(pairs)
        stack = np.concatenate([m.astype(float), A0, B0, A0 * A0, B0 * B0, A0 * B0], axis=1)
        roll = pd.DataFrame(stack, index=df.index).rolling(w, min_periods=1).sum().to_numpy()
        n_, sa, sb, saa, sbb, sab = (roll[:, k * P:(k + 1) * P] for k in range(6))
        with np.errstate(invalid="ignore", divide="ignore"):
            va = saa - sa * sa / n_
            vb = sbb - sb * sb / n_
            cov = sab - sa * sb / n_
            r = cov / np.sqrt(va * vb)
            std_a = np.sqrt(np.clip(va, 0, None) / (n_ - 1))
            std_b = np.sqrt(np.clip(vb, 0, None) / (n_ - 1))
        bad = (n_ < mp) | ~np.isfinite(r)
        z = np.arctanh(np.clip(r, -0.999, 0.999))
        z[bad] = np.nan
        std_a[bad] = np.nan
        std_b[bad] = np.nan
        return z, std_a, std_b

    def _candidate_pairs(self, df: pd.DataFrame) -> list[tuple[str, str]]:
        if self.pairs:
            return [tuple(p) for p in self.pairs if p[0] in df and p[1] in df]
        cols = list(df.columns)
        pairs = list(combinations(cols, 2))
        if len(pairs) > self.max_pairs:  # keep the most correlated pairs (global |r| on training data)
            c = np.abs(np.nan_to_num(df.corr().to_numpy()))
            iu = np.triu_indices(len(cols), 1)
            order = np.argsort(-c[iu])[: self.max_pairs]
            pairs = [(cols[iu[0][k]], cols[iu[1][k]]) for k in order]
        return pairs

    def _base(self, df: pd.DataFrame) -> dict:
        d = self._prep(df)
        pairs = self._candidate_pairs(d)
        if not pairs:
            return {"pairs": [], "center": {}}
        center = {c: float(np.nanmean(d[c])) if d[c].notna().any() else 0.0 for c in d.columns}
        z, sa, sb = self._rolling_pairs(d, pairs, center)
        keep, rows = [], []
        for k, (a, b) in enumerate(pairs):
            zv = z[:, k][np.isfinite(z[:, k])]
            if len(zv) < 10:
                continue
            med, sc = robust_location_scale(zv)
            if abs(np.tanh(med)) < self.min_abs_corr:
                continue
            keep.append((a, b))
            rows.append({"z": med, "scale": max(sc, 0.05), "sa": float(np.nanmedian(sa[:, k])),
                         "sb": float(np.nanmedian(sb[:, k]))})
        base = {"pairs": keep, "center": center, "stats": rows}
        base["agg"] = None
        if keep and self.combine != "max":
            raw = self._aggregate(self._pair_matrix(d, base))
            raw = raw[np.isfinite(raw)]
            if raw.size >= 10:
                base["agg"] = robust_location_scale(raw)
        return base

    def _pair_matrix(self, d: pd.DataFrame, base: dict) -> np.ndarray:
        pairs = base["pairs"]
        z, sa, sb = self._rolling_pairs(d, pairs, base["center"])
        bz = np.array([r["z"] for r in base["stats"]])
        bs = np.array([r["scale"] for r in base["stats"]])
        dev = (z - bz) / bs
        if self.direction == "both":
            sc = np.abs(dev)
        else:  # loss of |correlation| only
            sc = np.clip(-np.sign(bz) * dev, 0, None)
        if self.min_rel_std:
            ba = np.array([max(r["sa"], 1e-12) for r in base["stats"]])
            bb = np.array([max(r["sb"], 1e-12) for r in base["stats"]])
            with np.errstate(invalid="ignore"):
                moved = (sa >= self.min_rel_std * ba) & (sb >= self.min_rel_std * bb)
            sc = np.where(moved, sc, 0.0)
        return np.where(np.isfinite(z), sc, np.nan)

    def _aggregate(self, M: np.ndarray) -> np.ndarray:
        if M.shape[1] == 0:
            return np.full(M.shape[0], np.nan)
        allnan = np.isnan(M).all(axis=1)
        M0 = np.nan_to_num(M, nan=0.0)
        if self.combine == "max":
            out = M0.max(axis=1)
        else:
            k = max(1, int(np.ceil(self.top_frac * M.shape[1])))
            out = -np.sort(-M0, axis=1)[:, :k].mean(axis=1)
        out[allnan] = np.nan
        return out

    def fit(self, X):
        self._baseline = self._base(as_frame(X))
        self._fitted = True
        return self

    def pair_scores(self, X) -> pd.DataFrame:
        df = as_frame(X)
        base = self._baseline if self.is_fitted else self._base(df)
        if not base["pairs"]:
            return pd.DataFrame(index=df.index)
        M = self._pair_matrix(self._prep(df), base)
        return pd.DataFrame(M, index=df.index, columns=[f"{a}~{b}" for a, b in base["pairs"]])

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        base = self._baseline if self.is_fitted else self._base(df)
        if not base["pairs"]:
            return pd.Series(np.nan, index=df.index, name="score")
        raw = self._aggregate(self._pair_matrix(self._prep(df), base))
        if self.combine != "max" and base.get("agg") is not None:
            med, sc = base["agg"]
            raw = (raw - med) / max(sc, 1e-9)
        return pd.Series(raw, index=df.index, name="score")

    explain = pair_scores
