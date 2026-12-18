"""Equipment health on a three-unit compressor station: efficiency, fouling, plugging and remaining life.

Shows: monitoring *derived* health indices instead of raw tags - polytropic efficiency per unit, inlet-filter
flow-normalised dP (K = dP / q^2), aftercooler effectiveness - and projecting each to its limit with
``remaining_life`` (time to change-out / wash / overhaul, with an uncertainty band).
"""

import pandas as pd
from _util import connect, header, score

from sigint import Pipeline
from sigint.equipment import compressor_performance, curve_deviation, heat_exchanger, remaining_life, resistance
from sigint.scenarios import compressor_station
from sigint.utils import to_events

scn = connect(compressor_station())
print(scn.summary())
d, t_end, m = scn.data, scn.meta["train_end"], scn.meta
ev = {}

header("1. Polytropic efficiency per unit (from P and T only; flow and power give overall efficiency)")
eff = {}
for u in ["U1", "U2", "U3"]:
    cp = compressor_performance(d["STN.suction_p"], d["STN.discharge_p"], d["STN.suction_t"], d[f"{u}.discharge_t"],
                                flow=d[f"{u}.flow"], power=d[f"{u}.power"], k=m["k"], mw=m["mw"], p_atm=14.7)
    e = cp["eta_poly"].where(d[f"{u}.running"] > 0.5).resample("1h").median()
    eff[u] = e
    # efficiency depends on load (distance from best-efficiency point): compare with a load-aware curve
    q = d[f"{u}.flow"].resample("1h").mean()
    dev = curve_deviation(q, e, train=(None, t_end), degree=2)["deviation"]
    lo, hi = q.loc[:t_end].quantile([0.01, 0.99])
    dev = dev.where(q.between(lo, hi)).dropna()  # don't judge outside the load range the curve was fitted on
    p = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 10}}).fit(dev.loc[:t_end])
    r = p.detect(-dev.loc[t_end:] + 2 * dev.loc[:t_end].mean())  # one-sided: losses only
    e_ev = r.events(merge_gap="12h", min_duration="24h")  # wear is slow: insist on persistence
    e_ev = e_ev[[float(dev.loc[a:b].mean()) < 0 for a, b in zip(e_ev.start, e_ev.end, strict=True)]]
    if len(e_ev):
        ev[f"{u}.eff"] = e_ev.assign(tag=f"{u}.discharge_t")
        print(f"{u}: efficiency below its load-adjusted curve from {e_ev['start'].iloc[0]:%m-%d %H:%M}")
    print(f"{u}: median eta_poly first week {e.loc[:t_end].median():.3f}, last 3 days {e.iloc[-72:].median():.3f}")

rul = remaining_life(eff["U2"].rolling("24h").median(), limit=m["eta_limit"], window="10D", direction="down")
print(f"\nU2 to eta {m['eta_limit']}: {rul['status']}, {rul.get('rul_days') or 0:.1f} days "
      f"(80% band {rul.get('rul_days_low') or 0:.1f}-{rul.get('rul_days_high') or 0:.1f}), rate "
      f"{rul.get('rate_per_day', 0):+.4f}/day")

header("2. Inlet filter: flow-normalised dP (raw dP rises with rate; K only with plugging)")
k = resistance(d["FLT.dp"], d["STN.flow"]).resample("1h").median()
base = k.loc[:t_end].median()
kz = k / base
e = to_events((kz > 1.4).loc[t_end:], kz.loc[t_end:], merge_gap="6h", min_duration="6h")
ev["filter"] = e.assign(tag="FLT.dp")
print(e[["start", "end"]].to_string(index=False))
design_q = d["STN.flow"].quantile(0.95)
for day in ["2026-06-12", "2026-06-15", "2026-06-17"]:
    dp_at_design = (k.loc[:day] * design_q ** 2).rolling("12h").median()
    r = remaining_life(dp_at_design, limit=m["filter_dp_limit"], window="5D", model="exp")
    print(f"{day}: dP at design flow {r.get('level', float('nan')):.1f} psi -> {m['filter_dp_limit']} psi in "
          f"{r.get('rul_days') or float('nan'):.1f} d (band {r.get('rul_days_low') or float('nan'):.1f}-"
          f"{r.get('rul_days_high') or float('nan'):.1f})  [{r['status']}]")

header("3. Aftercooler: effectiveness (fouling) - independent of ambient temperature swings")
hx = heat_exchanger(d["AC.t_in"], d["AC.t_out"], d["AMB.t"], d["AMB.t"])
eff_hx = hx["effectiveness"].resample("1h").median()
# effectiveness also depends on gas rate (NTU): take the rate effect out with a curve fitted in the first week
dev = curve_deviation(d["STN.flow"].resample("1h").mean(), eff_hx, train=(None, t_end), degree=1)["deviation"]
p = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 10}}).fit(dev.loc[:t_end].dropna())
r = p.detect(-dev.loc[t_end:].dropna())
e = r.events(merge_gap="6h", min_duration="12h")
ev["aftercooler"] = e.assign(tag="AC.t_out")
print(f"approach (t_out - ambient) first week {hx['approach'].loc[:t_end].median():.1f} F, last 3 days "
      f"{hx['approach'].iloc[-864:].median():.1f} F; effectiveness {eff_hx.loc[:t_end].median():.3f} -> "
      f"{eff_hx.iloc[-72:].median():.3f}")
print(e[["start", "end"]].to_string(index=False))

header("4. Unit trips from running status")
for u in ["U1", "U2", "U3"]:
    t = to_events(d[f"{u}.running"].loc[t_end:] < 0.5, min_duration="10min")
    if len(t):
        ev[f"{u}.trip"] = t.assign(tag=f"{u}.running")
        print(f"{u} down: " + ", ".join(f"{a:%m-%d %H:%M}->{b:%H:%M}" for a, b in zip(t.start, t.end)))

header("Scorecard (equipment-health faults)")
merged = pd.concat([v.assign(monitor=k_) for k_, v in ev.items() if len(v)], ignore_index=True)
score(scn, merged, after=t_end, tolerance="30min",
      only=["u2_degradation", "filter_plugging", "filter_plugging_2", "aftercooler_fouling", "u1_trip",
            "filter_change"])
