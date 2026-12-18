"""VUS metric, alert-budget thresholds, sub-sequence detectors, benchmark gate, fleet runner, lead-lag
screening, correlation break and module stability."""

from __future__ import annotations

import pkgutil

import numpy as np
import pandas as pd
import pytest

import sigint as sg
from sigint import metrics
from sigint.benchmarks.datasets import parse_tsbad_name, parse_ucr_name, tsbad_case, ucr_case
from sigint.benchmarks.run import check_against, gated_metrics, summarize
from sigint.thresholds import AlertRateThreshold, make_threshold
from sigint.utils import estimate_period


# ---------------------------------------------------------------------------- metrics
def _tsbad_reference_cases():
    """Same generator used to check the port against TSB-AD 1.5 ``RangeAUC_volume_opt``."""
    rng = np.random.default_rng(0)
    out = []
    for trial in range(2):
        n = 3000
        lab = np.zeros(n, int)
        for _ in range(rng.integers(1, 5)):
            a = rng.integers(0, n - 60)
            lab[a: a + rng.integers(1, 60)] = 1
        sc = rng.random(n) + lab * rng.random() * 1.5
        out.append((lab, sc, [0, 7][trial]))
    return out


def test_vus_matches_tsbad_reference_values():
    (l0, s0, w0), (l1, s1, w1) = _tsbad_reference_cases()
    v0 = metrics.vus(l0, s0, window=w0)
    v1 = metrics.vus(l1, s1, window=w1)
    assert v0["vus_pr"] == pytest.approx(0.992736, abs=1e-6) and v0["vus_roc"] == pytest.approx(0.99991, abs=1e-6)
    assert v1["vus_pr"] == pytest.approx(0.209324, abs=1e-6) and v1["vus_roc"] == pytest.approx(0.668226, abs=1e-6)


def test_vus_ranks_good_scores_above_random_and_handles_edge_cases():
    rng = np.random.default_rng(1)
    y = np.zeros(2000, bool)
    y[500:540] = y[1500:1510] = True
    good = y + rng.normal(0, 0.3, 2000)
    rand = rng.random(2000)
    assert metrics.vus(y, good, 20)["vus_pr"] > 0.8 > metrics.vus(y, rand, 20)["vus_pr"]
    assert np.isnan(metrics.vus(np.zeros(10), np.arange(10.0))["vus_pr"])
    with_nan = good.copy()
    with_nan[:5] = np.nan
    assert np.isfinite(metrics.vus(y, with_nan, 20)["vus_pr"])


def test_false_alerts_per_day_counts_events_outside_labels():
    idx = pd.date_range("2026-01-01", periods=1440 * 2, freq="1min")
    y = np.zeros(len(idx), bool)
    y[100:200] = True
    p = np.zeros(len(idx), bool)
    p[150:160] = True  # true alert
    p[1000:1005] = p[2000:2003] = True  # two false alerts
    assert metrics.false_alerts_per_day(y, p, idx) == pytest.approx(2 / ((2880 - 100) / 1440), rel=1e-3)
    assert np.isnan(metrics.false_alerts_per_day(y, p))
    out = metrics.evaluate(y, p.astype(float), threshold=0.5, index=idx)
    assert {"vus_pr", "false_alerts_per_day", "event_recall"} <= set(out)


def test_estimate_period():
    rng = np.random.default_rng(0)
    x = np.sin(np.arange(5000) * 2 * np.pi / 37) + rng.normal(0, 0.3, 5000)
    assert estimate_period(x) == 37
    assert estimate_period(rng.normal(size=5000)) in range(3, 304)
    assert estimate_period(np.ones(5)) == 125


# ---------------------------------------------------------------------------- alert budget
def _noisy(days=14, freq="10min", seed=0):
    idx = pd.date_range("2026-01-01", periods=int(pd.Timedelta(f"{days}D") / pd.Timedelta(freq)), freq=freq)
    return pd.Series(np.abs(np.random.default_rng(seed).standard_t(3, len(idx))), index=idx)


@pytest.mark.parametrize("per_day", [2.0, 1 / 7])
def test_alert_rate_threshold_meets_budget_on_fresh_normal_data(per_day):
    train, test = _noisy(seed=0), _noisy(days=60, seed=1)
    thr = AlertRateThreshold(per_day=per_day, merge_gap=3).calibrate(train)
    ev = sg.DetectionResult(scores=test, flags=test > thr).events(merge_gap=3)
    rate = len(ev) / 60
    assert rate <= max(3 * per_day, 0.1), (per_day, rate, thr)


