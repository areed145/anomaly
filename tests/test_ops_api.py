"""One operations layer behind the console, the diagnostics UI and the /ops JSON API; `serve --once`; and the
console driving a running server (`sigint --connect URL`)."""

import asyncio
import json
import time

import pandas as pd
import pytest

from sigint.assets import AssetRegistry, onboard
from sigint.events import EventLog
from sigint.runner import FrameSource, Runner
from sigint.state import make_store


def _site(tmp, n_wells=3):
    from sigint.scenarios import esp_wells

    data = esp_wells(n_wells=n_wells, days_=40).data
    data.index.name = "timestamp"
    data.to_csv(tmp / "esp.csv")
    url = f"sqlite:///{tmp}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(data.loc[:"2026-01-20"], reg, store)
    r = Runner.from_url(url, FrameSource(data), workers=1, every="2D")
    for now in pd.date_range("2026-01-21", "2026-02-08", freq="2D", tz="UTC"):
        r.run_once(now=now)
    return {"url": url, "file": str(tmp / "esp.csv"), "data": data, "tmp": tmp}


@pytest.fixture()
def site(tmp_path):
    return _site(tmp_path)


def _client(site, **kw):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    return TestClient(build(site["url"], file=site["file"], **kw).app)


def _serve(app):
    """Run ``app`` on a free local port in a thread; returns (base URL, server)."""
    import socket
    import threading

    import uvicorn

    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


# ---------------------------------------------------------------------------- the /ops JSON API
def test_ops_api_reads_and_writes_sigints_own_state(site, monkeypatch, tmp_path):
    monkeypatch.delenv("SIGINT_API_KEY", raising=False)
    sink = tmp_path / "alerts.jsonl"
    c = _client(site, sinks=[f"jsonl:{sink}"])

    info = c.get("/ops/info").json()
    assert info["state"] == site["url"] and info["scheduler"]["scheduler"] == "off"
    assets = c.get("/ops/assets").json()
    assert [a["id"] for a in assets] == ["ESP-01", "ESP-02", "ESP-03"]
    assert c.get("/ops/assets/ESP-01").json()["monitors"]
    assert c.get("/ops/assets/nope").status_code == 404

    assert c.post("/ops/assets/ESP-02/status", json={"status": "paused"}).json()["status"] == "paused"
    assert c.post("/ops/assets/ESP-02/status", json={"status": "gone"}).status_code == 422
    assert c.post("/ops/assets/nope/status", json={"status": "active"}).status_code == 404

    events = c.get("/ops/events").json()
    assert events and all(e["asset"].startswith("ESP-") for e in events)
    one = c.get("/ops/events", params={"asset": events[0]["asset"], "limit": 1}).json()
    assert len(one) == 1 and one[0]["asset"] == events[0]["asset"]
    eid = events[0]["id"]
    assert c.get(f"/ops/events/{eid[:7]}").json()["id"] == eid
    assert c.post(f"/ops/events/{eid}/label", json={"label": "false", "note": "wash"}).json()["label"] == "false"
    assert EventLog.from_url(site["url"]).get(eid).label == "false"
    assert c.post(f"/ops/events/{eid}/label", json={"label": None}).json()["label"] is None
    assert c.get("/ops/events/zzzz").status_code == 404
    ex = c.get(f"/ops/events/{eid}/explain").json()
    assert ex["event"]["id"] == eid

    assert c.get("/ops/runs", params={"n": 3}).json()
    assert c.get("/ops/health").json()["assets"]
    assert c.get("/ops/sinks").json() == [{"name": f"jsonl:{sink}", "type": "JSONLSink"}]
    assert [r["delivered"] for r in c.post("/ops/sinks/test").json()] == [True] and sink.exists()

    exp = c.get("/ops/explore", params={"target": "asset:ESP-01"}).json()
    assert exp["rows"] > 100 and all(t.startswith("ESP-01.") for t in exp["tags"])
    bt = c.get("/ops/explore/tune", params={"target": "asset:ESP-01", "i": 0}).json()
    assert bt["monitor"] and "recommended" in bt and bt["rows"]
    r = c.post(f"/ops/assets/ESP-01/monitors/{bt['monitor']}/threshold", json={"value": 4.5})
    assert r.json()["threshold"] == 4.5
    mon = next(m for m in AssetRegistry.from_url(site["url"]).get("ESP-01").monitors if m.name == bt["monitor"])
    assert mon.threshold == 4.5

    for name, want in (("home", "attention"), ("health", "Runner"), ("runs", "events"), ("sinks", "jsonl"),
                       ("detectors", "robust_z")):
        r = c.get(f"/ops/view/{name}", params={"width": 120})
        assert r.status_code == 200 and "\x1b[" in r.text and want in r.text, name
    r = c.get("/ops/view/explore", params={"target": "asset:ESP-01", "tab": "chart", "width": 120})
    assert r.status_code == 200 and "ESP-01" in r.text
    assert c.get("/ops/view/nope").status_code == 404

    assert c.delete("/ops/assets/ESP-03").json() == {"removed": "ESP-03"}
    assert "ESP-03" not in AssetRegistry.from_url(site["url"])
    assert c.delete("/ops/assets/ESP-03").status_code == 404


