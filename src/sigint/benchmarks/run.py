"""Benchmark runner: ``python -m sigint.benchmarks --datasets tsbad_u,tsbad_m,tep,skab,nab``.

Every detector is fitted on the case's ``train`` part and scores the whole
``test`` series; metrics are computed on the part after the training rows
(so nothing is scored on data it was fitted on when train is a prefix).
Univariate detectors on multivariate data score each channel and take the
max. Outputs ``results.csv`` (per case x detector) and ``summary.md``.

Headline numbers, in order: VUS-PR (TSB-AD's recommended measure, buffer =
the series' dominant period), AUC-PR, AUC-ROC, and, at a threshold calibrated
on the train part to the default alert budget (:class:`AlertRateThreshold`),
event recall, event precision and false alerts per day. A ``random`` baseline
row shows the floor each dataset gives for free. Point-adjusted F1 is kept in
``results.csv`` for comparison with older papers but never summarised.
Public datasets come first; ``synthetic`` is reported last as a smoke test.

Untimed series (TSB-AD, UCR) are given a nominal one-minute index, so their
false alerts per day mean "per 1,440 samples".

Note: TSB-AD's own leaderboard scores the whole series, train prefix
included. Scores here exclude the prefix, so they are not identical.
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .. import metrics
from ..pipeline import DEFAULT_ALERTS_PER_DAY, fit_with_calibration_scores
from ..registry import create_detector
from ..thresholds import AlertRateThreshold
from ..utils import estimate_period
from .datasets import LOADERS, PUBLIC_DATASETS

UNIVARIATE_SUITE: dict[str, Any] = {
    "robust_z": {"name": "robust_z", "params": {"window": 200}},
    "ewma": {"name": "ewma", "params": {"halflife": 50}},
    "kalman": {"name": "kalman"},
    "rate_of_change": {"name": "rate_of_change"},
    "cusum": {"name": "cusum"},
    "bocpd": {"name": "bocpd", "params": {"hazard": 500}},
    "matrix_profile": {"name": "matrix_profile", "params": {"m": 50}},
    "streaming_ewma": {"name": "streaming_ewma", "params": {"halflife": 100}},
    "sub_pca": {"name": "sub_pca"},
    "sub_iforest": {"name": "sub_iforest"},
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
    "sub_pca_max": {"name": "sub_pca"},
    "multi_ensemble": {"name": "ensemble", "detectors": [
        {"name": "pca", "params": {"statistic": "spe"}}, {"name": "mahalanobis"},
        {"name": "robust_z", "params": {"window": 200}}]},
}

#: Settings chosen on the TSB-AD *tuning* split only (``benchmarks/tune_tsbad.py``,
#: ``benchmarks/tsbad_tuning/chosen.json``); only families whose winner differs from the default suite.
TUNED_UNIVARIATE: dict[str, Any] = {
    "sub_pca_tuned": {"name": "sub_pca", "params": {"align": "cover", "n_components": 0.9}},
    "sub_iforest_tuned": {"name": "sub_iforest", "params": {"align": "cover"}},
    "matrix_profile_tuned": {"name": "matrix_profile", "params": {"m": None}},
    "ewma_tuned": {"name": "ewma", "params": {"halflife": 20}},
}
TUNED_MULTIVARIATE: dict[str, Any] = {
    "pca_t2_spe_tuned": {"name": "pca", "params": {"n_components": 0.99}},
    "sub_pca_max_tuned": {"name": "sub_pca", "params": {"align": "center"}},
}
TUNED_SUITES = ({**UNIVARIATE_SUITE, **TUNED_UNIVARIATE}, {**MULTIVARIATE_SUITE, **TUNED_MULTIVARIATE})

RANDOM = "random"  # baseline: uniform noise scores


def run_case(case, spec: Any, alerts_per_day: float = DEFAULT_ALERTS_PER_DAY, seed: int = 0) -> dict[str, Any]:
    n_train = case.meta.get("n_train", 0) if case.dataset != "tep" else 0
    t0 = time.perf_counter()
    thr_obj = AlertRateThreshold(per_day=alerts_per_day)  # floor set below, as in Pipeline.fit
    if spec == RANDOM:
        rng = np.random.default_rng(seed)
        s = pd.Series(rng.random(len(case.test)), index=case.test.index)
        cal = pd.Series(rng.random(len(case.train)), index=case.train.index)
        default_thr = 1.0
    else:
        det = create_detector(spec)
        X_train = case.train if (det.multivariate or case.train.shape[1] > 1) else case.train.iloc[:, 0]
        X_test = case.test if (det.multivariate or case.test.shape[1] > 1) else case.test.iloc[:, 0]
        try:
            cal = fit_with_calibration_scores(det, X_train)
        except Exception:
            if det.requires_fit:
                raise
            cal = None
        if hasattr(det, "update") and hasattr(det, "reset"):
            det.reset()  # streaming: warm over the test prefix like a live deployment
        s = det.score(X_test)
        if isinstance(s, pd.DataFrame):
            s = s.max(axis=1)
        default_thr = float(det.default_threshold)
    secs = time.perf_counter() - t0
    thr_obj.floor = default_thr if spec != RANDOM else None
    try:
        thr = thr_obj.calibrate(cal) if cal is not None else default_thr
    except ValueError:
        thr = default_thr
    s = s.reindex(case.labels.index)
    y = case.labels.iloc[n_train:].to_numpy()
    sc = s.iloc[n_train:].to_numpy(dtype=float)
    window = estimate_period(case.train.iloc[:, 0].to_numpy(dtype=float))
    out = metrics.evaluate(y, sc, threshold=thr, window=window, index=case.labels.index[n_train:])
    if case.dataset.startswith("tsbad") and n_train > 0:
        # TSB-AD's own protocol scores the whole series, train prefix included, with the VUS buffer
        # from the whole series: comparable with the published leaderboard file by file
        full_window = estimate_period(case.test.iloc[:, 0].to_numpy(dtype=float))
        out["vus_pr_full"] = metrics.vus(case.labels.to_numpy(), s.to_numpy(dtype=float), window=full_window)["vus_pr"]
    elif case.dataset.startswith("tsbad"):
        out["vus_pr_full"] = out["vus_pr"]
    if case.dataset == "ucr":
        out["ucr_hit"] = ucr_hit(y, sc)
    out["threshold"] = thr
    out["default_threshold"] = default_thr
    out["vus_window"] = window
    out["seconds"] = secs
    out["points"] = len(case.test)
    if case.dataset == "tep":  # classic TEP: detection rate & false-alarm rate at the calibrated threshold
        flags = np.nan_to_num(sc, nan=-np.inf) > thr
        out["tep_detection_rate"] = float(flags[y].mean())
        out["tep_false_alarm_rate"] = float(flags[~y].mean())
    return out


UCR_TOLERANCE = 100  # samples either side of the labelled range (UCR / KDD Cup 2021 scoring)


def ucr_hit(y: np.ndarray, scores: np.ndarray, tolerance: int = UCR_TOLERANCE) -> float:
    """UCR archive accuracy for one series: 1 when the single highest score lies within
    ``tolerance`` samples of the labelled anomaly, else 0 (Wu & Keogh 2021)."""
    s = np.nan_to_num(np.asarray(scores, dtype=float), nan=-np.inf)
    lab = np.flatnonzero(y)
    if not len(lab) or not np.isfinite(s).any():
        return float("nan") if not len(lab) else 0.0
    top = int(np.argmax(s))
    return float(lab[0] - tolerance <= top <= lab[-1] + tolerance)


#: skip O(n^2) detectors above this many points (stumpy makes the matrix profile feasible to here)
QUADRATIC_MAX_POINTS = 25000


def _quadratic_limit() -> int:
    try:
        import stumpy  # noqa: F401

        return 200000
    except ImportError:
        return QUADRATIC_MAX_POINTS


def _is_quadratic(spec: Any) -> bool:
    if not isinstance(spec, dict):
        return False
    return spec.get("name") == "matrix_profile" or any(_is_quadratic(d) for d in spec.get("detectors", []))


def _run_case_suite(ds: str, case, suites: tuple[dict, dict], detectors: list[str] | None,
                    verbose: bool) -> list[dict[str, Any]]:
    uni, multi = suites
    suite = multi if case.multivariate else uni
    rows = []
    for name, spec in [*suite.items(), (RANDOM, RANDOM)]:
        if detectors and name not in detectors:
            continue
        if name.startswith("sub_pca_max") and not case.multivariate:
            continue
        if _is_quadratic(spec) and len(case.test) > _quadratic_limit():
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
            print(f"{ds:9s} {case.name[:40]:40s} {name:22s} vus_pr={r['vus_pr']:.3f} "
                  f"auc_pr={r['auc_pr']:.3f} fa/day={r['false_alerts_per_day']:.2f} {r['seconds']:.2f}s",
                  flush=True)
    return rows


def _single_thread() -> None:
    import os

    for v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
        os.environ[v] = "1"


def run(datasets: list[str], detectors: list[str] | None = None, cache: str | None = None, limit: int | None = None,
        out_dir: str = "benchmark_results", verbose: bool = True, jobs: int = 1,
        suites: tuple[dict, dict] | None = None) -> pd.DataFrame:
    """Run every detector of the suite on every case. ``jobs`` > 1 scores cases in parallel processes;
    ``suites`` replaces the (univariate, multivariate) detector suites."""
    suites = suites or (UNIVARIATE_SUITE, MULTIVARIATE_SUITE)
    rows: list[dict[str, Any]] = []

    def cases():
        for ds in datasets:
            loader = LOADERS[ds]
            kwargs = {"limit": limit} if ds == "synthetic" else {"cache": cache, "limit": limit}
            for case in loader(**kwargs):
                yield ds, case

    if jobs <= 1:
        for ds, case in cases():
            rows += _run_case_suite(ds, case, suites, detectors, verbose)
    else:
        import multiprocessing as mp
        from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

        # workers import numpy / numba before any initializer could run, so the one-thread limits go
        # in this process's environment, which they inherit (numpy here is already initialised)
        _single_thread()
        ex = ProcessPoolExecutor(jobs, mp_context=mp.get_context("spawn"))
        with ex:
            pending = set()
            for ds, case in cases():
                pending.add(ex.submit(_run_case_suite, ds, case, suites, detectors, verbose))
                if len(pending) >= 2 * jobs:
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for f in done:
                        rows += f.result()
            for f in pending:
                rows += f.result()
    df = pd.DataFrame(rows)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "results.csv", index=False)
    (out / "summary.md").write_text(summarize(df))
    return df


HEADLINE = ["vus_pr", "vus_pr_full", "ucr_hit", "auc_pr", "auc_roc", "event_recall", "event_precision",
            "false_alerts_per_day", "seconds"]


def summarize(df: pd.DataFrame) -> str:
    ok = df[df["error"].isna()] if "error" in df else df
    lines = ["# Benchmark summary", "",
             "Mean over cases, sorted by VUS-PR (TSB-AD's recommended measure; range-based, so it credits alarms "
             "just before or after an event and is not inflated like point-adjusted F1). Event recall, event "
             "precision and false alerts per day use a threshold calibrated on each case's train part to the "
             f"default alert budget ({DEFAULT_ALERTS_PER_DAY * 7:.0f} per week). `random` is uniform noise: the "
             "floor a dataset gives for free. Public benchmarks set defaults; `synthetic` is a smoke test only.", ""]
    order = [d for d in PUBLIC_DATASETS if d in set(ok["dataset"])]
    order += sorted(d for d in set(ok["dataset"]) if d not in order and d != "synthetic")
    order += ["synthetic"] if "synthetic" in set(ok["dataset"]) else []
    for ds in order:
        g = ok[ok["dataset"] == ds]
        cols = [c for c in HEADLINE if c in g and g[c].notna().any()]
        agg = g.groupby("detector")[cols].mean().sort_values("vus_pr", ascending=False)
        if ds == "tep":
            agg = agg.join(g.groupby("detector")[["tep_detection_rate", "tep_false_alarm_rate"]].mean())
        n = g["case"].nunique()
        title = f"## {ds} ({n} cases)" + (" - smoke test, not used for defaults" if ds == "synthetic" else "")
        lines += [title, "", agg.round(3).to_markdown(), ""]
    return "\n".join(lines)


GATED = {"vus_pr": "higher", "auc_pr": "higher", "false_alerts_per_day": "lower"}


def gated_metrics(df: pd.DataFrame) -> dict[str, dict[str, float]]:
    ok = df[df["error"].isna()] if "error" in df else df
    agg = ok.groupby(["dataset", "detector"])[[c for c in GATED if c in ok]].mean()
    return {f"{d}/{k}": {m: round(float(v), 4) for m, v in row.items() if np.isfinite(v)}
            for (d, k), row in agg.iterrows()}


def check_against(current: dict, baseline: dict, tolerance: float = 0.02) -> list[str]:
    """Regressions of ``current`` against ``baseline`` (both from :func:`gated_metrics`).

    A higher-is-better score may drop by ``tolerance``; false alerts per day may
    rise by 25 % plus 0.1. A detector or dataset missing from the run fails too.
    """
    problems = []
    for key, base in baseline.items():
        cur = current.get(key)
        if cur is None:
            problems.append(f"{key}: missing from this run")
            continue
        for m, b in base.items():
            c = cur.get(m)
            if c is None:
                problems.append(f"{key} {m}: missing (baseline {b:.3f})")
            elif GATED.get(m) == "higher" and c < b - tolerance:
                problems.append(f"{key} {m}: {c:.3f} < baseline {b:.3f} - {tolerance}")
            elif GATED.get(m) == "lower" and c > b * 1.25 + 0.1:
                problems.append(f"{key} {m}: {c:.3f} > baseline {b:.3f} x 1.25 + 0.1")
    return problems


def run_cli(a) -> int:
    import json

    ds = [d.strip() for d in a.datasets.split(",") if d.strip()]
    dets = [d.strip() for d in a.detectors.split(",")] if a.detectors else None
    df = run(ds, dets, a.cache, a.limit, a.out, verbose=not getattr(a, "check", None), jobs=getattr(a, "jobs", 1),
             suites=TUNED_SUITES if getattr(a, "tuned", False) else None)
    from ..console import console, markdown

    console.print(markdown((Path(a.out) / "summary.md").read_text()))
    if not len(df):
        return 1
    cur = gated_metrics(df)
    if getattr(a, "write_baseline", None):
        Path(a.write_baseline).write_text(json.dumps({"datasets": ds, "detectors": dets, "limit": a.limit,
                                                      "metrics": cur}, indent=1, sort_keys=True) + "\n")
        console.print(f"[sig.dim]wrote[/] {a.write_baseline}")
    if getattr(a, "check", None):
        base = json.loads(Path(a.check).read_text())["metrics"]
        problems = check_against(cur, base, a.tolerance)
        if problems:
            console.print("[sig.alert]Benchmark regressions:[/]")
            for msg in problems:
                console.print("  ✗ " + msg, style="sig.bad", markup=False)
            return 1
        console.print(f"[sig.ok]✓ Benchmark gate passed:[/] {len(base)} dataset/detector pairs within tolerance.")
    return 0


def build_parser():
    """``python -m sigint.benchmarks``: the public-benchmark runner (a developer tool, not part of the console)."""
    import argparse

    b = argparse.ArgumentParser(prog="python -m sigint.benchmarks",
                                description="run public benchmarks (downloads data on first use)")
    b.add_argument("--datasets", default="nab,skab",
                   help="comma list: tsbad_u, tsbad_m, tsbad_u_tuning, tsbad_m_tuning, ucr, tep, skab, nab, synthetic")
    b.add_argument("--detectors", default=None, help="comma list of suite names (default: all)")
    b.add_argument("--cache", default=None, help="data cache dir (default ~/.cache/sigint)")
    b.add_argument("--out", default="benchmark_results")
    b.add_argument("--limit", type=int, default=None, help="max series per dataset (quick runs)")
    b.add_argument("--tuned", action="store_true",
                   help="add the settings chosen on the TSB-AD tuning split (suffix _tuned) to the suites")
    b.add_argument("--jobs", type=int, default=1, help="score this many series in parallel processes")
    b.add_argument("--check", default=None, help="baseline JSON; exit 1 if any score drops more than --tolerance")
    b.add_argument("--tolerance", type=float, default=0.02, help="allowed drop in a gated metric (default 0.02)")
    b.add_argument("--write-baseline", default=None, help="write the gated metrics of this run to a JSON file")
    return b


def main(argv: list[str] | None = None) -> int:
    return run_cli(build_parser().parse_args(argv))