def test_alert_rate_threshold_extrapolates_rare_budgets_with_a_tail_fit():
    from scipy.stats import t as student_t

    true = student_t.isf(1 / 60 / 144 / 2, 3)  # |t3| at 10-minute samples: one exceedance in 60 days
    thr = [AlertRateThreshold(per_day=1 / 60, merge_gap=3).calibrate(_noisy(seed=k)) for k in range(7)]
    assert 0.5 * true < np.median(thr) < 2 * true


def test_alert_rate_threshold_needs_time_or_samples_per_day():
    s = pd.Series(np.random.default_rng(0).random(500))
    with pytest.raises(ValueError):
        AlertRateThreshold().calibrate(s)
    assert AlertRateThreshold(samples_per_day=100).calibrate(s) > 0
    with pytest.raises(RuntimeError):
        AlertRateThreshold().compute(np.ones(3))
    t = make_threshold({"type": "alert_rate", "per_week": 2})
    assert isinstance(t, AlertRateThreshold) and t.per_day == pytest.approx(2 / 7)


def test_pipeline_calibrates_by_default_and_keeps_explicit_thresholds():
    s = _noisy()
    p = sg.Pipeline("robust_z").fit(s)
    assert p.calibrated_threshold is not None and p.current_threshold == p.calibrated_threshold.value_
    assert p.current_threshold >= sg.RollingRobustZ.default_threshold  # calibration only raises thresholds
    assert sg.Pipeline("robust_z", threshold=7.0).fit(s).current_threshold == 7.0
    assert sg.Pipeline("robust_z", alerts_per_day=None).fit(s).current_threshold == 5.0
    unfitted = sg.Pipeline("robust_z")
    assert unfitted.current_threshold == 5.0
    cfg = sg.Pipeline.from_config({"detector": "pca", "alerts_per_day": 1.0}).to_config()
    assert cfg["alerts_per_day"] == 1.0


# ---------------------------------------------------------------------------- sub-sequence detectors
@pytest.mark.parametrize("cls", [sg.SubsequencePCA, sg.SubsequenceIForest])
def test_subsequence_detectors_find_a_shape_anomaly(cls):
    rng = np.random.default_rng(0)
    t = np.arange(6000)
    x = np.sin(2 * np.pi * t / 50) + rng.normal(0, 0.05, len(t))
    x[4000:4050] = np.sign(np.sin(2 * np.pi * t[4000:4050] / 50))  # same amplitude, wrong shape
    s = pd.Series(x, index=pd.date_range("2026-01-01", periods=len(t), freq="1min"))
    det = cls(align="cover").fit(s.iloc[:3000])
    assert det.window_ == 50
    sc = det.score(s)
    assert sc.iloc[3990:4070].max() > sc.iloc[3000:3900].max()
    assert sc.iloc[3990:4070].max() > det.default_threshold


# ---------------------------------------------------------------------------- benchmark plumbing
def test_dataset_name_parsing_and_cases():
    assert parse_tsbad_name("001_NAB_id_1_Facility_tr_1007_1st_2014.csv") == {
        "source": "NAB", "n_train": 1007, "first_anomaly": 2014}
    assert parse_ucr_name("001_UCR_Anomaly_DISTORTED1sddb40_35000_52000_52620.txt")["anomaly_end"] == 52620
    csv = "Data,Label\n" + "\n".join(f"{i % 7},{int(40 <= i < 45)}" for i in range(100))
    c = tsbad_case("009_YAHOO_id_9_WebService_tr_30_1st_40.csv", csv.encode(), "tsbad_u")
    assert c.train.shape == (30, 1) and int(c.labels.sum()) == 5 and isinstance(c.test.index, pd.DatetimeIndex)
    u = ucr_case("002_UCR_Anomaly_x_20_51_60.txt", " ".join(map(str, range(100))).encode())
    assert u.labels.to_numpy().nonzero()[0].tolist() == list(range(50, 60))


def test_tsbad_case_with_anomaly_inside_train_prefix():
    def case(first, n=1000, tr=500):
        csv = "Data,Label\n" + "\n".join(f"{i % 7},{int(first <= i < first + 5)}" for i in range(n))
        return tsbad_case(f"010_X_id_1_S_tr_{tr}_1st_{first}.csv", csv.encode(), "tsbad_u")

    c = case(300)  # enough clean data before the anomaly: fit on it, score from the anomaly on
    assert len(c.train) == 300 and c.meta["n_train"] == 300 and c.meta["contaminated_train"]
    c = case(20)  # too little: fit on the prefix as TSB-AD does, score the whole series
    assert len(c.train) == 500 and c.meta["n_train"] == 0
    assert not case(700).meta["contaminated_train"] and case(700).meta["n_train"] == 500


