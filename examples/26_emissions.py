"""Emissions and flaring: non-routine flaring with likely triggers, unlit flare, tank venting, methane and CO2e.

Uses the compressor station (blowdown at a unit trip, a pilot outage, a vapour-recovery outage) and the
three-CPF facility (a passing relief valve). Methane numbers are engineering estimates with the stated
assumptions (combustion efficiency, methane fraction, GWP) - not a regulatory inventory.
"""

import pandas as pd
from _util import connect, header, score

from sigint.emissions import emission_intensity, flare_events, methane_estimate, tank_venting, unlit_flare
from sigint.scenarios import compressor_station, multi_facility
from sigint.utils import to_events

scn = connect(compressor_station())
d, t_end = scn.data, scn.meta["train_end"]
ev = {}

header("1. Station flare: routine vs non-routine, with the likely trigger")
ctx = d[["U1.running", "U2.running", "U3.running", "STN.suction_p", "STN.discharge_p", "TANK.p"]]
fe = flare_events(d["FLR.flow"], train=(None, t_end), factor=2.0, min_excess=20, context=ctx)
print(f"routine level {fe['routine']:.0f} Mscf/d; total {fe['total_volume']:,.0f} Mscf, non-routine "
      f"{fe['nonroutine_volume']:,.0f} Mscf")
print(fe["events"][["start", "end", "volume", "peak_rate", "likely_trigger"]].round(1).to_string(index=False))
ev["flare"] = fe["events"].assign(tag="FLR.flow")

header("2. Unlit flare (gas to flare with the pilot out = venting) and tank venting")
ul = unlit_flare(d["FLR.flow"], d["FLR.pilot_t"])
print("unlit:", ", ".join(f"{a:%m-%d %H:%M}->{b:%H:%M}" for a, b in zip(ul.start, ul.end)) or "none")
ev["unlit"] = ul.assign(tag="FLR.pilot_t")
tv = tank_venting(d["TANK.p"], scn.meta["hatch_set"])
print("tank at hatch set:", ", ".join(f"{a:%m-%d %H:%M}->{b:%H:%M}" for a, b in zip(tv.start, tv.end)) or "none")
ev["tank"] = tv.assign(tag="TANK.p")
vru = to_events(d["TANK.vru_running"] < 0.5, min_duration="15min")  # the cause, visible before the tank fills
print("VRU down:", ", ".join(f"{a:%m-%d %H:%M}->{b:%H:%M}" for a, b in zip(vru.start, vru.end)) or "none")
ev["vru"] = vru.assign(tag="TANK.vru_running")

header("3. Methane and CO2e (CE 98 %, 80 % CH4, GWP 28); unlit periods counted as vented")
unlit_mask = pd.Series(False, index=d.index)
for a, b in zip(ul.start, ul.end, strict=True):
    unlit_mask.loc[a:b] = True
# tank vapours while the VRU is down: ~60 Mscf/d (assumed from tank throughput; no meter)
vent = pd.Series(60.0, index=d.index).where(d["TANK.vru_running"] < 0.5, 0.0)
me = methane_estimate(flared=d["FLR.flow"], vented=vent, unlit=unlit_mask)
print(me.round(1).loc[lambda x: x["ch4_kg"] > me["ch4_kg"].median() * 3].to_string())
print(f"month: CH4 {me['ch4_kg'].sum() / 1000:.1f} t, CO2e {me['co2e_t'].sum():,.0f} t; the 6-h unlit flare alone "
      f"emitted {me.loc['2026-06-23', 'ch4_kg']:.0f} kg CH4 vs {me['ch4_kg'].median():.0f} kg on a normal day")
thru = d["STN.flow"]  # MMscfd
inten = emission_intensity(me["co2e_t"], thru.resample("1D").mean(), freq="7D")
print("weekly intensity (t CO2e per MMscf compressed):", inten.round(3).to_dict())

header("Scorecard (station emissions events)")
merged = pd.concat([v.assign(monitor=k_) for k_, v in ev.items() if len(v)], ignore_index=True)
score(scn, merged, after=t_end, tolerance="1h", only=["u1_trip", "unlit_flare", "vru_down_tank_venting"])

header("4. Three CPFs: a passing relief valve shows up as non-routine flaring at CPF-A only")
mf = connect(multi_facility())
for f in mf.meta["facilities"]:
    r = flare_events(mf.data[f"{f}.flare"], train=(None, mf.meta["train_end"]), factor=1.5, min_duration="2h",
                     merge_gap="2h")
    e = r["events"]
    e = e[e["start"] >= mf.meta["train_end"]]
    print(f"CPF-{f}: {len(e)} non-routine event(s)" + (": " + ", ".join(
        f"{a:%m-%d %H:%M}->{b:%m-%d %H:%M} ({v:,.0f})" for a, b, v in zip(e.start, e.end, e.excess_volume))
        if len(e) else ""))
