"""A pad of ESP wells at 15-min SCADA resolution, monitored from an AF-style hierarchy with the
``esp`` asset template - one mapping per element template, applied to every well.

Shows: hierarchy -> AssetMonitor per well, incremental daily runs with saved state (SQLite),
template fault signatures as root-cause hints, and motor-temperature time-to-trip.
"""

import tempfile

import pandas as pd
from _util import connect, header, merge_events, score

from sigint.scenarios import esp_wells
from sigint.state import SQLiteStore
from sigint.templates import AssetMonitor

scn = connect(esp_wells())
print(scn.summary())
d, t_end = scn.data, scn.meta["train_end"]
h = scn.hierarchy()
store = SQLiteStore(tempfile.mktemp(suffix=".db"))

header("1. Build one AssetMonitor per AF element from the hierarchy")
monitors = {}
for el, g in h.groupby("element"):
    tag_map = dict(zip(g["attribute"], g["tag"], strict=True))
    monitors[el] = AssetMonitor(el, "esp", {"frequency": tag_map["frequency"], "motor_amps": tag_map["motor_amps"],
                                            "intake_p": tag_map["intake_p"], "discharge_p": tag_map["discharge_p"],
                                            "motor_t": tag_map["motor_t"], "intake_t": tag_map["intake_t"],
                                            "vibration": tag_map["vibration"], "rate": tag_map["rate"],
                                            "tubing_p": tag_map["tubing_p"]},
                                setpoints={"motor_t": scn.meta["setpoints"]["motor_t"]}, store=store, horizon="7D",
                                events={"merge_gap": "3h", "min_duration": "45min"})
    monitors[el].fit(d.loc[:t_end])
print(f"{len(monitors)} wells, monitors per well: {list(monitors['ESP-01'].pipelines())}")

header("2. Daily incremental runs (state persisted in SQLite between runs)")
events, hints, first_status = {}, {}, {}
for day in pd.date_range(t_end, d.index[-1], freq="1D"):
    chunk = d.loc[day: day + pd.Timedelta("1D") - pd.Timedelta("1ns")]
    for el, am in monitors.items():
        rep = am.process(chunk)
        for f in rep["findings"]:
            events.setdefault(el, []).append({"start": pd.Timestamp(f["start"]), "end": pd.Timestamp(f["end"])})
            sig = [m["name"] for m in f.get("signature_matches", [])][:1]
            if sig and el not in hints:
                hints[el] = (f["start"][:16], f["monitor"], sig[0])
        if rep["status"] not in ("normal", "ok") and el not in first_status:
            first_status[el] = (day.date(), rep["status"])
for el, (t, mon, sig) in sorted(hints.items()):
    print(f"{el}: first hint {t} via {mon}: {sig}")

header("Scorecard")
score(scn, merge_events({k: pd.DataFrame(v) for k, v in events.items()}, tag_of=lambda k: k), after=t_end,
      tolerance="12h")

header("3. Motor temperature forecast (ESP-07 cooling loss)")
print(monitors["ESP-07"].process(d.iloc[-1:])["forecasts"])
