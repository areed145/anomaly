"""PI Web API and Kusto connectors against fake transports (no server or Azure SDK needed)."""

from __future__ import annotations

import sys
import types
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import pytest

from sigint.connectors.pi_webapi import PIWebAPIClient, PIWebAPIError

BASE = "https://pi.test/piwebapi"


class FakeResponse:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload or {}
        self.status_code = status
        self.text = text

    def json(self):
        return self._payload


def item(t, v, good=True):
    return {"Timestamp": pd.Timestamp(t).isoformat(), "Value": v, "Good": good}


class FakePI:
    """A tiny in-memory PI Web API: points with recorded values, honouring maxCount and time ranges."""

    def __init__(self, data: dict[str, list[dict]]):
        self.data = data  # path -> items
        self.wid = {p: f"W{i}" for i, p in enumerate(data)}
        self.path_of = {w: p for p, w in self.wid.items()}
        self.calls: list[tuple] = []
        self.posts: list[tuple] = []
        self.fail_next: list[FakeResponse | Exception] = []
        self.headers: dict = {}
        self.verify = True
        self.auth = None
        self.reverse_streamsets = False

    def _range(self, path, start, end, max_count):
        a, b = pd.Timestamp(start), pd.Timestamp(end)
        a = a.tz_localize("UTC") if a.tzinfo is None else a
        b = b.tz_localize("UTC") if b.tzinfo is None else b
        items = [it for it in self.data[path] if a <= pd.Timestamp(it["Timestamp"]) <= b]
        return items[: int(max_count)]

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.fail_next:
            f = self.fail_next.pop(0)
            if isinstance(f, Exception):
                raise f
            return f
        path = urlparse(url).path.replace("/piwebapi/", "")
        p = dict(params) if isinstance(params, dict) else {}
        if path == "points":
            return FakeResponse({"WebId": self.wid[p["path"]]})
        if path.startswith("streams/") and path.endswith("/recorded"):
            tag = self.path_of[path.split("/")[1]]
            return FakeResponse({"Items": self._range(tag, p["startTime"], p["endTime"], p["maxCount"])})
        if path.startswith("streams/") and path.endswith("/interpolated"):
            tag = self.path_of[path.split("/")[1]]
            return FakeResponse({"Items": self.data[tag]})
        if path.startswith("streams/") and path.endswith("/summary"):
            tag = self.path_of[path.split("/")[1]]
            return FakeResponse({"Items": [{"Type": "Average", "Value": it} for it in self.data[tag]]})
        if path == "streamsets/recorded":
            pl = list(params)
            wids = [v for k, v in pl if k == "webId"]
            q = {k: v for k, v in pl if k != "webId"}
            out = [{"WebId": w, "Items": self._range(self.path_of[w], q["startTime"], q["endTime"], q["maxCount"])}
                   for w in wids]
            return FakeResponse({"Items": out[::-1] if self.reverse_streamsets else out})
        if path == "streamsets/value":
            wids = [v for k, v in params if k == "webId"]
            return FakeResponse({"Items": [{"WebId": w, "Value": self.data[self.path_of[w]][-1]} for w in wids]})
        return FakeResponse(status=404, text="not found")

    def post(self, url, json=None, params=None, timeout=None):
        self.posts.append((url, json, params))
        return FakeResponse({})


def minutes(start, n, f=lambda i: float(i)):
    t0 = pd.Timestamp(start, tz="UTC")
    return [item(t0 + pd.Timedelta(minutes=i), f(i)) for i in range(n)]


@pytest.fixture
def pi():
    data = {
        r"\\SRV\A": minutes("2026-01-01", 50),
        r"\\SRV\B": minutes("2026-01-01", 50, lambda i: 100.0 + i),
    }
    data[r"\\SRV\A"][3] = item(data[r"\\SRV\A"][3]["Timestamp"], {"Name": "I/O Timeout", "IsSystem": True})
    data[r"\\SRV\A"][4]["Good"] = False
    fake = FakePI(data)
    return PIWebAPIClient(BASE, session=fake, max_count=20, backoff=0.0), fake


def test_recorded_pages_and_cleans_states(pi):
    client, fake = pi
    s = client.recorded(r"\\SRV\A", "2026-01-01", "2026-01-02")
    assert len(s) == 50 and s.index.is_monotonic_increasing
    assert np.isnan(s.iloc[3]) and np.isnan(s.iloc[4]) and s.iloc[5] == 5.0
    pages = [c for c in fake.calls if c[0].endswith("/recorded")]
    assert len(pages) == 3  # 20 + 20 + 10 with max_count=20


