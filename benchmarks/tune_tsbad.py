"""Choose detector settings on the TSB-AD *tuning* split only.

    python benchmarks/tune_tsbad.py --jobs 4 --out benchmarks/tsbad_tuning

Scores a small grid per detector family on ``tsbad_u_tuning`` (48 series) and
``tsbad_m_tuning`` (20 series), ranks by mean VUS-PR, and writes the winner of
each family to ``<out>/chosen.json``. ``sigint.benchmarks.run.TUNED_SUITES``
holds those winners; the evaluation split is never looked at here.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sigint.benchmarks.run import run

UNI_GRID: dict[str, dict] = {}
for align in ("end", "center", "cover"):
    for k in (0.9, 0.95, 0.99):
        UNI_GRID[f"sub_pca@align={align},n_components={k}"] = {
            "name": "sub_pca", "params": {"align": align, "n_components": k}}
    UNI_GRID[f"sub_iforest@align={align}"] = {"name": "sub_iforest", "params": {"align": align}}
for m in (50, None):
    UNI_GRID[f"matrix_profile@m={m}"] = {"name": "matrix_profile", "params": {"m": m}}
for w in (50, 200, 1000):
    UNI_GRID[f"robust_z@window={w}"] = {"name": "robust_z", "params": {"window": w}}
for hl in (20, 50, 200):
    UNI_GRID[f"ewma@halflife={hl}"] = {"name": "ewma", "params": {"halflife": hl}}
UNI_GRID["kalman@default"] = {"name": "kalman"}
UNI_GRID["cusum@default"] = {"name": "cusum"}

MULTI_GRID: dict[str, dict] = {}
for stat in ("spe", "both"):
    for k in (0.9, 0.99):
        MULTI_GRID[f"pca@statistic={stat},n_components={k}"] = {
            "name": "pca", "params": {"statistic": stat, "n_components": k}}
for robust in (True, False):
    MULTI_GRID[f"mahalanobis@robust={robust}"] = {"name": "mahalanobis", "params": {"robust": robust}}
for lags in (0, 2):
    MULTI_GRID[f"isolation_forest@lags={lags}"] = {"name": "isolation_forest", "params": {"lags": lags}}
for align in ("end", "center"):
    MULTI_GRID[f"sub_pca_max@align={align}"] = {"name": "sub_pca", "params": {"align": align}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", default="benchmarks/tsbad_tuning")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    df = run(["tsbad_u_tuning", "tsbad_m_tuning"], out_dir=a.out, limit=a.limit, jobs=a.jobs, verbose=False,
             suites=(UNI_GRID, MULTI_GRID))
    ok = df[df["error"].isna()] if "error" in df else df
    ok = ok[ok["detector"] != "random"]
    agg = ok.groupby(["dataset", "detector"])["vus_pr"].agg(["mean", "count"]).reset_index()
    agg["family"] = agg["detector"].str.split("@").str[0]
    chosen = {}
    for (ds, fam), g in agg.groupby(["dataset", "family"]):
        full = g[g["count"] == g["count"].max()]  # only configs scored on every series of the family
        best = full.sort_values("mean", ascending=False).iloc[0]
        spec = (UNI_GRID | MULTI_GRID)[best["detector"]]
        chosen[f"{ds}/{fam}"] = {"config": best["detector"], "spec": spec, "tuning_vus_pr": round(best["mean"], 4)}
    Path(a.out, "chosen.json").write_text(json.dumps(chosen, indent=1) + "\n")
    agg.sort_values(["dataset", "family", "mean"], ascending=[True, True, False]).round(4).to_csv(
        Path(a.out, "grid.csv"), index=False)
    print(json.dumps(chosen, indent=1))


if __name__ == "__main__":
    main()
