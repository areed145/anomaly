"""Daily well on hyperbolic decline: separate decline, workovers and data errors from real problems.

A raw rate threshold alarms forever on a declining well. Instead: model log(rate) with a
rolling decline trend, score residuals (spikes / allocation errors), run change-point
detection on the residual and on water cut / GOR / casing pressure (reservoir and lift events),
and let a workover re-baseline the model rather than alarm.
"""

import numpy as np
import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Pipeline
from sigint.changepoint import pelt
from sigint.scenarios import well_decline
from sigint.utils import to_events

scn = connect(well_decline())
print(scn.summary())
d = scn.data
on = d["hours_on"] >= 20  # only full days carry rate information

header("1. Decline-aware residual: log(oil per producing hour) minus a 90-day robust trend")
q = np.log((d["oil"] / d["hours_on"].clip(lower=1) * 24).where(on))
trend = q.rolling("90D", min_periods=20).median().shift(1)
resid = (q - trend).dropna()
spikes = Pipeline({"name": "robust_z", "params": {"window": "30D", "min_periods": 10}}, threshold=5.0).detect(resid)
ev_spike = spikes.events()
print(f"{len(ev_spike)} one-day outliers")

header("2. Change points: rate residual, water cut, GOR and casing pressure")
found = {}
for tag, s in {"oil_resid": resid, "water_cut": d["water_cut"].where(on), "gor": np.log(d["gor"].where(on)),
               "casing_p": d["casing_p"].where(on)}.items():
    # weekly medians (daily allocation noise is large), differenced: trends are normal, *changes in
    # trend* (onset of breakthrough, loading) show up as level shifts in the weekly change
    base = q if tag == "oil_resid" else s
    s = base.resample("7D").median().dropna().diff().dropna()
    cps = pelt(s.to_numpy(), model="mean", penalty=8 * np.log(len(s)), min_size=4)
    found[tag] = [s.index[i] for i in cps]
    print(f"{tag:<10} change points: {[str(t.date()) for t in found[tag]]}")
cp_events = pd.DataFrame([{"start": t - pd.Timedelta("10D"), "end": t + pd.Timedelta("10D"), "tag": k}
                          for k, ts in found.items() for t in ts])

header("3. Allocation consistency: oil moved but pressures and gas did not")
ratio = np.log(d["oil"] / d["gas"]).where(on).rolling(7, min_periods=4).median()
dev = ratio - ratio.shift(7).rolling("60D", min_periods=20).median()
scale = (dev.loc[: scn.meta["train_end"]] - dev.loc[: scn.meta["train_end"]].median()).abs().median() * 1.4826
z = dev / scale
alloc_ev = to_events(z.abs() > 5, z.abs(), merge_gap=3, min_duration=5)
print(f"{len(alloc_ev)} stretches where oil moved without gas/pressure: "
      f"{[(str(a.date()), str(b.date())) for a, b in zip(alloc_ev['start'], alloc_ev['end'], strict=True)]}")

header("Scorecard (after the 1-year training period)")
score(scn, merge_events({"spike": ev_spike, "changepoint": cp_events, "allocation": alloc_ev}),
      after=scn.meta["train_end"], tolerance="15D")
print("Note: the workover is detected as a change point too - a planned event; in production you'd attach the\n"
      "work-order calendar as maintenance windows so it re-baselines instead of alerting.")
