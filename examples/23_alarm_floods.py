"""Alarm floods: find them, find what started each one, and spot the recurring ones.

A month of alarm journal from a production facility: ~4,800 activations, a handful of chattering bad actors,
and seven floods from three causes - a compressor trip, a power dip that trips several pumps, and a stuck
separator level valve that has *no alarm of its own* (its first alarm is a consequence). One minute process
data is available for the separator and compressor.
"""

import pandas as pd
from _util import connect, header

from sigint.alarm_floods import consequential_alarms, find_floods, flood_roots, similar_floods
from sigint.alarms import alarm_kpis
from sigint.scenarios import alarm_journal

scn = connect(alarm_journal())
log = scn.meta["log"]
print(scn.summary())

header("1. Alarm-system KPIs (ISA-18.2)")
k = alarm_kpis(log)
print(f"{k['n_alarms']} alarms, {k['avg_per_10min']:.2f} per 10 min, peak {k['peak_per_10min']}, "
      f"{k['pct_10min_in_flood']:.1f}% of 10-min periods in flood (raw count, chatter included)")
print("top bad actors:", ", ".join(f"{b['tag']} ({b['count']})" for b in k["top_bad_actors"][:5]))
print("chattering:", ", ".join(c["tag"] for c in k["chattering"][:7]))

header("2. Floods (chatter removed: re-activations of a tag within 2 min are not counted)")
raw = find_floods(log)
fl = find_floods(log, chatter="2min")
print(f"{len(raw)} floods counting chatter, {len(fl)} without - the rest were bad actors flapping")
print(fl.to_string(index=False))

header("3. Root-cause candidates per flood (alarm evidence + process data)")
roots = flood_roots(log, fl, process=scn.data, first_n=5)
top_alarm = roots[roots["kind"] == "alarm"].sort_values("score", ascending=False).groupby("flood").head(1)
top_proc = roots[roots["kind"] == "process"].sort_values("score", ascending=False).groupby("flood")
for i, f in fl.iterrows():
    a = top_alarm[top_alarm["flood"] == i]
    line = f"flood {i} {f['start']:%m-%d %H:%M}: top alarm {a['candidate'].iloc[0] if len(a) else '-'}"
    if i in top_proc.groups:
        p = top_proc.get_group(i)
        line += "; process: " + "; ".join(f"{r.candidate} {r.evidence}" for r in p.itertuples())
    print(line)

header("4. Recurring floods (same alarm signature)")
sim = similar_floods(log, fl)
print(sim[["start", "first_alarm", "n_alarms", "family", "family_size"]].to_string(index=False))

header("5. Consequential alarm pairs (suppression / first-out candidates)")
print(consequential_alarms(log, min_support=3, min_confidence=0.8).head(12).to_string(index=False))

header("Scorecard")
hits = []
for _, t in scn.truth.iterrows():
    root = t["tags"][0]
    f = fl[(fl["start"] <= t["end"]) & (fl["end"] >= t["start"])]
    if f.empty:
        hits.append({"id": t["id"], "flood_found": False, "root_rank1": False, "root_top3": False})
        continue
    r = roots[roots["flood"] == f.index[0]]
    # process evidence first (it is upstream of every alarm), then alarm candidates by score
    r = pd.concat([r[r["kind"] == "process"], r[r["kind"] == "alarm"].sort_values("score", ascending=False)])
    unit = [c.split(".")[0] for c in r["candidate"]]  # same equipment = same answer (K-101.speed ~ K-101.TRIP)
    want = root.split(".")[0]
    hits.append({"id": t["id"], "flood_found": True, "root_rank1": bool(unit and unit[0] == want),
                 "root_top3": want in unit[:3], "top_candidate": r["candidate"].iloc[0] if len(r) else None})
h = pd.DataFrame(hits)
print(h.to_string(index=False))
print(f"-> floods found {h['flood_found'].mean():.0%}; root equipment ranked first {h['root_rank1'].mean():.0%}, "
      f"in top 3 {h['root_top3'].mean():.0%}")
