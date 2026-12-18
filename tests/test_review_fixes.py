"""Regression tests for the gaps found in the December 2026 review: late tags, ensembles, shadow mode,
store leases, training-history screening, label feedback and provisional monitors."""

import numpy as np
import pandas as pd
import pytest

import sigint as sg


def _two_tags(n=3000, fault=(2960, 2985), seed=0):
    idx = pd.date_range("2026-01-01", periods=n, freq="1min", tz="UTC")
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({"a": rng.normal(size=n), "b": rng.normal(size=n)}, index=idx)
    if fault:
        df.loc[idx[fault[0]]:idx[fault[1]], "b"] += 12
    return df


def _late_run(max_wait, lag=45):
    df = _two_tags()
    p = sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}},
                    resample={"freq": "1min", "method": "time_weighted"})
    m = sg.Monitor("x", p, store=sg.MemoryStore(), max_wait=max_wait)
    m.fit(df.iloc[:2800])
    first = df.iloc[2800:].copy()
    first.loc[df.index[len(df) - lag]:, "b"] = np.nan  # tag b's interface is buffering
    r1 = m.process(first)
    r2 = m.process(df.iloc[len(df) - lag - 60:])  # the next run re-reads an hour and b has caught up
    return r1, r2


def test_fault_on_a_late_tag_is_scored_once_the_tag_catches_up():
    r1, r2 = _late_run("1h")
    assert r1.details["waiting_on"] == ["b"]
    assert int(r2.any_flag.sum()) > 20


def test_without_waiting_a_late_tag_fault_is_lost():
    r1, r2 = _late_run(None)
    assert int(r1.any_flag.sum()) + int(r2.any_flag.sum()) == 0
    assert r2.details["late_points"] > 0


def test_slow_polled_tag_does_not_hold_back_fast_tags():
    idx = pd.date_range("2026-01-01", periods=2000, freq="1min", tz="UTC")
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"fast": rng.normal(size=2000), "hourly": np.nan}, index=idx)
    df.loc[idx[::60], "hourly"] = rng.normal(size=len(idx[::60]))
    m = sg.Monitor("y", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore())
    m.fit(df.iloc[:1500])
    r = m.process(df.iloc[1500:])
    assert r.details["waiting_on"] == []
    assert r.scores.index.max() == idx[-1]


def test_max_wait_bounds_the_hold_back():
    df = _two_tags(fault=None)
    m = sg.Monitor("z", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore(),
                   max_wait="30min")
    m.fit(df.iloc[:2800])
    new = df.iloc[2800:].copy()
    new.loc[df.index[2900]:, "b"] = np.nan  # b dead for 100 minutes
    r = m.process(new)
    assert r.scores.index.max() == df.index[-1] - pd.Timedelta("30min")


# ---------------------------------------------------------------- leases


@pytest.mark.parametrize("kind", ["memory", "file", "sqlite"])
def test_store_lease_is_exclusive_and_lapses(tmp_path, kind):
    store = {"memory": sg.MemoryStore, "file": lambda: sg.FileStore(tmp_path / "s"),
             "sqlite": lambda: sg.SQLiteStore(tmp_path / "s.db")}[kind]()
    assert store.acquire("asset/A", "p1", ttl=60)
    assert store.acquire("asset/A", "p1", ttl=60)  # renew our own
    assert not store.acquire("asset/A", "p2", ttl=60)
    assert store.holder("asset/A") == "p1"
    store.release("asset/A", "p2")  # not ours: no effect
    assert not store.acquire("asset/A", "p2", ttl=60)
    store.release("asset/A", "p1")
    assert store.acquire("asset/A", "p2", ttl=0.01)
    import time
    time.sleep(0.05)
    assert store.acquire("asset/A", "p3", ttl=60)  # lapsed
    assert "asset/A" not in store.keys()


def test_sqlite_lease_is_shared_between_store_objects(tmp_path):
    a, b = sg.SQLiteStore(tmp_path / "s.db"), sg.SQLiteStore(tmp_path / "s.db", table="other")
    assert a.acquire("asset/A", "host:1", ttl=60)
    assert not b.acquire("asset/A", "host:2", ttl=60)


