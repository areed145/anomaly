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


@pytest.mark.parametrize("spec", [{"name": "robust_z", "params": {"window": "2h"}}, {"name": "mahalanobis"},
                                  {"name": "pca"}])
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


def test_rolling_warm_up_does_not_set_the_threshold():
    p = sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}).fit(_history_with_fault(fault=False))
    assert p.current_threshold < 6.0  # the first minutes of a 2h window spike to ~13 on this data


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
