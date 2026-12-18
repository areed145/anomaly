"""Leak detection on the gathering network: volume balance, pressure-model residuals and hydraulic location.

The network has a meter at every wellhead and at the plant inlet, and pressure at both manifolds, the
junction and the plant - typical: no meters inside the trunk lines. Shows how far that gets you:

1. field volume balance (wells in, plant out) with CUSUM and a meter-tolerance floor,
2. whether the interior pressures agree (leak) or not (meter error),
3. where on the M1 -> J trunk the leak is, from inlet/outlet pressure and flow.
"""

import pandas as pd
from _util import connect, header, score

from sigint.leaks import classify_imbalance, locate_leak, network_balance, pressure_residuals
from sigint.scenarios import gathering_network

scn = connect(gathering_network())
d, t_end, wells = scn.data, scn.meta["train_end"], scn.meta["wells"]
m1, m2 = scn.meta["manifolds"]["M1"], scn.meta["manifolds"]["M2"]
print(scn.summary())
up = d["PLANT.running"].rolling("6h").min() > 0.5  # skip the plant trip and its recovery (transient line pack)
dd = d.where(up)

header("1. Volume balance: sum of wellhead meters vs plant inlet meter")
nodes = {"field": {"in": [f"{w}.rate" for w in wells], "out": ["PLANT.gas"]}}
bal = network_balance(dd, nodes, freq="1h", smooth="6h", train=(None, t_end), meter_uncertainty=0.005)
print(bal["summary"].round(3).to_string(index=False))
print(bal["events"][["start", "end", "loss", "loss_pct"]].round(2).to_string(index=False))

header("2. Leak or meter? Interior pressures vs a hydraulic model of the boundaries")
flows = dd[[f"{w}.rate" for w in wells]].copy()
dd = dd.assign(Q1=flows[[f"{w}.rate" for w in m1]].sum(axis=1), Q2=flows[[f"{w}.rate" for w in m2]].sum(axis=1))
res = pressure_residuals(dd, interior=["M1.p", "J.p"], boundary=["PLANT.p", "Q1", "Q2"], train=(None, t_end))
print((res.loc[t_end:].resample("2D").median()).round(1).to_string())
cls = classify_imbalance(bal["events"], res)
print(cls[["start", "end", "loss", "verdict", "evidence"]].to_string(index=False))

header("3. Where on the M1 -> J trunk (8 miles)? Steady-state friction profile")
q_in = dd["Q1"]
q_out = dd["PLANT.gas"] - dd["Q2"]  # flow arriving at J from M1, if the M2 line is tight
pin, pout = dd["M1.p"] + 14.7, dd["J.p"] + 14.7
cal = {"p_in": pin.loc[:t_end], "p_out": pout.loc[:t_end], "q": q_in.loc[:t_end]}
for _, e in cls[cls["verdict"] == "leak"].iterrows():
    w = slice(e["start"] + pd.Timedelta("12h"), e["end"])
    loc = locate_leak(pin.loc[w], pout.loc[w], q_in.loc[w], q_out.loc[w], scn.meta["trunk_length_mi"],
                      calibration=cal)
    print(f"leak from {e['start']:%m-%d %H:%M}: ~{loc['leak_rate']:.2f} MMscfd at {loc['x']:.1f} mi from M1 "
          f"(truth {scn.meta['leak_at_mi']} mi)")

header("Scorecard (leak)")
ev = cls.assign(tag="PLANT.gas") if len(cls) else pd.DataFrame(columns=["start", "end", "tag"])
score(scn, ev, after=t_end, tolerance="6h", only=["trunk_leak"])
