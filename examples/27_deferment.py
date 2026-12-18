"""Automated deferment accounting on the gathering network: potential vs actual, attributed to causes.

Shows: per-well potential from each well's own unconstrained rate (tracks decline), deferment events with lost
volume, causes from tags (plant down, planned maintenance, well shut-in, hydrate, liquid loading - the last
two from the flow-assurance indices), planned vs unplanned, a Pareto, and the unexplained share.
"""

import pandas as pd
from _util import connect, header

from sigint.deferment import deferment_summary, potential_rate, well_deferment
from sigint.flow_assurance import hydrate_margin, liquid_loading
from sigint.scenarios import gathering_network

scn = connect(gathering_network())
d, wells = scn.data, scn.meta["wells"]
h = d.resample("1h").mean()
rates = h[[f"{w}.rate" for w in wells]].set_axis(wells, axis=1)
on = (rates > 0.05).astype(float)

header("1. Cause signals from tags")
plant_down = h["PLANT.running"] < 0.99
planned = pd.Series(False, index=h.index)
for _, t in scn.truth[scn.truth["id"].isin(scn.meta["planned"])].iterrows():  # from the maintenance plan / CMMS
    planned.loc[t["start"]: t["end"]] = True
causes_by_well = {}
for w in wells:
    mg = hydrate_margin(h[f"{w}.p_flowline"], h[f"{w}.t_flowline"])
    hyd = (mg < 0) & (rates[w] > 0.05)
    load = liquid_loading(rates[w], h[f"{w}.p_tubing"], 80.0, scn.meta["tubing_id_in"], smooth="12h")["ratio"] < 1
    choked = h[f"{w}.choke"] < 0.97 * h[f"{w}.choke"].rolling("3D").max()  # operator choked the well back
    causes_by_well[w] = {"plant down": plant_down, "planned maintenance": planned & (rates[w] < 0.05),
                         "hydrate": hyd.rolling("3h").max().astype(bool), "choked back": choked,
                         "liquid loading": load}
print("causes:", list(causes_by_well[wells[0]]) + ["<well> shut in"])

header("2. Deferment events per well (potential = rolling 90th percentile of the well's own rate, 3 days)")
rows = []
for w in wells:
    pot = potential_rate(rates[w], window="3D", q=0.9, on=on[w], freq="1h")  # trailing: what a live system knows
    ev = well_deferment(rates[[w]], on[[w]], potential=pot.to_frame(w), field_causes=causes_by_well[w],
                        freq="1h", min_loss=0.1, min_duration="2h", rate_per="1D")
    if len(ev):
        rows.append(ev)
events = pd.concat(rows, ignore_index=True)
events["planned"] = events["cause"].eq("planned maintenance")
print(events[["well", "start", "end", "lost_volume", "mean_loss_pct", "cause"]].round(2).to_string(index=False))

header("3. Pareto (MMscf lost)")
summ = deferment_summary(events)
print(summ["by_cause"].round(2).to_string())
print(f"\ntotal {summ['total_lost']:.1f} MMscf; planned {summ['planned_lost']:.1f}, unplanned "
      f"{summ['unplanned_lost']:.1f}; unexplained {summ['unexplained_pct']:.0f}%")

header("4. Check against the injected events")
truth_causes = {"plant_trip": "plant down", "g04_planned_shutin": "planned maintenance", "g07_hydrate": "hydrate",
                "g09_liquid_loading": "liquid loading"}
for tid, cause in truth_causes.items():
    t = scn.truth.set_index("id").loc[tid]
    hit = events[(events["start"] <= t["end"]) & (events["end"] >= t["start"]) & (events["cause"] == cause)]
    print(f"{tid:<20} -> {'attributed to ' + repr(cause) if len(hit) else 'NOT attributed'}"
          f" ({hit['lost_volume'].sum():.2f} MMscf, {hit['well'].nunique()} well(s))")