def test_load_ucr_keeps_one_copy_of_each_series(tmp_path, monkeypatch):
    import zipfile

    from sigint.benchmarks.datasets import load_ucr

    z = tmp_path / "ucr.zip"
    with zipfile.ZipFile(z, "w") as f:
        body = " ".join(map(str, range(100)))
        f.writestr("A/introducingMERLIN/002_UCR_Anomaly_x_20_51_60.txt", body)
        f.writestr("A/UCR_Anomaly_FullData/002_UCR_Anomaly_x_20_51_60.txt", body)
        f.writestr("A/UCR_Anomaly_FullData/001_UCR_Anomaly_y_20_31_40.txt", body)
    monkeypatch.setenv("SIGINT_UCR_ZIP", str(z))
    assert [c.name for c in load_ucr()] == ["001_UCR_Anomaly_y_20_31_40", "002_UCR_Anomaly_x_20_51_60"]


def test_ucr_hit_and_centered_subsequence_and_auto_matrix_profile_window():
    from sigint.benchmarks.run import ucr_hit
    from sigint.detectors.subsequence import SubsequencePCA
    from sigint.detectors.univariate import MatrixProfileDiscord

    y = np.zeros(1000, bool)
    y[500:520] = True
    sc = np.zeros(1000)
    sc[610] = 1
    assert ucr_hit(y, sc) == 1.0
    sc[610], sc[700] = 0, 1
    assert ucr_hit(y, sc) == 0.0
    x = pd.Series(np.sin(np.arange(3000) * 2 * np.pi / 40))
    x.iloc[2000:2010] += 2
    s = SubsequencePCA(window=40, align="center").fit(x.iloc[:1500]).score(x)
    assert s.notna().all() and 1990 <= int(s.to_numpy().argmax()) <= 2030
    m = MatrixProfileDiscord(m=None).score(x)
    assert 1960 <= int(m.to_numpy().argmax()) <= 2050


def _bench_df():
    return pd.DataFrame([
        {"dataset": "synthetic", "case": "a", "detector": "pca", "vus_pr": 0.9, "auc_pr": 0.9,
         "false_alerts_per_day": 0.1, "best_f1_pa": 0.99},
        {"dataset": "skab", "case": "a", "detector": "pca", "vus_pr": 0.7, "auc_pr": 0.6,
         "false_alerts_per_day": 1.0, "best_f1_pa": 0.99},
        {"dataset": "skab", "case": "a", "detector": "random", "vus_pr": 0.5, "auc_pr": 0.5,
         "false_alerts_per_day": 0.0, "best_f1_pa": 0.99},
    ])


def test_summary_puts_public_benchmarks_first_and_hides_point_adjusted_f1():
    md = summarize(_bench_df())
    assert md.index("## skab") < md.index("## synthetic")
    assert "smoke test" in md and "best_f1_pa" not in md and "vus_pr" in md


def test_benchmark_gate_flags_regressions():
    base = gated_metrics(_bench_df())
    worse = _bench_df()
    worse.loc[1, "vus_pr"] = 0.6
    worse.loc[1, "false_alerts_per_day"] = 3.0
    problems = check_against(gated_metrics(worse), base, tolerance=0.02)
    assert any("vus_pr" in p for p in problems) and any("false_alerts" in p for p in problems)
    assert check_against(base, base) == []
    assert check_against({}, base)[0].endswith("missing from this run")


# ---------------------------------------------------------------------------- fleet
def _series(n=600, seed=0):
    idx = pd.date_range("2026-01-01", periods=n, freq="10min")
    return pd.Series(np.random.default_rng(seed).normal(size=n), index=idx, name="v")


def test_fleet_threads_with_memory_store_and_isolates_failures():
    data = {f"w{i}": _series(seed=i) for i in range(6)}
    fleet = sg.Fleet(sg.MemoryStore(), n_jobs=3, backend="thread")
    fit = fleet.fit({"detector": {"name": "robust_z", "params": {"window": 50}}},
                    {k: v.iloc[:400] for k, v in data.items()})
    assert fit.errors == {} and sorted(fleet.series_ids()) == sorted(data)
    new = {k: v.iloc[380:] for k, v in data.items()}
    new["w5"] = "not a frame"
    out = fleet.process(new)
    s = out.summary()
    assert list(s["series_id"]) == list(new) and set(out.errors) == {"w5"}
    assert (s.loc[s.ok, "points"] == 200).all()
    with pytest.raises(ValueError):
        sg.Fleet(sg.MemoryStore(), n_jobs=2, backend="process")


