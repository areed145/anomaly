"""Gas-lift field: 24 wells with sparse, irregular SCADA polls + a 3-unit lift-gas compression station.

Shows: one root cause (a compressor trip) vs dozens of symptoms, per-well lift problems from
injection/casing/tubing relationships, heading detected as a *spectral* change on ~15-minute
irregular polls, a frozen transmitter, and virtual well tests from the facility meter with a
step-test plan for lift-gas optimisation.
"""

import pandas as pd
from _util import header, merge_events, score

from anomaly import Pipeline, resample
from anomaly.detectors.univariate import Flatline
from anomaly.diagnose import tag_deviations
from anomaly.production import facility_step_noise, infer_on_status, plan_step_tests, virtual_well_tests
from anomaly.scenarios import gas_lift_field
from anomaly.spectral import SpectralChange

scn = gas_lift_field()
print(scn.summary())
d, wells, t_end = scn.data, scn.meta["wells"], scn.meta["train_end"]
W = resample(d, "15min", method="time_weighted", max_gap="2h")  # irregular polls -> a common grid
events = {}
# shut-ins are routine: infer them from tubing pressure and don't score a well while it is off (+2 h settle)
tp15 = W[[f"{w}.tubing_p" for w in wells]].set_axis(wells, axis=1)
fl15 = W[[f"{w}.flowline_p" for w in wells]].set_axis(wells, axis=1)
on15 = infer_on_status(tp15.ffill(), fl15.ffill(), smooth=5, min_off=4).ffill().fillna(1)
running = on15.rolling(9, min_periods=1).min() >= 1  # off, or within 2 h of a restart -> not scored

header("1. Field-wide: how many wells are off-normal at once, and what moved first")
cas = W[[f"{w}.casing_p" for w in wells]]
z = (cas - cas.loc[:t_end].median()) / (cas.loc[:t_end].std() + 1e-9)
n_off = (z.abs() > 4).sum(axis=1)
field = Pipeline({"name": "range", "params": {"high": 6}}).detect(n_off.astype(float))
events["field_wide"] = field.events(merge_gap="1h", min_duration="30min")
for _, e in events["field_wide"].iterrows():
    dev = tag_deviations(W[["GLC.header_p", "GLC.unit_A_speed", "GLC.unit_B_speed", "GLC.unit_C_speed",
                             "GLC.suction_p", *cas.columns[:6]]], e["start"] - pd.Timedelta("1h"), e["end"])
    first = dev.sort_values("first_time").head(3) if "first_time" in dev else dev.head(3)
    print(f"{e['start']} -> {e['end']}: up to {int(n_off.loc[e['start']:e['end']].max())} wells off-normal; "
          f"first movers: {list(first.index)}")

# while a field-wide event is active, per-well symptoms are attributed to it (one alert, not 20)
for _, e in events["field_wide"].iterrows():
    running.loc[e["start"] - pd.Timedelta("1h"): e["end"] + pd.Timedelta("3h")] = False

header("2. Per well: injection vs setpoint, casing pressure, frozen transmitters")
for w in wells:
    ratio = (W[f"{w}.inj_rate"] / W[f"{w}.inj_sp"]).rename(w)
    # relative to the header (field upsets are handled above): what this well does that the field doesn't
    resid = ratio - (W[[f"{x}.inj_rate" for x in wells]].to_numpy() / W[[f"{x}.inj_sp" for x in wells]].to_numpy()
                     ).mean(axis=1)
    p = Pipeline({"name": "robust_z", "params": {"window": "1D", "min_periods": 20}}, threshold=6.0)
    resid = pd.Series(resid, index=W.index).where(running[w])
    ev = p.detect(resid.loc[t_end:]).events(merge_gap="2h", min_duration="1h")
    c = (W[f"{w}.casing_p"] - W["GLC.header_p"] * 0.82).where(running[w])
    evc = Pipeline({"name": "cusum", "params": {"k": 0.5, "h": 12}}).fit(c.loc[:t_end].dropna()).detect(
        c.loc[t_end:].dropna()).events(merge_gap="2h", min_duration="1h")
    raw = d[f"{w}.casing_p"].dropna()  # stuck check on the raw polls, not the interpolated grid
    evf = Flatline(min_duration="3h").detect(raw).events()
    for k, e in {"inj_ratio": ev, "casing_shift": evc, "frozen": evf}.items():
        if len(e):
            events[f"{w}:{k}"] = e
            print(f"{w:<6} {k:<13} {len(e)} event(s), first {e['start'].min()}")

