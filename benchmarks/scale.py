"""Scale check: discover() on many tags and a Fleet of many monitors.

    python benchmarks/scale.py --tags 200,1000 --monitors 2000 --jobs 4

Writes a small markdown table to stdout. Results from a 4-core container are in
``benchmarks/SCALE.md``.
"""

from __future__ import annotations

import argparse
import os
import tempfile
import time

import numpy as np
import pandas as pd

import sigint as sg


def plant(n_tags: int, rows: int, seed: int = 0) -> pd.DataFrame:
    """Units of 10 related tags: lagged, scaled copies of one AR(1) driver plus noise."""
    rng = np.random.default_rng(seed)
    cols = {}
    for u in range(max(1, n_tags // 10)):
        e = rng.normal(size=rows + 200)
        x = np.zeros(rows + 200)
        for t in range(1, rows + 200):
            x[t] = 0.98 * x[t - 1] + e[t]
        for j in range(10):
            lag = int(rng.integers(0, 60))
            cols[f"u{u}_t{j}"] = rng.uniform(0.5, 2) * x[200 - lag: 200 - lag + rows] + rng.normal(size=rows)
    return pd.DataFrame(cols, index=pd.date_range("2026-01-01", periods=rows, freq="1min"))


def series_for(i: int, n: int) -> pd.Series:
    rng = np.random.default_rng(i)
    idx = pd.date_range("2026-01-01", periods=n, freq="10min")
    return pd.Series(rng.normal(size=n).cumsum() * 0.05 + rng.normal(size=n), idx, name="v")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tags", default="200,1000")
    ap.add_argument("--rows", type=int, default=10_800, help="rows per tag for discover (default 7.5 days at 1 min)")
    ap.add_argument("--monitors", type=int, default=2000)
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    a = ap.parse_args()

    print("| test | size | seconds |\n|---|---|---|")
    for k in [int(x) for x in a.tags.split(",") if x]:
        X = plant(k, a.rows)
        t = time.perf_counter()
        sg.discover(X)
        print(f"| discover | {k} tags x {a.rows} rows | {time.perf_counter() - t:.1f} |", flush=True)

    n = 14 * 24 * 6  # two weeks at 10 minutes
    hist = {f"w{i}": series_for(i, n).iloc[:-36] for i in range(a.monitors)}
    new = {f"w{i}": series_for(i, n).iloc[-48:] for i in range(a.monitors)}
    with tempfile.TemporaryDirectory() as d:
        fleet = sg.Fleet(f"sqlite:///{d}/state.db", n_jobs=a.jobs)
        spec = {"detector": {"name": "robust_z", "params": {"window": "12h"}}}
        t = time.perf_counter()
        fit = fleet.fit(spec, hist)
        tf = time.perf_counter() - t
        t = time.perf_counter()
        out = fleet.process(new)
        tp = time.perf_counter() - t
        errs = len(fit.errors) + len(out.errors)
        print(f"| fleet fit ({a.jobs} workers) | {a.monitors} monitors x 2 weeks | {tf:.1f} |")
        print(f"| fleet process ({a.jobs} workers) | {a.monitors} monitors x 36 new points | {tp:.1f} |")
        if errs:
            print(f"\n{errs} monitors failed: {list({**fit.errors, **out.errors}.items())[:3]}")


if __name__ == "__main__":  # required: the fleet's worker processes re-import this module
    main()
