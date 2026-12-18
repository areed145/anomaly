"""Health scores: one 0-100 number per unit, filter and cooler on the compressor station, rolled up to the station.

Shows: building each entity's score from what is known about it on that day - load-adjusted efficiency loss, filter
resistance and aftercooler approach as health indices, remaining-life forecasts to their limits, recycle waste,
recent trips and frozen tags - then rolling the entities up to a station score that still shows its worst member.
Scores are computed once a day as a live system would (using only data up to that day), so the daily table is a
health trend.
"""

import pandas as pd
from _util import connect, header

from sigint.equipment import compressor_performance, curve_deviation, heat_exchanger, remaining_life, resistance
from sigint.health import health_score, health_table, rollup_health
from sigint.scenarios import compressor_station
from sigint.utils import to_events

scn = connect(compressor_station())
print(scn.summary())
d, t_end, m = scn.data, scn.meta["train_end"], scn.meta
units = ["U1", "U2", "U3"]

# ---- derived health indices (hourly), each baselined on the first week
eff_dev, recycle = {}, {}
for u in units:
    cp = compressor_performance(d["STN.suction_p"], d["STN.discharge_p"], d["STN.suction_t"], d[f"{u}.discharge_t"],
                                flow=d[f"{u}.flow"], power=d[f"{u}.power"], k=m["k"], mw=m["mw"], p_atm=14.7)
    e = cp["eta_poly"].where(d[f"{u}.running"] > 0.5).resample("1h").median()
    q = d[f"{u}.flow"].resample("1h").mean()
    eff_dev[u] = -curve_deviation(q, e, train=(None, t_end), degree=2)["deviation"]  # efficiency points lost
    recycle[u] = (d[f"{u}.recycle"] / d[f"{u}.flow"].clip(lower=1e-6)).resample("1h").median()
k_ratio = resistance(d["FLT.dp"], d["STN.flow"]).resample("1h").median()
k_ratio = k_ratio / k_ratio.loc[:t_end].median()
design_q = d["STN.flow"].quantile(0.95)
dp_design = (resistance(d["FLT.dp"], d["STN.flow"]).resample("1h").median() * design_q ** 2).rolling("12h").median()
hx = heat_exchanger(d["AC.t_in"], d["AC.t_out"], d["AMB.t"], d["AMB.t"])
approach = hx["approach"].resample("1h").median()
approach_rise = approach - approach.loc[:t_end].median()


def last(s: pd.Series, t, window="24h") -> float:
    w = s.loc[pd.Timestamp(t) - pd.Timedelta(window): t].dropna()
    return float(w.median()) if len(w) else float("nan")


def stale_fraction(cols, t, hours=6) -> dict:
    w = d.loc[pd.Timestamp(t) - pd.Timedelta(hours=hours): t, cols]
    bad = [c for c in cols if w[c].nunique() <= 1 and not c.endswith("running")]
    return {"bad": len(bad), "total": len(cols), "issues": bad}


def score_day(t) -> dict:
    out = {}
    for u in units:
        up = d.loc[pd.Timestamp(t) - pd.Timedelta("7D"): t, f"{u}.running"]
        trips = len(to_events(up < 0.5, min_duration="10min"))
        eta = (-eff_dev[u]).loc[:t].rolling("24h").median().dropna()  # loss as a falling "health" for remaining_life
        rul = remaining_life(eta.loc[pd.Timestamp(t) - pd.Timedelta("10D"): t], limit=-0.06, window="10D",
                             direction="down", as_of=t) if len(eta) > 48 else {}
        out[u] = health_score(
            u, as_of=t,
            indices={"efficiency loss": {"value": last(eff_dev[u], t), "good": 0.01, "bad": 0.06},
                     "recycle share": {"value": last(recycle[u], t), "good": 0.03, "bad": 0.20}},
            forecasts={"efficiency 6 points down": rul},
            availability={"trips": trips, "uptime": float((up > 0.5).mean()), "window": "7D"},
            data_quality=stale_fraction([c for c in d.columns if c.startswith(f"{u}.")], t))
    # a known maintenance event (from the CMMS) resets the history the forecast may use
    since = pd.Timestamp(t) - pd.Timedelta("5D")
    reset = m["filter_change"] + pd.Timedelta("3h")
    if since < reset <= pd.Timestamp(t):
        since = reset
    dp_hist = dp_design.loc[since: t]
    out["Filter"] = health_score(
        "Filter", as_of=t,
        indices={"filter resistance vs clean": {"value": last(k_ratio, t, "12h"), "good": 1.1, "bad": 2.0}},
        forecasts={f"dP {m['filter_dp_limit']:g} psi change-out": remaining_life(
            dp_hist, limit=m["filter_dp_limit"], window="5D", model="exp", as_of=t) if len(dp_hist) > 24 else {}},
        data_quality=stale_fraction(["FLT.dp"], t))
    out["Aftercooler"] = health_score(
        "Aftercooler", as_of=t,
        indices={"approach rise": {"value": last(approach_rise, t), "good": 2.0, "bad": 15.0, "unit": " F"}},
        data_quality=stale_fraction(["AC.t_in", "AC.t_out"], t))
    out["Station"] = rollup_health(out, "Station", weights={"U1": 2, "U2": 2, "U3": 2, "Filter": 1, "Aftercooler": 1})
    return out


header("1. Today's health (end of record)")
today = score_day(d.index[-1])
print(health_table(today.values()).to_string(index=False))

header("2. Why: the factors behind the worst entities")
for name in health_table([v for k, v in today.items() if k != "Station"])["entity"].head(3):
    h = today[name]
    print(f"{name} {h.score:.0f} ({h.grade}, confidence {h.confidence:.2f})")
    for f in sorted(h.factors, key=lambda x: -x.penalty)[:4]:
        if f.penalty >= 1:
            print(f"   -{f.penalty:4.1f}  {f.detail}")

header("3. Daily health trend (scored with data up to each day only)")
days = pd.date_range(t_end.normalize() + pd.Timedelta("1D"), d.index[-1].normalize(), freq="1D") + pd.Timedelta("23h")
trend = pd.DataFrame({t: {k: v.score for k, v in score_day(t).items()} for t in days}).T.round(0)
print(trend.to_string())

header("4. Check: does each injected fault pull its entity below 'good' while it is active?")
owner = {"u1_trip": "U1", "u3_recycle_passing": "U3", "u2_degradation": "U2", "aftercooler_fouling": "Aftercooler",
         "filter_plugging": "Filter", "filter_plugging_2": "Filter"}
rows = []
for tid, ent in owner.items():
    t = scn.truth.set_index("id").loc[tid]
    s = trend.loc[(trend.index >= t["start"]) & (trend.index <= t["end"] + pd.Timedelta("1D")), ent]
    first = s[s < 80].index.min() if (s < 80).any() else None  # noqa: SIM108
    rows.append({"fault": tid, "entity": ent, "lowest score": s.min(), "below good": first is not None,
                 "first day below good": None if first is None else f"{first:%m-%d}"})
chk = pd.DataFrame(rows)
print(chk.to_string(index=False))
healthy = trend.loc[:"2026-06-08", units].min().min()
print(f"-> {int(chk['below good'].sum())}/{len(chk)} faults pull their entity below 'good'; lowest unit score before "
      f"any fault: {healthy:.0f}")
