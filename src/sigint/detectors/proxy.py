"""Proxy (soft-sensor / virtual-meter) models: predict a tag from related tags and score the residual.

This is often the most powerful detector for equipment: the *relationship*
between tags is far more stable than any one tag. Examples:

* compressor discharge temperature from suction temp, pressure ratio and speed
* pump amps from flow and differential pressure (pump curve)
* well flowing tubing pressure from choke, casing pressure and rate
* pipeline outlet pressure from inlet pressure and flow (hydraulics)

:class:`ProxyModel` is the batch version (ridge / Huber / gradient boosting /
any scikit-learn regressor / your own physics function). :class:`RLSProxy` is
an online recursive-least-squares version with a forgetting factor that
tracks slow equipment change (wear, fouling) while flagging fast deviations.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

from ..base import BaseDetector, StreamingDetector
from ..utils import as_frame, robust_location_scale


class ProxyModel(BaseDetector):
    """Residual of a learned (or physics) model of ``target`` from ``features``.

    Parameters
    ----------
    target:     column to predict.
    features:   predictor columns (default: every other column).
    model:      ``"ridge"`` (default), ``"huber"`` (robust linear), ``"gbm"``
                (HistGradientBoosting - non-linear, tolerates NaNs), or a
                scikit-learn style regressor instance.
    expected:   instead of learning, a function ``f(df) -> Series`` giving the
                physically expected target value (e.g. a pump curve). ``fit``
                then only learns the residual spread.
    lags:       add lagged copies of features (process dynamics / dead time).
    """

    name = "proxy"
    multivariate = True
    requires_fit = True
    default_threshold = 5.0

    def __init__(self, target: str, features: list[str] | None = None, model: Any = "ridge", alpha: float = 1.0,
                 lags: int = 0, expected: Callable[[pd.DataFrame], pd.Series] | None = None,
                 direction: str = "both"):
        self.target = target
        self.features = features
        self.model = model
        self.alpha = alpha
        self.lags = lags
        self.expected = expected
        self.direction = direction

    def _design(self, df: pd.DataFrame) -> pd.DataFrame:
        feats = self.features_
        X = df[feats]
        parts = [X]
        for k in range(1, self.lags + 1):
            parts.append(X.shift(k).add_suffix(f"_lag{k}"))
        return pd.concat(parts, axis=1)

    def _make_model(self):
        if not isinstance(self.model, str):
            from sklearn.base import clone

            return clone(self.model)
        if self.model == "ridge":
            return _Ridge(self.alpha)
        if self.model == "huber":
            from sklearn.linear_model import HuberRegressor
            from sklearn.pipeline import make_pipeline
            from sklearn.preprocessing import StandardScaler

            return make_pipeline(StandardScaler(), HuberRegressor(alpha=self.alpha * 1e-4, max_iter=500))
        if self.model == "gbm":
            from sklearn.ensemble import HistGradientBoostingRegressor

            return HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, random_state=0)
        raise ValueError(f"unknown model {self.model!r}")

    def fit(self, X):
        df = as_frame(X)
        self.features_ = list(self.features or [c for c in df.columns if c != self.target])
        if self.expected is None:
            D = self._design(df)
            y = df[self.target]
            m = y.notna() & (D.notna().all(axis=1) if self.model != "gbm" else True)
            self._model = self._make_model().fit(D[m].to_numpy(), y[m].to_numpy())
        resid = (df[self.target] - self.predict(df)).to_numpy()
        self._loc, self._scale = robust_location_scale(resid)
        self._fitted = True
        return self

    def predict(self, X) -> pd.Series:
        """The virtual sensor: expected value of ``target``."""
        df = as_frame(X)
        if self.expected is not None:
            return pd.Series(np.asarray(self.expected(df), dtype=float), index=df.index, name=f"{self.target}_expected")
        D = self._design(df)
        ok = D.notna().all(axis=1).to_numpy() if self.model != "gbm" else np.ones(len(D), bool)
        pred = np.full(len(D), np.nan)
        if ok.any():
            pred[ok] = self._model.predict(D[ok].to_numpy())
        return pd.Series(pred, index=df.index, name=f"{self.target}_expected")

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        z = (df[self.target] - self.predict(df) - self._loc) / self._scale
        if self.direction == "up":
            z = z.clip(lower=0)
        elif self.direction == "down":
            z = (-z).clip(lower=0)
        else:
            z = z.abs()
        return z.rename("score")

    def explain(self, X) -> pd.DataFrame:
        df = as_frame(X)
        pred = self.predict(df)
        return pd.DataFrame({"actual": df[self.target], "expected": pred, "residual": df[self.target] - pred},
                            index=df.index)


class _Ridge:
    """Tiny closed-form ridge regression on standardised features (no sklearn needed)."""

    def __init__(self, alpha: float = 1.0):
        self.alpha = alpha

    def fit(self, X: np.ndarray, y: np.ndarray):
        self.mu, self.sd = X.mean(0), X.std(0)
        self.sd[self.sd == 0] = 1.0
        Z = (X - self.mu) / self.sd
        self.b0 = y.mean()
        A = Z.T @ Z + self.alpha * np.eye(Z.shape[1])
        self.coef = np.linalg.solve(A, Z.T @ (y - self.b0))
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        return ((X - self.mu) / self.sd) @ self.coef + self.b0


class RLSProxy(StreamingDetector):
    """Online proxy model via recursive least squares with exponential forgetting.

    ``forgetting`` close to 1 (0.9999 = memory of ~10,000 samples) adapts to slow
    equipment change while sudden relationship changes give large residuals.
    Samples whose residual exceeds ``clip`` sigmas are scored but not learned.
    """

    name = "rls_proxy"
    multivariate = True
    default_threshold = 5.0

    def __init__(self, target: str, columns: list[str] | None = None, forgetting: float = 0.9999,
                 warmup: int = 50, clip: float = 5.0, delta: float = 1e3):
        self.target = target
        self.columns = columns
        self.forgetting = forgetting
        self.warmup = warmup
        self.clip = clip
        self.delta = delta
        self.reset()

    def reset(self) -> None:
        self._s_theta = None
        self._s_P = None
        self._s_var = None
        self._s_n = 0

    def update(self, x: Any, t: Any = None) -> float:
        v = self._vector(x)
        cols = list(self.columns) if self.columns else [str(i) for i in range(len(v))]
        ti = cols.index(self.target) if self.target in cols else 0
        y = v[ti]
        f = np.delete(v, ti)
        if not (math.isfinite(y) and np.isfinite(f).all()):
            return math.nan
        p = len(f) + 1
        if self._s_theta is None:
            self._s_theta = np.zeros(p)
            self._s_P = np.eye(p) * self.delta
            self._s_var = 0.0
        lam = self.forgetting
        phi = np.concatenate([[1.0], f])
        theta, P = np.asarray(self._s_theta), np.asarray(self._s_P)
        e = y - float(phi @ theta)
        score = math.nan
        learn = True
        if self._s_n >= self.warmup and self._s_var > 0:
            z = e / math.sqrt(self._s_var)
            score = abs(z)
            learn = score <= self.clip
        if learn:
            Pphi = P @ phi
            k = Pphi / (lam + phi @ Pphi)
            theta = theta + k * e
            P = (P - np.outer(k, Pphi)) / lam
            if np.trace(P) > 1e8:  # guard against wind-up when inputs are not exciting
                P *= 1e8 / np.trace(P)
            a = max(1.0 - lam, 1.0 / (self._s_n + 1))
            self._s_var = (1 - a) * self._s_var + a * e * e
        self._s_theta, self._s_P = theta, P
        self._s_n += 1
        return score
