"""Gas transmission line: two receipts, three deliveries, a compressor station, line pack and four pressures.

Shows: a line-pack-corrected volume balance (receipts - deliveries - d(line pack)/dt), telling a leak from
a meter drift with the pressure profile, nomination tracking for offtake constraints, station trips from
unit counts, and forecasting when delivery pressure will reach its contractual minimum.
"""

import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Pipeline, SetpointForecaster, resample
from sigint.scenarios import pipeline_linepack
from sigint.utils import to_events

scn = connect(pipeline_linepack())
print(scn.summary())
d, t_end = scn.data, scn.meta["train_end"]
h = resample(d, "1h", method="mean")
live = h.loc[t_end:]
ev = {}


def z_vs_train(s: pd.Series) -> pd.Series:
    base = s.loc[:t_end]
    mad = (base - base.median()).abs().median() * 1.4826 or base.std() or 1.0
    return (s - base.median()) / mad


header("1. Line-pack-corrected balance: receipts - deliveries - d(line pack)/dt  (MMscfd)")
rec = h["R1.flow"] + h["R2.flow"]
dlv = h["D1.flow"] + h["D2.flow"] + h["D3.flow"]
dpack = h["LP.linepack"].diff() * 24  # MMscf per hour -> MMscfd
imb = (rec - dlv - dpack).rolling("12h").mean()
naive = (rec - dlv).rolling("12h").mean()
zi = z_vs_train(imb)
print(f"spread of the 12-h balance in training: corrected {imb.loc[:t_end].std():.2f}, "
      f"uncorrected {naive.loc[:t_end].std():.2f} MMscfd (line pack explains the swings)")
lost = to_events((zi > 5).loc[t_end:], zi.loc[t_end:], merge_gap="6h", min_duration="6h")
print(lost[["start", "end"]].to_string(index=False) if len(lost) else "balance OK")

header("2. Leak or meter? Look for a pressure-profile break between the valves")
# A leak between MLV1 and MLV2 steepens the gradient upstream of it and flattens it downstream;
# a meter drift moves the balance but leaves the hydraulics alone. Model P.mlv2 from the other pressures/flows.
feats = ["P.inlet", "P.mlv1", "P.outlet", "R1.flow", "R2.flow", "D1.flow", "D2.flow", "D3.flow"]
p = Pipeline({"name": "proxy", "params": {"target": "P.mlv2", "features": feats, "model": "ridge", "lags": 0}},
             resample={"freq": "1h", "method": "mean"}, threshold=6.0)
p.fit(d.loc[:t_end])
r = p.detect(d.loc[t_end:])
prof = r.events(merge_gap="6h", min_duration="6h")
for _, e in lost.iterrows():
    hyd = prof[(prof["start"] <= e["end"]) & (prof["end"] >= e["start"])]
    if len(hyd):
        verdict = "LEAK between MLV1 and MLV2 (balance loss + pressure-profile break)"
        ev.setdefault("leak", []).append({"start": max(e["start"], hyd["start"].min()), "end": e["end"],
                                          "tag": "P.mlv2"})
    else:
        verdict = "measurement problem (balance moves, hydraulics do not) - check meters"
    print(f"{e['start']:%m-%d %H:%M} -> {e['end']:%m-%d %H:%M}: {verdict}")

# Which meter? After the leak is accounted for, each receipt meter's ratio to its nomination is checked
for m in ["R1", "R2"]:
    ratio = (h[f"{m}.flow"] / h[f"{m}.nom"]).rolling("24h").median()
    z = z_vs_train(ratio)
    e = to_events((z > 6).loc[t_end:], z.loc[t_end:], merge_gap="12h", min_duration="12h")
    if len(e):
        ev[f"{m}.meter"] = e.assign(tag=f"{m}.flow")
        print(f"{m} meter reads high vs nomination from {e['start'].iloc[0]:%m-%d %H:%M} (possible drift)")

header("3. Offtake constraints: deliveries well below nomination")
for dl in ["D1", "D2", "D3"]:
    frac = live[f"{dl}.flow"] / live[f"{dl}.nom"]
    e = to_events(frac < 0.7, merge_gap="1h", min_duration="2h")
    if len(e):
        ev[f"{dl}.offtake"] = e.assign(tag=f"{dl}.flow")
        print(f"{dl}: delivering <70% of nomination " + ", ".join(f"{a:%m-%d %H:%M}" for a in e["start"]))
    over = to_events(frac > 1.25, merge_gap="2h", min_duration="4h")
    if len(over):
        ev[f"{dl}.overdraw"] = over.assign(tag=f"{dl}.flow")
        print(f"{dl}: drawing >125% of nomination from {over['start'].iloc[0]:%m-%d %H:%M} (line pack at risk)")

header("4. Station trips")
units = d.loc[t_end:, "STN.units_running"]
e = to_events(units < d.loc[:t_end, "STN.units_running"].median() - 0.5, merge_gap="15min", min_duration="15min")
ev["STN"] = e.assign(tag="STN.units_running")
print(e[["start", "end"]].to_string(index=False) if len(e) else "none")

header("5. Forecast: when will delivery pressure reach its contractual minimum?")
sp = scn.meta["setpoints"]["P.outlet"]
fc = SetpointForecaster(**sp, horizon="24h").fit(h.loc[:t_end, "P.outlet"])
warn = []
for t in live.index:
    if t.hour % 3:
        continue
    f = fc.forecast(h.loc[t - pd.Timedelta("2D"): t, "P.outlet"])
    lo = f.get("setpoints", {}).get("low", {})
    if lo.get("p_within_horizon", 0) > 0.5:
        warn.append(t)
        if len(warn) <= 3 or t.strftime("%H") == "00":
            print(f"{t:%m-%d %H:%M} P.outlet={f['level']:.0f} psig  P(<{sp['low']} within 24 h)="
                  f"{lo['p_within_horizon']:.2f}  ETA {str(lo.get('eta'))[:16]}")
if warn:
    ev["P.outlet.forecast"] = to_events(pd.Series(True, index=pd.DatetimeIndex(warn)), merge_gap="6h").assign(
        tag="P.outlet")
print(f"max inlet pressure after training: {live['P.inlet'].max():.0f} psig (MAOP {scn.meta['maop']:.0f})"
      f"; hours above the high alarm: {int((live['P.inlet'] > scn.meta['setpoints']['P.inlet']['high']).sum())}")

header("Scorecard")
score(scn, merge_events({k: pd.DataFrame(v) if isinstance(v, list) else v for k, v in ev.items()}),
      after=t_end, tolerance="3h")
