"""Root-cause ranking: how often is the tag where a fault entered ranked first?

    python benchmarks/rca.py --seeds 20

Compares four rankings of the tags around each fault, scored with PR@k (share of faults whose
cause is in the top k), as in PyRCA's evaluation:

* ``first_mover``  - the order ``diagnose`` reports first movers in (earliest |z| > 3, then size)
* ``largest``      - largest raw deviation from the pre-event baseline
* ``cause``        - :class:`sigint.diagnose.CauseModel` with a graph learned from normal data
* ``cause_true``   - the same model on the true graph (synthetic only): the ceiling for a better graph

Two sources of faults:

* ``synthetic`` - :func:`sigint.synthetic.make_causal_process`: random process networks with dead
  times and lags, faults injected at a known tag (shift, drift, broken link, noise). The first 40 %
  of each record trains the model.
* ``scenarios`` - the faults in the built-in scenarios whose truth names a measured ``cause``. Each
  is ranked by :func:`sigint.diagnose.rank_causes`, fitted on the 3 days before the event.

Writes a markdown summary to stdout. Results are in ``benchmarks/RCA.md``.
"""

from __future__ import annotations

import argparse
import time
import warnings

import pandas as pd

from sigint.diagnose import CauseModel, rank_accuracy, rank_causes, tag_deviations
from sigint.scenarios import SCENARIOS
from sigint.synthetic import make_causal_process

warnings.simplefilter("ignore")
METHODS = ["first_mover", "largest", "cause", "cause_true"]


def _baselines(df: pd.DataFrame, start, end) -> tuple[list[str], list[str]]:
    dev = tag_deviations(df, start, end)
    return list(dev["tag"]), list(dev.sort_values("abs_z", ascending=False)["tag"])


def synthetic(seeds: range) -> tuple[dict, pd.DataFrame]:
    res = {m: ([], []) for m in METHODS}
    rows = []
    for seed in seeds:
        cp = make_causal_process(seed=seed)
        train = cp.data.loc[: cp.train_end]
        learned = CauseModel.learn(train, max_lag="40min")
        true = CauseModel(cp.graph.assign(lag=cp.graph["deadtime"]), freq=cp.meta["freq"]).fit(train)
        for _, f in cp.faults.iterrows():
            fm, lg = _baselines(cp.data, f.start, f.end)
            ranks = dict(zip(METHODS, [fm, lg, list(learned.rank(cp.data, f.start, f.end)["tag"]),
                                       list(true.rank(cp.data, f.start, f.end)["tag"])], strict=True))
            for m, r in ranks.items():
                res[m][0].append(r)
                res[m][1].append(f.cause)
            rows.append({"type": f.type, **{m: r[:1] == [f.cause] for m, r in ranks.items()}})
    return res, pd.DataFrame(rows).groupby("type")[METHODS].mean()


def scenarios() -> tuple[dict, pd.DataFrame]:
    res = {m: ([], []) for m in METHODS[:3]}
    rows = []
    for name, make in SCENARIOS.items():
        sc = make()
        truth = sc.truth.dropna(subset=["cause"]) if "cause" in sc.truth else sc.truth.iloc[:0]
        if truth.empty:
            continue
        df = sc.data.select_dtypes("number")
        for _, e in truth.iterrows():
            fm, lg = _baselines(df, e.start, e.end)
            rc = list(rank_causes(df, e.start, e.end, fit_window="3D")["tag"])
            row = {"scenario": name, "fault": e.id, "true_cause": e.cause}
            for m, r in zip(METHODS[:3], [fm, lg, rc], strict=True):
                res[m][0].append(r)
                res[m][1].append(e.cause)
                row[m] = r.index(e.cause) + 1 if e.cause in r else None
            rows.append(row)
    return res, pd.DataFrame(rows)


def _table(res: dict) -> str:
    out = pd.DataFrame({m: rank_accuracy(r, c, 3) for m, (r, c) in res.items()}).T
    out["n"] = out["n"].astype(int)
    return out.round(3).to_markdown()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seeds", type=int, default=20)
    a = ap.parse_args()
    t0 = time.time()
    syn, by_type = synthetic(range(a.seeds))
    print(f"## Synthetic process networks ({a.seeds} seeds, 8 faults each)\n")
    print(_table(syn), "\n")
    print("Top-1 by fault type:\n")
    print(by_type.round(2).to_markdown(), "\n")
    sc, detail = scenarios()
    print(f"## Scenario faults with a measured cause ({len(detail)})\n")
    print(_table(sc), "\n")
    print("Rank of the true cause (1 = first):\n")
    print(detail.to_markdown(index=False), "\n")
    print(f"_{time.time() - t0:.0f} s_")


if __name__ == "__main__":
    main()
