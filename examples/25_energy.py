"""Energy on the compressor station: excess energy vs a driver-based baseline, recycle waste, load sharing.

Shows: per-unit expected power from flow, pressure ratio and suction temperature (so "more power because more
gas / hotter" is not flagged), excess-energy events in kWh and dollars, the energy spent on recycle, and the
saving from sharing load by each unit's own power curve instead of equally.
"""

import pandas as pd
from _util import connect, header, score

from sigint.energy import UnitCurves, energy_baseline, load_sharing_savings, optimal_load_split, recycle_energy
from sigint.scenarios import compressor_station

scn = connect(compressor_station())
d, t_end, price = scn.data, scn.meta["train_end"], scn.meta["power_price"]
units = ["U1", "U2", "U3"]
ev = {}

header("1. Excess energy per unit vs a baseline of flow, pressure ratio and suction temperature")
ratio = (d["STN.discharge_p"] + 14.7) / (d["STN.suction_p"] + 14.7)
for u in units:
    drivers = pd.DataFrame({"net_flow": d[f"{u}.flow"] - d[f"{u}.recycle"], "ratio": ratio, "ts": d["STN.suction_t"]})
    r = energy_baseline(d[f"{u}.power"], drivers, train=(None, t_end), running=d[f"{u}.running"], price=price,
                        threshold_pct=4.0, min_duration="12h")
    e = r["events"]
    e = e[e["start"] >= t_end]
    print(f"{u}: baseline error {r['model_rmse_pct']:.1f}% (training); excess {e['excess_energy'].sum():,.0f} kWh "
          f"(${e['cost'].sum() if len(e) else 0:,.0f}) in {len(e)} event(s)")
    for _, x in e.iterrows():
        print(f"     {x['start']:%m-%d %H:%M} -> {x['end']:%m-%d %H:%M}  +{x['mean_excess_pct']:.0f}%  "
              f"{x['excess_energy']:,.0f} kWh")
    if len(e):
        ev[f"{u}.energy"] = e.assign(tag=f"{u}.power")

header("2. Power spent recirculating gas")
for u in units:
    rc = recycle_energy(d[f"{u}.recycle"], d[f"{u}.flow"], d[f"{u}.power"], price=price)
    print(f"{u}: {rc['recycle_energy'].sum():,.0f} kWh on recycle (${rc['cost'].sum():,.0f}); worst day "
          f"{rc['recycle_fraction'].resample('1D').mean().max():.0%} of unit flow")

header("3. Load sharing: each unit's power curve vs the equal split operators use")
net = pd.DataFrame({u: (d[f"{u}.flow"] - d[f"{u}.recycle"]).where(d[f"{u}.running"] > 0.5) for u in units})
pw = pd.DataFrame({u: d[f"{u}.power"].where(d[f"{u}.running"] > 0.5) for u in units})
curves = UnitCurves(net.loc[:t_end], pw.loc[:t_end])
print(curves.table().round(3).to_string())
sav = load_sharing_savings(curves, net.loc[t_end:"2026-06-08"], pw.loc[t_end:"2026-06-08"], freq="1h")
print(f"\nmodelled saving by re-sharing load (healthy period): {sav['saving_pct'].mean():.1f}% "
      f"({sav['saving'].mean():.0f} kW, ${sav['saving'].sum() * price * 24 * 365 / len(sav):,.0f}/yr)")
ex = optimal_load_split(curves, 150.0)
print("at 150 MMscfd: " + ", ".join(f"{u} {v:.1f}" for u, v in ex["loads"].items()) + f" -> {ex['power']:,.0f} kW "
      f"vs equal split {sum(curves.power(u, 50.0) for u in units):,.0f} kW")
# the truth: units' real efficiency curves (meta) say which should carry more
best = max(scn.meta["eta_curves"], key=lambda k_: scn.meta["eta_curves"][k_][1])
print(f"(truth: {best} has the best peak efficiency; optimiser loads it most: "
      f"{max(ex['loads'], key=ex['loads'].get) == best})")

header("Scorecard (energy waste and efficiency loss)")
merged = pd.concat([v.assign(monitor=k_) for k_, v in ev.items() if len(v)], ignore_index=True)
score(scn, merged, after=t_end, tolerance="6h", only=["u3_recycle_passing", "u2_degradation"])

