"""Centrifugal pump: rotor/impeller wear, misalignment after maintenance, a bearing defect, and
process-caused cavitation - on 60 days of 1-minute data with normal VSD rate changes.

Shows: physics proxy models (pump curve: head and power from speed & flow) that ignore normal
speed moves, vibration-band monitors, a maintenance window, and time-to-alarm forecasts.
"""

from _util import connect, header, merge_events, score

from sigint import Pipeline, SetpointForecaster, resample
from sigint.scenarios import pump_train
from sigint.utils import to_events

scn = connect(pump_train())
print(scn.summary())
d = resample(scn.data, "5min", method="time_weighted")
t_end = scn.meta["train_end"]
train, live = d.loc[:t_end], d.loc[t_end:]
running = "speed > 1500"
maintenance = [{"start": "2026-05-01 00:00", "end": "2026-05-01 10:00", "note": "coupling job (work order)"}]
ev = {}

header("1. Pump-curve proxies: head and motor power expected from speed and flow")
for target, feats in {"head": ["speed", "flow"], "motor_kw": ["speed", "flow", "head"]}.items():
    p = Pipeline({"name": "proxy", "params": {"target": target, "features": feats, "model": "gbm"}}, operating=running,
                 threshold=6.0, suppress=maintenance)
    p.fit(train)
    r = p.detect(live)
    ev[f"proxy:{target}"] = r.events(merge_gap="6h", min_duration="2h")
    print(f"{target:<9} residual alarms from {ev[f'proxy:{target}']['start'].min()}")

header("2. Vibration bands vs their training baseline (speed-normalised)")
for band in ["vib_1x", "vib_2x", "vib_vane_pass", "vib_bearing_hf"]:
    x = (d[band] / (d["speed"] / 3550) ** 2).where(d["speed"] > 1500)
    p = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 25}}, suppress=maintenance)
    p.fit(x.loc[:t_end].dropna())
    r = p.detect(x.loc[t_end:].dropna())
    ev[f"band:{band}"] = r.events(merge_gap="6h", min_duration="30min")
    print(f"{band:<15} {len(ev[f'band:{band}'])} event(s), first {ev[f'band:{band}']['start'].min()}")

header("3. Cavitation: vane-pass energy up while suction head is low")
vp = (d["vib_vane_pass"] / (d["speed"] / 3550)).where(d["speed"] > 1500)
z = (vp - vp.loc[:t_end].median()) / (vp.loc[:t_end].std())
low_suction = d["suction_p"] < d["suction_p"].loc[:t_end].quantile(0.05)
ev["cavitation"] = to_events((z > 4) & low_suction, z, merge_gap="30min", min_duration="20min")
print(ev["cavitation"][["start", "end", "peak_score"]].round(1).to_string(index=False))

header("Scorecard")
score(scn, merge_events(ev), after=t_end, tolerance="2h")

header("4. Forecasts toward alarm limits (status as each fault develops)")
for tag, sp in scn.meta["setpoints"].items():
    for day in ["2026-05-10", "2026-05-20", "2026-05-30"]:
        fc = SetpointForecaster(**sp, horizon="14D").fit(train[tag].where(train["speed"] > 1500).dropna())
        f = fc.forecast(live.loc[:day, tag].where(live.loc[:day, "speed"] > 1500).dropna())
        name, nxt = next(iter(f.get("setpoints", {}).items()), ("-", {}))
        print(f"{tag:<15} {day}: {f['status']:<10} level={f['level']:.3f}  P(reach {name} in 14 d)="
              f"{nxt.get('p_within_horizon', 0):.2f}  ETA {str(nxt.get('eta'))[:16]}")
