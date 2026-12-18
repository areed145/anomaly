"""The operating views: event log, alerts, explain, health, tune, discover, sinks and the keyboard console."""

import json

import numpy as np
import pandas as pd
import pytest
from rich.console import Console

from sigint.alerts import CallbackSink, JSONLSink, LogSink, WebhookSink, check_sinks, load_sinks, redact, sink_from_url
from sigint.assets import AssetRegistry, MonitorEntry, onboard
from sigint.cli import main
from sigint.console import THEME
from sigint.events import EventLog
from sigint.runner import FrameSource, Runner
from sigint.state import MemoryStore, Monitor, make_store


def _text(renderable, width=110) -> str:
    con = Console(theme=THEME, width=width, record=True, file=open("/dev/null", "w"), color_system=None)
    con.print(renderable)
    return con.export_text()


def _ev(start, end, peak=3.0):
    return pd.DataFrame([{"start": pd.Timestamp(start), "end": pd.Timestamp(end), "n_points": 4, "peak_score": peak,
                          "peak_time": pd.Timestamp(start)}])


ENTRY = MonitorEntry(name="pca", monitor_id="A:pca", source="template", detector="pca", kind="batch", columns=None)


# ---------------------------------------------------------------------------- event log
def test_event_spanning_two_runs_is_one_event_and_sinks_hear_each_transition():
    sent = []
    log = EventLog(MemoryStore(), sinks=[CallbackSink(sent.append)])
    out = log.record("A", ENTRY, _ev("2026-01-01 10:00", "2026-01-01 12:00", 2.5), threshold=2.0,
                     through="2026-01-01 12:00")
    assert [t for t, _ in out] == ["open"] and out[0][1].open
    out = log.record("A", ENTRY, _ev("2026-01-01 12:15", "2026-01-01 13:00", 9.0), threshold=2.0,
                     through="2026-01-01 18:00")
    assert [t for t, _ in out] == ["escalate", "close"]
    recs = log.all()
    assert len(recs) == 1 and recs[0].severity == "high" and recs[0].points == 8 and not recs[0].open
    assert recs[0].end.startswith("2026-01-01 13:00")
    assert [a.transition for a in sent] == ["open", "escalate", "close"] and sent[0].details["asset"] == "A"
    # a later, separate event is a new record; an open one with no flags in the next run closes
    log.record("A", ENTRY, _ev("2026-01-02 10:00", "2026-01-02 11:00"), threshold=2.0, through="2026-01-02 11:00")
    out = log.record("A", ENTRY, pd.DataFrame(), threshold=2.0, through="2026-01-02 15:00")
    assert [t for t, _ in out] == ["close"] and len(log.all()) == 2


def test_query_filters_prefix_lookup_and_labels_reach_the_monitor():
    store = MemoryStore()
    Monitor("A:pca", "robust_z", store=store).save()
    log = EventLog(MemoryStore())
    log.record("A", ENTRY, _ev("2026-01-01", "2026-01-01 01:00", 2.1), threshold=2.0)
    log.record("B", ENTRY, _ev("2026-01-03", "2026-01-03 01:00", 9.0), threshold=2.0)
    assert [r.asset for r in log.query()] == ["B", "A"]  # newest first
    assert [r.asset for r in log.query(severity="high")] == ["B"]
    assert [r.asset for r in log.query(asset="A")] == ["A"]
    rec = log.query(asset="A")[0]
    assert log.get(rec.id[:6]).id == rec.id and log.get("zz") is None
    log.set_label(rec.id[:6], "false", "wash", monitor_store=store)
    assert log.get(rec.id).label == "false" and log.query(label="none")[0].asset == "B"
    assert Monitor("A:pca", store=store).state["labels"][0]["label"] == "false"
    with pytest.raises(ValueError):
        log.set_label(rec.id, "maybe")


def test_similar_prefers_the_same_monitor_and_pattern():
    log = EventLog(MemoryStore())
    for i, peak in enumerate((3.0, 3.1, 30.0)):
        log.record("A", ENTRY, _ev(f"2026-01-0{i + 1}", f"2026-01-0{i + 1} 01:00", peak), threshold=2.0)
    last = log.query()[0]
    sims = log.similar(last)
    assert len(sims) == 2 and all(0 <= s <= 1 for _, s in sims)
    sig = {r.id: {"a": 1.0, "b": 0.0} for r in log.all()}
    sig[last.id] = {"a": 0.0, "b": 1.0}
    assert all(s == 0.0 for _, s in log.similar(last, signatures=sig))


