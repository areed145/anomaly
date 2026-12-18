"""Equipment health, flow assurance, leaks, alarm floods, soft sensors, energy, emissions and deferment."""

import numpy as np
import pandas as pd

from sigint.alarm_floods import consequential_alarms, find_floods, flood_roots
from sigint.equipment import compressor_performance, heat_exchanger, remaining_life, resistance
from sigint.scenarios import alarm_journal
from sigint.soft_sensors import SoftSensor
from sigint_domains.deferment import deferment_events, deferment_summary
from sigint_domains.emissions import CH4_KG_PER_MSCF, flare_events, methane_estimate, unlit_flare
from sigint_domains.energy import UnitCurves, energy_baseline, optimal_load_split
from sigint_domains.flow_assurance import choke_coefficient, hydrate_margin, slugging, turner_critical_rate
from sigint_domains.leaks import locate_leak, network_balance

IDX = pd.date_range("2026-01-01", periods=30 * 24, freq="1h")
RNG = np.random.default_rng(0)


def test_compressor_efficiency_and_rul():
    ps = pd.Series(300.0, IDX)
    k, eta = 1.28, 0.78
    td = (80 + 459.67) * 3 ** ((k - 1) / k / eta) - 459.67
    cp = compressor_performance(ps, ps * 3, pd.Series(80.0, IDX), pd.Series(td, IDX), k=k)
    assert np.allclose(cp["eta_poly"], eta, atol=1e-6)
    h = pd.Series(1 + 0.02 * np.arange(len(IDX)) / 24 + RNG.normal(0, 0.01, len(IDX)), IDX)
    r = remaining_life(h, 2.0, window="20D")
    true_days = (2.0 - h.iloc[-24:].mean()) / 0.02
    assert r["status"] == "degrading" and abs(r["rul_days"] - true_days) < 2
    assert remaining_life(h, 1.2, direction="up")["status"] == "exceeded"


def test_heat_exchanger_and_resistance():
    hx = heat_exchanger(pd.Series(250.0, IDX), pd.Series(120.0, IDX), pd.Series(80.0, IDX), pd.Series(80.0, IDX),
                        duty=pd.Series(1000.0, IDX))
    assert np.allclose(hx["ua_ratio"], 1.0) and np.allclose(hx["effectiveness"], 130 / 170)
    q = pd.Series(RNG.uniform(50, 100, len(IDX)), IDX)
    k = resistance(2e-3 * q**2 * np.linspace(1, 2, len(IDX)), q)
    assert k.iloc[-1] / k.iloc[0] > 1.9


def test_flow_assurance_indices():
    assert 1.0 < turner_critical_rate(514.7, 100, 2.441) < 1.3  # ~1.1 MMscfd at 500 psig, 2-3/8 in tubing
    size = pd.Series(np.where(np.arange(len(IDX)) < 300, 24.0, 32.0), IDX)
    p_up = pd.Series(1500.0, IDX)
    rate = 4e-6 * size**1.89 * (p_up + 14.7)
    c = choke_coefficient(rate, p_up, size=size)["C_ratio"]
    assert np.allclose(c, 1.0)  # a bean change is not erosion
    assert hydrate_margin(pd.Series([1000.0]), pd.Series([40.0])).iloc[0] < 0 < hydrate_margin(
        pd.Series([1000.0]), pd.Series([80.0])).iloc[0]
    t = pd.date_range("2026-01-01", periods=24 * 60, freq="1min")
    x = pd.Series(RNG.normal(0, 0.3, len(t)), t)
    x.iloc[600:1200] += 5 * np.sin(2 * np.pi * np.arange(600) / 25)
    s = slugging(x, window="3h", step="30min", min_period="10min", max_period="60min")
    hot = s[s["slugging"]]
    assert len(hot) and abs(hot["period_s"].median() / 60 - 25) < 5


def test_leak_location_and_balance():
    k, L, x, qi, qo = 0.36, 100.0, 30.0, 100.0, 95.0
    po = np.sqrt(1e6 - k * qi**2 * x - k * qo**2 * (L - x))
    r = locate_leak(1000, po, qi, qo, L, calibration={"p_in": 1000, "p_out": 800, "q": 100})
    assert abs(r["x"] - x) < 1e-6
    t = pd.date_range("2026-01-01", periods=20 * 24, freq="1h")
    a = pd.Series(100 + RNG.normal(0, 0.3, len(t)), t)
    out = a - np.where(np.arange(len(t)) > 300, 1.5, 0.0) + RNG.normal(0, 0.3, len(t))
    df = pd.DataFrame({"in": a, "out": out})
    b = network_balance(df, {"seg": {"in": ["in"], "out": ["out"]}}, train=(None, t[200]), meter_uncertainty=0.005)
    e = b["events"]
    assert len(e) >= 1 and e["start"].min() >= t[290] and abs(e["loss"].mean() - 1.5) < 0.3


