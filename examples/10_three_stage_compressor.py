"""Three-stage gas compressor (~50 tags): discovery -> monitors -> live incremental runs -> diagnosis.

Shows: automatic process identification (running condition, units, key variables),
discovery-suggested monitors, an asset template with physics features, stateful
6-hourly processing (no reprocessing of history), root-cause hints and a
time-to-trip forecast for a developing bearing problem.
"""

import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Monitor, SetpointForecaster
from sigint.discovery import discover
from sigint.scenarios import three_stage_compressor
from sigint.state import MemoryStore
from sigint.templates import AssetMonitor

scn = connect(three_stage_compressor())
print(scn.summary())
train = scn.data.loc[: scn.meta["train_end"]]
live = scn.data.loc[scn.meta["train_end"]:]

header("1. Process identification on the training week (no configuration)")
pm = discover(train)
print(pm.summary(8))
plan = pm.suggest_monitors(max_proxies=4)
print("suggested monitors:", list(plan["monitors"]))

header("2. Asset template: compressor roles -> physics monitors + fault signatures")
tag_map = {"speed": "engine_speed", "suction_p": "s2_suction_p", "discharge_p": "s2_discharge_p",
           "suction_t": "s2_suction_t", "discharge_t": "s2_discharge_t", "flow": "flow",
           "vibration": "frame_vib_1", "lube_oil_p": "lube_oil_p"}
store = MemoryStore()
asset = AssetMonitor("C-101 stage 2", "compressor", tag_map, setpoints={"discharge_t": {"high": 300}},
                     params={"min_speed": 500}, store=store, resample={"freq": "1min", "method": "time_weighted"})
asset.fit(train)

header("3. Discovery-suggested monitors, run every 6 h on new data only")
mons = {}
for name, cfg in plan["monitors"].items():
    if name.startswith(("pca_", "proxy_")) or name == "stuck_sensors":
        mons[name] = Monitor(f"C-101:{name}", cfg, store=store)
        mons[name].fit(train)
fc = SetpointForecaster(high=0.5, high_high=0.6, horizon="48h").fit(train["frame_vib_1"].resample("10min").mean().dropna())
events, reports, first_fc = {}, [], None
for start in pd.date_range(live.index[0], live.index[-1], freq="6h"):
    chunk = live.loc[start: start + pd.Timedelta("6h") - pd.Timedelta("1ns")]
    for name, m in mons.items():
        res = m.process(chunk)
        ev = res.events(merge_gap="30min", min_duration="5min")
        if len(ev):
            events.setdefault(name, []).append(ev)
    reports.append(asset.process(chunk))
    f = fc.forecast(chunk["frame_vib_1"].resample("10min").mean().dropna())
    if first_fc is None and f["status"] in ("developing", "watch"):
        first_fc = (start, f)
ev_all = merge_events({k: pd.concat(v) for k, v in events.items()})
tmpl_ev = merge_events({f"template:{n}": pd.DataFrame([{"start": pd.Timestamp(f["start"]), "end": pd.Timestamp(f["end"])}])
                        for i, r in enumerate(reports) for j, f in enumerate(r["findings"]) for n in [f"{i}.{j}"]})
print(f"{len(ev_all)} monitor events, {len(tmpl_ev)} template findings")
score(scn, pd.concat([ev_all, tmpl_ev]), after=scn.meta["train_end"])

header("4. Root-cause hints from the template (most severe findings)")
seen = set()
for r in reports:
    for f in r["findings"][:2]:
        sig = [m["name"] for m in f.get("signature_matches", [])][:1]
        key = (f["monitor"], tuple(sig))
        if key in seen:
            continue
        seen.add(key)
        movers = ", ".join(x["tag"] for x in f["first_movers"][:3])
        print(f"{f['start'][:16]} {f['monitor']:<22} first movers: {movers:<45} signature: {sig or '-'}")

header("5. Forecast: main-bearing vibration toward its 0.6 ips trip")
if first_fc:
    t, f = first_fc
    print(f"first warning at {t} (fault began {scn.truth.set_index('id').loc['main_bearing_wear', 'start']}):")
    print({k: f[k] for k in ("status", "level", "slope_per_hour", "setpoints") if k in f})
print("now:", {k: v for k, v in fc.forecast().items() if k in ("status", "level", "slope_per_hour")})
