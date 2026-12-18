import pandas as pd

from sigint.scenarios import batch_reactor, compressor_fleet, instrument_air
from sigint.templates import AssetMonitor, list_templates
from sigint_domains.air import baseline_demand, delivered_air, dryer_check, leak_cost, load_cycles, spare_capacity
from sigint_domains.batch import (
    align,
    batch_features,
    batch_mspc,
    batches_from_tag,
    feature_drift,
    golden_envelope,
    score_batches,
)


def test_instrument_air_analytics():
    s = instrument_air(days_=12)
    d = s.data
    cyc = load_cycles(d["C1.load"], freq="1D")
    assert 0.6 < cyc["duty"].iloc[0] < 0.85 and cyc["starts_per_h"].iloc[0] > 5
    made = delivered_air({"C1": d["C1.load"], "C2": d["C2.load"]}, s.meta["capacity"])
    assert abs(made.loc[:"2026-03-04"].mean() - d["HDR.flow"].loc[:"2026-03-04"].mean() * 1.14) < 25
    floor = baseline_demand(d["HDR.flow"])
    assert floor.loc["2026-03-12"].max() > floor.loc["2026-03-03"].max() + 40  # the leak grows
    sp = spare_capacity(d["HDR.flow"] * 1.14, s.meta["capacity"])
    assert sp["margin"].loc[:"2026-03-04"].min() > 0 and sp["margin"].loc["2026-03-12"].min() < 0
    dry = dryer_check(d["DRY.dew_point"], tower=d["DRY.tower"], switch_every="5min")
    assert dry["summary"]["n_stalls"] == 1 and dry["stalls"]["start"].iloc[0] < dry["excursions"]["start"].iloc[0]
    assert round(leak_cost(100)["kw"]) == 20


def test_batch_envelope_and_drift():
    s = batch_reactor(n_batches=36)
    d, m = s.data, s.meta
    tags = ["R.temp", "R.pressure", "R.level", "J.temp", "J.valve", "A.power"]
    b = batches_from_tag(d["B.batch_id"], phase=d["B.phase"])
    assert b["batch"].nunique() == 36 and set(b["phase"]) == {1, 2, 3, 4, 5}
    al = align(d[tags], b, n_points=20)
    env = golden_envelope(al, good=m["reference_a"], k=4, min_sd=1.0)
    a_batches = [f"B{i:04d}" for i in range(16, 25)]
    sc = score_batches(al[al.index.get_level_values("batch").isin(a_batches)], env, k=4)
    assert sc.loc["B0018", "flagged"] and sc.loc["B0018", "max_abs_z"] == sc["max_abs_z"].max()
    f = batch_features(d[tags], b)
    fb = f[[int(x[1:]) >= 25 for x in f.index]]
    dr = feature_drift(fb, m["reference_b"], h=8)
    assert "2:duration_h" in set(dr["feature"])
    fa = f[[int(x[1:]) < 25 for x in f.index]]
    fa = fa[[c for c in fa.columns if c.endswith((":duration_h", ":mean"))]]
    assert batch_mspc(fa, m["reference_a"]).loc["B0018", "flagged"]


def test_compressor_type_templates():
    names = {t["name"] for t in list_templates()}
    assert {"reciprocating_compressor", "screw_compressor", "oil_free_screw", "centrifugal_compressor",
            "air_compressor"} <= names
    s = compressor_fleet(days_=10)
    d = s.data
    a = AssetMonitor("C-301", "centrifugal_compressor", {
        "speed": "C.speed", "flow": "C.flow", "suction_p": "C.suction_p", "discharge_p": "C.discharge_p",
        "recycle": "C.recycle"}, params=s.meta["surge"])
    fr = a.frame(d)
    assert 0.3 < fr["surge_margin"].iloc[:1000].median() < 0.45
    assert fr["surge_margin"].loc["2026-04-15 12:00":].median() < 0.2
    r = AssetMonitor("R-101", "reciprocating_compressor", {
        "speed": "R.speed", "suction_p": "R.suction_p", "discharge_p": "R.discharge_p",
        "discharge_t": "R.discharge_t", "rod_load": "R.rod_load"}, params={"rod_load_watch": 95})
    assert r.pipelines()["rod_load"]["detector"]["params"]["high"] == 95
    assert isinstance(pd.Timestamp(s.truth["start"].min()), pd.Timestamp)