# ---------------------------------------------------------------------------- sinks
def test_sink_urls_redaction_and_check(tmp_path):
    assert isinstance(sink_from_url("log"), LogSink)
    assert isinstance(sink_from_url(f"jsonl:{tmp_path}/a.jsonl"), JSONLSink)
    w = sink_from_url("teams+https://x.example/hook/secret")
    assert isinstance(w, WebhookSink) and w.style == "teams" and w.url == "https://x.example/hook/secret"
    assert sink_from_url("https://h.example/x").style == "json"
    with pytest.raises(ValueError):
        sink_from_url("carrier-pigeon://coop")
    assert "secret" not in redact("teams+https://x.example/hook/secret")
    (tmp_path / "s.yaml").write_text(f"sinks:\n  - {{name: file, url: 'jsonl:{tmp_path}/b.jsonl'}}\n")
    sinks = load_sinks([f"jsonl:{tmp_path}/a.jsonl"], str(tmp_path / "s.yaml"))
    assert [n for n, _ in sinks][0] == "file"

    class Broken:
        def send(self, a):
            raise ConnectionError("no route with url: /hook/secret")

    res = check_sinks([*sinks, ("https://x.example/hook/secret", Broken())])
    assert [r["delivered"] for r in res] == [True, True, False]
    assert "secret" not in res[2]["error"] and "secret" not in res[2]["sink"]
    assert json.loads((tmp_path / "a.jsonl").read_text())["kind"] == "test"


def test_sinks_test_command(tmp_path, capsys):
    assert main(["sinks", "test", "--sink", f"jsonl:{tmp_path}/a.jsonl"]) == 0
    assert "1/1 delivered" in capsys.readouterr().out
    assert main(["sinks", "test"]) == 1


# ---------------------------------------------------------------------------- a monitored site
@pytest.fixture(scope="module")
def site(tmp_path_factory):
    from sigint.scenarios import esp_wells

    tmp = tmp_path_factory.mktemp("site")
    sc = esp_wells(n_wells=5, days_=45)
    data = sc.data
    data.index.name = "timestamp"
    data.to_csv(tmp / "esp.csv")
    url = f"sqlite:///{tmp}/state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(data.loc[:"2026-01-20"], reg, store)
    r = Runner.from_url(url, FrameSource(data), workers=1, every="2D")
    for now in pd.date_range("2026-01-21", "2026-02-09", freq="2D", tz="UTC"):
        r.run_once(now=now)
    return {"url": url, "file": str(tmp / "esp.csv"), "data": data, "tmp": tmp}


def test_runner_keeps_events(site):
    log = EventLog.from_url(site["url"])
    recs = log.all()
    assert recs and {r.asset for r in recs} <= {f"ESP-0{i}" for i in range(1, 6)}
    assert all(r.tags and r.threshold for r in recs)


def test_alerts_list_json_label_and_explain(site, capsys):
    url = site["url"]
    assert main(["alerts", "--state", url, "--width", "120"]) == 0
    out = capsys.readouterr().out
    assert "Alerts" in out and "ESP-0" in out and "peak / threshold" in out
    assert main(["alerts", "--state", url, "--json", "--limit", "3"]) == 0
    recs = json.loads(capsys.readouterr().out)
    assert len(recs) <= 3 and {"id", "asset", "monitor", "severity", "open"} <= set(recs[0])
    eid = recs[0]["id"]
    assert main(["alerts", "label", eid[:7], "true", "--state", url]) == 0
    assert "real" in capsys.readouterr().out
    assert main(["alerts", "--state", url, "--label", "true", "--json"]) == 0
    assert [r["id"] for r in json.loads(capsys.readouterr().out)] == [eid]
    assert main(["alerts", "explain", eid[:7], "--state", url, "--file", site["file"], "--json"]) == 0
    ex = json.loads(capsys.readouterr().out)
    assert ex["deviations"] and {"tag", "z_mean", "first_deviation"} <= set(ex["deviations"][0])
    assert main(["alerts", "show", eid[:7], "--state", url, "--file", site["file"], "--width", "110"]) == 0
    out = capsys.readouterr().out
    assert "What moved" in out and "score" in out
    assert main(["alerts", "show", "nope", "--state", url]) == 1
    assert main(["alerts", "label", eid[:7], "clear", "--state", url]) == 0


