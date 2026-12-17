"""Model drift monitoring: is a fitted detector still valid?

A detector fitted on last quarter's data silently degrades when the process
moves (new operating envelope, equipment change, re-ranged instrument). The
:class:`DriftMonitor` compares recent data with what the model was trained on:

* **input drift** per tag - Population Stability Index (PSI) on training
  quantile bins, Kolmogorov-Smirnov test, and mean shift in training sigmas
  (a shift must be both statistically clear *and* material - mean moved by
  ``min_shift_sd`` or KS distance ``min_ks`` - to count as drift);
* **score drift** - alarm rate vs. training alarm rate, and the median score;

and returns ``ok`` / ``warn`` / ``drift`` with a plain recommendation
(``refit``, ``investigate``). :class:`~anomaly.state.Monitor` keeps one per
series automatically (``Monitor.drift_report()``).

Rules of thumb: PSI < 0.1 stable, 0.1-0.25 moderate shift, > 0.25 major shift.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def psi(ref: np.ndarray, cur: np.ndarray, bins: int = 10, edges: np.ndarray | None = None) -> float:
    ref = ref[np.isfinite(ref)]
    cur = cur[np.isfinite(cur)]
    if len(ref) < 10 or len(cur) < 10:
        return float("nan")
    if edges is None:
        edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
    if len(edges) < 3:
        return 0.0 if np.allclose(np.median(cur), np.median(ref)) else float("inf")
    e = edges.copy()
    e[0], e[-1] = -np.inf, np.inf
    p = np.histogram(ref, e)[0] / len(ref)
    q = np.histogram(cur, e)[0] / len(cur)
    p = np.clip(p, 1e-4, None)
    q = np.clip(q, 1e-4, None)
    return float(np.sum((q - p) * np.log(q / p)))


class DriftMonitor:
    def __init__(self, psi_warn: float = 0.1, psi_drift: float = 0.25, ks_alpha: float = 1e-3,
                 alarm_rate_factor: float = 3.0, max_ref: int = 5000, min_current: int = 100,
                 min_shift_sd: float = 0.5, min_ks: float = 0.25):
        self.min_shift_sd = min_shift_sd
        self.min_ks = min_ks
        self.psi_warn = psi_warn
        self.psi_drift = psi_drift
        self.ks_alpha = ks_alpha
        self.alarm_rate_factor = alarm_rate_factor
        self.max_ref = max_ref
        self.min_current = min_current

    def fit(self, X: pd.DataFrame, scores: pd.Series | None = None, threshold: float | None = None) -> DriftMonitor:
        X = X.select_dtypes("number")
        rng = np.random.default_rng(0)
        self.columns_ = list(X.columns)
        self.ref_: dict[str, np.ndarray] = {}
        self.edges_: dict[str, np.ndarray] = {}
        self.stats_: dict[str, tuple[float, float]] = {}
        for c in self.columns_:
            v = X[c].to_numpy(dtype=float)
            v = v[np.isfinite(v)]
            if len(v) > self.max_ref:
                v = rng.choice(v, self.max_ref, replace=False)
            self.ref_[c] = v
            self.edges_[c] = np.unique(np.quantile(v, np.linspace(0, 1, 11))) if len(v) else np.array([])
            self.stats_[c] = (float(np.mean(v)) if len(v) else 0.0, float(np.std(v)) if len(v) else 1.0)
        self.threshold_ = threshold
        if scores is not None and threshold is not None:
            s = scores.to_numpy(dtype=float) if hasattr(scores, "to_numpy") else np.asarray(scores, float)
            s = s[np.isfinite(s)]
            self.ref_alarm_rate_ = float(np.mean(s > threshold)) if len(s) else None
            self.ref_score_median_ = float(np.median(s)) if len(s) else None
        else:
            self.ref_alarm_rate_ = self.ref_score_median_ = None
        return self

    def check(self, X: pd.DataFrame, scores: pd.Series | None = None) -> dict[str, Any]:
        from scipy.stats import ks_2samp

        X = X.select_dtypes("number")
        out: dict[str, Any] = {"n_current": int(len(X)), "inputs": {}, "status": "ok", "reasons": []}
        if len(X) < self.min_current:
            out["status"] = "insufficient_data"
            return out
        worst = 0.0
        for c in self.columns_:
            if c not in X:
                continue
            cur = X[c].to_numpy(dtype=float)
            cur = cur[np.isfinite(cur)]
            if len(cur) < self.min_current or len(self.ref_[c]) < 10:
                continue
            p = psi(self.ref_[c], cur, edges=self.edges_[c])
            ks = ks_2samp(self.ref_[c], cur)
            mu, sd = self.stats_[c]
            shift = (float(np.mean(cur)) - mu) / (sd or 1.0)
            out["inputs"][c] = {"psi": round(p, 4), "ks_stat": round(float(ks.statistic), 4),
                                "ks_p": float(ks.pvalue), "mean_shift_sd": round(shift, 3)}
            if np.isfinite(p):
                worst = max(worst, p)
            material = abs(shift) > self.min_shift_sd or ks.statistic > self.min_ks
            out["inputs"][c]["material"] = bool(material)
            if p > self.psi_drift and material:
                out["reasons"].append(f"{c}: distribution shifted (PSI {p:.2f}, mean {shift:+.1f} sd)")
        out["max_psi"] = round(worst, 4)
        if scores is not None and self.threshold_ is not None:
            s = np.asarray(scores, dtype=float)
            s = s[np.isfinite(s)]
            if len(s):
                rate = float(np.mean(s > self.threshold_))
                out["alarm_rate"] = rate
                out["ref_alarm_rate"] = self.ref_alarm_rate_
                ref = max(self.ref_alarm_rate_ or 0.0, 1e-3)
                if rate > self.alarm_rate_factor * ref and rate > 0.01:
                    out["reasons"].append(f"alarm rate {rate:.1%} vs {ref:.1%} at training")
        if out["reasons"]:
            out["status"] = "drift"
        elif worst > self.psi_warn:
            out["status"] = "warn"
        out["recommendation"] = {
            "ok": "none",
            "warn": "watch; refit at next scheduled retrain",
            "drift": "investigate the shift - if it is a legitimate new operating envelope, refit on recent "
                     "known-good data; if not, it may itself be the anomaly",
        }.get(out["status"], "collect more data")
        return out
