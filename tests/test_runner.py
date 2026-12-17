import json
import threading

import numpy as np
import pandas as pd
import pytest

from sigint.assets import AssetRegistry, onboard
from sigint.cli import main
from sigint.runner import FileSource, FrameSource, KustoTimeSeries, PISource, Runner, read_history, source_from_url
from sigint.state import MemoryStore, make_store


@pytest.fixture(scope="module")
def esp():
    from sigint.scenarios import esp_wells

    sc = esp_wells(n_wells=3, days_=40)
    return sc.data, sc.hierarchy()


@pytest.fixture()
def registered(esp):
    data, _ = esp
    reg, store = AssetRegistry(MemoryStore()), MemoryStore()
    onboard(data.loc[:"2026-01-26"], reg, store)
    return reg, store


class Flaky(FrameSource):
    """Fails the first ``fails`` reads that include ``tag``."""

    def __init__(self, data, tag, fails):
        super().__init__(data)
        self.tag, self.fails, self.calls = tag, fails, 0

    def read(self, tags, start, end):
        if self.tag in tags:
            self.calls += 1
            if self.calls <= self.fails:
                raise ConnectionError("historian unavailable")
        return super().read(tags, start, end)


def test_cursor_overlap_and_catch_up(esp, registered):
    data, _ = esp
    reg, store = registered
    r = Runner(reg, store, FrameSource(data), workers=1)
    rep = r.run_once(now="2026-01-27")
    assert rep.failed == [] and all(row["rows_read"] == 97 for row in rep.rows)  # first_lookback 1D at 15 min
    assert reg.get("ESP-01").cursor.startswith("2026-01-27 00:00")
    rep = r.run_once(now="2026-01-27 06:00")
    assert all(row["rows_read"] == 29 for row in rep.rows)  # 6 h new + 1 h overlap
    rep = r.run_once(now="2026-01-30 06:00")  # 3 days later: read in 1-day windows
    assert all(row["rows_read"] > 3 * 96 for row in rep.rows)
    assert reg.get("ESP-02").last_run["through"].startswith("2026-01-30 06:00")
    assert len(r.history()) == 3 and r.history(1)[0]["started"].startswith("2026-01-30T06:00")


def test_retry_then_give_up_keeps_cursor(esp, registered):
    data, _ = esp
    reg, store = registered
    ok = Runner(reg, store, Flaky(data, "ESP-02.rate", fails=2), retries=2, sleep=lambda s: None, workers=1)
    assert ok.run_once(now="2026-01-27").failed == []  # two failures, third attempt succeeds
    bad = Runner(reg, store, Flaky(data, "ESP-02.rate", fails=99), retries=1, sleep=lambda s: None, workers=1)
    rep = bad.run_once(now="2026-01-28")
    assert rep.failed == ["ESP-02"]
    row = next(r for r in rep.rows if r["asset"] == "ESP-02")
    assert "ConnectionError" in row["read_error"]
    assert reg.get("ESP-02").cursor.startswith("2026-01-27")  # not moved: next run re-reads the gap
    assert reg.get("ESP-01").cursor.startswith("2026-01-28")


def test_stale_paused_and_parallel(esp, registered):
    data, _ = esp
    reg, store = registered
    reg.set_status("ESP-03", "paused")
    r = Runner(reg, store, FrameSource(data), workers=3, stale_after="6h")
    r.run_once(now="2026-01-27")
    rep = r.run_once(now="2026-03-01")  # data ends on 2026-02-09
    assert {row["asset"] for row in rep.rows} == {"ESP-01", "ESP-02"}
    assert set(rep.stale) == {"ESP-01", "ESP-02"}


def test_loop_runs_on_cadence(esp, registered):
    data, _ = esp
    reg, store = registered
    t = iter(pd.date_range("2026-01-27", periods=10, freq="15min", tz="UTC"))
    seen = []
    r = Runner(reg, store, FrameSource(data), workers=1)
    stop = threading.Event()
    waits = []
    n = r.loop(every="15min", max_runs=3, stop=stop, on_run=seen.append, clock=lambda: next(t), wait=waits.append)
    assert n == 3 and len(seen) == 3
    assert waits == [900.0, 900.0]  # aligned to the next quarter hour


def test_tz_aware_source_with_naive_onboarding(esp, registered):
    data, _ = esp
    reg, store = registered
    aware = data.tz_localize("UTC")
    rep = Runner(reg, store, FrameSource(aware), workers=1).run_once(now="2026-01-27")
    assert all(row["errors"] == 0 and row["ran"] == 5 for row in rep.rows)


