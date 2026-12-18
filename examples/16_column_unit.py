"""Controlled column with coordinated operator setpoint changes, a sticky valve, an unannounced feed
change and a drifting flow meter.

Shows: automatic loop discovery and process models, control-loop performance (stiction / oscillation),
and how to *not* alarm on coordinated setpoint moves: model relationships with the setpoints as
inputs, so a planned rate change is "expected" and only unexplained behaviour scores.
"""

import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Pipeline
from sigint.discovery import discover
from sigint.loops import assess_loop
from sigint.scenarios import column_unit

scn = connect(column_unit())
print(scn.summary())
d, t_end = scn.data, scn.meta["train_end"]

header("1. Discovery: loops, units, key variables and process models (whole record)")
pm = discover(d)
print(pm.summary(6))
print(pm.models[["source", "target", "kind", "ok", "gain", "tau", "deadtime", "r2_sim", "method"]].round(3)
      .head(6).to_string(index=False))

header("2. Control-loop performance, day by day")
ev = {}
for day in pd.date_range(d.index[0], d.index[-1], freq="1D"):
    w = d.loc[day: day + pd.Timedelta("1D")]
    for name, lp in pm.loops.items():
        r = assess_loop(w[lp["pv"]], w[lp["sp"]], w[lp["op"]], w.get(lp.get("mode")), name=lp["pv"])
        if (r.get("stiction_likely") or r.get("osc_oscillating")) and r.get("diagnosis") != ["No significant issues."]:
            print(f"{day.date()} {name:<10} {r.get('diagnosis')}")
            if day >= t_end:
                ev.setdefault(f"loop:{name}", []).append({"start": day, "end": day + pd.Timedelta("1D"),
                                                          "tag": lp["pv"]})

header("3. Unexplained behaviour: models driven by the setpoints (coordinated SP moves are 'expected')")
sps = ["FC_feed.sp", "TC_tray.sp", "FC_reflux.sp", "PC_col.sp"]
for target in ["T_tray1", "T_tray2", "T_tray5", "TC_tray.op", "LC_drum.op", "dp_col"]:
    p = Pipeline({"name": "proxy", "params": {"target": target, "features": sps + ["FC_feed.pv", "FC_reflux.pv"],
                                              "model": "ridge", "lags": 0}},
                 resample={"freq": "5min", "method": "time_weighted"}, threshold=6.0)
    p.fit(d.loc[:t_end + pd.Timedelta("0.4D")])  # includes the first coordinated move
    r = p.detect(d.loc[t_end:])
    e = r.events(merge_gap="1h", min_duration="20min")
    if len(e):
        ev[f"proxy:{target}"] = e.assign(tag=target)
        print(f"{target:<11} {len(e)} event(s): " + ", ".join(f"{a:%m-%d %H:%M}" for a in e["start"].head(4)))

header("Scorecard")
score(scn, merge_events({k: pd.DataFrame(v) if isinstance(v, list) else v for k, v in ev.items()}), after=t_end,
      tolerance="2h")
