import pickle

import numpy as np
import pandas as pd

import sigint as sg


def _chunks(df, size, overlap=0):
    for i in range(0, len(df), size):
        yield df.iloc[max(0, i - overlap): i + size]


def test_streaming_incremental_equals_batch(spiky):
    batch = sg.StreamingEWMA(halflife=50).score(spiky)
    m = sg.Monitor("s", {"detector": {"name": "streaming_ewma", "params": {"halflife": 50}}})
    parts = [m.process(c).scores for c in _chunks(spiky, 250, overlap=40)]
    inc = pd.concat(parts)
    assert inc.index.is_unique and len(inc) == len(spiky)
    np.testing.assert_allclose(inc.to_numpy(), batch.to_numpy(), equal_nan=True)


def test_batch_detector_incremental_matches(spiky):
    det = {"detector": {"name": "robust_z", "params": {"window": 120}}}
    batch = sg.Pipeline.from_config(det).score(spiky).iloc[:, 0] if False else \
        sg.Pipeline.from_config(det).score(spiky)
    batch = batch.iloc[:, 0] if isinstance(batch, pd.DataFrame) else batch
    m = sg.Monitor("s", det, lookback=400)
    inc = pd.concat([m.process(c).scores for c in _chunks(spiky, 300, overlap=30)])
    inc = inc.iloc[:, 0] if isinstance(inc, pd.DataFrame) else inc
    np.testing.assert_allclose(inc.to_numpy(), batch.reindex(inc.index).to_numpy(), equal_nan=True)


def test_state_survives_restart(tmp_path, spiky):
    for store in (sg.SQLiteStore(tmp_path / "s.db"), sg.FileStore(tmp_path / "files")):
        m = sg.Monitor("well/1", {"detector": "kalman"}, store=store)
        m.process(spiky.iloc[:1000])
        m2 = sg.Monitor("well/1", store=store)  # new process, same store
        r = m2.process(spiky.iloc[900:2000])
        assert r.scores.index[0] == spiky.index[1000]
        assert m2.state["n_processed"] == 2000
        assert "well/1" in store.keys()


def test_resampled_monitor_emits_complete_bins_once():
    rng = np.random.default_rng(0)
    t = np.sort(rng.uniform(0, 6 * 3600, 3000))
    s = pd.Series(rng.normal(0, 1, 3000), index=pd.to_datetime(t, unit="s"))
    m = sg.Monitor("r", {"detector": "streaming_ewma", "resample": {"freq": "1min"}})
    out = [m.process(c).scores for c in _chunks(s, 400)]
    idx = pd.concat(out).index
    assert idx.is_unique and (idx.to_series().diff().dropna() == pd.Timedelta("1min")).all()


def test_streaming_state_json_roundtrip(spiky):
    import json

    for cls in (sg.StreamingEWMA, sg.StreamingRobustZ, sg.StreamingCUSUM, sg.KalmanDetector, sg.BOCPD):
        a = cls()
        a.score(spiky.iloc[:1500])
        b = cls()
        b.set_state(json.loads(json.dumps(a.get_state())))
        np.testing.assert_allclose(a.score(spiky.iloc[1500:]).to_numpy(), b.score(spiky.iloc[1500:]).to_numpy(),
                                   equal_nan=True)


def test_pickle_fitted(compressor):
    d, _, _ = compressor
    det = sg.PCADetector().fit(d.iloc[:2000])
    det2 = pickle.loads(pickle.dumps(det))
    pd.testing.assert_series_equal(det.score(d.iloc[:100]), det2.score(d.iloc[:100]))


def test_pipeline_operating_and_suppress(compressor):
    d, _, _ = compressor
    p = sg.Pipeline.from_config({"detector": {"name": "robust_z", "params": {"window": "1h"}}, "columns": ["flow"],
                                 "operating": "speed > 300",
                                 "suppress": [{"start": str(d.index[100]), "end": str(d.index[200])}]})
    s = p.score(d)
    s = s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s
    assert (s[d["speed"] <= 300] == 0).all()
    assert (s.iloc[100:201] == 0).all()


def test_alerts_lifecycle_and_feedback(spiky):
    got = []
    m = sg.Monitor("a", {"detector": {"name": "robust_z", "params": {"window": 120}}, "min_history_days": 0},
                   alerts={"clear_after": "5min"}, sinks=[sg.alerts.CallbackSink(got.append)])
    m.fit(spiky.iloc[:300])
    for c in _chunks(spiky.iloc[300:], 200):
        m.process(c)
    opens = [a for a in got if a.transition == "open"]
    closes = [a for a in got if a.transition == "close"]
    assert len(opens) == 3 and len(closes) == 3
    m.label(opens[0].start, closes[0].end, "false")
    tuned = m.tune_threshold()
    assert tuned["new_threshold"] > tuned["old_threshold"]
    assert m.drift_report()["status"] in ("ok", "warn", "drift")


def test_events_found_across_short_batches():
    """A fault longer than min_duration is found even when every batch is shorter than min_duration."""
    import numpy as np
    import pandas as pd

    from sigint import Monitor, Pipeline
    from sigint.state import MemoryStore

    idx = pd.date_range("2026-01-01", periods=600, freq="30s")
    x = pd.Series(np.random.default_rng(0).normal(0, 1, len(idx)), index=idx, name="x")
    x.iloc[400:440] += 25  # 20 minutes of fault
    p = Pipeline({"name": "robust_z", "params": {"window": "1h"}}, threshold=5.0,
                 events={"merge_gap": "5min", "min_duration": "2min"})
    mon = Monitor("s", p, store=MemoryStore())
    mon.fit(x.iloc[:300])
    found = []
    for i in range(300, 600, 2):  # 2 points (30 s) per run
        ev = mon.process(x.iloc[i:i + 2]).details.get("events")
        if ev is not None and len(ev):
            found.append(ev)
    assert found, "the fault was never reported"
    first = pd.Timestamp(found[0]["start"].iloc[0])
    assert idx[400] <= first <= idx[404]
