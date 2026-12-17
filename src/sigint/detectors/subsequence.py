"""Sub-sequence detectors: score sliding windows of a series instead of single points.

In the TSB-AD benchmark (Liu & Paparrizos, NeurIPS 2024) simple sub-sequence
methods such as Sub-PCA and Sub-IForest were among the strongest univariate
detectors, ahead of most deep models. They catch *shape* anomalies (a pump
stroke, plunger cycle or compressor start-up that looks wrong) that point
detectors miss.

The window defaults to the series' dominant period
(:func:`sigint.utils.estimate_period`). Each window is scored as a whole;
``align="end"`` gives the score to the window's last sample, which is causal
and suits monitoring, and ``align="cover"`` gives each sample the highest
score of any window covering it, which localises anomalies better offline.
``align="center"`` gives each window's score to its middle sample, as TSB-AD's
own Sub-PCA does (offline only: it looks half a window ahead).
Scores are scaled so 0 is the training median and 1 the training
``limit_quantile``. Needs regularly sampled data (resample first).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..base import BaseDetector
from ..utils import estimate_period


class _Subsequence(BaseDetector):
    requires_fit = True
    default_threshold = 1.0
    max_train_windows = 20000

    def __init__(self, window: int | None = None, align: str = "end", limit_quantile: float = 0.995):
        self.window = window
        self.align = align
        self.limit_quantile = limit_quantile

    # -- helpers
    @staticmethod
    def _values(s: pd.Series) -> np.ndarray:
        s = pd.to_numeric(s, errors="coerce")
        return s.interpolate(limit_direction="both").to_numpy(dtype=float)

    def _windows(self, x: np.ndarray) -> np.ndarray:
        W = np.lib.stride_tricks.sliding_window_view(x, self.window_)
        return (W - self._loc) / self._scale

    def _fit_model(self, W: np.ndarray) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def _raw_scores(self, W: np.ndarray) -> np.ndarray:  # pragma: no cover - abstract
        raise NotImplementedError

    def fit(self, X):
        s = X.iloc[:, 0] if isinstance(X, pd.DataFrame) else X
        x = self._values(s)
        x = x[np.isfinite(x)]
        self.window_ = int(self.window or estimate_period(x))
        self.window_ = max(2, min(self.window_, max(2, len(x) // 4)))
        self._loc = float(np.median(x)) if len(x) else 0.0
        sd = float(np.std(x)) if len(x) else 1.0
        self._scale = sd if sd > 1e-12 else 1.0
        W = self._windows(x)
        if len(W) > self.max_train_windows:
            W = W[np.linspace(0, len(W) - 1, self.max_train_windows).astype(int)]
        self._fit_model(W)
        raw = self._raw_scores(W)
        self._med = float(np.median(raw))
        self._lim = float(np.quantile(raw, self.limit_quantile))
        if self._lim <= self._med:
            self._lim = self._med + 1e-9
        self._fitted = True
        return self

    def _score_series(self, s: pd.Series) -> pd.Series:
        x = self._values(s)
        n, m = len(x), self.window_
        out = np.full(n, np.nan)
        if n < m or not np.isfinite(x).all():
            return pd.Series(out, index=s.index, name=s.name)
        sc = (self._raw_scores(self._windows(x)) - self._med) / (self._lim - self._med)
        if self.align == "cover":
            padded = np.concatenate([np.full(m - 1, -np.inf), sc, np.full(m - 1, -np.inf)])
            out = np.lib.stride_tricks.sliding_window_view(padded, m).max(axis=1)
        elif self.align == "center":
            lead = (m - 1) // 2 + (m - 1) % 2
            out = np.concatenate([np.full(lead, sc[0]), sc, np.full((m - 1) // 2, sc[-1])])
        else:
            out[m - 1:] = sc
        return pd.Series(out, index=s.index, name=s.name)


class SubsequencePCA(_Subsequence):
    """PCA reconstruction error of sliding windows (Sub-PCA).

    Learns the normal shapes of a cycle from training windows; a window whose
    shape the leading components cannot rebuild scores high.
    """

    name = "sub_pca"

    def __init__(self, window: int | None = None, n_components: float = 0.95, align: str = "end",
                 limit_quantile: float = 0.995):
        super().__init__(window=window, align=align, limit_quantile=limit_quantile)
        self.n_components = n_components

    def _fit_model(self, W):
        from sklearn.decomposition import PCA

        k = self.n_components
        if isinstance(k, float) and k < 1:
            k = min(k, 0.9999)
        else:
            k = int(min(k, W.shape[1], W.shape[0]))
        self._pca = PCA(n_components=k, svd_solver="full").fit(W)

    def _raw_scores(self, W):
        R = W - self._pca.inverse_transform(self._pca.transform(W))
        return np.sqrt((R ** 2).sum(axis=1))


class SubsequenceIForest(_Subsequence):
    """Isolation forest on sliding windows (Sub-IForest)."""

    name = "sub_iforest"

    def __init__(self, window: int | None = None, n_estimators: int = 100, align: str = "end",
                 limit_quantile: float = 0.995, random_state: int = 0, max_samples: Any = "auto"):
        super().__init__(window=window, align=align, limit_quantile=limit_quantile)
        self.n_estimators = n_estimators
        self.random_state = random_state
        self.max_samples = max_samples

    def _fit_model(self, W):
        from sklearn.ensemble import IsolationForest

        self._iforest = IsolationForest(n_estimators=self.n_estimators, max_samples=self.max_samples,
                                        random_state=self.random_state).fit(W)

    def _raw_scores(self, W):
        return -self._iforest.score_samples(W)
