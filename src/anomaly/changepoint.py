"""Change point detection: *when* did the behaviour of a signal change?

* :func:`pelt` / :class:`ChangePointDetector` - offline, exact-penalised
  segmentation (PELT, Killick et al. 2012) on mean, or mean+variance. Use for
  historical analysis: when did the well's rate step down, when did the
  compressor's vibration level change, how do you split a year into stable
  operating periods.
* :class:`BOCPD` - online Bayesian change point detection (Adams & MacKay
  2007) with a Normal-Gamma model. Streaming and stateful; score is the
  posterior probability that a change happened within the last few samples.

Both complement spike detectors: a level shift with normal noise is invisible
to a z-score after a few samples, but is exactly what these find.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy.special import gammaln

from .base import BaseDetector, StreamingDetector
from .utils import robust_location_scale


def _seg_cost_factory(x: np.ndarray, model: str):
    c1 = np.concatenate([[0.0], np.cumsum(x)])
    c2 = np.concatenate([[0.0], np.cumsum(x * x)])
    floor = max(np.var(x) * 1e-4, 1e-12)

    def cost(s: np.ndarray | int, e: int) -> np.ndarray:
        n = e - s
        m1 = c1[e] - c1[s]
        m2 = c2[e] - c2[s]
        if model == "mean":
            return m2 - m1 * m1 / n
        var = np.maximum(m2 / n - (m1 / n) ** 2, floor)
        return n * np.log(var)

    return cost


def pelt(x: np.ndarray, penalty: float | None = None, model: str = "meanvar", min_size: int = 5) -> list[int]:
    """Indices where new segments start (excluding 0). ``penalty`` defaults to BIC-like ``k*log(n)``."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n < 2 * min_size:
        return []
    if model == "mean":
        _, sc = robust_location_scale(np.diff(x) / math.sqrt(2))
        x = x / sc  # unit noise so the penalty is meaningful
    if penalty is None:
        penalty = (2 if model == "meanvar" else 1) * 2 * math.log(n)
    cost = _seg_cost_factory(x, model)
    F = np.full(n + 1, np.inf)
    F[0] = -penalty
    last = np.zeros(n + 1, dtype=int)
    R = np.array([0])
    for t in range(min_size, n + 1):
        cand = R[R <= t - min_size]
        if cand.size == 0:
            continue
        vals = F[cand] + cost(cand, t) + penalty
        k = int(np.argmin(vals))
        F[t] = vals[k]
        last[t] = cand[k]
        keep = F[cand] + cost(cand, t) <= F[t]  # pruning
        R = np.concatenate([cand[keep], R[R > t - min_size], [t - min_size + 1]]) if t - min_size + 1 > 0 else R
        R = np.unique(R)
    cps, t = [], n
    while t > 0:
        s = last[t]
        if s > 0:
            cps.append(s)
        t = s
    return sorted(cps)


class ChangePointDetector(BaseDetector):
    """Offline change points (PELT). Score is the size of each change at its first sample, 0 elsewhere.

    Change size = |mean after - mean before| / pooled sd (a step-size in
    sigmas); for ``model="meanvar"`` the log-ratio of sds is also considered.
    :meth:`segments` lists the stable periods with their statistics.
    """

    name = "changepoint"
    default_threshold = 2.0

    def __init__(self, penalty: float | None = None, model: str = "meanvar", min_size: int = 10):
        self.penalty = penalty
        self.model = model
        self.min_size = min_size

    def _cps(self, s: pd.Series) -> tuple[pd.Series, list[int]]:
        v = s.dropna()
        return v, pelt(v.to_numpy(), self.penalty, self.model, self.min_size)

    def _score_series(self, s: pd.Series) -> pd.Series:
        v, cps = self._cps(s)
        x = v.to_numpy()
        score = np.zeros(len(x))
        bounds = [0, *cps, len(x)]
        for i, cp in enumerate(cps):
            a, b = x[bounds[i] : cp], x[cp : bounds[i + 2]]
            sd = math.sqrt((a.var() * len(a) + b.var() * len(b)) / (len(a) + len(b))) or 1e-12
            step = abs(b.mean() - a.mean()) / sd
            if self.model == "meanvar":
                step = max(step, abs(math.log((b.std() + 1e-12) / (a.std() + 1e-12))) * 2)
            score[cp] = step
        return pd.Series(score, index=v.index).reindex(s.index).fillna(0).rename(s.name)

    def segments(self, s: pd.Series) -> pd.DataFrame:
        v, cps = self._cps(s)
        bounds = [0, *cps, len(v)]
        rows = []
        for a, b in zip(bounds[:-1], bounds[1:], strict=True):
            seg = v.iloc[a:b]
            rows.append({"start": seg.index[0], "end": seg.index[-1], "n": len(seg), "mean": seg.mean(),
                         "std": seg.std(), "median": seg.median()})
        return pd.DataFrame(rows)


