"""Versioned, pickle-free state: every detector round-trips; unsafe input is refused."""

from __future__ import annotations

import json
import pickle
import zlib

import numpy as np
import pandas as pd
import pytest

import sigint as sg
from sigint import serialization as ser
from sigint.registry import REGISTRY, create_detector

SPECIAL = {"spectral": {"window": "2h", "step": "30min"}, "proxy": {"target": "a"}, "rls_proxy": {"target": "a"},
           "setpoint_forecast": {"high": 1e9},
           "ensemble": {"detectors": [create_detector("robust_z"), create_detector("pca")]}}
FRAME_INPUT = {"proxy", "rls_proxy", "sensor_fusion", "regime_aware", "ensemble"}


@pytest.fixture(scope="module")
def frame():
    rng = np.random.default_rng(0)
    n = 1200
    base = rng.normal(size=n).cumsum() * 0.05
    idx = pd.date_range("2026-01-01", periods=n, freq="1min", tz="UTC")
    return pd.DataFrame({"a": base + rng.normal(size=n) * 0.2, "b": 2 * base + rng.normal(size=n) * 0.2,
                         "c": rng.normal(size=n)}, index=idx)


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_registered_detector_round_trips(name, frame):
    cls = REGISTRY[name]
    det = cls(**SPECIAL.get(name, {}))
    X = frame if cls.multivariate or name in FRAME_INPUT else frame["a"]
    det.fit(X.iloc[:800])
    det2 = ser.loads(ser.dumps(det))
    a, b = det.score(X.iloc[800:]), det2.score(X.iloc[800:])
    a = a.max(axis=1) if isinstance(a, pd.DataFrame) else a
    b = b.max(axis=1) if isinstance(b, pd.DataFrame) else b
    np.testing.assert_allclose(a.to_numpy(float), b.to_numpy(float), equal_nan=True)


def test_values_round_trip():
    idx = pd.date_range("2026-01-01", periods=3, freq="1h", tz="America/Chicago")
    obj = {
        "df": pd.DataFrame({"x": [1.0, np.nan, 3.0], "s": ["a", None, "c"], "t": idx}, index=idx),
        "s": pd.Series([True, False, True], index=pd.RangeIndex(3), name="flag"),
        "nested": [(1, 2.5, "x"), {3, 4}, frozenset({"k"}), b"raw", None],
        "td": pd.Timedelta("15min"), "ts": pd.Timestamp("2026-01-01", tz="UTC"), "nat": pd.NaT,
        "arr": np.arange(6, dtype="float32").reshape(2, 3), "np": np.int16(7), "int_keys": {1: "a", (2, 3): "b"},
    }
    out = ser.loads(ser.dumps(obj))
    pd.testing.assert_frame_equal(out["df"], obj["df"])
    pd.testing.assert_series_equal(out["s"], obj["s"])
    assert out["nested"] == obj["nested"] and out["td"] == obj["td"] and out["ts"] == obj["ts"]
    assert out["nat"] is pd.NaT and out["arr"].dtype == np.float32 and out["np"] == 7 and out["int_keys"] == obj["int_keys"]


def test_monitor_state_is_not_pickle_and_survives_reload(frame):
    store = sg.MemoryStore()
    mon = sg.Monitor("m", {"detector": "pca"}, store=store, alerts={"clear_after": "30min"})
    mon.fit(frame.iloc[:800])
    mon.process(frame.iloc[800:1000])
    raw = store.get("m")
    assert raw.startswith(ser.MAGIC) and not ser.is_legacy_pickle(raw)
    again = sg.Monitor("m", store=store)
    r = again.process(frame.iloc[1000:])
    assert len(r.scores) == 200 and again.state["n_processed"] == 400


def test_legacy_pickle_refused_unless_trusted_and_migrated(frame):
    store = sg.MemoryStore()
    p = sg.Pipeline("robust_z")
    store.put("old", pickle.dumps({"pipeline": p, "tail": None, "watermark": None, "lookback": 200,
                                   "n_processed": 0, "created": 0.0, "updated": None}))
    with pytest.raises(ser.LegacyPickleError):
        sg.Monitor("old", store=store)
    assert sg.migrate_store(store) == {"old": "migrated"}
    assert sg.Monitor("old", store=store).pipeline.detector.name == "robust_z"
    assert sg.migrate_store(store) == {"old": "current"}


def _blob(tree, version=ser.FORMAT_VERSION):
    payload = {"format": "sigint-state", "version": version, "written_by": {}, "data": tree}
    return ser.MAGIC + zlib.compress(json.dumps(payload).encode())


@pytest.mark.parametrize("path", ["os:system", "subprocess:Popen", "builtins:eval", "pickle:loads",
                                  "pandas:read_pickle", "numpy:load", "sigint.serialization:loads",
                                  "sigint:__builtins__"])
def test_unknown_or_unsafe_classes_are_refused(path):
    with pytest.raises(ser.SerializationError):
        ser.loads(_blob({"__obj__": path, "state": {"__dict__": []}}))
    with pytest.raises(ser.SerializationError):
        ser.loads(_blob({"__cls__": path}))


def test_functions_newer_formats_and_garbage_are_refused():
    with pytest.raises(ser.SerializationError):
        ser.dumps({"f": lambda x: x})
    with pytest.raises(ser.SerializationError, match="newer"):
        ser.loads(_blob(1, version=ser.FORMAT_VERSION + 1))
    with pytest.raises(ser.SerializationError):
        ser.loads(b"garbage")
    with pytest.raises(ser.SerializationError):
        ser.loads(ser.MAGIC + b"not zlib")


def test_detector_save_load(tmp_path, frame):
    det = sg.IsolationForestDetector(n_estimators=20).fit(frame.iloc[:800])
    det.save(tmp_path / "m.sig")
    again = sg.BaseDetector.load(tmp_path / "m.sig")
    np.testing.assert_allclose(det.score(frame).to_numpy(), again.score(frame).to_numpy())
    (tmp_path / "old.pkl").write_bytes(pickle.dumps(det))
    with pytest.raises(ser.LegacyPickleError):
        sg.BaseDetector.load(tmp_path / "old.pkl")
    assert sg.BaseDetector.load(tmp_path / "old.pkl", allow_pickle=True).n_estimators == 20
