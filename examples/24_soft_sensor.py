"""Soft sensor: continuous bottoms RVP from tray temperatures, trained on lab samples every 4 hours.

Shows: lag search and sample alignment, time-ordered cross-validation (honest skill), bias updating as new
lab results arrive, rejection of a bad lab result, an extrapolation flag, and a residual that flags the
unmeasured feed-composition change (the soft sensor can't see it; the lab can).
"""

import pandas as pd
from _util import connect, header

from sigint.scenarios import column_unit
from sigint.soft_sensors import SoftSensor

scn = connect(column_unit())
d = scn.data
lab = d["rvp"].dropna()
proc = d.drop(columns=["rvp"])
feats = ["T_tray4", "T_tray5", "T_tray6", "steam_flow", "PC_col.pv", "FC_feed.pv"]
t_fit = pd.Timestamp("2026-05-04 18:00")
print(f"{len(lab)} lab samples; fitting on {int((lab.index <= t_fit).sum())} up to {t_fit:%m-%d %H:%M}")

header("1. Fit with lag search and time-ordered cross-validation")
ss = SoftSensor(features=feats, model="ridge", window="30min", lags=["0min", "15min", "30min", "1h"])
ss.fit(proc.loc[:t_fit], lab.loc[:t_fit])
print(ss.report())

header("2. Continuous prediction between samples")
pred = ss.predict(proc)
print(pred["prediction"].resample("12h").mean().round(2).to_string())
print(f"extrapolating {pred['extrapolating'].mean():.0%} of the time "
      f"(first at {pred.index[pred['extrapolating'].fillna(False).astype(bool)][0]:%m-%d %H:%M})"
      if pred["extrapolating"].any() else "inputs always inside the training domain")

header("3. New lab results: bias update, bad-sample rejection, and what the residuals say")
new = lab.loc[t_fit:].iloc[1:].copy()
bad_t = new.index[4]
new.loc[bad_t] += 1.5  # a lab error (wrong sample / transcription)
u = ss.update(proc, new)
print(u.assign(time=u["time"].dt.strftime("%m-%d %H:%M")).round(3).to_string(index=False))
rej = u[~u["accepted"]]
print(f"\nrejected (|z| > 4): {', '.join(rej['time'].dt.strftime('%m-%d %H:%M'))}  "
      f"(injected lab error at {bad_t:%m-%d %H:%M})")
fc = scn.truth.set_index("id").loc["feed_composition"]
inside = u[(u["time"] >= fc["start"]) & (u["time"] <= fc["end"])]
print(f"feed-composition change {fc['start']:%m-%d %H:%M}-{fc['end']:%H:%M}: mean residual {inside['residual'].mean():+.2f} "
      f"vs {u.loc[~u['time'].isin(inside['time']) & u['accepted'], 'residual'].abs().mean():.2f} typical - "
      "the lab sees what the temperatures cannot")