def test_sources(tmp_path, esp):
    data, _ = esp
    d = data.iloc[:200, :3].copy()
    d.index.name = "timestamp"
    d.to_csv(tmp_path / "a.csv")
    src = source_from_url(str(tmp_path))
    assert isinstance(src, FileSource)
    got = src.read(list(d.columns), pd.Timestamp("2026-01-01", tz="UTC"), pd.Timestamp("2026-01-01 05:00", tz="UTC"))
    assert len(got) == 21 and got.index.tz is not None
    assert isinstance(source_from_url(f"file://{tmp_path}/a.csv"), FileSource)
    with pytest.raises(ValueError):
        source_from_url("ftp://x/y")
    pytest.importorskip("requests")
    assert isinstance(source_from_url("pi+https://pi.example.com/piwebapi?auth=basic"), PISource)

    class FakePI:
        base = "https://pi"

        def recorded_frame(self, tags, start, end):
            return d.loc[str(start.tz_localize(None)):str(end.tz_localize(None)), tags]

    class FakeKusto:
        cluster, database = "https://c", "db"

        def raw(self, tags, start, end):
            return d.tz_localize("UTC").loc[start:end, list(tags)]

        def binned(self, tags, start, end, interval):
            return self.raw(tags, start, end).resample(interval).mean()

        def hierarchy(self, root=None):
            return pd.DataFrame({"element": ["E"] * 3, "attribute": list("abc"), "tag": list(d.columns)})

    t0, t1 = pd.Timestamp("2026-01-01", tz="UTC"), pd.Timestamp("2026-01-01 02:00", tz="UTC")
    assert len(PISource(FakePI()).read(list(d.columns[:2]), t0, t1)) == 9
    k = KustoTimeSeries(FakeKusto(), interval="1h")
    assert len(k.read(list(d.columns), t0, t1)) == 3 and len(k.hierarchy()) == 3
    hist = read_history(KustoTimeSeries(FakeKusto()), list(d.columns), since="3D", until="2026-01-04")
    assert len(hist) == 200 and not hist.index.duplicated().any()


def test_cli_run_schedule_runs(tmp_path, capsys, esp):
    data, hier = esp
    data = data.copy()
    data.index.name = "timestamp"
    data.loc[:"2026-01-26"].to_csv(tmp_path / "hist.csv")
    drop = tmp_path / "drop"
    drop.mkdir()
    data.loc["2026-01-20":].to_csv(drop / "new.csv")
    hier.to_csv(tmp_path / "af.csv", index=False)
    st = f"sqlite:///{tmp_path / 's.db'}"
    assert main(["onboard", str(tmp_path / "hist.csv"), "--state", st]) == 0
    assert main(["assets", "--state", st, "run", "--source", str(drop), "--max-lookback", "400D",
                 "--first-lookback", "400D", "--json"]) == 0
    out = capsys.readouterr().out
    rep = json.loads(out[out.index("{"):])
    assert rep["ran"] == 3 and rep["failed"] == []
    assert main(["assets", "--state", st, "schedule", "--source", str(drop), "--every", "1s", "--max-runs", "1"]) == 0
    capsys.readouterr()
    assert main(["assets", "--state", st, "runs", "--json"]) == 0
    runs = json.loads(capsys.readouterr().out)
    assert len(runs) == 2 and runs[0]["source"].startswith("file:")
    assert main(["assets", "--state", st, "run"]) == 1  # neither a file nor a source
    # onboarding straight from a source, with the tags from a hierarchy
    st2 = f"sqlite:///{tmp_path / 't.db'}"
    assert main(["onboard", "--source", str(drop), "--hierarchy", str(tmp_path / "af.csv"), "--since", "400D",
                 "--state", st2, "--json"]) == 0
    out = capsys.readouterr().out
    assert len(json.loads(out[out.index("["):])) == 3


def test_gbm_models_save_and_load():
    from sklearn.ensemble import HistGradientBoostingRegressor

    from sigint import serialization

    rng = np.random.default_rng(0)
    X = rng.random((300, 2))
    y = X[:, 0] ** 2 + X[:, 1]
    m = HistGradientBoostingRegressor(max_iter=30).fit(X, y)
    m2 = serialization.loads(serialization.dumps(m))
    assert np.allclose(m.predict(X), m2.predict(X))


def test_centrifugal_pump_template_fits(esp):
    from sigint.scenarios import pump_train
    from sigint.state import Monitor
    from sigint.templates import AssetMonitor

    d = pump_train().data.iloc[:20000]
    am = AssetMonitor("P1", "centrifugal_pump", {c: c for c in ("suction_p", "discharge_p", "flow")},
                      store=make_store("memory://"))
    am.fit(d)
    assert Monitor("P1:pump_curve", store=am.store).state.get("fit_error") is None
    assert am.process(pump_train().data.iloc[20000:22000])["monitors"]["pump_curve"]["n_points"] > 0