def test_alarm_flood_roots():
    scn = alarm_journal()
    log = scn.meta["log"]
    fl = find_floods(log, chatter="2min")
    assert len(fl) >= 6
    roots = flood_roots(log, fl, process=scn.data)
    assert "LV-100.op" in set(roots.loc[roots["kind"] == "process", "candidate"])
    assert ((roots["kind"] == "alarm") & (roots["candidate"] == "K-101.TRIP")).any()
    cons = consequential_alarms(log)
    assert len(cons) and (cons["confidence"] >= 0.6).all()


def test_soft_sensor_fit_update():
    t = pd.date_range("2026-01-01", periods=10 * 24 * 12, freq="5min")
    x = pd.Series(np.cumsum(RNG.normal(0, 0.05, len(t))), t)
    proc = pd.DataFrame({"x": x, "noise": RNG.normal(0, 1, len(t))}, index=t)
    st = t[::48]
    y = pd.Series(2 * x.reindex(st).to_numpy() + 5 + RNG.normal(0, 0.02, len(st)), st, name="q")
    ss = SoftSensor(model="ridge", window="5min").fit(proc, y.iloc[:40])
    assert ss.cv_r2 > 0.6  # time-ordered CV on 40 samples of a random walk: extrapolation keeps this honest
    new = y.iloc[40:].copy()
    new.iloc[3] += 5
    u = ss.update(proc, new)
    assert not u["accepted"].iloc[3] and u["accepted"].drop(index=3).all()


def test_energy_curves_and_baseline():
    loads = pd.DataFrame({"A": RNG.uniform(40, 60, 500), "B": RNG.uniform(40, 60, 500)})
    powers = pd.DataFrame({"A": 500 + 40 * loads["A"], "B": 500 + 46 * loads["B"]})
    c = UnitCurves(loads, powers)
    r = optimal_load_split(c, 100.0)
    assert r["loads"]["A"] > r["loads"]["B"]
    flow = pd.Series(RNG.uniform(80, 120, len(IDX)), IDX)
    power = 100 + 20 * flow + RNG.normal(0, 5, len(IDX))
    power.iloc[500:600] *= 1.15
    e = energy_baseline(power, flow.to_frame("q"), train=(None, IDX[300]), min_duration="12h")["events"]
    assert len(e) == 1 and e["mean_excess_pct"].iloc[0] > 10


def test_emissions():
    t = pd.date_range("2026-01-01", periods=2 * 24 * 12, freq="5min")
    f = pd.Series(50.0, t)
    f.iloc[100:112] = 1000.0  # 1 h at 1000 Mscf/d
    fe = flare_events(f, baseline=50.0)
    assert len(fe["events"]) == 1 and abs(fe["events"]["excess_volume"].iloc[0] - 950 / 24) < 5
    pilot = pd.Series(800.0, t)
    pilot.iloc[300:350] = 90.0
    assert len(unlit_flare(f, pilot)) == 1
    me = methane_estimate(flared=pd.Series(100.0, t), combustion_efficiency=0.98, methane_frac=1.0)
    assert abs(me["ch4_kg"].iloc[0] - 2.0 * CH4_KG_PER_MSCF) < 1e-6


def test_deferment_attribution():
    t = pd.date_range("2026-01-01", periods=10 * 24, freq="1h")
    pot = pd.Series(100.0, t)
    act = pot.copy()
    act.iloc[50:60] = 0.0
    act.iloc[120:130] = 50.0
    down = pd.Series(False, t)
    down.iloc[50:60] = True
    ev = deferment_events(act, pot, {"compressor down": down}, min_duration="3h")
    assert list(ev["cause"]) == ["compressor down", "unexplained"]
    assert abs(ev["lost_volume"].iloc[0] - 100 * 10 / 24) < 1
    s = deferment_summary(ev)
    assert 0 < s["unexplained_pct"] < 100


def test_health_score_and_rollup():
    from sigint.health import combine, health_score, rollup_health

    assert combine([]) == 0 and abs(combine([50, 50]) - 75) < 1e-9
    clean = health_score("U1", indices={"eff": {"value": 0.0, "good": 0.01, "bad": 0.06}})
    assert clean.score == 100 and clean.grade == "good"
    bad = health_score("U2", indices={"eff": {"value": 0.06, "good": 0.01, "bad": 0.06}},
                       forecasts={"eff limit": {"status": "degrading", "rul_days": 3.0}},
                       alerts=[{"severity": "high", "transition": "open", "message": "efficiency"}],
                       availability={"trips": 1, "uptime": 0.97}, data_quality={"bad": 1, "total": 10})
    assert bad.score < 40 and bad.grade == "critical" and len(bad.factors) >= 4
    assert "open high alert" in " ".join(f.detail for f in bad.factors)
    st = rollup_health({"U1": clean, "U2": bad}, "Station")
    assert st.score <= bad.score + 25 + 1e-9 and "U2" in st.top_reason
    assert health_score("X").confidence < 0.5  # nothing known is not "healthy with confidence"
