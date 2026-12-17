"""Operating-regime detection and regime-aware detection.

Equipment behaves differently in different operating modes (a compressor at
low vs high load, in recycle, during start-up; a well on gas lift vs. natural
flow). One global baseline either alarms on every mode change or is so wide
it misses real faults. :class:`RegimeModel` learns the modes from a few
operating variables (speed, rate, valve position...) with a Gaussian mixture,
smooths regime chatter with a minimum dwell time, reports transitions and
flags operating points unlike any learned mode (novelty).
:class:`RegimeAware` wraps any detector and keeps one baseline per regime.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from .base import BaseDetector
from .utils import as_frame, robust_location_scale


class RegimeModel:
    """Learn operating regimes from ``columns`` with a Gaussian mixture.

    Parameters
    ----------
    columns:     operating variables that define the mode (default: all).
    n_regimes:   integer, or ``"auto"`` to choose 1..``max_regimes`` by BIC.
    min_dwell:   a new regime must persist this many samples before it is
                 accepted (removes chatter at mode boundaries).
    offline:     optional expression (e.g. ``"speed < 50"``) for a dedicated
                 *offline* regime (label -1) that is not modelled.
    """

    def __init__(self, columns: list[str] | None = None, n_regimes: int | str = "auto", max_regimes: int = 6,
                 min_dwell: int = 1, offline: str | None = None, random_state: int = 0):
        self.columns = columns
        self.n_regimes = n_regimes
        self.max_regimes = max_regimes
        self.min_dwell = min_dwell
        self.offline = offline
        self.random_state = random_state

    def _X(self, df: pd.DataFrame) -> np.ndarray:
        X = (df[self.columns_] - self._c) / self._s
        return X.to_numpy()

    def _offline_mask(self, df: pd.DataFrame) -> np.ndarray:
        if not self.offline:
            return np.zeros(len(df), bool)
        return df.eval(self.offline).fillna(False).to_numpy(dtype=bool)

    def fit(self, X) -> RegimeModel:
        from sklearn.mixture import GaussianMixture

        df = as_frame(X)
        self.columns_ = list(self.columns or df.columns)
        cs = [robust_location_scale(df[c].to_numpy()) for c in self.columns_]
        self._c = np.array([a for a, _ in cs])
        self._s = np.array([b for _, b in cs])
        m = ~self._offline_mask(df)
        Z = self._X(df[m])
        Z = Z[np.isfinite(Z).all(1)]
        if len(Z) > 20000:  # subsample for speed; regimes are low-dimensional
            Z = Z[np.random.default_rng(self.random_state).choice(len(Z), 20000, replace=False)]
        ks = range(1, self.max_regimes + 1) if self.n_regimes == "auto" else [int(self.n_regimes)]
        best, best_bic = None, np.inf
        for k in ks:
            g = GaussianMixture(k, covariance_type="full", random_state=self.random_state, reg_covar=1e-4).fit(Z)
            bic = g.bic(Z)
            if bic < best_bic:
                best, best_bic = g, bic
        # order regimes by the first operating variable so labels are stable & interpretable
        order = np.argsort(best.means_[:, 0])
        self._remap = np.empty_like(order)
        self._remap[order] = np.arange(len(order))
        self.gmm_ = best
        self.n_regimes_ = best.n_components
        ll = best.score_samples(Z)
        self._ll_loc, self._ll_scale = robust_location_scale(ll)
        return self

    def predict(self, X) -> pd.Series:
        df = as_frame(X)
        Z = self._X(df)
        ok = np.isfinite(Z).all(1)
        lab = np.full(len(df), -2)  # -2 = unknown (missing inputs)
        if ok.any():
            lab[ok] = self._remap[self.gmm_.predict(Z[ok])]
        lab[self._offline_mask(df)] = -1
        if self.min_dwell > 1:
            lab = _dwell(lab, self.min_dwell)
        return pd.Series(lab, index=df.index, name="regime")

    def fit_predict(self, X) -> pd.Series:
        return self.fit(X).predict(X)

    def novelty(self, X) -> pd.Series:
        """How unlike *every* learned regime each row is (robust z of negative log-likelihood)."""
        df = as_frame(X)
        Z = self._X(df)
        ok = np.isfinite(Z).all(1)
        out = np.full(len(df), np.nan)
        if ok.any():
            out[ok] = (self._ll_loc - self.gmm_.score_samples(Z[ok])) / self._ll_scale
        out[self._offline_mask(df)] = 0.0
        return pd.Series(np.maximum(out, 0), index=df.index, name="novelty")

    def transitions(self, X) -> pd.DataFrame:
        """Regime change events: when, from, to."""
        r = self.predict(X)
        ch = r.ne(r.shift()) & r.shift().notna()
        return pd.DataFrame({"time": r.index[ch], "from": r.shift()[ch].astype(int).to_numpy(),
                             "to": r[ch].to_numpy()})

    def describe(self) -> pd.DataFrame:
        means = self.gmm_.means_ * self._s + self._c
        order = np.argsort(self._remap)
        return pd.DataFrame(means[order], columns=self.columns_).assign(weight=self.gmm_.weights_[order]) \
            .rename_axis("regime")


def _dwell(lab: np.ndarray, k: int) -> np.ndarray:
    out = lab.copy()
    cur = lab[0]
    run_label, run_len = lab[0], 0
    for i in range(len(lab)):
        if lab[i] == run_label:
            run_len += 1
        else:
            run_label, run_len = lab[i], 1
        if run_label != cur and run_len >= k:
            cur = run_label
            out[i - k + 1 : i + 1] = cur  # back-date the confirmed switch
        out[i] = cur
    return out


class RegimeAware(BaseDetector):
    """Fit a separate copy of ``detector`` for each operating regime.

    ``regime_columns`` define the mode (e.g. ``["speed", "flow"]``); the
    detector sees ``columns`` (default: all). Regimes with fewer than
    ``min_samples`` training rows fall back to a global model. With
    ``novelty=True`` the score also includes how unusual the operating point
    itself is (scaled so ``novelty_threshold`` maps to the detector threshold).
    ``explain`` returns the regime label and novelty per row.
    """

    name = "regime_aware"
    multivariate = True
    requires_fit = True

    def __init__(self, detector: Any = "robust_z", regime_columns: list[str] | None = None,
                 columns: list[str] | None = None, n_regimes: int | str = "auto", max_regimes: int = 6,
                 min_dwell: int = 1, min_samples: int = 100, offline: str | None = None,
                 novelty: bool = False, novelty_threshold: float = 8.0):
        self.detector = detector
        self.regime_columns = regime_columns
        self.columns = columns
        self.n_regimes = n_regimes
        self.max_regimes = max_regimes
        self.min_dwell = min_dwell
        self.min_samples = min_samples
        self.offline = offline
        self.novelty = novelty
        self.novelty_threshold = novelty_threshold

    def _make(self) -> BaseDetector:
        from .registry import create_detector

        spec = self.detector
        return create_detector(spec).clone() if isinstance(spec, BaseDetector) else create_detector(spec)

    @property
    def default_threshold(self) -> float:  # type: ignore[override]
        return self._make().default_threshold

    def _inputs(self, df: pd.DataFrame):
        sub = df[self.columns] if self.columns else df
        return sub.iloc[:, 0] if sub.shape[1] == 1 else sub

    def fit(self, X):
        df = as_frame(X)
        self.regimes_ = RegimeModel(self.regime_columns, self.n_regimes, self.max_regimes, self.min_dwell,
                                    self.offline).fit(df)
        lab = self.regimes_.predict(df)
        self.models_: dict[int, BaseDetector] = {}
        self.global_ = self._make().fit(self._inputs(df[lab >= 0]))
        for r in sorted(set(lab[lab >= 0])):
            rows = df[lab == r]
            if len(rows) >= self.min_samples:
                self.models_[int(r)] = self._make().fit(self._inputs(rows))
        self._thr = self.global_.default_threshold
        self._fitted = True
        return self

    def _score_frame(self, df: pd.DataFrame) -> pd.Series:
        lab = self.regimes_.predict(df)
        out = pd.Series(np.nan, index=df.index, name="score")
        for r in sorted(set(lab)):
            if r < 0:
                continue
            rows = df[lab == r]
            det = self.models_.get(int(r), self.global_)
            s = det.score(self._inputs(rows))
            if isinstance(s, pd.DataFrame):
                s = s.max(axis=1)
            out.loc[rows.index] = s.to_numpy()
        out[(lab == -1).to_numpy()] = 0.0  # offline: not scored
        if self.novelty:
            nov = self.regimes_.novelty(df) / self.novelty_threshold * self._thr
            out = pd.concat([out, nov], axis=1).max(axis=1).rename("score")
        self._last_regimes = lab
        return out

    def explain(self, X) -> pd.DataFrame:
        df = as_frame(X)
        return pd.DataFrame({"regime": self.regimes_.predict(df), "novelty": self.regimes_.novelty(df)})
