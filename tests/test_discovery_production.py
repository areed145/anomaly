"""Scenario simulators, process discovery, running condition, virtual well tests, metadata QC, detrend."""

import numpy as np
import pandas as pd
import pytest

from sigint import Pipeline
from sigint.discovery import discover, fit_fopdt, infer_running
from sigint.metadata_qc import apply_fixes, qc_mapping
from sigint.scenarios import SCENARIOS, corrupt_metadata, esp_wells, three_stage_compressor
from sigint_domains.production import infer_on_status, virtual_well_tests


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scenarios_have_truth_and_score(name):
    scn = SCENARIOS[name]()
    assert len(scn.data) > 100 and len(scn.truth) >= 3
    assert scn.data.index.is_monotonic_increasing
    # perfect detections (the truth itself, tagged) give full recall and no false events
    faults = scn.truth[scn.truth["kind"].isin(["fault", "data"])]
    ev = faults[["start", "end"]].copy()
    if "tags" in faults:
        ev["tag"] = [t[0] if isinstance(t, list | tuple) and len(t) else None for t in faults["tags"]]
        ev = ev.drop(columns="tag") if ev["tag"].isna().any() else ev
    r = scn.evaluate(ev)
    assert r["recall"] == 1.0 and r["false_events"] == 0


def test_fopdt_recovers_known_model():
    rng = np.random.default_rng(0)
    idx = pd.date_range("2026-01-01", periods=2000, freq="1min")
    u = pd.Series(np.repeat(rng.choice([0.0, 1.0, 2.0], 20), 100), index=idx)
    k, tau, theta = 2.0, 15.0, 5
    y = np.zeros(len(u))
    for i in range(1, len(u)):
        ui = u.iloc[i - 1 - theta] if i - 1 - theta >= 0 else 0.0
        y[i] = y[i - 1] + (k * ui - y[i - 1]) / tau
    y = pd.Series(y + rng.normal(0, 0.02, len(y)), index=idx)
    m = fit_fopdt(u, y)
    assert m["ok"] and abs(m["gain"] - k) / k < 0.15
    assert abs(m["tau_samples"] - tau) / tau < 0.3
    assert abs(m["deadtime_samples"] - theta) <= 2


def test_discover_and_running_condition():
    scn = three_stage_compressor(days_=4, freq="1min")
    d = scn.data
    pm = discover(d, n_models=5)
    assert len(pm.tags) == d.shape[1] and len(pm.units) >= 1
    assert pm.key_variables() is not None
    cfg = pm.suggest_monitors(max_proxies=2)
    assert cfg["monitors"]
    run = infer_running(d)
    assert run["rule"] is not None and run["down_fraction"] > 0


def test_infer_on_status_and_virtual_well_tests():
    rng = np.random.default_rng(1)
    idx = pd.date_range("2026-01-01", periods=24 * 60, freq="5min")
    wells = [f"W{i}" for i in range(4)]
    rates = np.array([100.0, 200.0, 300.0, 400.0])
    on = pd.DataFrame(1.0, index=idx, columns=wells)
    for i in range(len(wells)):  # one isolated shut-in per well
        s = 200 + 250 * i
        on.iloc[s:s + 36, i] = 0.0
    tp = pd.DataFrame(300 + rng.normal(0, 3, on.shape), index=idx, columns=wells) + (1 - on) * 400
    inferred = infer_on_status(tp)
    assert (inferred.round() == on).mean().mean() > 0.97
    fac = pd.Series(on.to_numpy() @ rates + rng.normal(0, 5, len(idx)), index=idx)
    res = virtual_well_tests(fac, inferred, freq="1h", step_freq="5min")
    est = res["wells"]["rate"].reindex(wells).to_numpy()
    assert np.all(np.abs(est - rates) / rates < 0.25)
    assert list(res["wells"].sort_values("rank").index[:1]) == ["W3"]


def test_metadata_qc_finds_injected_problems():
    scn = esp_wells()
    data, mapping, truth = corrupt_metadata(scn, seed=1)
    req = {t: sorted(set(g["attribute"])) for t, g in scn.hierarchy().groupby("template")}
    qc = qc_mapping(data, mapping, required=req)
    iss = qc["issues"]
    for _, tr in truth.iterrows():
        assert (iss["element"] == tr["element"]).any(), tr["problem"]
    m2, d2 = apply_fixes(mapping, data, iss, accept=iss.index[iss["check"].isin(["order", "units"])].tolist())
    left = qc_mapping(d2, m2, required=req)["issues"]
    assert not left["check"].isin(["order", "units"]).any()


def test_pipeline_detrend_removes_slow_drift():
    idx = pd.date_range("2026-01-01", periods=5000, freq="15min")
    rng = np.random.default_rng(2)
    base = np.linspace(0, 30, len(idx))
    df = pd.DataFrame({"a": base + rng.normal(0, 1, len(idx)), "b": rng.normal(0, 1, len(idx))}, index=idx)
    cfg = {"name": "mahalanobis", "params": {}}
    plain = Pipeline(cfg, threshold=6.0).fit(df.iloc[:1500]).detect(df.iloc[1500:])
    detr = Pipeline(cfg, threshold=6.0, detrend="2D").fit(df.iloc[:1500]).detect(df.iloc[1500:])
    assert detr.scores.abs().mean() < 0.5 < plain.scores.mean()