def test_webids_are_cached(pi):
    client, fake = pi
    client.recorded(r"\\SRV\A", "2026-01-01", "2026-01-02")
    client.interpolated(r"\\SRV\A")
    assert sum(1 for u, _ in fake.calls if u.endswith("/points")) == 1


def test_recorded_frame_matches_items_by_webid_and_falls_back_when_truncated(pi):
    client, fake = pi
    fake.reverse_streamsets = True  # the server answers in a different order than asked
    df = client.recorded_frame([r"\\SRV\A", r"\\SRV\B"], "2026-01-01", "2026-01-02")
    assert list(df.columns) == [r"\\SRV\A", r"\\SRV\B"]
    assert df[r"\\SRV\B"].dropna().iloc[0] == 100.0
    assert len(df) == 50  # truncated streamset (max_count=20) fell back to paged single-tag reads


def test_summary_current_and_write_back(pi):
    client, fake = pi
    assert len(client.summary(r"\\SRV\B")) == 50
    cur = client.current([r"\\SRV\A", r"\\SRV\B"])
    assert cur[r"\\SRV\B"][1] == 149.0
    s = pd.Series(np.arange(25_000, dtype=float), index=pd.date_range("2026-01-01", periods=25_000, freq="1s"))
    client.write_series(r"\\SRV\A", s)
    assert len(fake.posts) == 3 and fake.posts[0][2] == {"bufferOption": "Buffer"}
    client.write_value(r"\\SRV\A", 1.5, "2026-01-01")
    assert fake.posts[-1][1]["Value"] == 1.5


def test_retries_transient_errors_but_not_client_errors(pi):
    client, fake = pi
    fake.fail_next = [ConnectionError("reset"), FakeResponse(status=503, text="busy")]
    assert len(client.recorded(r"\\SRV\B", "2026-01-01", "2026-01-01 00:10")) == 11
    fake.fail_next = [FakeResponse(status=403, text="denied")]
    with pytest.raises(PIWebAPIError, match="403"):
        client._get("dataservers")
    client.retries = 1
    fake.fail_next = [FakeResponse(status=500), FakeResponse(status=500)]
    with pytest.raises(PIWebAPIError, match="500"):
        client._get("dataservers")


def test_poll_delivers_late_buffered_values_once():
    t0 = pd.Timestamp("2026-01-01", tz="UTC")
    fast = minutes("2026-01-01", 30)
    slow = minutes("2026-01-01", 10)  # B's interface goes silent after 10 minutes (comms outage)
    fake = FakePI({r"\\SRV\A": fast, r"\\SRV\B": slow})
    client = PIWebAPIClient(BASE, session=fake, max_count=1000, backoff=0.0)
    now = {"t": t0 + pd.Timedelta(minutes=20)}
    fake.data[r"\\SRV\A"] = [it for it in fast if pd.Timestamp(it["Timestamp"]) <= now["t"]]

    def advance(_):
        now["t"] += pd.Timedelta(minutes=10)
        fake.data[r"\\SRV\A"] = [it for it in fast if pd.Timestamp(it["Timestamp"]) <= now["t"]]
        # the outage ends: B's buffer flushes 10..19 with their original timestamps
        fake.data[r"\\SRV\B"] = minutes("2026-01-01", 20, lambda i: 100.0 + i)

    frames = list(client.poll([r"\\SRV\A", r"\\SRV\B"], every=300, start=t0, late_window="1h", max_polls=2,
                              clock=lambda: now["t"], sleep=advance))
    assert len(frames) == 2
    first, second = frames
    assert first[r"\\SRV\B"].count() == 10
    assert second[r"\\SRV\B"].count() == 10  # 10..19 arrived late and were delivered
    assert second.attrs["late"] == 0  # B had no newer value, so its flush is not older than its high-water mark
    assert first[r"\\SRV\A"].count() + second[r"\\SRV\A"].count() == 30  # nothing duplicated


def test_monitor_settle_waits_for_late_data():
    import sigint as sg

    idx = pd.date_range("2026-01-01", periods=600, freq="1min")
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"a": rng.normal(size=600), "b": rng.normal(size=600)}, index=idx)
    mon = sg.Monitor("m", {"name": "robust_z", "params": {"window": 60}}, settle="15min")
    r1 = mon.process(df.iloc[:300])
    assert r1.scores.index.max() <= idx[299] - pd.Timedelta("15min")
    late = df.iloc[280:300].assign(b=5.0)  # late correction for rows not yet scored
    r2 = mon.process(pd.concat([late, df.iloc[300:400]]))
    assert r2.scores.index.min() > r1.scores.index.max()
    assert r2.details["late_points"] == 5  # 280..284 were already scored; 285..299 were held back


