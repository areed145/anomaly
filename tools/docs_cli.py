"""Screenshots of the console, the diagnostics UI and the few commands, for the docs.

Run from the repository root:  python tools/docs_cli.py   (everything but ``live``), or one of ``console`` (every
tab, the help and the Explore screen, as SVG), ``ui`` (the diagnostics UI, as PNG through Playwright), ``commands``
(``sigint --help``, ``sigint serve``, ``sigint mcp``) or ``live`` (the live ESP pad onboarded in the console over the
PI Web API simulator). Writes docs/assets/cli/*.svg and docs/assets/screens/ui-*.png, working in a scratch directory
on data exported from the scenarios.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console
from rich.terminal_theme import TerminalTheme
from rich.text import Text

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "cli"
# Grafana dark grays with the Homelab cyan accent (areed145 dark tokens)
THEME = TerminalTheme(
    (24, 27, 31), (243, 241, 238),
    [(17, 18, 23), (248, 113, 113), (74, 222, 128), (251, 191, 36), (54, 232, 255), (241, 122, 166),
     (79, 194, 142), (243, 241, 238)],
    [(159, 161, 171), (248, 113, 113), (74, 222, 128), (251, 191, 36), (54, 232, 255), (241, 122, 166),
     (79, 194, 142), (255, 255, 255)],
)


def shot(name: str, title: str, commands: list[str], cwd: Path, max_lines: int = 40, width: int = 118):
    con = Console(record=True, width=width, force_terminal=True, color_system="truecolor", file=open(os.devnull, "w"))
    for cmd in commands:
        con.print(Text.assemble(("$ ", "bold #36e8ff"), (cmd, "bold #f3f1ee")))
        env = {**os.environ, "COLUMNS": str(width), "PYTHONWARNINGS": "ignore", "FORCE_COLOR": "1",
               "TERM": "xterm-256color", "COLORTERM": "truecolor"}
        env.pop("NO_COLOR", None)
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, env=env, timeout=900)
        lines = (r.stdout + r.stderr).rstrip("\n").splitlines()
        lines = [ln for ln in lines if "findfont" not in ln and "Warning" not in ln]
        if len(lines) > max_lines:
            lines = lines[: max_lines - 1] + [f"… ({len(lines) - max_lines + 1} more lines)"]
        for ln in lines:
            txt = Text.from_ansi(ln, style="#f3f1ee")
            txt.truncate(width)
            con.print(txt, soft_wrap=False)
        con.print()
    OUT.mkdir(parents=True, exist_ok=True)
    svg = con.export_svg(title=title, theme=THEME)
    # no web fonts: use the site's code font where installed, else the system monospace
    svg = re.sub(r"@font-face \{.*?\}\s*", "", svg, flags=re.S)
    svg = svg.replace("Fira Code, monospace", "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace")
    svg = svg.replace("font-family: arial", "font-family: DM Sans, system-ui, sans-serif")
    (OUT / f"{name}.svg").write_text(svg)
    print("wrote", name)


def _site(work: Path):
    """An ESP pad monitored every 6 hours for three weeks, shifted so the last run was minutes ago.

    One well's feed goes quiet a day before the end (stale) and one well's reads fail in the last run, so the health
    view has something to show. A few events are labelled, so tune has labels to weigh."""
    import pandas as pd

    from sigint.assets import AssetRegistry, onboard
    from sigint.events import EventLog
    from sigint.runner import FrameSource, Runner
    from sigint.scenarios import esp_wells
    from sigint.state import make_store

    sc = esp_wells()
    d = sc.data
    end = pd.Timestamp("2026-02-09")
    now = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("6h")
    d = d.set_axis(d.index + (now - end))
    d.index.name = "timestamp"
    d.loc[now - pd.Timedelta("26h"):, [c for c in d if c.startswith("ESP-07.")]] = float("nan")
    d = d.loc[:now]
    d.to_csv(work / "esp.csv")
    url = f"sqlite:///{work}/sigint_state.db"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(d.loc[: now - pd.Timedelta("20D")], reg, store, hierarchy=sc.hierarchy())
    for a in reg.all():
        a.source = {"kind": "file", "ref": "esp.csv"}
        reg.put(a)

    class Flaky(FrameSource):
        name = "pi+https://pi.example/piwebapi"

        def __init__(self, data):
            super().__init__(data)
            self.fail = False

        def read(self, tags, start, stop):
            if self.fail and any(t.startswith("ESP-03.") for t in tags):
                raise ConnectionError("PI Web API: 503 Service Unavailable")
            return super().read(tags, start, stop)

    src = Flaky(d)
    r = Runner.from_url(url, src, workers=4, every="6h", retries=0)
    times = pd.date_range(now - pd.Timedelta("19D"), now, freq="6h", tz="UTC")
    for i, t in enumerate(times):
        src.fail = i == len(times) - 1
        r.run_once(now=t)
    log = EventLog.from_url(url)
    evs = log.query(asset="ESP-04")
    strong = sorted(evs, key=lambda e: -e.peak_score)
    if strong:
        log.set_label(strong[0].id, "true", "confirmed on the well test", monitor_store=store)
    if len(strong) > 3:
        log.set_label(strong[3].id, "false", "choke change", monitor_store=store)
    return log, strong[0].id[:7] if strong else None



def _clean(path: Path):
    path.write_text(re.sub(r"@font-face \{.*?\}\s*", "", path.read_text(), flags=re.S))


def _save(app, name: str):
    path = OUT / f"{name}.svg"
    app.save_screenshot(str(path))
    _clean(path)
    print("wrote", name)


async def _until(pilot, cond, n=2400):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    raise TimeoutError


def console(work: Path):
    """Every tab of the console, the help, and the Explore screen, on a monitored ESP pad (from ``_site``) and the
    column unit (for discovery)."""
    import asyncio

    from sigint.scenarios import column_unit
    from sigint.tui import SigintTUI

    _site(work)
    c = column_unit().data
    c.index.name = "timestamp"
    c.to_csv(work / "column.csv")
    sinks = ["jsonl:alerts.jsonl", "log", "teams+https://127.0.0.1:9/webhook/abc"]

    async def tabs():
        os.chdir(work)
        app = SigintTUI("sqlite:///sigint_state.db", file="esp.csv", refresh=0, splash=False, sinks=sinks)
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(1.5)
            _save(app, "console-home")
            await pilot.press("2", "s")  # medium and up
            await _until(pilot, lambda: bool(app.ops._explained))
            await pilot.pause(0.8)
            _save(app, "console-alerts")
            for name, key in (("console-health", "3"), ("console-assets", "4"), ("console-runs", "5")):
                await pilot.press(key)
                await pilot.pause(1.2)
                _save(app, name)
            await pilot.press("6", "T")
            await _until(pilot, lambda: app.sink_results is not None)
            await pilot.pause(0.3)
            _save(app, "console-sinks")
            await pilot.press("7")
            await pilot.pause(0.5)
            _save(app, "console-detectors")
            await pilot.press("question_mark")
            await pilot.pause(0.5)
            _save(app, "console-help")

    async def explore_asset():
        os.chdir(work)
        app = SigintTUI("sqlite:///sigint_state.db", file="esp.csv", refresh=0, splash=False)
        async with app.run_test(size=(140, 52)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("4", "down", "down", "down", "x")  # ESP-04
            scr = app.screen
            await _until(pilot, lambda: scr.data is not None)
            await pilot.pause(1.5)
            _save(app, "explore-chart")
            await pilot.press("c")
            await pilot.pause(0.8)
            _save(app, "explore-scores")
            await pilot.press("c", "w")  # last 7 days for the rest
            for name in ("explore-overview", "explore-overlay", "explore-heatmap", "explore-hist"):
                await pilot.press("m")
                await pilot.pause(0.8)
                _save(app, name)
            await pilot.press("2")
            await pilot.pause(0.8)
            _save(app, "explore-profile")
            await pilot.press("4")
            mons = [m.name for m in app.ops._monitors(scr.target)]
            for _ in range(mons.index("process_pca") if "process_pca" in mons else 0):
                await pilot.press("n")
            await _until(pilot, lambda: scr.tune_i in scr._tune and "tune" in scr.drawn)
            await pilot.pause(0.5)
            _save(app, "explore-tune")

    async def explore_file():
        os.chdir(work)
        app = SigintTUI("sqlite:///other.db", file="column.csv", refresh=0, splash=False)
        async with app.run_test(size=(140, 60)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("x")
            scr = app.screen
            await _until(pilot, lambda: scr.data is not None)
            await pilot.press("3")
            await _until(pilot, lambda: "discover" in scr.drawn)
            await pilot.pause(1.0)
            _save(app, "explore-discover")

    async def connected():
        from sigint.headless import build
        from sigint.ops import RemoteOps

        os.chdir(work)
        h = build("sqlite:///sigint_state.db", file="esp.csv")
        base, server = _serve(h.app, 8441)
        base = base.removesuffix("/piwebapi")
        try:
            app = SigintTUI(ops=RemoteOps(base), refresh=0, splash=False)
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.press("2")
                await _until(pilot, lambda: bool(app.events))
                await pilot.pause(2.0)
                _save(app, "console-connect")
        finally:
            server.should_exit = True

    asyncio.run(tabs())
    asyncio.run(explore_asset())
    asyncio.run(explore_file())
    asyncio.run(connected())


def ui(work: Path):
    """The diagnostics UI (``sigint serve --ui``) over the same ESP pad, screenshotted with Playwright (PNG)."""
    import threading
    import time

    import uvicorn
    from playwright.sync_api import sync_playwright

    from sigint.events import EventLog
    from sigint.headless import build

    os.chdir(work)
    url = "sqlite:///sigint_state.db"
    h = build(url, ui=True)
    server = uvicorn.Server(uvicorn.Config(h.app, host="127.0.0.1", port=8771, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    top = sorted(EventLog.from_url(url).query(severity="medium"), key=lambda r: -r.peak_score)[0]
    shots = (("ui-home", "/ui/"), ("ui-alerts", "/ui/alerts?severity=medium"), ("ui-event", f"/ui/alerts/{top.id}"),
             ("ui-health", "/ui/health"), ("ui-assets", "/ui/assets"))
    out = ROOT / "docs" / "assets" / "screens"
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("SIGINT_CHROMIUM") or None)
        pg = b.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        for name, path in shots:
            pg.goto(f"http://127.0.0.1:8771{path}")
            pg.wait_for_timeout(300)
            pg.screenshot(path=str(out / f"{name}.png"))
            print("wrote", name)
        b.close()
    server.should_exit = True


def _serve(app, port: int = 8440):
    """Run an ASGI app on a local port (``port`` if free, else any) in a thread; returns (url, server)."""
    import socket
    import threading
    import time

    import uvicorn

    with socket.socket() as so:
        try:
            so.bind(("127.0.0.1", port))
        except OSError:
            so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}/piwebapi", server


def live(work: Path, replay: str = "90min"):
    """The live ESP pad over the PI Web API simulator: onboarding in the console from blank, then the console after
    ``replay`` of 1-minute scheduled runs (on the simulator's clock), with the detections against the truth."""
    import asyncio
    import importlib.util

    import pandas as pd

    from sigint.events import EventLog
    from sigint.runner import Runner, source_from_url
    from sigint.tui import SigintTUI

    spec = importlib.util.spec_from_file_location("live_feed", ROOT / "examples" / "32_live_feed.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)

    def clean(path: Path):
        path.write_text(re.sub(r"@font-face \{.*?\}\s*", "", path.read_text(), flags=re.S))

    def save(app, name):
        path = OUT / f"{name}.svg"
        app.save_screenshot(str(path))
        clean(path)
        print("wrote", name)

    async def until(pilot, cond, n=2400):
        for _ in range(n):
            await pilot.pause(0.05)
            if cond():
                return True
        raise TimeoutError

    def one(naming: str) -> None:
        site = work / naming
        ex.setup(site, "2D", "3h", "30s", 3, naming)
        sim = ex.simulator(site)
        t0 = pd.read_csv(site / "feed" / "history.csv", index_col=0).index[-1]
        clock = {"t": pd.Timestamp(t0)}
        sim.clock = lambda: clock["t"]
        url, server = _serve(sim.app())
        os.chdir(site)  # a short state URL in the screenshots
        state = "sqlite:///state.db"
        src = f"pi+{url}"

        async def onboard_in_console():
            app = SigintTUI(state, refresh=0, splash=False, now=clock["t"])
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.5)
                if naming == "roles":
                    save(app, "live-blank")
                await pilot.press("n")
                await pilot.pause(0.3)
                scr = app.screen
                scr.query_one("#ob-source").value = src
                scr.query_one("#ob-hier").value = f"\\\\{ex.AF_SERVER}\\{ex.AF_DB}"
                scr.query_one("#ob-since").value = "2D"
                if naming == "roles":
                    save(app, "live-onboard-source")
                await pilot.click("#ob-plan")
                await until(pilot, lambda: scr.query_one("#ob-switch").current == "step-review")
                await pilot.pause(0.5)
                save(app, f"live-onboard-review-{naming}")
                if naming != "roles":
                    return
                await pilot.press("f")
                await until(pilot, lambda: scr.done)
                await pilot.pause(0.3)
                save(app, "live-onboard-fit")
                await pilot.press("p")
                await pilot.pause(0.3)
                app.screen.query_one("#sched-every").value = "1min"
                save(app, "live-schedule")

        asyncio.run(onboard_in_console())
        if naming != "roles":
            server.should_exit = True
            return
        runner = Runner.from_url(state, source_from_url(src), every="1min")
        end = clock["t"] + pd.Timedelta(replay)
        for t in pd.date_range(clock["t"] + pd.Timedelta("1min"), end, freq="1min"):
            clock["t"] = t
            runner.run_once(now=t)

        async def watch():
            app = SigintTUI(state, source=src, refresh=0, splash=False, now=end)
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(1.0)
                save(app, "live-home")
                await pilot.press("2")
                await until(pilot, lambda: bool(app.ops._explained))
                await pilot.pause(1.0)
                save(app, "live-alerts")
                await pilot.press("3")
                await pilot.pause(1.0)
                save(app, "live-health")

        asyncio.run(watch())
        server.should_exit = True
        truth = pd.read_csv(site / "truth.csv", parse_dates=["start"])
        evs = EventLog.from_url(state).all()
        print("\n| Injected | Kind | At (min) | First detection | After | Monitors |\n|---|---|---|---|---|---|")
        for _, e in truth.sort_values("start").iterrows():
            well = e["id"][3:5]
            mine = sorted([v for v in evs if v.asset == f"ESP-{well}" and pd.Timestamp(v.end) >= e["start"]],
                          key=lambda v: pd.Timestamp(v.start))
            at = (e["start"] - pd.Timestamp(t0)).total_seconds() / 60
            if mine:
                lag = max(0.0, (pd.Timestamp(mine[0].start) - e["start"]).total_seconds() / 60)
                mons = ", ".join(sorted({v.monitor for v in mine}))
                print(f"| {e['description']} | {e['kind']} | {at:.0f} | {pd.Timestamp(mine[0].start):%H:%M} | "
                      f"{lag:.0f} min | {mons} |")
            else:
                print(f"| {e['description']} | {e['kind']} | {at:.0f} | none | – | – |")

    for naming in ("roles", "af"):
        one(naming)


def main():
    work = Path(tempfile.mkdtemp(prefix="sigint-cli-"))
    sys.path.insert(0, str(ROOT / "src"))
    which = sys.argv[1:]
    if which == ["live"]:
        live(work)
        return
    if which in (["console"], []):
        console(work)
    if which in (["ui"], []):
        if not (work / "sigint_state.db").exists():
            _site(work)
        ui(work)
    if which in (["commands"], []):
        shot("help", "sigint --help", ["sigint --help"], work, max_lines=70)
        shot("serve", "sigint serve", ["timeout 6 sigint serve --ui --port 8765 2>&1 | head -6"], work)
        shot("example", "python examples/10_three_stage_compressor.py",
             ["cd examples && python 10_three_stage_compressor.py | tail -24"], ROOT, max_lines=30)
        shot("mcp", "claude mcp add", ["echo 'claude mcp add sigint -- sigint mcp'", "sigint mcp --help"], work)


if __name__ == "__main__":
    main()
