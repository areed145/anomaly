import numpy as np
import pandas as pd

import anomaly as ad
from anomaly import alarms, loops, metrics
from anomaly.templates import AssetMonitor, list_templates


def test_preprocessing_time_weighted():
    idx = pd.to_datetime(["2026-01-01 00:00", "2026-01-01 00:30", "2026-01-01 01:00"])
    s = pd.Series([0.0, 10.0, 10.0], index=idx)
    r = ad.resample(s, "1h")
    assert abs(r.iloc[0] - 7.5) < 1e-9  # trapezoid: 0->10 over 30 min, then flat 10
    st = ad.resample(s, "1h", step=True)
    assert abs(st.iloc[0] - 5.0) < 1e-9
    gap = pd.Series([1.0, 1.0], index=pd.to_datetime(["2026-01-01", "2026-01-02"]))
    assert ad.resample(gap, "1h", max_gap="2h").isna().sum() > 20


def test_clean_pi_states():
    s = pd.Series(["1.5", "I/O Timeout", 3, "Shutdown", None], dtype=object)
    out = ad.clean_pi_values(s)
    assert out.isna().tolist() == [False, True, False, True, True]


def test_changepoints():
    rng = np.random.default_rng(0)
    x = np.r_[rng.normal(0, 1, 300), rng.normal(4, 1, 300)]
    cps = ad.pelt(x)
    assert len(cps) == 1 and abs(cps[0] - 300) <= 3
    s = ad.BOCPD(hazard=300).score(pd.Series(x))
    assert 300 <= s.idxmax() <= 310


def test_regimes_and_regime_aware(compressor):
    d, lab, _ = compressor
    rm = ad.RegimeModel(columns=["speed"], offline="speed < 100", min_dwell=20).fit(d)
    r = rm.predict(d)
    assert (r[d["speed"] < 100] == -1).all() and rm.n_regimes_ >= 2
    cols = ["speed", "suction_p", "discharge_p_a", "discharge_t", "flow"]
    ra = ad.RegimeAware("pca", regime_columns=["speed"], offline="speed < 100", columns=cols)
    s = ra.fit(d.iloc[: len(d) // 2]).score(d)
    assert len(s) == len(d)


def test_setpoint_forecaster():
    rng = np.random.default_rng(0)
    idx = pd.date_range("2026-01-01", periods=400, freq="h")
    x = pd.Series(100 + np.r_[np.zeros(250), np.linspace(0, 20, 150)] + rng.normal(0, 0.5, 400), index=idx)
    f = ad.SetpointForecaster(high=125, horizon="48h")
    p = f.score(x)
    assert p.iloc[:240].max() < 0.1
    fc = f.forecast()
    assert fc["status"] in ("developing", "watch") and fc["slope_per_hour"] > 0.05


def test_spectral_change():
    rng = np.random.default_rng(0)
    t = np.sort(rng.uniform(0, 6 * 86400, 1800))
    per = np.where(t < 3 * 86400, 2400, 6000)
    y = 900 + 15 * np.sin(2 * np.pi * t / per) + rng.normal(0, 2, len(t))
    s = pd.Series(y, index=pd.to_datetime(t, unit="s"))
    sp = ad.SpectralChange(window="12h", step="2h", min_period="10min", max_period="4h").fit(s.iloc[:800])
    ws = sp.window_scores(s)
    assert ws["score"].iloc[:10].max() < 1 < ws["score"].iloc[-10:].min()


def test_alarm_logic_and_kpis():
    idx = pd.date_range("2026", periods=10, freq="s")
    x = pd.Series([0, 11, 9.5, 11, 9.5, 11, 5, 5, 5, 5], index=idx, dtype=float)
    assert len(alarms.alarm_events(x, 10)) == 3
    assert len(alarms.alarm_events(x, 10, deadband=2)) == 1
    log = pd.DataFrame({"timestamp": pd.date_range("2026", periods=100, freq="10s"), "tag": ["A"] * 100})
    k = alarms.alarm_kpis(log)
    assert k["peak_per_10min"] == 60 and k["chattering"][0]["tag"] == "A"


def test_loop_assessment():
    rng = np.random.default_rng(0)
    t = np.arange(10000)
    ix = pd.date_range("2026", periods=len(t), freq="s")
    pv = pd.Series(50 + 2 * np.sin(2 * np.pi * t / 100) + rng.normal(0, 0.1, len(t)), ix)
    op = pd.Series(50 + 10 * np.sin(2 * np.pi * (t - 25) / 100), ix)
    r = loops.assess_loop(pv, 50.0, op)
    assert r["osc_oscillating"] and abs(r["osc_period_s"] - 100) < 10


def test_asset_template_end_to_end(compressor):
    d, lab, _ = compressor
    assert {t["name"] for t in list_templates()} >= {"compressor", "esp", "pipeline"}
    tm = {"speed": "speed", "suction_p": "suction_p", "discharge_p": "discharge_p_a", "discharge_p_b": "discharge_p_b",
          "suction_t": "suction_t", "discharge_t": "discharge_t", "flow": "flow", "vibration": "vibration"}
    am = AssetMonitor("C1", "compressor", tm, setpoints={"discharge_t": {"high": 250}}, params={"min_speed": 300})
    am.fit(d.iloc[: len(d) // 2])
    rep = am.process(d.iloc[len(d) // 2:])
    assert rep["status"] in ("anomaly", "alarm", "developing", "watch", "normal")
    names = {m["name"] for f in rep["findings"] for m in f.get("signature_matches", [])}
    assert any("Valve" in n or "Instrument" in n for n in names)
    assert "discharge_t" in rep["forecasts"]


def test_metrics():
    y = np.array([0, 0, 1, 1, 1, 0, 0, 1, 0, 0], bool)
    p = np.array([0, 0, 0, 1, 0, 0, 0, 0, 0, 1], bool)
    assert metrics.point_adjust(y, p).sum() == 4
    ev = metrics.event_metrics(y, p)
    assert ev["event_recall"] == 0.5 and ev["event_precision"] == 0.5
    s = np.where(y, 2.0, 1.0)
    assert metrics.best_f1(y, s)["f1"] == 1.0


def test_registry_and_config_roundtrip():
    cat = ad.describe_detectors()
    names = {c["name"] for c in cat}
    assert {"pca", "kalman", "sensor_fusion", "spectral", "setpoint_forecast", "bocpd", "regime_aware"} <= names
    det = ad.create_detector({"name": "ensemble", "detectors": ["robust_z", {"name": "kalman"}]})
    assert len(det.detectors) == 2


def test_diagnose_first_mover(compressor):
    from anomaly.diagnose import tag_deviations

    d, lab, ev = compressor
    e = [x for x in ev if x["type"] == "stuck"][0]
    # stuck sensor itself barely moves; check that the function runs and orders by first deviation
    dev = tag_deviations(d, e["start"], e["end"])
    assert {"tag", "z_mean", "first_deviation"} <= set(dev.columns)
