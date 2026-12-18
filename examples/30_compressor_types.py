"""Compressor templates by type: reciprocating, oil-flooded screw and centrifugal, on one site.

Shows: binding each machine to its type's template (roles -> tags), fitting on a clean week, processing the rest
day by day as a scheduled job would, and reading the findings. Then the type-specific numbers that matter most:
rod load against its rating, the centrifugal's surge margin, and the screw's separator dP, each projected to its
limit with ``remaining_life``.
"""

import pandas as pd
from _util import connect, header, score

from sigint.equipment import remaining_life
from sigint.scenarios import compressor_fleet
from sigint.templates import AssetMonitor

scn = connect(compressor_fleet())
print(scn.summary())
d, t_end, m = scn.data, scn.meta["train_end"], scn.meta
EV = {"merge_gap": "2h", "min_duration": "1h"}

machines = {
    "R-101": ("reciprocating_compressor", {
        "speed": "R.speed", "suction_p": "R.suction_p", "discharge_p": "R.discharge_p", "suction_t": "R.suction_t",
        "discharge_t": "R.discharge_t", "valve_cap_t_discharge": "R.cyl2_dvc_t", "valve_cap_t_suction": "R.cyl2_svc_t",
        "rod_load": "R.rod_load", "packing_vent": "R.packing_vent", "frame_vib": "R.frame_vib"}, {}),
    "S-201": ("screw_compressor", {
        "load": "S.load", "motor_amps": "S.motor_amps", "suction_p": "S.suction_p", "discharge_p": "S.discharge_p",
        "discharge_t": "S.discharge_t", "oil_t": "S.oil_t", "oil_p": "S.oil_p", "separator_dp": "S.separator_dp",
        "oil_filter_dp": "S.oil_filter_dp", "ambient_t": "AMB.t"}, {}),
    "C-301": ("centrifugal_compressor", {
        "speed": "C.speed", "flow": "C.flow", "suction_p": "C.suction_p", "discharge_p": "C.discharge_p",
        "suction_t": "C.suction_t", "discharge_t": "C.discharge_t", "recycle": "C.recycle",
        "vib_radial": "C.vib_radial", "seal_vent": "C.seal_vent"}, m["surge"]),
}
prefix = {"R-101": "R", "S-201": "S", "C-301": "C"}

header("1. Bind each machine to its template and fit on the first 4.5 days")
assets = {}
for name, (tpl, tag_map, params) in machines.items():
    a = AssetMonitor(name, tpl, tag_map, params=params, resample={"freq": "15min"}, events=EV)
    a.fit(d.loc[:t_end])
    assets[name] = a
    print(f"{name}: {tpl:24s} monitors: {', '.join(a.pipelines())}")

header("2. Process the rest a day at a time (state carries over between runs)")
rows, found = [], []
for day in pd.date_range(t_end.normalize() + pd.Timedelta("1D"), d.index[-1], freq="1D"):
    chunk = d.loc[day - pd.Timedelta("30min"): day + pd.Timedelta("1D")]
    for name, a in assets.items():
        rep = a.process(chunk)
        for mon, info in rep["monitors"].items():
            if info.get("n_events"):
                rows.append({"asset": name, "day": day, "monitor": mon, "events": info["n_events"]})
        for f in rep["findings"]:
            found.append({"asset": name, "start": pd.Timestamp(f["start"]), "end": pd.Timestamp(f["end"]),
                          "monitor": f.get("monitor"),
                          "hint": (f.get("signature_matches") or [{}])[0].get("name", "")})
fd = pd.DataFrame(found)
print(pd.DataFrame(rows).groupby(["asset", "monitor"])["events"].sum().to_string())

header("3. What the templates said, first hint per monitor and machine")
if len(fd):
    first = fd.sort_values("start").groupby(["asset", "monitor"]).first().reset_index()
    for r in first.itertuples():
        print(f"{r.asset} {r.monitor:22s} from {r.start:%m-%d %H:%M}: {r.hint or '(no signature matched)'}")

header("4. Type-specific limits, projected")
rl = d["R.rod_load"].resample("1h").median()
for day in ["2026-04-22", "2026-04-24", "2026-04-26"]:
    r = remaining_life(rl.loc[:day], limit=m["rod_load_limit"], window="5D")
    print(f"R-101 rod load on {day}: {r.get('level', float('nan')):.1f} % -> 100 % in "
          f"{r.get('rul_days') or float('nan'):.1f} d (band {r.get('rul_days_low') or float('nan'):.1f}-"
          f"{r.get('rul_days_high') or float('nan'):.1f}) [{r['status']}]")
a = assets["C-301"]
margin = a.frame(d)["surge_margin"]
print(f"\nC-301 surge margin: first week median {margin.loc[:t_end].median():.0%}, "
      f"lowest daily median {margin.resample('1D').median().min():.0%} (anti-surge control line 10 %)")
for day in ["2026-04-14", "2026-04-15"]:
    r = remaining_life(margin.resample("1h").median().loc[:day], limit=0.10, window="2D", direction="down")
    print(f"  on {day}: margin {r.get('level', float('nan')):.0%} -> control line in "
          f"{r.get('rul_days') or float('nan'):.1f} d [{r['status']}]")
rec = d["C.recycle"].resample("1h").mean()
print(f"  recycle open > 10 % for {(rec > 10).sum()} h; worst day mean {rec.resample('1D').mean().max():.0f} %")
sep = d["S.separator_dp"].resample("1h").median()
for day in ["2026-04-18", "2026-04-22"]:
    r = remaining_life(sep.loc[:day], limit=m["separator_dp_limit"], window="5D", model="exp")
    print(f"S-201 separator dP on {day}: {r.get('level', float('nan')):.1f} psi -> 15 psi in "
          f"{r.get('rul_days') or float('nan'):.1f} d (band {r.get('rul_days_low') or float('nan'):.1f}-"
          f"{r.get('rul_days_high') or float('nan'):.1f}) [{r['status']}]")

header("Scorecard")
ev = fd.assign(tag=fd["asset"].map(prefix)) if len(fd) else pd.DataFrame(columns=["start", "end", "tag"])
score(scn, ev, after=t_end, tolerance="2h")
