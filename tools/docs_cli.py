"""Capture real command-line runs as terminal screenshots (SVG) for the docs.

Run from the repository root:  python tools/docs_cli.py   (or  python tools/docs_cli.py assets  for the
onboarding and registry captures only,  python tools/docs_cli.py view  for the terminal charts and help, or
python tools/docs_cli.py ops  for alerts, health, tune, discover, sinks and the keyboard console, or
python tools/docs_cli.py live  for the live ESP pad onboarded in the console over the PI Web API simulator)
Writes docs/assets/cli/*.svg. Commands run in a scratch directory on a CSV exported from a scenario.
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


def assets(work: Path):
    """Onboarding and the asset registry, on the ESP pad (with its AF hierarchy) and the compressor station."""
    from sigint.scenarios import compressor_station, esp_wells

    e = esp_wells()
    d = e.data
    d.index.name = "timestamp"
    d.loc[:"2026-01-26"].to_csv(work / "esp_history.csv")
    d.loc["2026-01-26":].to_csv(work / "esp_new.csv")
    e.hierarchy().to_csv(work / "esp_af.csv", index=False)
    c = compressor_station().data
    c.index.name = "timestamp"
    c.iloc[: len(c) // 2].to_csv(work / "station.csv")
    shot("onboard", "sigint onboard",
         ["sigint onboard esp_history.csv --hierarchy esp_af.csv", "sigint onboard station.csv"], work, max_lines=60)
    shot("assets", "sigint assets",
         ["sigint assets run esp_new.csv", "sigint assets list"], work, max_lines=60)
    shot("asset-show", "sigint assets show", ["sigint assets show U1"], work, max_lines=60)


def view(work: Path):
    """Terminal charts from `sigint view` on the compressor export (needs compressor.csv in work)."""
    pca = "--detector pca --train-fraction 0.3"
    shot("view", "sigint view", [f"sigint view compressor.csv -t exh_t_left,lube_oil_p {pca} --scores --height 8"],
         work, max_lines=70)
    shot("view-overview", "sigint view --overview", [f"sigint view compressor.csv --overview {pca} --no-events"],
         work, max_lines=40)
    shot("view-overlay", "sigint view --overlay",
         [f"sigint view compressor.csv -t 'exh_t_*,lube_oil_p' --overlay --normalize {pca} --no-events"], work)
    shot("view-heatmap", "sigint view --heatmap",
         [f"sigint view compressor.csv -t jacket_water_t --heatmap {pca} --no-events"], work)
    shot("view-hist", "sigint view --hist",
         [f"sigint view compressor.csv -t engine_vib --hist {pca} --no-events --width 100"], work)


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


def tui_shots(work: Path):
    """Keyboard-console screenshots, taken with Textual's test pilot."""
    import asyncio

    from sigint.tui import SigintTUI

    def clean(path: Path):
        svg = path.read_text()
        svg = re.sub(r"@font-face \{.*?\}\s*", "", svg, flags=re.S)
        path.write_text(svg)

    async def drive():
        os.chdir(work)
        app = SigintTUI("sqlite:///sigint_state.db", file="esp.csv", refresh=0, splash=False)
        async with app.run_test(size=(140, 46)) as pilot:
            await pilot.pause(0.5)
            await pilot.pause(1.0)
            home = OUT / "tui-home.svg"
            app.save_screenshot(str(home))
            clean(home)
            print("wrote tui-home")
            await pilot.press("2")
            await pilot.press("s")  # medium and up
            for _ in range(60):
                await pilot.pause(0.25)
                if app._explained:
                    break
            await pilot.pause(0.5)
            for name, keys in (("tui-alerts", ""), ("tui-health", "3"), ("tui-assets", "4"), ("tui-help", "?")):
                for k in keys:
                    await pilot.press("question_mark" if k == "?" else k)
                await pilot.pause(1.5)
                path = OUT / f"{name}.svg"
                app.save_screenshot(str(path))
                clean(path)
                print("wrote", name)

    asyncio.run(drive())


