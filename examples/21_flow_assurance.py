"""Flow assurance on a ten-well gas gathering network: chokes, hydrates, slugging, liquid loading, restrictions.

Shows: physics-normalised indices that a generic detector can then watch - choke coefficient (erosion vs a
known bean change), hydrate margin plus a restriction signature, rolling spectral slug detection, Turner
critical rate, and flow-normalised flowline dP - each with far fewer false alarms than raw pressure limits.
"""

import pandas as pd
from _util import header, score

from sigint import Pipeline
from sigint.scenarios import gathering_network
from sigint.utils import to_events
from sigint_domains.flow_assurance import (
    choke_coefficient,
    hydrate_margin,
    hydrate_signature,
    liquid_loading,
    resistance,
    slugging,
)

scn = gathering_network()
print(scn.summary())
d, t_end, wells = scn.data, scn.meta["train_end"], scn.meta["wells"]
h = d.resample("15min").mean()
ev = {}
manifold = {w: "M1.p" if w in scn.meta["manifolds"]["M1"] else "M2.p" for w in wells}

header("1. Choke coefficient (rate / choke equation): erosion vs a deliberate bean change")
for w in wells:
    on = h[f"{w}.rate"] > 0.2
    c = choke_coefficient(h[f"{w}.rate"].where(on), h[f"{w}.p_tubing"], h[f"{w}.p_flowline"], size=h[f"{w}.choke"],
                          baseline=(None, t_end))["C_ratio"]
    z = (c - 1) / c.loc[:t_end].std()
    e = to_events((z.abs() > 6).loc[t_end:], z.loc[t_end:], merge_gap="6h", min_duration="12h")
    if len(e):
        ev[f"{w}.choke"] = e.assign(tag=f"{w}.p_tubing")
        print(f"{w}: C/C0 = {c.iloc[-96:].median():.2f} (from {e['start'].iloc[0]:%m-%d %H:%M}) -> "
              f"{'erosion / bigger effective bean' if c.iloc[-96:].median() > 1 else 'restriction in the choke'}")
c01 = choke_coefficient(h["G01.rate"], h["G01.p_tubing"], h["G01.p_flowline"], size=h["G01.choke"],
                        baseline=(None, t_end))["C_ratio"]
print(f"G01 C/C0 after its bean-up: {c01.iloc[-96:].median():.2f} (size change explained, no alarm)")

header("2. Hydrates: margin to the hydrate curve, and restriction building while inside it")
for w in wells:
    on = d[f"{w}.rate"] > 0.2
    mg = hydrate_margin(d[f"{w}.p_flowline"], d[f"{w}.t_flowline"]).where(on)
    near = to_events((mg.rolling("1h").median() < 0).loc[t_end:], -mg.loc[t_end:], merge_gap="1h",
                     min_duration="1h")
    dp = (d[f"{w}.p_flowline"] - d[manifold[w]]).where(on)
    sig = hydrate_signature(mg, dp, d[f"{w}.rate"].where(on), margin_limit=3.0, window="1h",
                            baseline=(None, t_end))
    if len(near):
        print(f"{w}: inside the hydrate region {len(near)} time(s), e.g. {near['start'].iloc[0]:%m-%d %H:%M}"
              f" (min margin {mg.loc[t_end:].min():.1f} F)")
    if len(sig):
        ev[f"{w}.hydrate"] = sig.assign(tag=f"{w}.p_flowline")
        print(f"   -> {w}: HYDRATE FORMING (restriction rising inside the region) from {sig['start'].iloc[0]:%m-%d %H:%M}")

header("3. Slugging: rolling spectrum of the junction pressure and slug-catcher level")
for tag in ["J.p", "SC.level"]:
    x = d[tag].where(d["PLANT.running"].rolling("2h").min() > 0.5)  # a plant trip is not slugging
    s = slugging(x, freq="1min", window="4h", step="30min", min_period="10min", max_period="90min")
    e = to_events(s["slugging"], s["amplitude"], merge_gap="1h", min_duration="1h")
    if len(e):
        ev[f"{tag}.slug"] = e.assign(tag=tag)
        top = s[s["slugging"]]
        print(f"{tag}: slugging {e['start'].iloc[0]:%m-%d %H:%M} -> {e['end'].iloc[-1]:%m-%d %H:%M}, period "
              f"~{top['period_s'].median() / 60:.0f} min, amplitude {top['amplitude'].median():.1f}")

header("4. Liquid loading: rate vs Turner critical rate (2.441 in tubing)")
for w in wells:
    r = liquid_loading(d[f"{w}.rate"].resample("1h").mean(), d[f"{w}.p_tubing"].resample("1h").mean(), 80.0,
                       scn.meta["tubing_id_in"], smooth="12h", min_duration="12h")
    e = r["events"]
    e = e[e["start"] >= t_end]
    if len(e):
        ev[f"{w}.loading"] = e.assign(tag=f"{w}.rate")
        print(f"{w}: below critical from {e['start'].iloc[0]:%m-%d %H:%M}; rate/critical now "
              f"{r['ratio'].iloc[-1]:.2f}")

header("5. Flowline restrictions (wax / scale): dP / q^2 trend per well")
for w in wells:
    # gas: friction is linear in P^2, so use P1^2 - P2^2 (absolute) rather than P1 - P2
    dp2 = (h[f"{w}.p_flowline"] + 14.7) ** 2 - (h[manifold[w]] + 14.7) ** 2
    k = resistance(dp2, h[f"{w}.rate"]).rolling("12h").median()
    p = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 15}}).fit(k.loc[:t_end].dropna())
    e = p.detect(k.loc[t_end:].dropna()).events(merge_gap="12h", min_duration="1D")
    e = e[[k.loc[a:b].median() > 1.15 * k.loc[:t_end].median() for a, b in zip(e.start, e.end, strict=True)]]
    if len(e):
        ev[f"{w}.restriction"] = e.assign(tag=f"{w}.p_flowline")
        print(f"{w}: flowline resistance up {k.iloc[-48:].median() / k.loc[:t_end].median() - 1:+.0%} "
              f"(from {e['start'].iloc[0]:%m-%d %H:%M})")

header("6. Plant availability")
e = to_events(d["PLANT.running"].loc[t_end:] < 0.5, min_duration="10min")
ev["plant"] = e.assign(tag="PLANT.running")
print(e[["start", "end"]].to_string(index=False))

header("Scorecard (flow-assurance events)")
merged = pd.concat([v.assign(monitor=k_) for k_, v in ev.items() if len(v)], ignore_index=True)
score(scn, merged, after=t_end, tolerance="2h",
      only=["g01_bean_up", "g03_choke_erosion", "g05_flowline_restriction", "g04_planned_shutin", "g07_hydrate",
            "plant_trip", "m2_slugging", "g09_liquid_loading"])
