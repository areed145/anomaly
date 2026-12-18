"""Instrument air: two load/unload screw compressors, a receiver, a heatless dryer and the plant header.

Shows: what the load/unload state tells you without a flow meter (duty, starts per hour, air made), finding a
growing leak from the demand floor, catching lost compressor capacity from loaded amps and a meter mismatch,
the N+1 spare-capacity check projected forward, dryer switching stalls before the dew point moves, and a frozen
header transmitter. Ends with the trip that the N+1 check warned about.
"""

import pandas as pd
from _util import connect, header, score

from sigint import Pipeline
from sigint.air import baseline_demand, delivered_air, dryer_check, leak_cost, load_cycles, loaded_amps, spare_capacity
from sigint.equipment import remaining_life
from sigint.scenarios import instrument_air
from sigint.utils import to_events

scn = connect(instrument_air())
print(scn.summary())
d, t_end, m = scn.data, scn.meta["train_end"], scn.meta
cap = m["capacity"]
ev = {}

header("1. Load cycles per compressor (daily)")
cyc = {u: load_cycles(d[f"{u}.load"], freq="1D") for u in ["C1", "C2"]}
tab = pd.DataFrame({f"{u} {c}": cyc[u][c] for u in cyc for c in ["duty", "starts_per_h"]})
print(tab.round(2).to_string())

header("2. Air made vs the header meter (loaded state x rated capacity)")
made = delivered_air({u: d[f"{u}.load"] for u in ["C1", "C2"]}, cap).resample("1h").mean()
meter = d["HDR.flow"].resample("1h").mean() * 1.14  # meter is downstream of the dryer purge (~14 %)
gap = (made - meter)
base_gap = gap.loc[:t_end].median()
g = (gap - base_gap).rolling("12h").median()
e = to_events((g > 40).loc[t_end:], g.loc[t_end:], merge_gap="6h", min_duration="6h")
ev["capacity_gap"] = e.assign(tag="C1.load")
print(f"made minus metered, first days {base_gap:+.0f} scfm; last day {gap.iloc[-24:].median():+.0f} scfm")
print(e[["start", "end"]].to_string(index=False))

header("3. Loaded amps (C1): a screw's amps follow the air it moves")
la = loaded_amps(d["C1.load"], d["C1.amps"], freq="1h")
p = Pipeline({"name": "cusum", "params": {"k": 1.0, "h": 12}}).fit(la.loc[:t_end].dropna())
r = p.detect(la.loc[t_end:].dropna())
e = r.events(merge_gap="6h", min_duration="6h")
e = e[[float(la.loc[a:b].mean()) < la.loc[:t_end].mean() for a, b in zip(e.start, e.end, strict=True)]]
ev["c1_amps"] = e.assign(tag="C1.amps")
print(f"C1 loaded amps: first days {la.loc[:t_end].median():.1f} A, last day {la.iloc[-24:].median():.1f} A")
print(e[["start", "end"]].to_string(index=False))

header("4. Demand floor: leaks and continuous users")
demand = d["HDR.flow"]
a, b = m["shutdown"]
running = demand.mask((demand.index >= a) & (demand.index < b + pd.Timedelta("1h")))  # floor only while running
floor = baseline_demand(running.dropna(), window="1D", q=0.05)
f0 = floor.loc[:t_end].median()
up = (floor - f0 > 25) & ~((floor.index >= a) & (floor.index < b))  # no leak verdicts while the plant is down
e = to_events(up.loc[t_end:], floor.loc[t_end:], merge_gap="1h", min_duration="12h")
ev["leak"] = e.assign(tag="HDR.flow")
during = demand.loc[a + pd.Timedelta("1h"):b].median()
daily_floor = floor.resample("1D").last()
print("daily floor while the plant runs (5th percentile of hourly demand over the last 24 h):")
print(daily_floor.round(0).to_string())
before_trip = floor.loc[:"2026-03-14 23:00"].iloc[-1]
print(f"during the plant shutdown ({a:%m-%d %H:%M}) the header still drew {during:.0f} scfm: leaks + continuous users")
cost = leak_cost(before_trip - f0, m["kw_per_100cfm"], m["price_per_kwh"])
print(f"growth of {before_trip - f0:.0f} scfm (first days to 03-14) costs about {cost['kw']:.0f} kW, "
      f"{cost['mwh_per_year']:.0f} MWh/yr, ${cost['cost_per_year']:,.0f}/yr")
