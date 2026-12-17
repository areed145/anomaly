"""Threshold strategies that turn scores into flags.

All expose ``compute(scores) -> float``. Pass an instance anywhere a numeric
threshold is accepted (``detector.detect(X, threshold=POTThreshold())``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .utils import robust_location_scale


@dataclass
class StaticThreshold:
    value: float

    def compute(self, scores: np.ndarray) -> float:
        return float(self.value)


@dataclass
class QuantileThreshold:
    """Flag the top ``1 - q`` fraction of scores (use when a contamination rate is known)."""

    q: float = 0.99

    def compute(self, scores: np.ndarray) -> float:
        s = scores[np.isfinite(scores)]
        return float(np.quantile(s, self.q)) if s.size else np.inf


@dataclass
class RobustThreshold:
    """median + k * MAD-sigma of the scores themselves."""

    k: float = 5.0

    def compute(self, scores: np.ndarray) -> float:
        med, sc = robust_location_scale(scores)
        return med + self.k * sc


@dataclass
class POTThreshold:
    """Peaks-over-threshold (extreme value theory, as in SPOT, Siffer et al. 2017).

    Fits a generalised Pareto distribution to the exceedances above the
    ``level`` quantile and returns the score whose exceedance probability is
    ``risk``. Adapts to heavy-tailed score distributions without a hand-tuned k.
    """

    risk: float = 1e-4
    level: float = 0.98

    def compute(self, scores: np.ndarray) -> float:
        from scipy.stats import genpareto

        s = scores[np.isfinite(scores)]
        if s.size < 50:
            return RobustThreshold().compute(s)
        t = float(np.quantile(s, self.level))
        exc = s[s > t] - t
        if exc.size < 10:
            return float(s.max())
        gamma, _, sigma = genpareto.fit(exc, floc=0.0)
        n, nt = s.size, exc.size
        r = self.risk * n / nt
        if abs(gamma) < 1e-6:
            return t - sigma * np.log(r)
        return float(t + sigma / gamma * (r ** (-gamma) - 1.0))


def make_threshold(spec) -> object:
    """Build from a number or a dict like ``{"type": "pot", "risk": 1e-4}``."""
    if spec is None or isinstance(spec, (int, float)):
        return spec
    if hasattr(spec, "compute"):
        return spec
    spec = dict(spec)
    kind = spec.pop("type", "static").lower()
    table = {"static": StaticThreshold, "quantile": QuantileThreshold, "robust": RobustThreshold,
             "pot": POTThreshold, "evt": POTThreshold}
    return table[kind](**spec)