# ---------------------------------------------------------------------------- Kusto
@pytest.fixture
def fake_kusto(monkeypatch):
    """Stand-ins for the parts of azure-kusto-data that KustoSource uses."""
    class CRP:
        def __init__(self):
            self.params = {}

        def set_parameter(self, k, v):
            self.params[k] = v

    def dataframe_from_result_table(table):
        return table

    data = types.ModuleType("azure.kusto.data")
    data.ClientRequestProperties = CRP
    helpers = types.ModuleType("azure.kusto.data.helpers")
    helpers.dataframe_from_result_table = dataframe_from_result_table
    for name, mod in {"azure": types.ModuleType("azure"), "azure.kusto": types.ModuleType("azure.kusto"),
                      "azure.kusto.data": data, "azure.kusto.data.helpers": helpers}.items():
        monkeypatch.setitem(sys.modules, name, mod)

    class Client:
        def __init__(self, result):
            self.result = result
            self.calls = []

        def execute(self, db, kql, crp):
            self.calls.append((db, kql, crp.params))
            return types.SimpleNamespace(primary_results=[self.result])

    return Client


def test_kusto_raw_parameterises_and_pivots(fake_kusto):
    from sigint.connectors.kusto import KustoSchema, KustoSource

    long = pd.DataFrame({"t": ["2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", "2026-01-01T00:00:00Z"],
                         "tag": ["A", "A", "B"], "v": [1.0, "I/O Timeout", 3.0]})
    client = fake_kusto(long)
    src = KustoSource("https://c", "db", schema=KustoSchema(ts_quality="Quality"), client=client)
    w = src.raw(["A", "B'; drop"], "2026-01-01", "2026-01-02")
    db, kql, params = client.calls[0]
    assert db == "db" and kql.startswith("declare query_parameters(tags:dynamic, t0:datetime, t1:datetime);")
    assert "drop" not in kql  # tag names travel as parameters, never spliced into KQL
    assert "in ('Good', 'good', 'GOOD', '0', '192')" in kql
    assert params["tags"].startswith("dynamic([")
    assert list(w.columns) == ["A", "B"]
    assert np.isnan(w["A"].reindex(pd.to_datetime(["2026-01-01T00:01:00Z"])).iloc[0])  # PI state -> NaN


def test_kusto_binned_hierarchy_and_asset_monitors(fake_kusto):
    from sigint.connectors.kusto import KustoSource

    client = fake_kusto(pd.DataFrame({"t": ["2026-01-01T00:00:00Z"], "tag": ["A"], "v": [1.0]}))
    src = KustoSource("https://c", "db", client=client)
    src.binned(["A"], "2026-01-01", "2026-01-02", interval="5min", agg="median")
    _, kql, params = client.calls[-1]
    assert "percentile(v, 50)" in kql and params["step"] == "time(300.0s)"
    client.result = pd.DataFrame({"element": ["E1", "E1", "E2"], "attribute": ["Suct", "Disch", "Suct"],
                                  "tag": ["t1", "t2", "t3"], "template": ["Compressor", "Compressor", "Pump"]})
    h = src.hierarchy(root="\\\\AF\\DB", template="Compressor")
    assert len(h) == 3 and client.calls[-1][2] == {"root": "\\\\AF\\DB", "tmpl": "Compressor"}
    assert "startswith root" in client.calls[-1][1]
    mons = src.asset_monitors({"Compressor": {"template": "compressor", "roles": {"Suct": "suction_p"}}})
    assert set(mons) | set(src.skipped_) == {"E1"}


def test_kusto_write_needs_ingest_uri(fake_kusto):
    from sigint.connectors.kusto import KustoSource

    src = KustoSource("https://c", "db", client=fake_kusto(pd.DataFrame()))
    ing = types.ModuleType("azure.kusto.ingest")
    ing.IngestionProperties = lambda **kw: kw
    ing.QueuedIngestClient = object
    sys.modules["azure.kusto.ingest"] = ing
    try:
        with pytest.raises(ValueError, match="ingest_uri"):
            src.write(pd.DataFrame({"x": [1]}), "T")
    finally:
        del sys.modules["azure.kusto.ingest"]