header("3. Heading: spectral change in tubing pressure on irregular ~15 min polls")
# score each well's tubing-pressure spectrum against its own training spectrum, then remove the field-wide
# component (an upset changes every well's spectrum at once - that's the field event, not heading)
sc_scores = {}
for w in wells:
    s = d[f"{w}.tubing_p"].where(running[w].reindex(d.index, method="ffill")).dropna()
    sc = SpectralChange(window="12h", step="2h", min_period="40min", max_period="6h").fit(s.loc[:t_end])
    sc_scores[w] = sc.score(s.loc[t_end:])
S = pd.DataFrame(sc_scores).resample("2h").max()
specific = S.sub(S.median(axis=1), axis=0)
for w in wells:
    flag = (specific[w] > 5.0) & (S[w] > 5.0)
    from anomaly.utils import to_events
    ev = to_events(flag, specific[w], merge_gap="4h", min_duration="4h")
    if len(ev):
        events[f"{w}:spectral"] = ev
        print(f"{w}: well-specific spectral change from {ev['start'].min()} (peak score {ev['peak_score'].max():.1f})")

header("Scorecard (after training)")
score(scn, merge_events(events, tag_of=lambda k: "GLC" if k == "field_wide" else k.split(":")[0]),
      after=t_end, tolerance="1h")

header("4. Virtual well tests: per-well oil from the facility meter + shut-ins + stale tests")
inj = resample(d[[f"{w}.inj_rate" for w in wells]], "1h", method="time_weighted").set_axis(wells, axis=1)
on = on15
sl = slice(None, t_end)  # the quiet pre-fault days
vwt = virtual_well_tests(d.loc[sl, "FAC.oil"], on.loc[sl], drivers={"inj": inj.loc[sl].ffill().bfill()},
                         tests=scn.meta["well_tests"], value="oil")
truth = scn.meta["true_oil"].loc[sl].sum() / resample(scn.meta["true_on"], "1h", method="time_weighted").loc[sl].sum()
tab = vwt["wells"].join(truth.rename("true_oil"))
tab["est_err"] = tab["rate"] / tab["true_oil"] - 1
tab["test_err"] = tab["test_rate"].astype(float) / tab["true_oil"] - 1
print(tab[["rate", "rate_std", "test_rate", "condition", "n_step_tests", "informed", "flag", "true_oil", "est_err",
           "test_err"]].round(2).to_string())
inf = tab[tab["informed"]]
print(f"\nwells identified from data: {len(inf)}/{len(tab)}; their error {inf['est_err'].abs().mean():.0%} vs stale tests "
      f"{inf['test_err'].abs().mean():.0%}. Unidentified wells keep their test value (flagged).")

header("5. Lift gas: plan step tests the facility meter can resolve")
noise = facility_step_noise(d.loc[sl, "FAC.oil"], hold="12h", on=on.loc[sl])
print(f"facility meter: a 12 h before/after comparison resolves about +/-{noise:.0f} bbl/d (1 sigma)")
plan = plan_step_tests(inj.loc[sl].median(), facility_noise=noise, marginal_guess=0.15, hold="12h", max_change=0.4,
                       start=d.index[-1].ceil("D"))
print(plan.head(8).to_string(index=False))
print(f"... {int((plan['status'] == 'scheduled').sum())} wells schedulable, "
      f"{int((plan['status'] != 'scheduled').sum())} too small for the facility meter (use the test separator).")