def test_health_view_and_json(site, capsys):
    url = site["url"]
    assert main(["health", "--state", url, "--now", "2026-02-08 03:00", "--width", "120"]) == 0
    out = capsys.readouterr().out
    assert "Runner health" in out and "on schedule" in out and "ESP-01" in out
    assert main(["health", "--state", url, "--now", "2026-02-12", "--json"]) == 0
    h = json.loads(capsys.readouterr().out)
    assert "overdue" in h["scheduler"]["state"] and h["counts"].get("stale") == 5


def test_tune_on_a_file_and_on_a_monitor(site, capsys, tmp_path):
    d = site["data"]
    d[["ESP-01.intake_p", "ESP-01.discharge_p"]].to_csv(tmp_path / "w.csv")
    assert main(["tune", str(tmp_path / "w.csv"), "--detector", "robust_z,ewma", "--width", "110"]) == 0
    out = capsys.readouterr().out
    assert "Tune" in out and "suggested threshold" in out and "Detectors compared" in out
    assert main(["tune", str(tmp_path / "w.csv"), "--detector", "nope"]) == 1
    capsys.readouterr()
    url = site["url"]
    reg = AssetRegistry.from_url(url)
    mon = next(m for m in reg.get("ESP-01").monitors if m.status == "fitted" and m.detector == "pca")
    args = ["tune", site["file"], "--asset", "ESP-01", "--monitor", mon.name, "--state", url]
    assert main([*args, "--json", "--threshold", "1,2,3"]) == 0
    bt = json.loads(capsys.readouterr().out)
    assert [r["threshold"] for r in bt["rows"]] == [1.0, 2.0, 3.0]
    assert bt["rows"][0]["events"] >= bt["rows"][2]["events"] or bt["rows"][0]["time_in_alarm"] >= \
        bt["rows"][2]["time_in_alarm"]
    assert main([*args, "--apply", "2.5"]) == 0
    assert "saved" in capsys.readouterr().out
    assert Monitor(mon.monitor_id, store=make_store(url)).pipeline.threshold == 2.5
    assert next(m for m in AssetRegistry.from_url(url).get("ESP-01").monitors if m.name == mon.name).threshold == 2.5


def test_sweep_uses_labels():
    from sigint.incidents import sweep

    idx = pd.date_range("2026-01-01", periods=2000, freq="5min", tz="UTC")
    s = pd.Series(np.zeros(2000), index=idx)
    s.iloc[500:510] = 5.0  # a real event
    s.iloc[1500:1505] = 3.0  # a false alarm
    labels = [{"start": idx[500], "end": idx[510], "label": "true"},
              {"start": idx[1500], "end": idx[1505], "label": "false"}]
    bt = sweep(s, [2.0, 4.0, 6.0], labels)
    r = bt.rows.set_index("threshold")
    assert r.loc[2.0, "false_raised"] == 1 and r.loc[4.0, "true_caught"] == 1 and r.loc[6.0, "true_caught"] == 0
    assert bt.recommended == 4.0


def test_discover_view(capsys, tmp_path):
    from sigint.scenarios import column_unit

    d = column_unit(days_=3).data
    d.index.name = "timestamp"
    d.to_csv(tmp_path / "c.csv")
    assert main(["discover", str(tmp_path / "c.csv"), "--width", "120", "--top", "8"]) == 0
    out = capsys.readouterr().out
    assert "Process map" in out and "Control loops" in out and "Lead / lag" in out and "Key variables" in out
    assert "evidence" in out
    assert main(["discover", str(tmp_path / "c.csv"), "--loops", "--json"]) == 0
    assert "loops" in json.loads(capsys.readouterr().out)