class BOCPD(StreamingDetector):
    """Online Bayesian change point detection (Gaussian with unknown mean and variance).

    Parameters
    ----------
    hazard:    expected run length between changes (samples).
    recent:    score = P(run length < ``recent``), i.e. probability that a
               change occurred in the last ``recent`` samples.
    max_run:   run-length truncation (memory/CPU bound per update).
    warmup:    samples used to set the data scale for the prior.
    """

    name = "bocpd"
    default_threshold = 0.5

    def __init__(self, hazard: float = 250.0, recent: int = 5, max_run: int = 300, warmup: int = 30,
                 kappa0: float = 1.0, alpha0: float = 1.0, beta0: float = 1.0):
        self.hazard = hazard
        self.recent = recent
        self.max_run = max_run
        self.warmup = warmup
        self.kappa0 = kappa0
        self.alpha0 = alpha0
        self.beta0 = beta0
        self.reset()

    def reset(self) -> None:
        self._s_buf: list = []
        self._s_loc = None
        self._s_scale = None
        self._s_logR = None
        self._s_mu = None
        self._s_kappa = None
        self._s_alpha = None
        self._s_beta = None
        self._s_n = 0

    def update(self, x: Any, t: Any = None) -> float:
        x = float(x) if x is not None else math.nan
        if not math.isfinite(x):
            return math.nan
        if self._s_loc is None:
            self._s_buf.append(x)
            if len(self._s_buf) < self.warmup:
                return math.nan
            self._s_loc, self._s_scale = robust_location_scale(np.asarray(self._s_buf))
            self._s_buf = []
            self._s_logR = np.array([0.0])
            self._s_mu = np.array([0.0])
            self._s_kappa = np.array([self.kappa0])
            self._s_alpha = np.array([self.alpha0])
            self._s_beta = np.array([self.beta0])
            self._s_n = 0
            return math.nan
        z = (x - self._s_loc) / self._s_scale
        logR = np.asarray(self._s_logR, float)
        mu, kappa = np.asarray(self._s_mu, float), np.asarray(self._s_kappa, float)
        alpha, beta = np.asarray(self._s_alpha, float), np.asarray(self._s_beta, float)
        # Student-t predictive for each run length
        scale2 = beta * (kappa + 1) / (alpha * kappa)
        nu = 2 * alpha
        logpred = (gammaln((nu + 1) / 2) - gammaln(nu / 2) - 0.5 * np.log(np.pi * nu * scale2)
                   - (nu + 1) / 2 * np.log1p((z - mu) ** 2 / (nu * scale2)))
        h = 1.0 / self.hazard
        growth = logR + logpred + math.log(1 - h)
        cp = np.logaddexp.reduce(logR + logpred) + math.log(h)
        newR = np.concatenate([[cp], growth])
        newR -= np.logaddexp.reduce(newR)
        # posterior update of sufficient statistics
        mu_n = (kappa * mu + z) / (kappa + 1)
        beta_n = beta + kappa * (z - mu) ** 2 / (2 * (kappa + 1))
        mu = np.concatenate([[0.0], mu_n])
        kappa = np.concatenate([[self.kappa0], kappa + 1])
        alpha = np.concatenate([[self.alpha0], alpha + 0.5])
        beta = np.concatenate([[self.beta0], beta_n])
        if len(newR) > self.max_run:  # truncate, folding the tail mass into the last kept run
            tail = np.logaddexp.reduce(newR[self.max_run - 1 :])
            newR = np.concatenate([newR[: self.max_run - 1], [tail]])
            mu, kappa, alpha, beta = (a[: self.max_run] for a in (mu, kappa, alpha, beta))
        self._s_logR, self._s_mu, self._s_kappa, self._s_alpha, self._s_beta = newR, mu, kappa, alpha, beta
        self._s_n = int(self._s_n) + 1
        if self._s_n <= 3 * self.recent:  # all mass is necessarily at short run lengths right after start
            return math.nan
        k = min(self.recent, len(newR))
        # exclude run length 0 (always ~hazard) and require the old regime to have lost its mass
        return float(np.exp(np.logaddexp.reduce(newR[1:k + 1]))) if len(newR) > k else math.nan

    def run_length(self) -> int | None:
        return None if self._s_logR is None else int(np.argmax(self._s_logR))
