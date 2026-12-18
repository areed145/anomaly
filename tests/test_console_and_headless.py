"""The two ways to run Sigint: the keyboard console (`sigint`) and headless (`sigint serve`, optionally with --ui)."""

import asyncio
import html

import pandas as pd
import pytest

from sigint.assets import AssetRegistry, onboard
from sigint.cli import build_parser, main
from sigint.events import EventLog
from sigint.runner import FrameSource, Runner
from sigint.state import make_store


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    from sigint.scenarios import esp_wells

    tmp = tmp_path_factory.mktemp("site")
    sc = esp_wells(n_wells=3, days_=40)
    data = sc.data
    data.index.name = "timestamp"
    data.to_csv(tmp / "esp.csv")
    url = f"sqlite:///{tmp}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(data.loc[:"2026-01-20"], reg, store)
    r = Runner.from_url(url, FrameSource(data), workers=1, every="2D")
    for now in pd.date_range("2026-01-21", "2026-02-08", freq="2D", tz="UTC"):
        r.run_once(now=now)
    return {"url": url, "file": str(tmp / "esp.csv"), "data": data, "tmp": tmp}


# ---------------------------------------------------------------------------- command line
def test_command_line_has_only_the_console_and_headless_modes(capsys):
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "serve" in out and "mcp" in out and "--state" in out
    for gone in ("onboard", "assets", "alerts", "view", "tune", "discover", "detect", "benchmark"):
        with pytest.raises(SystemExit):
            build_parser().parse_args([gone])
    a = build_parser().parse_args(["--state", "memory://", "--file", "x.csv", "--no-splash"])
    assert a.cmd is None and a.file == "x.csv" and a.no_splash
    a = build_parser().parse_args(["serve", "--ui", "--source", "feed/", "--every", "1h", "--sink", "log"])
    assert a.cmd == "serve" and a.ui and a.source == "feed/" and a.every == "1h" and a.sink == ["log"]


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "sigint" in capsys.readouterr().out


def test_no_command_opens_the_console(monkeypatch):
    seen = {}
    import sigint.tui

    monkeypatch.setattr(sigint.tui, "run_tui", lambda url, **kw: seen.update(url=url, **kw) or 0)
    assert main(["--state", "memory://", "--sink", "log", "--no-splash"]) == 0
    assert seen["url"] == "memory://" and seen["sinks"] == ["log"] and seen["splash"] is False


def test_mcp_help(capsys):
    with pytest.raises(SystemExit):
        main(["mcp", "--help"])
    assert "--transport" in capsys.readouterr().out


def test_benchmark_runner_is_a_module():
    from sigint.benchmarks.run import build_parser as bench

    a = bench().parse_args(["--datasets", "skab", "--limit", "2"])
    assert a.datasets == "skab" and a.limit == 2


# ---------------------------------------------------------------------------- headless
def test_headless_runs_the_scheduler_beside_the_api(tmp_path, site):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    (tmp_path / "feed").mkdir()
    site["data"].to_csv(tmp_path / "feed" / "history.csv")
    url = f"sqlite:///{tmp_path}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(site["data"].loc[:"2026-01-20"], reg, store)
    h = build(url, source=str(tmp_path / "feed"), every="1h", sinks=[f"jsonl:{tmp_path}/alerts.jsonl"],
              max_lookback="400D", first_lookback="400D")
    h.start(max_runs=1)
    h.thread.join(60)
    assert h.runs == 1 and h.error is None
    c = TestClient(h.app)
    assert c.get("/health").status_code == 200
    st = c.get("/health/scheduler").json()
    assert st["runs"] == 1 and st["every"] == "1h"
    assert c.get("/ui/").status_code == 404  # no --ui
    h.close()


def test_headless_without_a_source_is_just_the_api(tmp_path):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    h = build(f"sqlite:///{tmp_path}/s.db")
    h.start()
    assert h.runner is None and h.thread is None
    assert TestClient(h.app).get("/health/scheduler").json()["scheduler"] == "off"


def test_diagnostics_ui_pages(site, monkeypatch):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    monkeypatch.delenv("SIGINT_API_KEY", raising=False)
    c = TestClient(build(site["url"], ui=True).app)
    assert c.get("/", follow_redirects=False).headers["location"] == "/ui/"
    for path, want in (("/ui/", "attention"), ("/ui/health", "Runner"), ("/ui/assets", "ESP-01"),
                       ("/ui/runs", "events"), ("/ui/alerts", "threshold")):
        r = c.get(path)
        text = html.unescape(r.text).replace("\xa0", " ")
        assert r.status_code == 200 and want in text and "<svg" in text, path
    rec = EventLog.from_url(site["url"]).query()[0]
    r = c.get(f"/ui/alerts/{rec.id[:7]}")
    assert r.status_code == 200 and rec.id[:7] in r.text
    assert c.get("/ui/alerts/zzzz").status_code == 404
    assert c.get("/ui/assets/ESP-01").status_code == 200 and c.get("/ui/assets/nope").status_code == 404
    assert "/ui" not in c.get("/openapi.json").text