def test_panels_render_without_a_terminal(site):
    from sigint.incidents import explain_event, health
    from sigint.panels import alerts_view, bar, explain_view, health_view
    from sigint.runner import last_runs

    url = site["url"]
    log, reg = EventLog.from_url(url), AssetRegistry.from_url(url)
    assert "nothing fired" in _text(alerts_view([]))
    assert len(bar(0.5, 10).plain) == 10
    rec = log.query()[0]
    ex = explain_event(rec, reg, make_store(url), log, data=site["data"])
    assert rec.id[:7] in _text(explain_view(ex, width=100), 100)
    h = health(reg, last_runs(url), log, now="2026-02-09 03:00")
    assert "Assets" in _text(health_view(h, width=100), 100)


def test_tui_keys(site):
    pytest.importorskip("textual")
    import asyncio

    from sigint.tui import SigintTUI

    async def drive():
        app = SigintTUI(site["url"], file=site["file"], refresh=0, now="2026-02-09 03:00", splash=False)
        async with app.run_test(size=(130, 44)) as pilot:
            await pilot.pause(0.3)
            seen = []
            assert app.query_one("#tabs").active == "home"
            for k in "34521":
                await pilot.press(k)
                await pilot.pause(0.1)
                seen.append(app.query_one("#tabs").active)
            await pilot.press("2")
            await pilot.pause(0.1)
            first = app.events[0].id
            await pilot.press("f")
            await pilot.pause(0.1)
            await pilot.press("u")
            await pilot.pause(0.1)
            await pilot.press("question_mark")
            await pilot.pause(0.1)
            return seen, first, app

    seen, first, app = asyncio.run(drive())
    assert seen == ["health", "assets", "runs", "alerts", "home"]
    assert EventLog.from_url(site["url"]).get(first).label is None  # labelled false, then cleared


def test_tui_onboards_and_schedules_from_blank(tmp_path):
    """From an empty state: n, source + AF hierarchy, review (skip one, force one to discovery), fit, p, one run."""
    pytest.importorskip("textual")
    import asyncio

    from sigint.scenarios import esp_wells
    from sigint.tui import SigintTUI

    sc = esp_wells(n_wells=3, days_=6, freq="15min")
    d = sc.data.set_axis(sc.data.index.tz_localize("UTC"))
    d.index.name = "timestamp"
    d = d.set_axis(d.index + (pd.Timestamp.now(tz="UTC").floor("15min") - d.index[-1]))
    (tmp_path / "feed").mkdir()
    d.to_csv(tmp_path / "feed" / "history.csv")
    sc.hierarchy().to_csv(tmp_path / "af.csv", index=False)
    url = f"sqlite:///{tmp_path}/state.db"

    async def wait(pilot, cond, n=400):
        for _ in range(n):
            await pilot.pause(0.05)
            if cond():
                return True
        return False

    async def drive():
        app = SigintTUI(url, refresh=0, splash=False)
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(0.2)
            await pilot.press("n")
            await pilot.pause(0.2)
            scr = app.screen
            scr.query_one("#ob-source").value = str(tmp_path / "feed")
            scr.query_one("#ob-hier").value = str(tmp_path / "af.csv")
            scr.query_one("#ob-since").value = "10D"
            await pilot.click("#ob-plan")
            assert await wait(pilot, lambda: scr.query_one("#ob-switch").current == "step-review")
            assert [a.id for a, _ in scr.plan] == ["ESP-01", "ESP-02", "ESP-03"]
            await pilot.press("t")  # ESP-01: the matched esp -> discovered monitors
            assert await wait(pilot, lambda: not scr.busy)
            assert scr.override == {"ESP-01": ""} and scr.plan[0][0].template is None
            await pilot.press("down", "down", "space")  # leave ESP-03 out
            await pilot.press("f")
            assert await wait(pilot, lambda: scr.done, 2000)
            await pilot.press("p")
            await pilot.pause(0.2)
            app.screen.query_one("#sched-every").value = "1h"
            await pilot.click("#sched-start")
            assert await wait(pilot, lambda: app.sched is not None and app.sched["runs"] >= 1, 1000)
            app.stop_scheduler()

    asyncio.run(drive())
    reg = AssetRegistry.from_url(url)
    assert sorted(a.id for a in reg.all()) == ["ESP-01", "ESP-02"]
    assert reg.get("ESP-01").template is None and reg.get("ESP-02").template == "esp"
    assert all(m.status == "fitted" for a in reg.all() for m in a.monitors)
    assert Runner.from_url(url, FrameSource(d)).history(1)[0]["assets"] == 2
