import numpy as np
import pandas as pd

import anomaly as ad

COLS = ["speed", "suction_p", "discharge_p_a", "suction_t", "discharge_t", "flow"]


def _split(compressor):
    d, lab, _ = compressor
    op = d["speed"] > 300
    train = d.iloc[: len(d) // 2]
    train = train[train["speed"] > 300]
    return d, lab, op, train


def test_pca_spe_and_contributions(compressor):
    d, lab, op, train = _split(compressor)
    det = ad.PCADetector(statistic="spe").fit(train[COLS])
    s = det.score(d[COLS]).where(op, 0)
    assert s[lab["discharge_t"]].mean() > 3 * s[~lab["any"] & op].median()
    c = det.contributions(d[COLS])
    assert c.loc[lab["discharge_t"]].mean().idxmax() == "discharge_t"


def test_proxy_model_flags_process_fault(compressor):
    d, lab, op, train = _split(compressor)
    det = ad.ProxyModel(target="discharge_t", features=["speed", "suction_p", "suction_t", "discharge_p_a"])
    s = det.fit(train).score(d).where(op, 0)
    f = s > 5
    assert (f & lab["discharge_t"]).sum() > 0.5 * lab["discharge_t"].sum()
    assert (f & ~lab["any"]).sum() < 20


def test_sensor_fusion_isolates_drift(compressor):
    d, lab, op, train = _split(compressor)
    sf = ad.SensorFusionKalman(columns=["discharge_p_a", "discharge_p_b"]).fit(train)
    sens = sf.score_sensors(d)
    assert (sens["discharge_p_b"][lab["discharge_p_b"]] > 5).mean() > 0.6
    assert (sens["discharge_p_b"][~lab["any"] & op] > 5).mean() < 0.01
    assert abs(sf.calibration.loc["discharge_p_b", "gain"] - 0.995) < 0.01


def test_rls_proxy_streaming(compressor):
    d, lab, op, _ = _split(compressor)
    cols = ["speed", "suction_p", "suction_t", "discharge_p_a", "discharge_t"]
    s = ad.RLSProxy(target="discharge_t", columns=cols).score(d[cols]).where(op, 0)
    assert (s[lab["discharge_t"]] > 5).mean() > 0.3


def test_correlation_break():
    rng = np.random.default_rng(0)
    n = 3000
    a = np.cumsum(rng.normal(0, 1, n))
    b = a + rng.normal(0, 0.5, n)
    b[2000:2300] = rng.normal(0, 5, 300) + b[1999]  # relationship broken
    df = pd.DataFrame({"a": a, "b": b})
    s = ad.CorrelationBreak(window=100).fit(df.iloc[:1500]).score(df)
    assert s.iloc[2100:2300].mean() > 5 * max(s.iloc[200:1500].mean(), 0.1)


def test_streaming_mahalanobis_dict_updates():
    det = ad.StreamingMahalanobis(warmup=20)
    rng = np.random.default_rng(0)
    for _ in range(200):
        x = rng.normal(0, 1)
        det.update({"a": x, "b": x + rng.normal(0, 0.1)})
    normal = det.update({"a": 0.5, "b": 0.5})
    broken = det.update({"a": 2.0, "b": -2.0})
    assert broken > 5 > normal


def test_isolation_forest_and_mahalanobis_run(compressor):
    d, lab, op, train = _split(compressor)
    for det in (ad.IsolationForestDetector(n_estimators=50), ad.MahalanobisDetector()):
        s = det.fit(train[COLS]).score(d[COLS])
        assert s.notna().all() and len(s) == len(d)