def test_ops_api_needs_the_api_key(site, monkeypatch):
    monkeypatch.setenv("SIGINT_API_KEY", "k3y")
    c = _client(site)
    assert c.get("/ops/assets").status_code == 401
    assert c.get("/ops/assets", headers={"X-API-Key": "k3y"}).status_code == 200


def _feed(tmp, n_wells=2):
    """Six days of recent 15-minute ESP data in tmp/feed, ending now."""
    from sigint.scenarios import esp_wells

    sc = esp_wells(n_wells=n_wells, days_=6, freq="15min")
    d = sc.data.set_axis(sc.data.index.tz_localize("UTC"))
    d.index.name = "timestamp"
    d = d.set_axis(d.index + (pd.Timestamp.now(tz="UTC").floor("15min") - d.index[-1]))
    (tmp / "feed").mkdir()
    d.to_csv(tmp / "feed" / "history.csv")
    return d


def test_ops_api_onboards_as_a_job(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    monkeypatch.delenv("SIGINT_API_KEY", raising=False)
    _feed(tmp_path)
    url = f"sqlite:///{tmp_path}/state.db"
    c = TestClient(build(url).app)
    job = c.post("/ops/onboard", json={"source": str(tmp_path / "feed"), "since": "10D"}).json()["job"]
    for _ in range(1200):
        j = c.get(f"/ops/jobs/{job}").json()
        if j["state"] != "running":
            break
        time.sleep(0.1)
    assert j["state"] == "done", j
    assert [p["asset"]["id"] for p in j["result"]["plan"]] == ["ESP-01", "ESP-02"]
    assert sorted(a.id for a in AssetRegistry.from_url(url).all()) == ["ESP-01", "ESP-02"]
    assert c.get("/ops/jobs/nope").status_code == 404
    assert c.post("/ops/onboard/nope/fit", json={}).status_code == 409


# ---------------------------------------------------------------------------- serve --once
def test_serve_once_makes_one_pass_and_prints_json(tmp_path, capsys):
    from sigint.cli import main

    d = _feed(tmp_path)
    url = f"sqlite:///{tmp_path}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(d.iloc[:300], reg, store)
    rc = main(["serve", "--state", url, "--source", str(tmp_path / "feed"), "--once", "--workers", "1"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0 and rep["assets"] == 2 and rep["failed"] == [] and len(rep["rows"]) == 2
    assert Runner.from_url(url, FrameSource(d)).history(1)[0]["assets"] == 2
    with pytest.raises(SystemExit):
        main(["serve", "--state", url, "--once"])  # needs --source


# ---------------------------------------------------------------------------- the console, remote
def test_connect_opens_the_console_on_a_server(monkeypatch):
    import sigint.tui
    from sigint.cli import main
    from sigint.ops import RemoteOps

    seen = {}
    monkeypatch.setattr(sigint.tui, "run_tui", lambda url, **kw: seen.update(url=url, **kw) or 0)
    assert main(["--connect", "http://srv:8000/", "--api-key", "k", "--no-splash"]) == 0
    ops = seen["ops"]
    assert isinstance(ops, RemoteOps) and ops.base == "http://srv:8000" and ops.key == "k"


def test_remote_ops_matches_local_ops(site, monkeypatch):
    from sigint.headless import build
    from sigint.ops import Ops, RemoteError, RemoteOps

    monkeypatch.setenv("SIGINT_API_KEY", "k3y")
    base, server = _serve(build(site["url"], file=site["file"]).app)
    try:
        assert pytest.raises(RemoteError, RemoteOps(base, api_key="bad").assets)
        rem, loc = RemoteOps(base, api_key="k3y"), Ops(site["url"], file=site["file"])
        assert [a.id for a in rem.assets()] == [a.id for a in loc.assets()]
        assert [e.id for e in rem.events(limit=5)] == [e.id for e in loc.events(limit=5)]
        assert rem.asset("nope") is None and rem.event("zzzz") is None
        with pytest.raises(ValueError):
            rem.set_status("ESP-01", "gone")
        assert rem.health()["assets"] and rem.runs(2)
        bt = rem.tune("asset:ESP-01", 0)
        assert bt.monitor and bt.name
        assert rem.tune_count("asset:ESP-01") == loc.tune_count("asset:ESP-01")
        assert "Runner" in rem.view("health", 100).plain
    finally:
        server.should_exit = True


async def _wait(pilot, cond, n=600):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


def test_console_drives_a_running_server(site, monkeypatch):
    pytest.importorskip("textual")
    from sigint.headless import build
    from sigint.ops import RemoteOps
    from sigint.tui import SigintTUI

    monkeypatch.delenv("SIGINT_API_KEY", raising=False)
    base, server = _serve(build(site["url"], file=site["file"]).app)

    async def drive():
        app = SigintTUI(ops=RemoteOps(base), refresh=0, splash=False)
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(0.3)
            assert app.remote and base in app.sub_title
            await pilot.press("2")
            assert await _wait(pilot, lambda: bool(app.events))
            first = app.events[0].id
            await pilot.press("f")
            await pilot.pause(0.3)
            await pilot.press("4", "z")
            await pilot.pause(0.3)
            await pilot.press("p")  # the server schedules; nothing starts here
            await pilot.pause(0.1)
            assert app.sched is None
            await pilot.press("x")
            scr = app.screen
            assert type(scr).__name__ == "ExploreScreen" and scr.asset_id == "ESP-01"
            assert await _wait(pilot, lambda: scr.data is not None and "chart" in scr.drawn)
            await pilot.press("4")
            assert await _wait(pilot, lambda: 0 in scr._tune and "tune" in scr.drawn, 1200)
            await pilot.press("escape")
            return first

    try:
        first = asyncio.run(drive())
    finally:
        server.should_exit = True
    assert EventLog.from_url(site["url"]).get(first).label == "false"
    assert AssetRegistry.from_url(site["url"]).get("ESP-01").status == "paused"


# ---------------------------------------------------------------------------- sigint ops: one-shot JSON
def _ops(capsys, *argv):
    from sigint.cli import main

    rc = main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def test_sigint_ops_prints_json_and_meaningful_exit_codes(site, capsys, tmp_path):
    url = ["--state", site["url"], "--file", site["file"]]
    rc, out, _ = _ops(capsys, "ops", *url, "assets")
    assert rc == 0 and [a["id"] for a in json.loads(out)] == ["ESP-01", "ESP-02", "ESP-03"]
    rc, out, _ = _ops(capsys, "ops", *url, "events", "--limit", "2")
    evs = json.loads(out)
    assert rc == 0 and len(evs) == 2
    rc, out, _ = _ops(capsys, "ops", *url, "label", evs[0]["id"][:7], "false", "--note", "wash")
    assert rc == 0 and json.loads(out)["label"] == "false"
    assert EventLog.from_url(site["url"]).get(evs[0]["id"]).label == "false"
    rc, out, _ = _ops(capsys, "ops", *url, "explain", evs[0]["id"])
    assert rc == 0 and json.loads(out)["event"]["id"] == evs[0]["id"]
    rc, out, _ = _ops(capsys, "ops", *url, "status", "ESP-02", "paused")
    assert rc == 0 and json.loads(out)["status"] == "paused"
    rc, out, _ = _ops(capsys, "ops", *url, "tune", "ESP-01")
    bt = json.loads(out)
    assert rc == 0 and bt["monitor"] and "recommended" in bt
    rc, out, _ = _ops(capsys, "ops", *url, "threshold", "ESP-01", bt["monitor"], "4.5")
    assert rc == 0 and json.loads(out)["threshold"] == 4.5
    rc, out, _ = _ops(capsys, "ops", *url, "health")
    assert rc == 0 and json.loads(out)["assets"]
    rc, out, _ = _ops(capsys, "ops", *url, "view", "health", "--width", "100")
    assert rc == 0 and "Runner" in out
    with pytest.raises(SystemExit) as e:  # options go before the action
        _ops(capsys, "ops", *url, "sinks", "test", "--sink", f"jsonl:{tmp_path}/a.jsonl")
    assert e.value.code == 2
    capsys.readouterr()

    # exit codes
    rc, _, err = _ops(capsys, "ops", *url, "event", "zzzz")
    assert rc == 3 and "no event" in json.loads(err)["error"]
    rc, _, err = _ops(capsys, "ops", *url, "remove", "ESP-03")
    assert rc == 2 and "--yes" in json.loads(err)["error"]
    rc, out, _ = _ops(capsys, "ops", *url, "remove", "ESP-03", "--yes")
    assert rc == 0 and "ESP-03" not in AssetRegistry.from_url(site["url"])
    rc, _, _ = _ops(capsys, "ops", "--state", site["url"], "--sink", f"jsonl:{tmp_path}/a.jsonl", "sinks", "test")
    assert rc == 0 and (tmp_path / "a.jsonl").exists()
    rc, _, _ = _ops(capsys, "ops", "--state", site["url"], "--sink", "https://127.0.0.1:9/hook", "sinks", "test")
    assert rc == 1  # not delivered
    rc, _, err = _ops(capsys, "ops", "--connect", "http://127.0.0.1:9", "assets")
    assert rc == 6 and "reach" in json.loads(err)["error"]


def test_sigint_ops_against_a_server(site, capsys, monkeypatch):
    from sigint.headless import build

    monkeypatch.setenv("SIGINT_API_KEY", "k3y")
    base, server = _serve(build(site["url"], file=site["file"]).app)
    try:
        rc, out, _ = _ops(capsys, "--connect", base, "ops", "assets")  # --connect before `ops` works too
        assert rc == 0 and len(json.loads(out)) == 3
        rc, out, _ = _ops(capsys, "ops", "--connect", base, "status", "ESP-01", "paused")
        assert rc == 0 and AssetRegistry.from_url(site["url"]).get("ESP-01").status == "paused"
        rc, _, _ = _ops(capsys, "ops", "--connect", base, "status", "nope", "paused")
        assert rc == 3
        rc, out, _ = _ops(capsys, "ops", "--connect", base, "health", "--check")
        assert rc in (0, 1) and json.loads(out)["assets"]
        rc, out, _ = _ops(capsys, "ops", "--connect", base, "view", "runs")
        assert rc == 0 and "events" in out
    finally:
        server.should_exit = True


def test_sigint_ops_onboards_locally(tmp_path, capsys):
    _feed(tmp_path)
    url = f"sqlite:///{tmp_path}/state.db"
    rc, out, _ = _ops(capsys, "ops", "--state", url, "onboard", str(tmp_path / "feed"), "--since", "10D", "--dry-run")
    assert rc == 0 and [p["asset"]["id"] for p in json.loads(out)["plan"]] == ["ESP-01", "ESP-02"]
    assert not AssetRegistry.from_url(url).all()
    rc, out, _ = _ops(capsys, "ops", "--state", url, "onboard", str(tmp_path / "feed"), "--since", "10D",
                      "--only", "ESP-01")
    assert rc == 0 and [a.id for a in AssetRegistry.from_url(url).all()] == ["ESP-01"]