def test_runner_skips_an_asset_another_process_is_running(tmp_path):
    from sigint.assets import Asset, AssetRegistry
    from sigint.runner import FrameSource, Runner

    store = sg.SQLiteStore(tmp_path / "s.db")
    reg = AssetRegistry(sg.SQLiteStore(tmp_path / "s.db", table="assets"))
    reg.put(Asset(id="A", tags={"x": "x"}, status="active"))
    idx = pd.date_range("2026-01-01", periods=10, freq="1min", tz="UTC")
    r = Runner(reg, store, FrameSource(pd.DataFrame({"x": np.arange(10.0)}, index=idx)), workers=1)
    assert store.acquire("asset/A", "otherhost:99:1", ttl=60)
    rep = r.run_once(now=idx[-1])
    assert rep.busy == ["A"] and rep.failed == []
    assert "otherhost" in rep.rows[0]["note"]
    store.release("asset/A", "otherhost:99:1")
    assert r.run_once(now=idx[-1]).busy == []


def test_label_from_a_stale_monitor_object_keeps_the_runs_progress():
    store = sg.MemoryStore()
    df = _two_tags(fault=None)
    m = sg.Monitor("x", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=store)
    m.fit(df.iloc[:2000])
    console = sg.Monitor("x", store=store)  # loaded by the console before the scheduled run
    sg.Monitor("x", store=store).process(df.iloc[2000:2500])  # the scheduled run
    console.label(df.index[2100], df.index[2110], "false")
    again = sg.Monitor("x", store=store)
    assert again.state["watermark"] == df.index[2499]
    assert len(again.state["labels"]) == 1


# ---------------------------------------------------------------- screening the training history


def _history_with_fault(n=4 * 1440, fault=True, seed=3):
    idx = pd.date_range("2026-01-01", periods=n, freq="1min", tz="UTC")
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)
    df = pd.DataFrame({"x": x, "y": 0.9 * x + 0.3 * rng.normal(size=n)}, index=idx)
    if fault:
        df.iloc[2000:2090, 1] += 6.0  # a 90-minute fault inside the training history
    return df


@pytest.mark.parametrize("spec", [{"name": "mahalanobis"}, {"name": "pca"}])
def test_a_fault_in_the_history_does_not_blunt_the_monitor(spec):
    new = _history_with_fault(n=1440, fault=False, seed=9)
    new.iloc[600:690, 1] += 6.0  # the same fault again, after fitting

    def caught(fault=True, **kw):
        p = sg.Pipeline(spec, **kw).fit(_history_with_fault(fault=fault))
        return int(p.detect(new).any_flag.iloc[600:690].sum()), p

    clean, _ = caught(fault=False)
    screened, p = caught()
    unscreened, _ = caught(screen=False)
    assert p.screen_info["excluded"], p.screen_info
    assert screened == clean
    assert unscreened < clean


def test_screening_keeps_frequent_excursions_as_normal():
    df = _history_with_fault(fault=False)
    df.iloc[::200, 1] += 8.0  # a spike every 200 minutes is how this tag behaves
    p = sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}).fit(df)
    assert p.screen_info["excluded_share"] <= 0.05


def test_refit_leaves_out_windows_labelled_as_real_faults():
    df = _history_with_fault()
    m = sg.Monitor("lab", sg.Pipeline({"name": "mahalanobis"}, screen=False), store=sg.MemoryStore())
    m.label(df.index[1990], df.index[2100], "true")
    m.fit(df)
    blunt = sg.Pipeline({"name": "mahalanobis"}, screen=False).fit(df)
    new = _history_with_fault(n=1440, fault=False, seed=9)
    new.iloc[600:690, 1] += 6.0
    assert m.pipeline.detect(new).any_flag.sum() > blunt.detect(new).any_flag.sum()


# ---------------------------------------------------------------- label feedback


def _tuned_monitor(keep_recent=5000):
    df = _history_with_fault(fault=False)
    m = sg.Monitor("t", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore(),
                   keep_recent=keep_recent)
    m.fit(df.iloc[:3000])
    m.process(df.iloc[3000:])
    return m, df


def test_labels_keep_counting_after_their_scores_age_out():
    m, df = _tuned_monitor(keep_recent=200)
    cur = m.pipeline.current_threshold
    m.label(df.index[3100], df.index[3110], "false", peak=cur * 1.3)  # outside the 200 recent rows
    out = m.tune_threshold()
    assert out["changed"] and out["new_threshold"] == pytest.approx(cur * 1.3 * 1.05)


def test_one_huge_false_alarm_cannot_make_the_monitor_deaf():
    m, df = _tuned_monitor()
    cur = m.pipeline.current_threshold
    m.label(df.index[3100], df.index[3110], "false", peak=cur * 50)
    out = m.tune_threshold()
    assert out["capped"] and out["new_threshold"] == pytest.approx(cur * 2)


