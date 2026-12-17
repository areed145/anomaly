"""Evaluation metrics for anomaly detection.

Point-wise metrics treat every sample independently. Real alarms are about
*events*, so we also provide event-level recall/precision and the widely used
(if optimistic) *point-adjusted* F1, where detecting any point of a labelled
event counts the whole event as detected. ``best_f1`` sweeps the threshold
so detectors can be compared independent of threshold choice; AUC-PR is
threshold-free.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _arr(x) -> np.ndarray:
    return np.asarray(x.to_numpy() if hasattr(x, "to_numpy") else x)


def _segments(labels: np.ndarray) -> list[tuple[int, int]]:
    lab = labels.astype(bool)
    if not lab.any():
        return []
    d = np.diff(np.concatenate([[0], lab.astype(int), [0]]))
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1) - 1
    return list(zip(starts, ends, strict=True))


def prf(y_true, y_pred) -> dict[str, float]:
    t = _arr(y_true).astype(bool)
    p = _arr(y_pred).astype(bool)
    tp = int((t & p).sum())
    fp = int((~t & p).sum())
    fn = int((t & ~p).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"precision": prec, "recall": rec, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


def point_adjust(y_true, y_pred) -> np.ndarray:
    """If any point in a labelled segment is predicted, mark the whole segment predicted."""
    t = _arr(y_true).astype(bool)
    p = _arr(y_pred).astype(bool).copy()
    for s, e in _segments(t):
        if p[s : e + 1].any():
            p[s : e + 1] = True
    return p


def event_metrics(y_true, y_pred, tolerance: int = 0) -> dict[str, float]:
    """Event recall (labelled events hit) and event precision (predicted events that overlap a label)."""
    t = _arr(y_true).astype(bool)
    p = _arr(y_pred).astype(bool)
    n = len(t)
    tsegs, psegs = _segments(t), _segments(p)
    hit = sum(p[max(0, s - tolerance) : min(n, e + tolerance + 1)].any() for s, e in tsegs)
    good = sum(t[max(0, s - tolerance) : min(n, e + tolerance + 1)].any() for s, e in psegs)
    rec = hit / len(tsegs) if tsegs else 0.0
    prec = good / len(psegs) if psegs else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"event_precision": prec, "event_recall": rec, "event_f1": f1, "n_true_events": len(tsegs),
            "n_pred_events": len(psegs)}


def auc_pr(y_true, scores) -> float:
    from sklearn.metrics import average_precision_score

    t = _arr(y_true).astype(bool)
    s = np.nan_to_num(_arr(scores).astype(float), nan=0.0, posinf=1e300)
    if t.sum() == 0 or t.all():
        return float("nan")
    return float(average_precision_score(t, s))


def auc_roc(y_true, scores) -> float:
    from sklearn.metrics import roc_auc_score

    t = _arr(y_true).astype(bool)
    s = np.nan_to_num(_arr(scores).astype(float), nan=0.0, posinf=1e300)
    if t.sum() == 0 or t.all():
        return float("nan")
    return float(roc_auc_score(t, s))


def best_f1(y_true, scores, adjust: bool = False, n_thresholds: int = 200) -> dict[str, float]:
    """Best F1 over candidate thresholds (quantiles of the scores)."""
    t = _arr(y_true).astype(bool)
    s = np.nan_to_num(_arr(scores).astype(float), nan=-np.inf)
    finite = s[np.isfinite(s)]
    if finite.size == 0:
        return {"f1": 0.0, "precision": 0.0, "recall": 0.0, "threshold": float("nan")}
    cands = np.unique(np.quantile(finite, np.linspace(0.0, 1.0, n_thresholds)))
    best = {"f1": -1.0}
    for thr in cands:
        pred = s >= thr
        if adjust:
            pred = point_adjust(t, pred)
        m = prf(t, pred)
        if m["f1"] > best["f1"]:
            best = {**m, "threshold": float(thr)}
    return best


def evaluate(y_true, scores, threshold: float | None = None) -> dict[str, Any]:
    """All the usual numbers in one dict."""
    out: dict[str, Any] = {"auc_pr": auc_pr(y_true, scores), "auc_roc": auc_roc(y_true, scores)}
    bf = best_f1(y_true, scores)
    out.update({"best_f1": bf["f1"], "best_f1_threshold": bf.get("threshold")})
    out["best_f1_pa"] = best_f1(y_true, scores, adjust=True)["f1"]
    if threshold is not None:
        pred = np.nan_to_num(_arr(scores).astype(float), nan=-np.inf) > threshold
        out.update({f"thr_{k}": v for k, v in prf(y_true, pred).items() if k in ("precision", "recall", "f1")})
        out.update(event_metrics(y_true, pred))
    return out


def nab_windows_to_labels(index: pd.DatetimeIndex, windows: list[list[str]]) -> np.ndarray:
    lab = np.zeros(len(index), bool)
    for a, b in windows:
        lab |= (index >= pd.Timestamp(a)) & (index <= pd.Timestamp(b))
    return lab
