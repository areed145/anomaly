"""Batch processes: a jacketed batch reactor, 60 batches, two grades.

Shows: splitting the record into batches and phases from the batch id and phase tags, aligning every batch onto
the same recipe clock, a golden-batch envelope per grade, scoring each new batch against it, batch-to-batch drift
in phase durations and valve positions (slow jacket fouling that no single batch shows), a batch-level
multivariate check, and the link to end-of-batch quality.
"""

import pandas as pd
from _util import header, score

from sigint.scenarios import batch_reactor
from sigint_domains.batch import (
    align,
    batch_features,
    batch_mspc,
    batches_from_tag,
    feature_drift,
    golden_envelope,
    score_batches,
)

scn = batch_reactor()
print(scn.summary())
d, m = scn.data, scn.meta
TAGS = ["R.temp", "R.pressure", "R.level", "J.temp", "J.valve", "A.power"]
grade_b = lambda b: int(b[1:]) >= m["grade_b_from"]  # noqa: E731

header("1. Batches and phases from the batch id and phase tags")
b = batches_from_tag(d["B.batch_id"], phase=d["B.phase"])
dur = b.pivot(index="batch", columns="phase", values="duration_h").rename(columns=m["phases"])
print(f"{dur.shape[0]} batches; median phase length (h) by grade:")
print(dur.groupby(dur.index.map(lambda x: "B" if grade_b(x) else "A")).median().round(2).to_string())

header("2. Align on the recipe clock and build a golden envelope per grade")
al = align(d[TAGS], b, n_points={1: 30, 2: 40, 3: 60, 4: 40, 5: 20})
floor = {"R.temp": 1.5, "R.pressure": 0.15, "R.level": 1.5, "J.temp": 3.0, "J.valve": 3.0, "A.power": 1.0,
         "elapsed_h": 0.03}
env = {"A": golden_envelope(al, good=m["reference_a"], k=4, min_sd=floor),
       "B": golden_envelope(al, good=m["reference_b"], k=4, min_sd=floor)}
print(f"grade A reference: {m['reference_a'][0]}..{m['reference_a'][-1]}; grade B reference: "
      f"{m['reference_b'][0]}..{m['reference_b'][-1]} (a new grade needs its own reference)")

header("3. Score every batch outside the reference against its grade's envelope")
ids = list(dict.fromkeys(b["batch"]))
new = [x for x in ids if x not in m["reference_a"] + m["reference_b"]]
parts = []
for g in ["A", "B"]:
    sel = [x for x in new if grade_b(x) == (g == "B")]
    parts.append(score_batches(al[al.index.get_level_values("batch").isin(sel)], env[g], k=4, min_points=4))
sc = pd.concat(parts).sort_index()
flag = sc[sc["flagged"]]
print(f"{len(flag)} of {len(sc)} new batches leave the envelope:")
for bid, r in flag.iterrows():
    ph = m["phases"].get(r["worst_phase"], r["worst_phase"])
    print(f"  {bid}: worst {r['worst_tag']} in {ph} (|z| {r['max_abs_z']:.0f}); tags out: {', '.join(r['tags_out'])}")

header("4. Batch-to-batch drift (grade B batches against the grade B reference)")
f = batch_features(d[TAGS], b, stats=("mean", "max"))
fb = f[[grade_b(x) for x in f.index]]
drift = feature_drift(fb, m["reference_b"], k=0.5, h=8, z_min=3)
drift["phase"] = drift["feature"].str.split(":").str[0].astype(int).map(m["phases"])
print(drift.sort_values("first_batch").head(10).round({"z_last": 0, "change": 2}).to_string(index=False))

header("5. Batch-level multivariate check (grade A: PCA on per-batch durations and means, 15 reference batches)")
fa = f[[not grade_b(x) for x in f.index]]
fa = fa[[c for c in fa.columns if c.endswith((":duration_h", ":mean"))]]
msa = batch_mspc(fa, m["reference_a"])
print(msa.loc[[x for x in msa.index if x not in m["reference_a"]]].round(1).to_string())
print("grade B has only 6 reference batches: too few for a batch-level PCA yet; it relies on 3 and 4.")

header("6. End-of-batch quality")
q = m["quality"]
lo, hi = m["quality_spec"]
print(f"viscosity spec {lo}-{hi} cP; off-spec: " + ", ".join(f"{k} ({v:.0f})" for k, v in q.items()
                                                            if not lo <= v <= hi))
react = dur["react"]
print(f"react phase length vs viscosity, correlation {react.corr(q):+.2f}: the long reaction is the bad batch")

header("Scorecard")
span = b.groupby("batch").agg(start=("start", "min"), end=("end", "max"))
rows = [span.loc[x] for x in flag.index]
for r in drift.itertuples():  # a drift alert stands from its first batch to the end
    rows.append(pd.Series({"start": span.loc[r.first_batch, "start"], "end": span["end"].max()}))
rows += [span.loc[x] for x in msa.index[msa["flagged"]]]
events = pd.DataFrame(rows).reset_index(drop=True)
score(scn, events, after=span.loc[m["reference_a"][-1], "end"], tolerance="0s")