def ops(work: Path):
    """Alerts, explain, health, tune, discover, sinks and the keyboard console, on a monitored ESP pad."""
    from sigint.scenarios import column_unit

    os.environ["SIGINT_STATE_URL"] = f"sqlite:///{work}/sigint_state.db"
    log, top = _site(work)
    shot("alerts", "sigint alerts", ["sigint alerts --limit 12"], work, max_lines=60, width=120)
    shot("alerts-show", "sigint alerts show", [f"sigint alerts show {top} --height 5"], work, max_lines=120,
         width=120)
    shot("health", "sigint health", ["sigint health"], work, max_lines=60, width=120)
    shot("tune", "sigint tune", ["sigint tune --asset ESP-04 --monitor process_pca"], work, max_lines=60, width=120)
    c = column_unit().data
    c.index.name = "timestamp"
    c.to_csv(work / "column.csv")
    import pandas as pd

    pad = pd.read_csv(work / "esp.csv", index_col=0, parse_dates=True)
    pad[["ESP-04.intake_p", "ESP-04.discharge_p", "ESP-04.motor_amps"]].to_csv(work / "esp04.csv")
    shot("tune-detectors", "sigint tune, comparing detectors",
         ["sigint tune esp04.csv --detector robust_z,ewma,isolation_forest --target-rate 0.5"], work, max_lines=90,
         width=120)
    shot("discover", "sigint discover", ["sigint discover column.csv --top 10"], work, max_lines=140, width=120)
    shot("sinks", "sigint sinks test",
         ["sigint sinks test --sink jsonl:alerts.jsonl --sink log --sink teams+https://127.0.0.1:9/webhook/abc"],
         work, max_lines=30, width=110)
    tui_shots(work)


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
                await until(pilot, lambda: bool(app._explained))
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
    if sys.argv[1:] == ["live"]:
        live(work)
        return
    if sys.argv[1:] == ["assets"]:
        assets(work)
        return
    if sys.argv[1:] == ["ops"]:
        ops(work)
        return
    from sigint.scenarios import three_stage_compressor

    d = three_stage_compressor().data.iloc[:, :12].resample("5min").mean()
    d.index.name = "timestamp"
    d.to_csv(work / "compressor.csv")
    if sys.argv[1:] == ["view"]:
        view(work)
        shot("help", "sigint", ["sigint"], work, max_lines=60)
        return
    d.iloc[:1440].to_csv(work / "monday.csv")
    d.iloc[1440:].to_csv(work / "friday.csv")

    shot("help", "sigint", ["sigint"], work, max_lines=60)
    shot("list", "sigint list", ["sigint list"], work, max_lines=60)
    shot("stability", "sigint stability", ["sigint stability"], work, max_lines=60)
    shot("profile", "sigint profile", ["sigint profile compressor.csv"], work, max_lines=60)
    view(work)
    shot("detect", "sigint detect", ["sigint detect compressor.csv --detector pca --train-fraction 0.3 --out scores.csv",
                                      "head -4 scores.csv"], work)
    shot("incremental", "sigint detect, resumable",
         ["sigint detect monday.csv --detector pca --state sqlite:///state.db --series-id COMP-101",
          "sigint detect friday.csv --state sqlite:///state.db --series-id COMP-101"], work, max_lines=14)
    shot("serve", "sigint serve", ["timeout 6 sigint serve --port 8765 2>&1 | head -6"], work)
    shot("example", "python examples/10_three_stage_compressor.py",
         ["cd examples && python 10_three_stage_compressor.py | tail -24"], ROOT, max_lines=30)
    shot("mcp", "claude mcp add", ["echo 'claude mcp add sigint -- sigint mcp'", "sigint mcp --help"], work)


if __name__ == "__main__":
    main()
