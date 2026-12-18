"""Balance of plant across three central processing facilities (CPF-A/B/C) sharing a sales header, with APC on B.

Shows: per-facility gas mass balance (inlet - export - fuel - flare), flare baselining, a common-cause
check (all CPFs backing out at once + header pressure up => downstream constraint, not three faults),
APC constraint-limited detection (MV pinned at its limit, target missed), equipment trips from status
tags, and frozen-meter detection.
"""

import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Pipeline
from sigint.detectors.univariate import Flatline
from sigint.scenarios import multi_facility
from sigint.utils import to_events

scn = connect(multi_facility())
print(scn.summary())
d, t_end, facs = scn.data, scn.meta["train_end"], scn.meta["facilities"]
live = d.loc[t_end:]
ev = {}


def z_vs_train(s: pd.Series, smooth: str = "1h") -> pd.Series:
    s = s.rolling(smooth).median()
    base = s.loc[:t_end]
    mad = (base - base.median()).abs().median() * 1.4826 or base.std() or 1.0
    return (s - base.median()) / mad


header("1. Common cause: are several CPFs backing out together while the sales header rises?")
exp_z = pd.DataFrame({f: z_vs_train(d[f"{f}.export_gas"] - d[f"{f}.inlet_gas"] * 0) for f in facs})
hdr_z = z_vs_train(d["SALES.header_p"])
common = ((exp_z < -4).sum(axis=1) >= 2) & (hdr_z > 4)
ev["SALES.header_p"] = to_events(common.loc[t_end:], hdr_z.loc[t_end:], merge_gap="1h", min_duration="1h")
print(ev["SALES.header_p"][["start", "end"]].to_string(index=False) or "none")
in_common = common.rolling("2h").max().astype(bool)  # suppress per-facility alarms during a common-cause event

header("2. Per-facility gas balance and flare (residual vs the training period)")
for f in facs:
    imb = (d[f"{f}.inlet_gas"] - d[f"{f}.export_gas"] - d[f"{f}.fuel_gas"] - d[f"{f}.flare"]) / d[f"{f}.inlet_gas"]
    z = z_vs_train(imb, "3h")
    e = to_events(((z.abs() > 6) & ~in_common).loc[t_end:], z.loc[t_end:], merge_gap="2h", min_duration="3h")
    if len(e):
        ev[f"{f}.balance"] = e.assign(tag=f"{f}.export_gas")
        print(f"CPF-{f} balance: " + ", ".join(f"{a:%m-%d %H:%M}->{b:%m-%d %H:%M}" for a, b in zip(e.start, e.end)))
    fz = z_vs_train(d[f"{f}.flare"], "2h")
    e = to_events(((fz > 6) & ~in_common).loc[t_end:], fz.loc[t_end:], merge_gap="2h", min_duration="3h")
    if len(e):
        ev[f"{f}.flare"] = e.assign(tag=f"{f}.flare")
        print(f"CPF-{f} flare:   " + ", ".join(f"{a:%m-%d %H:%M}->{b:%m-%d %H:%M}" for a, b in zip(e.start, e.end)))

header("3. APC on CPF-B: constraint-limited (an MV or CV sits at its limit while the target is missed)")
on = live["B.apc_on"] > 0.5
mv_at_limit = live["B.apc_speed_mv"] >= live["B.apc_speed_mv_hi"] - 0.5
cv_at_limit = live["B.comp_discharge_t"].rolling("30min").mean() >= live["B.apc_dt_limit"] - 5
short = live["B.export_gas"].rolling("30min").mean() < 0.995 * live["B.apc_export_target"]
lim = on & (mv_at_limit | cv_at_limit) & short & ~in_common.loc[t_end:]
ev["B.apc"] = to_events(lim, merge_gap="30min", min_duration="1h").assign(tag="B.comp_discharge_t")
print(ev["B.apc"][["start", "end"]].to_string(index=False) or "none")
print(f"APC service factor after training: {on.mean():.0%} (off periods are planned here, so they are reported, "
      "not alarmed)")

header("4. Equipment trips from status tags, and frozen meters")
for f in facs:
    trip = live[f"{f}.water_inj_pump"] < 0.5
    e = to_events(trip, merge_gap="15min", min_duration="15min")
    if len(e):
        ev[f"{f}.water_inj"] = e.assign(tag=f"{f}.water_inj_pump")
        print(f"CPF-{f} water injection pump down: " + ", ".join(f"{a:%m-%d %H:%M}" for a in e.start))
for tag in [c for c in d.columns if c.endswith(("power_mw", "export_gas", "fuel_gas", "inlet_gas"))]:
    e = Flatline(min_duration="6h").detect(live[tag]).events()
    if len(e):
        ev[f"flat:{tag}"] = e.assign(tag=tag)
        print(f"{tag} frozen from {e['start'].iloc[0]:%m-%d %H:%M}")

header("5. Multivariate check per facility (PCA, for anything the targeted checks above did not cover)")
for f in facs:
    cols = [c for c in d.columns if c.startswith(f"{f}.") and not c.endswith(("_pump", "apc_on", "apc_n_active"))]
    p = Pipeline({"name": "pca", "params": {}}, threshold=8.0,
                 resample={"freq": "15min", "method": "mean"})
    p.fit(d.loc[:t_end, cols])
    r = p.detect(live[cols])
    e = r.events(merge_gap="1h", min_duration="1h")
    e = e[~e["start"].map(lambda t: bool(in_common.asof(t)))]
    print(f"CPF-{f}: {len(e)} multivariate event(s)")

header("Scorecard")
score(scn, merge_events(ev), after=t_end, tolerance="2h")