print(e[["start", "end"]].to_string(index=False))

header("5. N+1: could the plant ride through a trip of the largest unit?")
# capacity C1 can actually deliver: its rating scaled by loaded amps vs baseline (amps ~ capacity^0.6)
c1_eff = (cap["C1"] * (la / la.loc[:t_end].median()) ** (1 / 0.6)).clip(upper=cap["C1"]).ffill()
need = (demand * 1.14).resample("1h").quantile(0.95)
n1 = pd.DataFrame({"C1": c1_eff, "C2": cap["C2"]}).reindex(need.index).ffill()
margin = (n1.sum(axis=1) - n1.max(axis=1) - need).rename("margin")
nominal = spare_capacity(demand * 1.14, cap)["margin"]
daily = pd.DataFrame({"nominal margin": nominal.resample("1D").min(), "with C1 derate": margin.resample("1D").min()})
print(daily.round(0).to_string())
e = to_events((margin.rolling("6h").median() < 0).loc[t_end:], margin.loc[t_end:], merge_gap="6h",
              min_duration="6h")
ev["n_plus_1"] = e.assign(tag="C1.load")
for day in ["2026-03-06", "2026-03-07", "2026-03-08"]:
    rl = remaining_life(margin.rolling("12h").median().loc[:day], limit=0, window="4D", direction="down")
    print(f"on {day}: margin {rl.get('level', float('nan')):+.0f} scfm -> N+1 lost in "
          f"{rl.get('rul_days') or float('nan'):.1f} d [{rl['status']}]")

header("6. Dryer: tower switching and dew point")
dry = dryer_check(d["DRY.dew_point"], tower=d["DRY.tower"], limit=m["dew_limit"], switch_every=m["switch_every"])
print("tower stalls:", ", ".join(f"{s:%m-%d %H:%M}->{t:%m-%d %H:%M}" for s, t in
                                 zip(dry["stalls"].start, dry["stalls"].end)))
print("dew point above spec:", ", ".join(f"{s:%m-%d %H:%M}->{t:%m-%d %H:%M}" for s, t in
                                         zip(dry["excursions"].start, dry["excursions"].end)))
print(dry["summary"])
ev["dryer"] = pd.concat([dry["stalls"], dry["excursions"]]).assign(tag="DRY.tower")

header("7. Header pressure: low-air alarm and a frozen transmitter")
hp = d["HDR.p"]
low = to_events(hp < m["low_alarm"], hp, merge_gap="5min", min_duration="1min")
ev["low_air"] = low.assign(tag="HDR.p")
print("below 90 psig:", ", ".join(f"{s:%m-%d %H:%M}->{t:%H:%M} (min {hp.loc[s:t].min():.0f})"
                                   for s, t in zip(low.start, low.end)))
fl = Pipeline({"name": "flatline", "params": {"min_duration": "20min"}}).fit(hp.loc[:t_end].to_frame())
e = fl.detect(hp.loc[t_end:].to_frame()).events(merge_gap="10min", min_duration="20min")
ev["frozen"] = e.assign(tag="HDR.p")
print("frozen:", ", ".join(f"{s:%m-%d %H:%M}->{t:%H:%M}" for s, t in zip(e.start, e.end)))

header("Scorecard")
merged = pd.concat([v.assign(monitor=k) for k, v in ev.items() if len(v)], ignore_index=True)
score(scn, merged, after=t_end, tolerance="30min")