def _load_new(series_id: str) -> pd.Series:
    """Module-level loader: process pools pickle the function, so it cannot be a lambda."""
    return _series(seed=int(series_id[1:])).iloc[400:]


def test_fleet_processes_share_a_sqlite_store(tmp_path):
    url = f"sqlite:///{tmp_path / 'state.db'}"
    data = {f"w{i}": _series(seed=i) for i in range(4)}
    fleet = sg.Fleet(url, n_jobs=2)
    assert fleet.fit({k: "robust_z" for k in data}, {k: v.iloc[:400] for k, v in data.items()}).errors == {}
    out = fleet.process(_load_new)  # data loaded inside the workers
    assert out.errors == {} and out.summary()["points"].sum() == 4 * 200
    assert sg.Monitor("w0", store=sg.make_store(url)).state["n_processed"] == 200


# ---------------------------------------------------------------------------- discovery scaling
def test_lead_lag_screen_keeps_the_same_edges():
    from sigint.discovery import lead_lag

    rng = np.random.default_rng(0)
    n, cols = 6000, {}
    for u in range(20):
        e = rng.normal(size=n + 100)
        x = np.zeros(n + 100)
        for t in range(1, n + 100):
            x[t] = 0.98 * x[t - 1] + e[t]
        for j in range(9):
            lag = int(rng.integers(0, 40))
            cols[f"u{u}_{j}"] = x[100 - lag: 100 - lag + n] + rng.normal(size=n) * 0.5
    X = pd.DataFrame(cols, index=pd.date_range("2026-01-01", periods=n, freq="1min"))
    full = lead_lag(X, max_lag=60, min_corr=0.3, screen_above=None)
    fast = lead_lag(X, max_lag=60, min_corr=0.3, screen_above=100)
    key = lambda d: set(zip(d.source, d.target, d.lag, strict=True))  # noqa: E731
    assert len(full) > 100 and key(full) == key(fast)


# ---------------------------------------------------------------------------- correlation break
def test_correlation_break_both_directions_and_fast_path():
    rng = np.random.default_rng(0)
    n = 3000
    a = rng.normal(size=n).cumsum() * 0.1 + rng.normal(size=n)
    b = a + rng.normal(size=n) * 0.3
    c = rng.normal(size=n)
    c[2000:2300] = a[2000:2300] + rng.normal(size=300) * 0.3  # new coupling
    b[2500:2800] = rng.normal(size=300)  # broken relationship
    df = pd.DataFrame({"a": a, "b": b, "c": c}, index=pd.date_range("2026-01-01", periods=n, freq="1min"))
    both = sg.CorrelationBreak(window=60, min_abs_corr=0.0).fit(df.iloc[:1500])
    loss = sg.CorrelationBreak(window=60, min_abs_corr=0.0, direction="loss").fit(df.iloc[:1500])
    sb, sl = both.score(df), loss.score(df)
    assert sb.iloc[2050:2300].max() > 5 and sb.iloc[2550:2800].max() > 5
    assert sl.iloc[2550:2800].max() > 5
    ex = both.explain(df)
    assert "a~c" in ex and ex["a~c"].iloc[2050:2300].max() > ex["a~b"].iloc[2050:2300].max()
    top = sg.CorrelationBreak(window=60, min_abs_corr=0.0, combine="top", top_frac=0.5).fit(df.iloc[:1500])
    assert np.isfinite(top.score(df).iloc[100:]).all()


# ---------------------------------------------------------------------------- stability
def test_every_module_has_a_stability_tier():
    from sigint.stability import STABILITY, stability_table, tier

    mods = [m.name.removeprefix("sigint.") for m in pkgutil.walk_packages(sg.__path__, "sigint.")]
    packages = {"detectors", "connectors", "service", "benchmarks"}
    moved = {f"sigint_domains.{m}" for m in mods} & set(STABILITY)  # deprecated aliases of moved modules
    missing = [m for m in mods if m not in packages and f"sigint_domains.{m}" not in moved
               and not any(m == k or m.startswith(k + ".") for k in STABILITY)]
    assert missing == []
    import sigint_domains

    assert all(f"sigint_domains.{m}" in STABILITY for m in sigint_domains.MODULES)
    assert tier("sigint.leaks") == "experimental" and tier("scenarios.wells") == "beta"
    assert list(stability_table()["tier"].unique()) == ["stable", "beta", "experimental"]