def test_real_events_win_a_conflict_and_the_budget_threshold_is_kept():
    m, df = _tuned_monitor()
    cur = m.pipeline.current_threshold
    m.label(df.index[3100], df.index[3110], "false", peak=cur * 1.6)
    m.label(df.index[3200], df.index[3210], "true", peak=cur * 1.4)
    out = m.tune_threshold()
    assert out["conflict"] and out["new_threshold"] < cur * 1.4
    m2 = sg.Monitor("t", store=m.store)
    assert m2.pipeline.threshold is None and m2.pipeline.calibrated_threshold.info_["tuned_from_labels"]
    assert m2.pipeline.current_threshold == pytest.approx(out["new_threshold"])


# ---------------------------------------------------------------- ensembles


def test_ensemble_scales_members_by_their_own_normal_scores():
    df = _history_with_fault(fault=False)
    ens = sg.create_detector({"name": "ensemble", "detectors": [{"name": "pca", "params": {"statistic": "spe"}},
                                                                 {"name": "mahalanobis"}]}).fit(df)
    m = ens.member_scores(df)
    q = m.quantile(0.995)
    assert ((q > 0.5) & (q < 2.0)).all(), q  # each member sits near 1 at its own 99.5th percentile
    old = sg.create_detector({"name": "ensemble", "scale": "default", "detectors": [
        {"name": "pca", "params": {"statistic": "spe"}}, {"name": "mahalanobis"}]}).fit(df)
    assert old.scales_ == [d.default_threshold for d in old.detectors]


# ---------------------------------------------------------------- provisional monitors


def test_short_history_gives_a_provisional_monitor_that_recalibrates_itself():
    df = _history_with_fault(n=10 * 1440, fault=False)
    got = []
    m = sg.Monitor("p", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore(),
                   alerts={"clear_after": "10min"}, sinks=[sg.alerts.CallbackSink(got.append)])
    m.fit(df.iloc[:1440])  # one day
    assert m.pipeline.provisional
    spikes = df.copy()
    spikes.iloc[3000:3010, 0] += 15
    r = m.process(spikes.iloc[1440:4000])
    assert r.details["provisional"] and len(r.details["events"]) and not got  # an event, but no alert
    for a in range(4000, 10 * 1440, 1440):
        m.process(df.iloc[a:a + 1440])
    assert not m.pipeline.provisional
    assert m.pipeline.calibrated_threshold.info_["from_live_scores"]
    assert sg.Monitor("p", store=m.store).pipeline.provisional is False


def test_long_history_is_not_provisional_and_opt_out_works():
    assert not sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}).fit(
        _history_with_fault(n=8 * 1440, fault=False)).provisional
    assert not sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}, min_history_days=0).fit(
        _history_with_fault(n=1440, fault=False)).provisional


# ---------------------------------------------------------------- shadow mode


