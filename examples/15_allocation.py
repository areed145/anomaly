"""Production allocation QC: a year of daily well-test proration for a 12-well battery.

Shows: proration-factor monitoring (meter drift, bad/stale tests), wells allocated while their
pressure says shut in, facility meter outages, and *virtual well tests* - estimating each well's
current rate from the facility meter + hours-on + tubing pressure, then comparing with the tests.
"""

import pandas as pd
from _util import connect, header, merge_events, score

from sigint import Pipeline
from sigint.production import virtual_well_tests
from sigint.scenarios import allocation
from sigint.utils import to_events

scn = connect(allocation())
print(scn.summary())
d, wells, t_end = scn.data, scn.meta["wells"], scn.meta["train_end"]
ev = {}

header("1. Proration factor (meter / sum of theoretical) - should hover near 1")
pf = d["FAC.proration_oil"]
r = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 6}}).fit(pf.loc[:t_end]).detect(pf.loc[t_end:])
ev["FAC.proration_oil"] = r.events(merge_gap=5)
print(ev["FAC.proration_oil"][["start", "end"]].to_string(index=False))

header("2. Allocated while shut in: hours_on says producing, tubing pressure says shut in")
for w in wells:
    tp = d[f"{w}.tubing_p"]
    shut = tp > tp.loc[:t_end].median() + 150
    bad = shut & (d[f"{w}.hours_on"] > 0) & (d[f"{w}.oil_alloc"] > 0)
    e = to_events(bad, merge_gap=2, min_duration=2)
    if len(e):
        ev[f"{w}.downtime"] = e
        print(f"{w}: {len(e)} stretch(es) allocated while shut in, e.g. {e['start'].iloc[0].date()} -> {e['end'].iloc[0].date()}")

header("3. Facility meters: dead / zero stretches")
for m in ["FAC.oil_meter", "FAC.gas_meter", "FAC.water_meter"]:
    e = to_events(d[m] <= 0.01 * d[m].loc[:t_end].median(), min_duration=1)
    if len(e):
        ev[m] = e
        print(f"{m}: zero from {e['start'].iloc[0].date()} to {e['end'].iloc[0].date()}")

header("4. Well-test jumps that the well's pressure doesn't support")
tests = scn.meta["tests"]
for w, g in tests.groupby("well"):
    g = g.set_index("date")["oil"]
    jump = g / g.shift(1)
    tp = d[f"{w}.tubing_p"].rolling(7).median()
    for t, j in jump.items():
        if pd.notna(j) and (j > 1.5 or j < 0.6):
            p_ratio = tp.asof(t) / tp.asof(t - pd.Timedelta("20D"))
            if 0.9 < p_ratio < 1.1:
                ev[f"{w}.test"] = pd.DataFrame([{"start": t, "end": t + pd.Timedelta("29D")}])
                print(f"{w} test {t.date()}: rate x{j:.2f} vs previous test, tubing pressure x{p_ratio:.2f} -> suspect test")

header("Scorecard")
score(scn, merge_events(ev, tag_of=lambda k: k.split(".")[0] if k.startswith("W") else k), after=t_end,
      tolerance="5D")

header("5. Virtual well tests vs the well tests (last 70 days, after the meter recalibration)")
win = slice(d.index[-1] - pd.Timedelta("70D"), None)
shut = pd.DataFrame({w: d[f"{w}.tubing_p"] > d[f"{w}.tubing_p"].loc[:t_end].median() + 150 for w in wells})
on = pd.DataFrame({w: d[f"{w}.hours_on"] / 24 for w in wells}).where(~shut, 0)  # pressure overrides missed downtime
tp = pd.DataFrame({w: d[f"{w}.tubing_p"] for w in wells}).where(~shut)
res = virtual_well_tests(d.loc[win, "FAC.oil_meter"], on.loc[win], drivers={"tp": tp.loc[win].ffill().bfill()},
                         tests=tests, value="oil", freq="1D", use_steps=False)
true = scn.meta["true_oil"].loc[win].sum() / (on.loc[win] > 0).sum().to_numpy()
true.index = [c.split(".")[0] for c in true.index]
tab = res["wells"].join(true.rename("true_oil"))
tab["est_err"] = tab["rate"] / tab["true_oil"] - 1
tab["test_err"] = tab["test_rate"].astype(float) / tab["true_oil"] - 1
print(tab[["rate", "rate_std", "test_rate", "informed", "flag", "true_oil", "est_err", "test_err"]].round(2).to_string())
print(f"fit R2 {res['fit']['r2']:.2f}; mean |error| estimate {tab['est_err'].abs().mean():.0%} vs tests "
      f"{tab['test_err'].abs().mean():.0%}")
print("Takeaway: with monthly, accurate tests the tests win - virtual tests are for when tests are stale,\n"
      "non-standard or missing; with daily data and few shut-ins most wells aren't separable (flagged).")
