"""Benchmark runner: ``anomaly benchmark --datasets nab,skab,tep,synthetic``.

Every detector is fitted on the case's ``train`` part and scores the whole
``test`` series; metrics are computed on the part after the training rows
(so nothing is scored on data it was fitted on when train is a prefix).
Univariate detectors on multivariate data score each channel and take the
max. Outputs ``results.csv`` (per case x detector) and ``summary.md``.
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .. import metrics
from ..registry import create_detector
from .datasets import LOADERS

UNIVARIATE_SUITE: dict[str, Any] = {
    "robust_z": {"name": "robust_z", "params": {"window": 200}},
    "ewma": {"name": "ewma", "params": {"halflife": 50}},
    "kalman": {"name": "kalman"},
    "rate_of_change": {"name": "rate_of_change"},
    "cusum": {"name": "cusum"},
    "bocpd": {"name": "bocpd", "params": {"hazard": 500}},
    "matrix_profile": {"name": "matrix_profile", "params": {"m": 50}},
    "streaming_ewma": {"name": "streaming_ewma", "params": {"halflife": 100}},
    "uni_ensemble": {"name": "ensemble", "detectors": [
        {"name": "robust_z", "params": {"window": 200}}, {"name": "kalman"}, {"name": "matrix_profile",
                                                                              "params": {"m": 50}}]},
}

MULTIVARIATE_SUITE: dict[str, Any] = {
    "pca_spe": {"name": "pca", "params": {"statistic": "spe"}},
    "pca_t2_spe": {"name": "pca"},
    "mahalanobis": {"name": "mahalanobis"},
    "isolation_forest": {"name": "isolation_forest"},
    "isolation_forest_lag2": {"name": "isolation_forest", "params": {"lags": 2}},
    "streaming_mahalanobis": {"name": "streaming_mahalanobis", "params": {"halflife": 500}},
    "correlation_break": {"name": "correlation_break", "params": {"window": 60}},
    "robust_z_max": {"name": "robust_z", "params": {"window": 200}},
    "multi_ensemble": {"name": "ensemble", "detectors": [
        {"name": "pca", "params": {"statistic": "spe"}}, {"name": "mahalanobis"},
        {"name": "robust_z", "params": {"window": 200}}]},
}


def run_case(case, spec: Any) -> dict[str, Any]:
    det = create_detector(spec)
    t0 = time.perf_counter()
    X_train = case.train if (det.multivariate or case.train.shape[1] > 1) else case.train.iloc[:, 0]
    X_test = case.test if (det.multivariate or case.test.shape[1] > 1) else case.test.iloc[:, 0]
    try:
        det.fit(X_train)
    except Exception:
        if det.requires_fit:
            raise
    if hasattr(det, "update") and hasattr(det, "reset"):
        det.reset()  # streaming: warm over the test prefix like a live deployment
    s = det.score(X_test)
    if isinstance(s, pd.DataFrame):
        s = s.max(axis=1)
    secs = time.perf_counter() - t0
    s = s.reindex(case.labels.index)
    n_train = case.meta.get("n_train", 0) if case.dataset != "tep" else 0
    y = case.labels.iloc[n_train:].to_numpy()
    sc = s.iloc[n_train:].to_numpy(dtype=float)
    out = metrics.evaluate(y, sc, threshold=det.default_threshold)
    out["seconds"] = secs
    out["points"] = len(case.test)
    if case.dataset == "tep":  # classic TEP: detection rate & false-alarm rate at the default threshold
        flags = np.nan_to_num(sc, nan=-np.inf) > det.default_threshold
        out["tep_detection_rate"] = float(flags[y].mean())
        out["tep_false_alarm_rate"] = float(flags[~y].mean())
    return out


def run(datasets: list[str], detectors: list[str] | None = None, cache: str | None = None, limit: int | None = None,
        out_dir: str = "benchmark_results", verbose: bool = True) -> pd.DataFrame:
    rows = []
    for ds in datasets:
        loader = LOADERS[ds]
        kwargs = {"limit": limit} if ds == "synthetic" else {"cache": cache, "limit": limit}
        for case in loader(**kwargs):
            suite = MULTIVARIATE_SUITE if case.multivariate else UNIVARIATE_SUITE
            for name, spec in suite.items():
                if detectors and name not in detectors:
                    continue
                if name == "matrix_profile" or name == "uni_ensemble":
                    if len(case.test) > 25000:
                        continue
                try:
                    r = run_case(case, spec)
                    r.update({"dataset": ds, "case": case.name, "detector": name})
                except Exception as e:
                    r = {"dataset": ds, "case": case.name, "detector": name, "error": repr(e)[:200]}
                    if verbose:
                        traceback.print_exc()
                rows.append(r)
                if verbose and "error" not in r:
                    print(f"{ds:9s} {case.name[:40]:40s} {name:22s} auc_pr={r['auc_pr']:.3f} "
                          f"f1={r['best_f1']:.3f} pa_f1={r['best_f1_pa']:.3f} {r['seconds']:.2f}s", flush=True)
    df = pd.DataFrame(rows)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "results.csv", index=False)
    (out / "summary.md").write_text(summarize(df))
    return df


def summarize(df: pd.DataFrame) -> str:
    ok = df[df.get("error").isna()] if "error" in df else df
    lines = ["# Benchmark summary", "",
             "Mean over cases. AUC-PR is threshold-free; best F1 sweeps the threshold (upper bound); "
             "PA-F1 is point-adjusted (optimistic, reported for comparability with literature); "
             "event recall/precision use each detector's default threshold.", ""]
    cols = ["auc_pr", "auc_roc", "best_f1", "best_f1_pa", "event_recall", "event_precision", "seconds"]
    for ds, g in ok.groupby("dataset"):
        agg = g.groupby("detector")[[c for c in cols if c in g]].mean().sort_values("auc_pr", ascending=False)
        if ds == "tep":
            agg = agg.join(g.groupby("detector")[["tep_detection_rate", "tep_false_alarm_rate"]].mean())
        n = g["case"].nunique()
        lines += [f"## {ds} ({n} cases)", "", agg.round(3).to_markdown(), ""]
    return "\n".join(lines)


def run_cli(a) -> int:
    ds = [d.strip() for d in a.datasets.split(",") if d.strip()]
    dets = [d.strip() for d in a.detectors.split(",")] if a.detectors else None
    df = run(ds, dets, a.cache, a.limit, a.out)
    print((Path(a.out) / "summary.md").read_text())
    return 0 if len(df) else 1
