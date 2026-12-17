"""Evaluation metrics for anomaly detection.

Point-wise metrics treat every sample independently. Real alarms are about
*events*, so we also provide event-level recall/precision and the widely used
(if optimistic) *point-adjusted* F1, where detecting any point of a labelled
event counts the whole event as detected. ``best_f1`` sweeps the threshold
so detectors can be compared independent of threshold choice; AUC-PR is
threshold-free.

Headline metric: **VUS-PR** (volume under the range-based precision-recall
surface, Paparrizos et al. VLDB 2022), the measure the TSB-AD benchmark
(NeurIPS 2024) found most reliable. It gives partial credit for alarms just
before or after a labelled event and is not inflated the way point-adjusted F1
is (point adjustment rewards even random scores with F1 near 1 on long
events). ``best_f1_pa`` is still computed for comparison with older papers,
but it is not shown in benchmark summaries.

For operations the other headline number is **false alerts per day** on
normal data at the threshold actually deployed (:func:`false_alerts_per_day`).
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


def _soft_extend(lab: np.ndarray, segs: list[tuple[int, int]], window: int) -> np.ndarray:
    """Labels with a sqrt ramp of ``window // 2`` samples either side of every segment (TSB-AD ``sequencing``)."""
    out = lab.astype(float)
    n = len(out)
    h = window // 2
    for s, e in segs:
        x1 = np.arange(e + 1, min(e + h + 1, n))
        out[x1] += np.sqrt(1 - (x1 - e) / window)
        x2 = np.arange(max(s - h, 0), s)
        out[x2] += np.sqrt(1 - (s - x2) / window)
    return np.minimum(out, 1.0)


def _merge_extended(segs: list[tuple[int, int]], window: int, n: int) -> list[tuple[int, int]]:
    """Segments widened by ``window // 2`` and merged where they touch (TSB-AD ``new_sequence``)."""
    h = window // 2
    a = max(segs[0][0] - h, 0)
    out = []
    for i in range(len(segs) - 1):
        if segs[i][1] + h < segs[i + 1][0] - h:
            out.append((a, segs[i][1] + h))
            a = segs[i + 1][0] - h
    out.append((a, min(segs[-1][1] + h, n - 1)))
    return out


def vus(y_true, scores, window: int | None = None, n_thresholds: int = 250) -> dict[str, float]:
    """Volume under the range-based ROC and PR surfaces (``vus_roc``, ``vus_pr``).

    A vectorised port of TSB-AD's ``RangeAUC_volume_opt`` (same thresholds,
    buffers and quirks, so numbers are comparable with the TSB-AD leaderboard).
    Range AUCs are averaged over buffer lengths ``0..window``; ``window``
    defaults to the TSB-AD sliding window (:func:`sigint.utils.estimate_period`
    of the series, which the caller should pass) or 100.
    """
    t = _arr(y_true).astype(bool)
    s = _arr(scores).astype(float)
    n = len(t)
    if n == 0 or t.sum() == 0 or t.all():
        return {"vus_roc": float("nan"), "vus_pr": float("nan")}
    fin = np.isfinite(s)
    s = np.where(fin, s, np.nanmin(s[fin]) if fin.any() else 0.0)
    window = int(window if window is not None else 100)
    segs = _segments(t)
    P = float(t.sum())
    order = np.argsort(-s, kind="stable")
    desc = s[order]
    asc = desc[::-1]
    thr = desc[np.linspace(0, n - 1, n_thresholds).astype(int)]
    k = n - np.searchsorted(asc, thr, side="left")  # number predicted at each threshold (score >= thr)
    o_cum = np.concatenate([[0.0], np.cumsum(t[order].astype(float))])
    tp_orig = o_cum[k]
    aucs, aps = [], []
    for w in range(window + 1):
        ext = _soft_extend(t, segs, w)
        a = np.where(t, 0.0, ext)  # soft credit outside the labelled points
        a_cum = np.concatenate([[0.0], np.cumsum(a[order])])
        soft = a_cum[k]
        tp = tp_orig + soft
        n_labels = P + soft
        L = _merge_extended(segs, w, n)
        segmax = np.array([s[x : y + 1].max() for x, y in L])
        existence = (segmax[None, :] >= thr[:, None]).sum(axis=1) / len(L)
        p_new = (P + n_labels) / 2
        recall = np.minimum(tp / p_new, 1.0)
        tpr = recall * existence
        fpr = (k - tp) / (n - p_new)
        prec = tp / k
        tpr_full = np.concatenate([[0.0], tpr, [1.0]])
        fpr_full = np.concatenate([[0.0], fpr, [1.0]])
        aucs.append(float(np.dot(np.diff(fpr_full), (tpr_full[1:] + tpr_full[:-1]) / 2)))
        aps.append(float(np.dot(np.diff(tpr_full[:-1]), prec)))
    return {"vus_roc": float(np.mean(aucs)), "vus_pr": float(np.mean(aps))}


def false_alerts_per_day(y_true, y_pred, index: pd.DatetimeIndex | None = None,
                         samples_per_day: float | None = None) -> float:
    """Predicted events that overlap no labelled anomaly, per day of label-free data.

    Days come from ``index`` (time spent outside labelled events) or from
    ``samples_per_day``. Returns NaN when neither is available.
    """
    t = _arr(y_true).astype(bool)
    p = _arr(y_pred).astype(bool)
    false_events = sum(not t[s : e + 1].any() for s, e in _segments(p))
    if index is not None and isinstance(index, pd.DatetimeIndex) and len(index) > 1:
        dt = np.diff(index.as_unit("ns").asi8) / 86400e9
        dt = np.append(dt, np.median(dt))
        days = float(dt[~t].sum())
    elif samples_per_day:
        days = float((~t).sum() / samples_per_day)
    else:
        return float("nan")
    return false_events / days if days > 0 else float("nan")


def evaluate(y_true, scores, threshold: float | None = None, window: int | None = None,
             index: pd.DatetimeIndex | None = None, samples_per_day: float | None = None) -> dict[str, Any]:
    """All the usual numbers in one dict (VUS-PR first)."""
    out: dict[str, Any] = vus(y_true, scores, window=window)
    out.update({"auc_pr": auc_pr(y_true, scores), "auc_roc": auc_roc(y_true, scores)})
    bf = best_f1(y_true, scores)
    out.update({"best_f1": bf["f1"], "best_f1_threshold": bf.get("threshold")})
    out["best_f1_pa"] = best_f1(y_true, scores, adjust=True)["f1"]
    if threshold is not None:
        pred = np.nan_to_num(_arr(scores).astype(float), nan=-np.inf) > threshold
        out.update({f"thr_{k}": v for k, v in prf(y_true, pred).items() if k in ("precision", "recall", "f1")})
        out.update(event_metrics(y_true, pred))
        out["false_alerts_per_day"] = false_alerts_per_day(y_true, pred, index, samples_per_day)
    return out


def nab_windows_to_labels(index: pd.DatetimeIndex, windows: list[list[str]]) -> np.ndarray:
    lab = np.zeros(len(index), bool)
    for a, b in windows:
        lab |= (index >= pd.Timestamp(a)) & (index <= pd.Timestamp(b))
    return lab
