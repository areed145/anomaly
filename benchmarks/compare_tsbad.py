"""Place Sigint's detectors on the published TSB-AD leaderboard, file by file.

    python benchmarks/compare_tsbad.py benchmark_results/results.csv > benchmarks/TSBAD_LEADERBOARD.md

Uses ``vus_pr_full`` (whole series scored, TSB-AD's own protocol) so each
Sigint number is averaged over exactly the files the published baselines were
averaged over. The baseline tables come from TSB-AD's repository
(``benchmark_exp/benchmark_eval_results``, Apache-2.0) and are cached.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pandas as pd

from sigint.benchmarks.datasets import _fetch, cache_dir

LB = "https://raw.githubusercontent.com/TheDatumOrg/TSB-AD/main/benchmark_exp/benchmark_eval_results/{}_mergedTable_VUS-PR.csv"
META = {"ts_len", "anomaly_len", "num_anomaly", "avg_anomaly_len", "anomaly_ratio", "point_anomaly", "seq_anomaly"}


def leaderboard(kind: str) -> pd.DataFrame:
    raw = _fetch(LB.format(kind), cache_dir() / "tsbad" / f"leaderboard_{kind}.csv")
    df = pd.read_csv(io.BytesIO(raw))
    df["case"] = df["file"].str.replace(r"\.csv$", "", regex=True)
    return df.set_index("case").drop(columns=["file", *[c for c in df if c in META]])


def table(results: pd.DataFrame, dataset: str, kind: str) -> str:
    lb = leaderboard(kind)
    ok = results[(results["dataset"] == dataset) & results["vus_pr_full"].notna()]
    ours = ok.pivot_table(index="case", columns="detector", values="vus_pr_full")
    ours.columns = [f"**sigint {c}**" for c in ours.columns]
    rows = []
    full = [c for c in ours if ours[c].notna().sum() == len(lb)]
    both = lb.join(ours[full], how="inner")
    for c in both:
        rows.append({"method": c, "vus_pr": both[c].mean(), "files": int(both[c].notna().sum())})
    partial = [c for c in ours if c not in full]
    notes = []
    for c in partial:  # detectors skipped on long series: compare on the files they ran on
        sub = lb.join(ours[[c]], how="inner").dropna(subset=[c])
        best = sub.drop(columns=[c]).mean().sort_values(ascending=False)
        notes.append(f"- {c}: {sub[c].mean():.3f} on the {len(sub)} files it ran on; on those files the best "
                     f"published method is {best.index[0]} ({best.iloc[0]:.3f}), MatrixProfile "
                     f"{sub['MatrixProfile'].mean() if 'MatrixProfile' in sub else float('nan'):.3f}.")
    out = pd.DataFrame(rows).sort_values("vus_pr", ascending=False).reset_index(drop=True)
    out.index += 1
    lines = [f"## {dataset} ({len(both)} files, VUS-PR over the whole series)", "",
             out.round(3).to_markdown(), ""]
    if notes:
        lines += ["Run on a subset of files only (skipped on series longer than the quadratic-cost limit):", "",
                  *notes, ""]
    return "\n".join(lines)


def main() -> None:
    res = pd.read_csv(sys.argv[1] if len(sys.argv) > 1 else "benchmark_results/results.csv")
    print("# Sigint on the TSB-AD leaderboard\n")
    print("Published numbers: TSB-AD `benchmark_eval_results` (whole series scored, VUS-PR). Sigint numbers use "
          "the same protocol (`vus_pr_full`) on the same files, with settings chosen on the tuning split only.\n")
    for ds, kind in (("tsbad_u", "uni"), ("tsbad_m", "multi")):
        if (res["dataset"] == ds).any():
            print(table(res, ds, kind))


if __name__ == "__main__":
    main()