def test_diagnostics_ui_honours_the_api_key(site, monkeypatch):
    from fastapi.testclient import TestClient

    from sigint.headless import build

    monkeypatch.setenv("SIGINT_API_KEY", "k3y")
    c = TestClient(build(site["url"], ui=True).app)
    assert c.get("/ui/health").status_code == 401
    assert c.get("/ui/health?key=k3y").status_code == 200
    assert c.get("/ui/health").status_code == 200  # cookie kept


# ---------------------------------------------------------------------------- the console
def _run(coro):
    return asyncio.run(coro)


async def _wait(pilot, cond, n=600):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


def test_console_explore_chart_profile_discover_tune(site, tmp_path):
    pytest.importorskip("textual")
    from sigint.tui import SigintTUI

    url = f"sqlite:///{tmp_path}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(site["data"].loc[:"2026-01-20"], reg, store)

    async def drive():
        app = SigintTUI(url, file=site["file"], refresh=0, splash=False)
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(0.2)
            await pilot.press("4", "x")
            scr = app.screen
            assert type(scr).__name__ == "ExploreScreen" and scr.asset_id == "ESP-01"
            assert await _wait(pilot, lambda: scr.data is not None)
            await pilot.press("m", "c", "w")
            await pilot.pause(0.2)
            assert scr.mode == "overview" and scr.show_scores and scr.win_i == 1
            await pilot.press("2")
            await pilot.pause(0.3)
            assert scr._profile is not None
            await pilot.press("3")
            assert await _wait(pilot, lambda: scr._pm is not None, 1200)
            await pilot.press("4")
            assert await _wait(pilot, lambda: 0 in scr._tune, 1200)
            bt = scr._tune[0]
            assert not isinstance(bt, str), bt
            await pilot.press("a")
            await pilot.pause(0.1)
            applied = dict(scr.applied)
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert app.screen is app.screen_stack[0]
            return applied, bt

    applied, bt = _run(drive())
    if bt.recommended is not None:
        name, value = next(iter(applied.items()))
        assert next(m for m in AssetRegistry.from_url(url).get("ESP-01").monitors if m.name == name).threshold == value


def test_console_explores_a_file_without_assets(site, tmp_path):
    pytest.importorskip("textual")
    from sigint.tui import SigintTUI

    path = tmp_path / "w.csv"
    site["data"][["ESP-01.intake_p", "ESP-01.discharge_p"]].iloc[:2000].to_csv(path)

    async def drive():
        app = SigintTUI(f"sqlite:///{tmp_path}/s.db", file=str(path), refresh=0, splash=False)
        async with app.run_test(size=(130, 44)) as pilot:
            await pilot.pause(0.2)
            await pilot.press("x")
            scr = app.screen
            assert scr.asset_id is None
            assert await _wait(pilot, lambda: scr.data is not None)
            await pilot.press("4")
            assert await _wait(pilot, lambda: 0 in scr._tune, 1200)
            await pilot.press("n")
            assert await _wait(pilot, lambda: 1 in scr._tune, 1200)
            return scr._tune

    tunes = _run(drive())
    assert tunes[0].name == "robust_z" and tunes[1].name == "ewma"


def test_console_asset_actions_sinks_and_detectors(site, tmp_path):
    pytest.importorskip("textual")
    from sigint.tui import SigintTUI

    url = f"sqlite:///{tmp_path}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(site["data"].loc[:"2026-01-20"], reg, store)
    sink = tmp_path / "alerts.jsonl"

    async def drive():
        app = SigintTUI(url, refresh=0, splash=False, sinks=[f"jsonl:{sink}"])
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(0.2)
            await pilot.press("4", "z")
            await pilot.pause(0.1)
            assert AssetRegistry.from_url(url).get("ESP-01").status == "paused"
            await pilot.press("a")
            await pilot.pause(0.1)
            assert AssetRegistry.from_url(url).get("ESP-01").status == "active"
            await pilot.press("down", "delete")
            await pilot.pause(0.1)
            await pilot.press("n")  # anything but y keeps it
            await pilot.pause(0.1)
            assert "ESP-02" in AssetRegistry.from_url(url)
            await pilot.press("delete")
            await pilot.pause(0.1)
            await pilot.press("y")
            await pilot.pause(0.2)
            assert "ESP-02" not in AssetRegistry.from_url(url)
            await pilot.press("6", "T")
            assert await _wait(pilot, lambda: app.sink_results is not None)
            await pilot.press("7")
            await pilot.pause(0.1)
            return app.sink_results, app.query_one("#tabs").active

    res, tab = _run(drive())
    assert [r["delivered"] for r in res] == [True] and sink.exists() and tab == "detectors"
