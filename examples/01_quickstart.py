"""Quick start: zero-config discovery, a stateful monitor run incrementally, and alerts.

Uses the simulated three-stage compressor (49 tags, 30-second data, ground truth included).
"""

import pandas as pd
from _util import connect, header

import sigint as sg
from sigint.scenarios import three_stage_compressor

scn = connect(three_stage_compressor())
d, t_end = scn.data, scn.meta["train_end"]

header("1. What is this data? (no configuration)")
pm = sg.discover(d.loc[:t_end])
print(pm.summary(5))

header("2. One detector on one tag")
r = sg.RollingRobustZ(window="2h").detect(d["s2_discharge_t"])
print(r.events(merge_gap="10min", min_duration="5min").head())

header("3. A stateful multivariate monitor, fed every 6 hours (state survives restarts via SQLite)")
store = sg.SQLiteStore("/tmp/quickstart_state.db")
cols = [c for c in d.columns if c.startswith(("s2_", "cooler2", "engine_speed", "engine_load"))]  # include the running-rule tag
mon = sg.Monitor("COMP-1:stage2", {"detector": {"name": "pca", "params": {}}, "threshold": 8.0,
                                   "operating": pm.running.get("rule") if pm.running else None},
                 store=store, reset=True, alerts={"clear_after": "30min"})
mon.fit(d.loc[:t_end, cols])
for start in pd.date_range(t_end, d.index[-1], freq="6h"):
    batch = d.loc[start: start + pd.Timedelta("6h") - pd.Timedelta("1s"), cols]
    res = sg.Monitor("COMP-1:stage2", store=store).process(batch)  # reloads state each run
    ev = res.events(merge_gap="15min", min_duration="10min")
    if len(ev):
        print(f"{start:%m-%d %H:%M} run: {len(ev)} event(s), first at {ev['start'].iloc[0]:%m-%d %H:%M}")

header("4. Ground truth for comparison")
print(scn.summary())
