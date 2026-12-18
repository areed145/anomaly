"""Combine several detectors into one score."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .base import BaseDetector, StreamingDetector
from .utils import as_frame


class Ensemble(BaseDetector):
    """Run several detectors and combine their scores.

    Each member's score is divided by that member's own scale, so 1.0 means
    "at threshold" for every member and the ensemble threshold is 1. With
    ``scale="calibrated"`` (the default) the scale is learned in ``fit``: the
    ``scale_quantile`` of the member's out-of-sample scores on the training data
    (never below a small positive value), so a member whose built-in default is
    loose or tight for this data can't drown out or vanish beside the others.
    ``scale="default"`` uses each detector's ``default_threshold`` (the old
    behaviour). Explicit ``thresholds`` always win.
    Univariate members applied to several columns contribute their worst
    column. ``combine`` is ``max`` (any detector fires), ``mean`` or
    ``vote`` (fraction of members at/above threshold).
    ``details["explain"]`` from ``detect`` holds each member's normalised score.
    """

    name = "ensemble"
    multivariate = True
    default_threshold = 1.0

    def __init__(self, detectors: list[BaseDetector], combine: str = "max", weights: list[float] | None = None,
                 thresholds: list[float] | None = None, scale: str = "calibrated", scale_quantile: float = 0.995):
        self.detectors = detectors
        self.combine = combine
        self.weights = weights
        self.thresholds = thresholds
        self.scale = scale
        self.scale_quantile = scale_quantile

    def fit(self, X):
        from .pipeline import fit_with_calibration_scores

        scales = []
        for d in self.detectors:
            if self.scale == "calibrated" and not self.thresholds:
                sc = fit_with_calibration_scores(d, X, min_holdout_rows=50)
                fin = np.asarray(sc, dtype=float)
                fin = fin[np.isfinite(fin)]
                q = float(np.quantile(fin, self.scale_quantile)) if fin.size >= 20 else float(d.default_threshold)
                floor = 0.25 * float(d.default_threshold) if d.default_threshold > 0 else 1e-9
                scales.append(max(q, floor))  # a member that is ~0 on normal data must not become a hair trigger
            else:
                d.fit(X)
                scales.append(float(d.default_threshold))
        self.scales_ = scales
        self._fitted = True
        return self

    def _scale(self, i: int, d: BaseDetector) -> float:
        if self.thresholds:
            return float(self.thresholds[i])
        sc = getattr(self, "scales_", None)
        if sc is not None and i < len(sc):
            return float(sc[i])
        return float(d.default_threshold)

    @property
    def requires_fit(self) -> bool:  # type: ignore[override]
        return any(d.requires_fit for d in self.detectors)

    def member_scores(self, X) -> pd.DataFrame:
        cols = {}
        for i, d in enumerate(self.detectors):
            s = d.score(X)
            if isinstance(s, pd.DataFrame):
                s = s.max(axis=1)
            thr = self._scale(i, d)
            label = f"{i}:{d.name}"
            cols[label] = s / thr
        return pd.DataFrame(cols, index=as_frame(X).index)

    def score(self, X):
        if self.requires_fit and not self.is_fitted:
            raise RuntimeError("Ensemble has members that must be fit first")
        m = self.member_scores(X)
        self._last_details = m if any(isinstance(d, StreamingDetector) for d in self.detectors) else None
        w = np.asarray(self.weights, dtype=float) if self.weights else np.ones(m.shape[1])
        if self.combine == "max":
            out = (m * w).max(axis=1)
        elif self.combine == "mean":
            out = (m * w).sum(axis=1, min_count=1) / w.sum()
        elif self.combine == "vote":
            out = ((m >= 1.0) * w).sum(axis=1) / w.sum() * 2  # 0.5 of members -> 1.0
        else:
            raise ValueError(self.combine)
        return out.rename("score")

    def explain(self, X) -> pd.DataFrame:
        return self.member_scores(X)