def test_shadow_model_runs_beside_the_live_one_and_can_be_promoted():
    day = 1440
    df = _history_with_fault(n=11 * day, fault=False)
    shifted = df.copy()
    shifted.iloc[3 * day:, 1] = 0.5 * shifted.iloc[3 * day:, 0] + 0.3 * np.random.default_rng(5).normal(
        size=8 * day)  # a new, legitimate operating envelope from day 3
    got = []
    m = sg.Monitor("s", sg.Pipeline({"name": "mahalanobis"}, min_history_days=0), store=sg.MemoryStore(),
                   alerts={"clear_after": "10min"}, sinks=[sg.alerts.CallbackSink(got.append)])
    m.fit(df.iloc[:2 * day])
    m.process(shifted.iloc[2 * day:7 * day])
    m.start_shadow(shifted.iloc[3 * day:7 * day], note="refit after the envelope change")
    n_alerts = len(got)
    for a in range(7 * day, 11 * day, day // 2):
        m.process(shifted.iloc[a:a + day // 2])
    rep = m.shadow_report()
    assert rep["days"] >= 3.9 and rep["points"] > 5000
    assert rep["shadow"]["alarm_share"] < rep["live"]["alarm_share"]
    assert rep["recommendation"] == "promote", rep
    assert all(a.source == "s" for a in got[n_alerts:])  # the shadow raised nothing of its own
    old = m.pipeline
    m.promote_shadow()
    m2 = sg.Monitor("s", store=m.store)
    assert m2.pipeline is not old and m2.state["shadow"] is None and m2.state["history"]


def test_a_broken_shadow_never_stops_the_live_monitor():
    df = _history_with_fault(n=3 * 1440, fault=False)
    m = sg.Monitor("b", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore())
    m.fit(df.iloc[:1440])
    m.start_shadow(df.iloc[:1440], pipeline={"detector": "robust_z", "columns": ["x"]})
    m.state["shadow"]["pipeline"].columns = ["missing"]
    r = m.process(df.iloc[1440:])
    assert len(r.scores) and "error" in r.details["shadow"]
    assert m.shadow_report()["recommendation"] == "reject"


def test_runner_starts_a_shadow_when_a_monitor_drifts(monkeypatch):
    from sigint.assets import AssetRegistry, onboard
    from sigint.runner import FrameSource, Runner
    from sigint.scenarios import esp_wells
    from sigint.state import Monitor

    data = esp_wells(n_wells=1, days_=30).data
    reg, store = AssetRegistry(sg.MemoryStore()), sg.MemoryStore()
    onboard(data.loc[:"2026-01-20"], reg, store)
    monkeypatch.setattr(Monitor, "drift_report", lambda self: {"status": "drift"})
    r = Runner(reg, store, FrameSource(data), workers=1, auto_shadow=True, shadow_history="5D")
    rep = r.run_once(now="2026-01-21")
    row = rep.rows[0]
    assert row.get("shadow_started"), row
    a = reg.get(row["asset"])
    fitted = [m for m in a.monitors if m.status == "fitted" and m.name in row["shadow_started"]]
    assert Monitor(fitted[0].monitor_id, store=store).shadow_report()["status"] == "running"
    rep = r.run_once(now="2026-01-21 06:00")
    assert not rep.rows[0].get("shadow_started")  # one shadow at a time


def test_shadow_over_rest():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from sigint.service import core
    from sigint.service.app import create_app

    c = TestClient(create_app(core.MonitorService("memory://")))
    df = _history_with_fault(n=2 * 1440, fault=False)
    payload = lambda d: {"columns": {k: d[k].tolist() for k in d}, "timestamps": [t.isoformat() for t in d.index]}  # noqa: E731
    assert c.post("/monitors", json={"series_id": "r", "pipeline": {"detector": "mahalanobis"},
                                     "fit_data": payload(df.iloc[:1440])}).status_code == 201
    assert c.post("/monitors/r/shadow", json={"data": payload(df.iloc[:1440]), "note": "t"}).json()["status"] \
        == "running"
    c.post("/monitors/r/process", json={"data": payload(df.iloc[1440:])})
    rep = c.get("/monitors/r/shadow").json()
    assert rep["points"] > 0 and rep["recommendation"] in ("watch", "promote", "reject")
    assert c.post("/monitors/r/shadow/promote").status_code == 200
    assert c.get("/monitors/r/shadow").json()["status"] == "none"


# ---------------------------------------------------------------- root-cause ranking


def test_rank_causes_carries_the_largest_deviation_order_too():
    import warnings

    from sigint.diagnose import rank_causes
    from sigint.scenarios import SCENARIOS

    warnings.simplefilter("ignore")
    sc = SCENARIOS["instrument_air"]()
    e = sc.truth.dropna(subset=["cause"]).iloc[0]
    df = sc.data.select_dtypes("number")
    r = rank_causes(df, e.start, e.end, fit_window="3D")
    assert "deviation_rank" in r and r["deviation_rank"].notna().any()
    assert rank_causes(df, e.start, e.end, fit_window="3D", method="largest")["tag"].iloc[0] == e.cause


# ---------------------------------------------------------------- API key


def test_api_key_header_bearer_and_websocket_subprotocol(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from sigint.service import core
    from sigint.service.app import create_app, exposure_warning

    monkeypatch.setenv("SIGINT_API_KEY", "s3cret")
    c = TestClient(create_app(core.MonitorService("memory://")))
    assert c.get("/monitors").status_code == 401
    assert c.get("/monitors", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert c.get("/monitors", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert c.get("/monitors", headers={"Authorization": "Bearer nope"}).status_code == 401
    with c.websocket_connect("/monitors/x/ws", subprotocols=["sigint-key.s3cret"]) as ws:
        assert ws.accepted_subprotocol == "sigint-key.s3cret"
    assert exposure_warning("0.0.0.0") is None
    monkeypatch.delenv("SIGINT_API_KEY")
    assert exposure_warning("127.0.0.1") is None
    assert "SIGINT_API_KEY" in exposure_warning("0.0.0.0")


# ---------------------------------------------------------------- PI Web API replay


def test_pi_quirks_from_a_cassette():
    from pathlib import Path

    from sigint.connectors.pi_replay import ReplaySession
    from sigint.connectors.pi_webapi import PIWebAPIClient

    s = ReplaySession(Path(__file__).parent / "data" / "pi_quirks.jsonl")
    pi = PIWebAPIClient("https://pi.recorded/piwebapi", session=s, retries=0)
    tags = ["\\\\PISRV\\P1.SUCT_P", "\\\\PISRV\\P1.STATE", "\\\\PISRV\\GONE"]
    df = pi.recorded_frame(tags, pd.Timestamp("2026-03-08 09:55"), pd.Timestamp("2026-03-08 10:05"))
    p = df["\\\\PISRV\\P1.SUCT_P"].dropna()
    assert list(p) == [101.5, 101.7, 102.0]  # system state, Good=false and "Bad Input" are gaps, not zeros
    assert p.index[1] == pd.Timestamp("2026-03-08 09:59:00.25", tz="UTC")
    state = df["\\\\PISRV\\P1.STATE"].dropna()
    assert list(state) == [1.0, 0.0]  # a digital state set reads as its codes
    assert "\\\\PISRV\\GONE" not in df and "not found" in df.attrs["errors"]["\\\\PISRV\\GONE"][0]
    # a naive time is sent as UTC with a Z, never as the server's local time
    assert any("startTime=2026-03-08T09%3A55%3A00.000000Z" in r for r in s.requests)


def test_pi_every_tag_failing_is_a_read_error_not_no_data():
    from sigint.connectors.pi_replay import ReplaySession
    from sigint.connectors.pi_webapi import PIWebAPIClient, PIWebAPIError

    rows = [{"key": "GET /points?path=%5CX&selectedFields=WebId", "body": {"WebId": "X"}},
            {"key": "GET /streamsets/recorded?endTime=%2A&maxCount=150000&startTime=%2A-1d&webId=X", "status": 207,
             "body": {"Items": [{"WebId": "X", "Exception": {"Errors": ["no access"]}}]}}]
    pi = PIWebAPIClient("https://pi.recorded/piwebapi", session=ReplaySession(entries=rows), retries=0)
    with pytest.raises(PIWebAPIError, match="no access"):
        pi.recorded_frame(["\\X"])


def test_record_then_replay_round_trip(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from sigint.connectors.pi_replay import RecordingSession, ReplaySession
    from sigint.connectors.pi_sim import PISimulator
    from sigint.connectors.pi_webapi import PIWebAPIClient

    now = pd.Timestamp("2026-03-01 12:00", tz="UTC")
    idx = pd.date_range(now - pd.Timedelta("2h"), now, freq="1min")
    d = pd.DataFrame({"W1.p": np.arange(len(idx), dtype=float)}, index=idx)
    h = pd.DataFrame([{"element": "W1", "template": "Well", "attribute": "p", "tag": "W1.p"}])
    sim = PISimulator(d, h, clock=lambda: now)
    cassette = tmp_path / "c.jsonl"
    live = PIWebAPIClient("http://testserver/piwebapi", session=RecordingSession(TestClient(sim.app()), cassette))
    tag = live.af_hierarchy()["tag"].iloc[0]
    a = live.recorded_frame([tag], now - pd.Timedelta("1h"), now)
    assert "testserver" not in cassette.read_text()
    replay = PIWebAPIClient("https://pi.recorded/piwebapi", session=ReplaySession(cassette))
    b = replay.recorded_frame([tag], now - pd.Timedelta("1h"), now)
    pd.testing.assert_frame_equal(a, b)


# ---------------------------------------------------------------- domain modules moved out of the core


def test_domain_modules_live_in_sigint_domains_and_old_paths_warn():
    import importlib
    import sys

    import sigint
    import sigint_domains.production as prod

    assert sigint.virtual_well_tests is prod.virtual_well_tests
    sys.modules.pop("sigint.leaks", None)
    with pytest.warns(DeprecationWarning, match="sigint_domains.leaks"):
        old = importlib.import_module("sigint.leaks")
    assert old is importlib.import_module("sigint_domains.leaks")
    core = [m for m in sys.modules if m.startswith("sigint.") and m.split(".")[1] in
            ("production", "deferment", "energy", "emissions", "flow_assurance", "air", "batch")]
    assert not core  # importing sigint itself loads none of them
