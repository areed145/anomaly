"""The keyboard console: Sigint's interactive interface, opened by ``sigint`` with no command.

(The other way to run Sigint is headless, ``sigint serve``: see :mod:`sigint.headless`.)

It opens on a splash of the ``sigint`` banner (any key skips it), then seven tabs:

* **Home**: the banner, the site at a glance (assets, runner, events, what needs attention) and the latest events.
* **Alerts**: events from the event log; the highlighted one is charted and explained below. ``t`` / ``f`` / ``k``
  label it real, false alarm or expected (``u`` clears), ``o`` shows only open events, ``s`` cycles the minimum
  severity.
* **Health**: the scheduler and every asset's last pull, lag and errors, refreshed on a timer.
* **Assets**: the registry; the highlighted asset's monitors and a sparkline per tag. ``a`` approves it (active),
  ``z`` pauses it, ``delete`` removes it and its monitors' state (after a confirmation).
* **Runs**: the run log.
* **Sinks**: where events are forwarded (``--sink``, ``--sinks`` or ``SIGINT_SINKS``); ``T`` sends a test alert
  through each and shows what was delivered.
* **Detectors**: every detector, and how stable each module is.

``x`` opens Explore for the highlighted asset (or the ``--file``): charts with anomalies marked, a profile, the
process map from discovery, and threshold tuning (see :mod:`sigint.tui_explore`).

``n`` onboards assets (source, review, fit) and ``p`` starts or stops a scheduler inside the console, so a blank
state can be taken all the way to live monitoring here (see :mod:`sigint.tui_onboard`).

``1``-``7`` switch tabs, the arrow keys move, ``enter`` jumps to the detail pane, ``r`` refreshes, ``?`` shows the
keys and ``q`` quits. Built on `Textual <https://textual.textualize.io>`_ (``pip install 'sigint-ops[tui]'``); it
runs in the terminal, over SSH, with no server.

The console reads data and writes only Sigint's own state: labels, asset status, thresholds, and the assets and
monitors it onboards.
"""

from __future__ import annotations

import io
import threading
from typing import Any

from rich.console import Console
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Static, TabbedContent, TabPane

from .console import THEME

BG, PANEL, BORDER, ACCENT, DIM_C = "#181b1f", "#111217", "#2c3036", "#4ade80", "#6b7280"
SEV_HEX = {"high": "bold #f87171", "medium": "#fbbf24", "low": "#86efac"}
LABEL_HEX = {"true": "bold #f87171", "false": "#93c5fd", "known": DIM_C}
STATE_HEX = {"ok": ACCENT, "stale": "#fbbf24", "read failing": "#f87171", "monitor errors": "#f87171",
             "paused": DIM_C, "waiting for data": DIM_C}


def paint(renderable: Any, width: int) -> Text:
    """Render a rich renderable that uses Sigint's theme into plain styled Text that any rich host can show."""
    buf = io.StringIO()
    con = Console(theme=THEME, file=buf, width=max(40, width), force_terminal=True, color_system="truecolor",
                  highlight=False)
    con.print(renderable)
    return Text.from_ansi(buf.getvalue().rstrip("\n"))


class Panel(Static):
    """A Static that re-renders its panel at its own width (on resize too)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._make = None

    def show(self, make) -> None:
        self._make = make
        self._paint()

    def _paint(self) -> None:
        if self._make is None:
            return
        w = (self.size.width or self.app.size.width) - 1
        try:
            self.update(paint(self._make(w), w))
        except Exception as e:  # keep the console up whatever one panel does
            self.update(Text(f"could not draw this: {type(e).__name__}: {e}", "#f87171"))

    def on_resize(self) -> None:
        self._paint()


FOCUS = {"home": "#home-scroll", "alerts": "#alerts-table", "assets": "#assets-table", "health": "#health-scroll",
         "runs": "#runs-scroll", "sinks": "#sinks-scroll", "detectors": "#detectors-scroll"}

HELP = """[b #4ade80]Keys[/]

  [b]1 2 3 4 5 6 7[/] Home, Alerts, Health, Assets, Runs, Sinks, Detectors
  [b]↑ ↓ PgUp PgDn[/] move in the list
  [b]enter[/]        jump to the detail pane (tab or esc to come back)
  [b]r[/]            refresh now
  [b]n[/]            onboard assets: source, review, fit
  [b]p[/]            start / stop the scheduler (runs in this console)
  [b]x[/]            explore the highlighted asset (or --file): chart,
               profile, discover, tune

  [b #4ade80]Alerts[/]
  [b]t[/] real   [b]f[/] false alarm   [b]k[/] expected   [b]u[/] clear label
  [b]o[/]          only open events
  [b]s[/]          minimum severity: any, medium, high
  [b]e[/]          jump to the explanation below the list

  [b #4ade80]Assets[/]
  [b]a[/] approve   [b]z[/] pause   [b]delete[/] remove (asks first)

  [b #4ade80]Sinks[/]
  [b]T[/]          send a test alert through every sink

  [b]?[/] this help    [b]q[/] quit

Labels go to the monitor too, so Explore's Tune tab can use them.
Acknowledging and routing alerts happen downstream, not here.

[dim]press any key[/]"""


class HelpScreen(ModalScreen):
    DEFAULT_CSS = f"""
    HelpScreen {{ align: center middle; background: {BG} 60%; }}
    HelpScreen > Static {{ width: 72; padding: 1 3; background: {PANEL}; border: round {ACCENT}; }}
    """

    def compose(self) -> ComposeResult:
        yield Static(HELP)

    def on_key(self) -> None:
        self.dismiss()


class ConfirmScreen(ModalScreen):
    """A yes/no question: ``y`` answers yes, any other key no."""

    DEFAULT_CSS = f"""
    ConfirmScreen {{ align: center middle; background: {BG} 60%; }}
    ConfirmScreen > Static {{ width: 64; padding: 1 3; background: {PANEL}; border: round #f87171; }}
    """

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        yield Static(self.question)

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(event.key == "y")


class SplashScreen(ModalScreen):
    """The ``sigint`` banner at launch; any key or ``seconds`` later it goes."""

    DEFAULT_CSS = f"""
    SplashScreen {{ align: center middle; background: {BG}; }}
    SplashScreen > Static {{ width: auto; height: auto; padding: 1 4; background: {BG}; }}
    """

    def __init__(self, seconds: float = 2.0):
        super().__init__()
        self.seconds = seconds

    def compose(self) -> ComposeResult:
        from .console import banner

        yield Static(paint(banner(), 100))

    def on_mount(self) -> None:
        self.set_timer(self.seconds, self._close)

    def _close(self) -> None:
        if self.is_current:
            self.dismiss()

    def on_key(self, event) -> None:
        event.stop()
        self._close()


class SigintTUI(App):
    TITLE = "sigint"
    CSS = f"""
    Screen {{ background: {BG}; }}
    Header {{ background: {PANEL}; color: {ACCENT}; }}
    Footer {{ background: {PANEL}; }}
    TabbedContent {{ height: 1fr; }}
    Tabs {{ background: {PANEL}; }}
    TabPane {{ padding: 0; }}
    DataTable {{ height: auto; max-height: 45%; background: {BG}; border: round {BORDER}; }}
    DataTable:focus {{ border: round {ACCENT}; }}
    DataTable > .datatable--header {{ background: {PANEL}; color: #e5e7eb; text-style: bold; }}
    DataTable > .datatable--cursor {{ background: #1f3a2a; }}
    .detail {{ height: 1fr; border: round {BORDER}; background: {BG}; padding: 0 1; }}
    .detail:focus-within {{ border: round {ACCENT}; }}
    #home-scroll, #health-scroll, #runs-scroll, #sinks-scroll, #detectors-scroll {{
        height: 1fr; border: round {BORDER}; padding: 0 1;
    }}
    #status {{ height: 1; padding: 0 1; background: {PANEL}; color: {DIM_C}; }}
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("question_mark", "help", "keys"),
        Binding("1", "tab('home')", "home"),
        Binding("2", "tab('alerts')", "alerts"),
        Binding("3", "tab('health')", "health"),
        Binding("4", "tab('assets')", "assets"),
        Binding("5", "tab('runs')", "runs"),
        Binding("6", "tab('sinks')", "sinks", show=False),
        Binding("7", "tab('detectors')", "detectors", show=False),
        Binding("x", "explore", "explore"),
        Binding("r", "refresh", "refresh"),
        Binding("n", "onboard", "onboard"),
        Binding("p", "scheduler", "schedule"),
        Binding("t", "label('true')", "real", show=False),
        Binding("f", "label('false')", "false alarm", show=False),
        Binding("k", "label('known')", "expected", show=False),
        Binding("u", "label('clear')", "clear label", show=False),
        Binding("o", "toggle_open", "open only", show=False),
        Binding("s", "cycle_severity", "severity", show=False),
        Binding("e", "explain", "explain", show=False),
        Binding("a", "asset_status('active')", "approve", show=False),
        Binding("z", "asset_status('paused')", "pause", show=False),
        Binding("delete", "remove_asset", "remove", show=False),
        Binding("T", "test_sinks", "test sinks", show=False),
    ]

    def __init__(self, state_url: str, file: str | None = None, source: str | None = None, refresh: float = 30.0,
                 now: Any = None, splash: bool = True, sinks: list[str] | None = None, sinks_file: str | None = None):
        super().__init__()
        from .assets import AssetRegistry
        from .events import EventLog
        from .state import make_store

        self.url, self.file, self.source, self.every, self.now = state_url, file, source, refresh, now
        self.splash = splash
        self.sink_urls, self.sinks_file = list(sinks or []), sinks_file
        self.sink_results: list[dict] | None = None
        self.last_source, self.last_every = source or "", "15min"
        self.sched: dict[str, Any] | None = None
        self.registry, self.store, self.event_log = AssetRegistry.from_url(state_url), make_store(state_url), \
            EventLog.from_url(state_url)
        self.events: list = []
        self.open_only, self.min_sev = False, None
        self._explained: dict[str, Any] = {}
        self._data: dict[str, Any] = {}

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="home", id="tabs"):
            with TabPane("1 Home", id="home"):
                with VerticalScroll(id="home-scroll"):
                    yield Panel(id="home-panel")
            with TabPane("2 Alerts", id="alerts"):
                with Vertical():
                    yield DataTable(id="alerts-table", cursor_type="row", zebra_stripes=False)
                    with VerticalScroll(classes="detail", id="alert-scroll"):
                        yield Panel(id="alert-detail")
            with TabPane("3 Health", id="health"):
                with VerticalScroll(id="health-scroll"):
                    yield Panel(id="health-panel")
            with TabPane("4 Assets", id="assets"):
                with Vertical():
                    yield DataTable(id="assets-table", cursor_type="row")
                    with VerticalScroll(classes="detail", id="asset-scroll"):
                        yield Panel(id="asset-detail")
            with TabPane("5 Runs", id="runs"):
                with VerticalScroll(id="runs-scroll"):
                    yield Panel(id="runs-panel")
            with TabPane("6 Sinks", id="sinks"):
                with VerticalScroll(id="sinks-scroll"):
                    yield Panel(id="sinks-panel")
            with TabPane("7 Detectors", id="detectors"):
                with VerticalScroll(id="detectors-scroll"):
                    yield Panel(id="detectors-panel")
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self.url
        at = self.query_one("#alerts-table", DataTable)
        for c in ("id", "asset", "monitor", "severity", "start", "lasted", "peak / thr", "state", "label"):
            at.add_column(c, key=c)
        st = self.query_one("#assets-table", DataTable)
        for c in ("asset", "status", "template", "tags", "monitors", "last run", "events"):
            st.add_column(c, key=c)
        self.action_refresh()
        self._draw_detectors()
        if self.every:
            self.set_interval(self.every, self.action_refresh)
        self.query_one("#home-scroll").focus()
        if self.splash:
            self.push_screen(SplashScreen())

    # ------------------------------------------------------------------ data
    def _status(self, msg: str = "") -> None:
        f = []
        if self.open_only:
            f.append("open only")
        if self.min_sev:
            f.append(f"{self.min_sev}+")
        filt = f"  ·  filter: {', '.join(f)}" if f else ""
        line = self._sched_text()
        line.append("  ·  ", DIM_C)
        line.append(f"{len(self.events)} events{filt}", ACCENT)
        if msg:
            line.append("  ·  ", DIM_C)
            line.append(msg, DIM_C)
        self.query_one("#status", Static).update(line)

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if len(self.screen_stack) > 1 and action not in ("quit",):
            return False  # the main screen's keys sleep while onboarding or a dialog is open
        return True

    def action_refresh(self) -> None:
        if len(self.screen_stack) > 1:
            return
        self._load_alerts()
        self._load_assets()
        self._draw_health()
        self._draw_runs()
        self._draw_sinks()
        self._draw_home()
        self._status("t/f/k label  ·  e explain  ·  ? keys")

    def _load_alerts(self) -> None:
        from .panels import _duration, _when
        from .termplot import fmt_num

        t = self.query_one("#alerts-table", DataTable)
        keep = t.cursor_row
        self.events = self.event_log.query(open_only=self.open_only, severity=self.min_sev)
        t.clear()
        for r in self.events:
            peak = Text(fmt_num(r.peak_score), SEV_HEX.get(r.severity, ""))
            if r.threshold:
                peak.append(f" / {fmt_num(r.threshold)}", DIM_C)
            label = Text({"true": "real", "false": "false alarm", "known": "expected"}.get(r.label or "", "–"),
                         LABEL_HEX.get(r.label or "", DIM_C))
            t.add_row(Text(r.id[:7], ACCENT), r.asset, r.monitor, Text(f"● {r.severity}", SEV_HEX.get(r.severity, "")),
                      _when(r.start), _duration(r.duration), peak,
                      Text("open", "bold #f87171") if r.open else Text("closed", DIM_C), label, key=r.id)
        if self.events:
            t.move_cursor(row=min(keep, len(self.events) - 1))
            self._show_event(self.events[t.cursor_row])
        else:
            self.query_one("#alert-detail", Panel).show(
                lambda w: Text("Nothing in the event log yet. Events appear here once the scheduler has run: press p "
                               "here, or run `sigint serve --source ...` headless.", DIM_C))

    def _load_assets(self) -> None:
        from .panels import _when

        t = self.query_one("#assets-table", DataTable)
        keep = t.cursor_row
        t.clear()
        assets = self.registry.all()
        for a in assets:
            fitted = sum(m.status == "fitted" for m in a.monitors)
            ev = (a.last_run or {}).get("events", 0)
            t.add_row(Text(a.id, ACCENT), Text(a.status, {"active": ACCENT, "review": "#fbbf24"}.get(a.status, DIM_C)),
                      a.template or "generic", str(len(a.tags)), f"{fitted}/{len(a.monitors)}",
                      _when((a.last_run or {}).get("at")), Text(str(ev), "bold #f87171" if ev else DIM_C), key=a.id)
        if assets:
            t.move_cursor(row=min(keep, len(assets) - 1))
            self._show_asset(assets[t.cursor_row].id)

    def _draw_health(self) -> None:
        from .incidents import health
        from .panels import health_view
        from .runner import last_runs

        h = health(self.registry, last_runs(self.url, 40), self.event_log, now=self.now)
        self.query_one("#health-panel", Panel).show(lambda w: health_view(h, width=w))

    def _draw_home(self) -> None:
        from .incidents import health
        from .panels import home_view
        from .runner import last_runs

        h = health(self.registry, last_runs(self.url, 40), self.event_log, now=self.now)
        recs = self.event_log.all()
        self.query_one("#home-panel", Panel).show(lambda w: home_view(h, recs, self.url, width=w))

    # ------------------------------------------------------------------ onboarding and scheduling
    def action_onboard(self) -> None:
        from .tui_onboard import OnboardScreen

        self.push_screen(OnboardScreen(source=self.last_source), lambda _r: self._back_to_main())

    def _back_to_main(self) -> None:
        self.sub_title = self.url
        self.call_after_refresh(self.action_refresh)

    def action_scheduler(self) -> None:
        if self.sched is not None and self.sched["thread"].is_alive():
            self.stop_scheduler()
            return
        from .tui_onboard import ScheduleScreen

        src = self.last_source
        if not src:  # an asset onboarded from a historian remembers where
            refs = [(a.source or {}).get("ref") for a in self.registry.all()]
            src = next((r[5:] if r.startswith("file:") else r for r in refs if r), "")
        self.push_screen(ScheduleScreen(src, self.last_every), lambda _r: self._back_to_main())

    def start_scheduler(self, source: str, every: str) -> str | None:
        """Start the in-console scheduler; returns an error message, or None."""
        from .runner import Runner

        if not any(a.status == "active" for a in self.registry.all()):
            return "no active assets yet: press n to onboard some first"
        try:
            sinks = self._sinks()
            runner = Runner.from_url(self.url, source, every=every, sinks=[s for _, s in sinks] or None)
        except Exception as e:
            return f"can't open {source}: {e.args[0] if e.args else type(e).__name__}"
        stop = threading.Event()

        def body():
            try:
                runner.loop(every=every, stop=stop, on_run=lambda rep: self.call_from_thread(self._on_run, rep))
            except Exception as e:  # keep the console up; show why it stopped
                self.call_from_thread(self._sched_failed, f"{type(e).__name__}: {e}")

        th = threading.Thread(target=body, name="sigint-scheduler", daemon=True)
        self.sched = {"thread": th, "stop": stop, "source": source, "every": every, "runs": 0, "last": None,
                      "error": None}
        self.last_source, self.last_every = source, every
        if not self.source:
            self.source = source  # for charts
        th.start()
        self._status(f"scheduler started: every {every} from {source}")
        return None

    def stop_scheduler(self) -> None:
        if self.sched is not None:
            self.sched["stop"].set()
            self._status("scheduler stopped")

    def _on_run(self, rep) -> None:
        if self.sched is None:
            return
        self.sched["runs"] += 1
        self.sched["last"] = rep.summary() if hasattr(rep, "summary") else {}
        self.action_refresh()

    def _sched_failed(self, msg: str) -> None:
        if self.sched is not None:
            self.sched["error"] = msg
        self._status(f"scheduler stopped: {msg}")

    def _sched_text(self) -> Text:
        s = self.sched
        if s is None or not s["thread"].is_alive() or s["stop"].is_set():
            if s is not None and s.get("error"):
                return Text("■ scheduler failed  ·  p restart", "#f87171")
            return Text("○ scheduler off  ·  p start", DIM_C)
        t = Text(f"● scheduling every {s['every']}", ACCENT)
        last = s.get("last") or {}
        t.append(f"  ·  {s['runs']} run{'s' if s['runs'] != 1 else ''}", DIM_C)
        if last.get("events"):
            t.append(f"  ·  {last['events']} event{'s' if last['events'] != 1 else ''} last run", "#fbbf24")
        if last.get("failed"):
            t.append(f"  ·  {len(last['failed'])} failing", "#f87171")
        return t

    def on_unmount(self) -> None:
        if self.sched is not None:  # widgets are gone: just tell the thread to stop
            self.sched["stop"].set()

    # ------------------------------------------------------------------ sinks and detectors
    def _sinks(self) -> list:
        from .alerts import load_sinks

        return load_sinks(self.sink_urls or None, self.sinks_file)

    def _draw_sinks(self) -> None:
        from rich.console import Group
        from rich.table import Table

        from .alerts import redact
        from .panels import sinks_view

        try:
            sinks = self._sinks()
            err = None
        except (ValueError, KeyError, OSError) as e:
            sinks, err = [], str(e)
        results = self.sink_results

        def make(w):
            if err:
                return Text(f"can't read the sinks: {err}", "#f87171")
            if not sinks:
                return Text("No sinks configured. Events stay in Sigint's event log until one is: start the console "
                            "with --sink URL (repeatable) or --sinks FILE, or set SIGINT_SINKS.", DIM_C)
            t = Table(title=f"Sinks  ·  {len(sinks)} configured", title_style="sig.title", header_style="sig.key",
                      border_style="#2c3036")
            t.add_column("sink", style="sig.accent")
            t.add_column("type")
            for name, s in sinks:
                t.add_row(redact(name), type(s).__name__)
            parts = [t, Text("\n  T sends a test alert (kind=test, severity=low) through each one.\n", DIM_C)]
            if results is not None:
                parts.append(sinks_view(results))
            return Group(*parts)

        self.query_one("#sinks-panel", Panel).show(make)

    def action_test_sinks(self) -> None:
        if self.query_one("#tabs", TabbedContent).active != "sinks":
            return
        self._status("sending a test alert through each sink…")
        self._test_sinks()

    @work(thread=True, exclusive=True, group="sinks")
    def _test_sinks(self) -> None:
        from .alerts import check_sinks

        try:
            res = check_sinks(self._sinks())
        except Exception as e:
            self.call_from_thread(self._status, f"sink test failed: {e}")
            return
        self.sink_results = res
        ok = sum(r["delivered"] for r in res)
        self.call_from_thread(self._draw_sinks)
        self.call_from_thread(self._status, f"test alert: {ok}/{len(res)} delivered")

    def _draw_detectors(self) -> None:
        from rich.console import Group

        from .console import detectors_table, stability_table
        from .registry import describe_detectors
        from .stability import stability_table as rows

        dets, st = describe_detectors(), rows()
        self.query_one("#detectors-panel", Panel).show(
            lambda w: Group(detectors_table(dets), Text(""), stability_table(st.itertuples(index=False))))

    # ------------------------------------------------------------------ explore and asset actions
    def _selected_asset(self) -> str | None:
        tab = self.query_one("#tabs", TabbedContent).active
        if tab == "alerts":
            rec = self._current()
            return rec.asset if rec is not None and rec.asset in self.registry else None
        if tab == "assets":
            t = self.query_one("#assets-table", DataTable)
            assets = self.registry.all()
            if assets and t.cursor_row is not None and t.cursor_row < len(assets):
                return assets[t.cursor_row].id
        return None

    def action_explore(self) -> None:
        from .tui_explore import ExploreScreen

        aid = self._selected_asset()
        if aid is None and not self.file:
            self._status("highlight an asset on the Assets tab (or start with --file) to explore")
            return
        self.push_screen(ExploreScreen(self.url, asset_id=aid, file=self.file, source=self.source,
                                       registry=self.registry, store=self.store, event_log=self.event_log),
                         lambda _r: self._back_to_main())

    def action_asset_status(self, status: str) -> None:
        if self.query_one("#tabs", TabbedContent).active != "assets":
            return
        aid = self._selected_asset()
        if aid is None:
            return
        self.registry.set_status(aid, status)
        self._load_assets()
        self._status(f"{aid} {'approved: active' if status == 'active' else 'paused'}")

    def action_remove_asset(self) -> None:
        if self.query_one("#tabs", TabbedContent).active != "assets":
            return
        aid = self._selected_asset()
        if aid is None:
            return

        def done(yes: bool | None) -> None:
            if yes:
                self.registry.delete(aid, monitor_store=self.store)
                self._data.pop(aid, None)
                self._status(f"removed {aid} and its monitors")
            self._back_to_main()

        self.push_screen(ConfirmScreen(f"Remove [b]{aid}[/] and its monitors' state?\n\n"
                                       "Its events stay in the event log. [b]y[/] remove  ·  any other key keeps it"),
                         done)

    def _draw_runs(self) -> None:
        from .console import runs_table
        from .runner import last_runs

        runs = last_runs(self.url, 50)
        self.query_one("#runs-panel", Panel).show(
            lambda w: runs_table(runs) if runs else Text("no runs logged yet", DIM_C))

    # ------------------------------------------------------------------ alerts
    def _current(self):
        t = self.query_one("#alerts-table", DataTable)
        if not self.events or t.cursor_row is None or t.cursor_row >= len(self.events):
            return None
        return self.events[t.cursor_row]

    @on(DataTable.RowHighlighted, "#alerts-table")
    def _alert_highlighted(self, ev: DataTable.RowHighlighted) -> None:
        rec = self._current()
        if rec is not None:
            self._show_event(rec)

    def _show_event(self, rec) -> None:
        from rich.console import Group

        from .panels import event_header, explain_view

        ex = self._explained.get(rec.id)
        pane = self.query_one("#alert-detail", Panel)
        if ex is not None:
            pane.show(lambda w: explain_view(ex, width=w, height=5))
            return
        pane.show(lambda w: Group(event_header(rec), Text("\n  loading the data around this event…", DIM_C)))
        self._explain(rec)

    @work(thread=True, exclusive=True, group="explain")
    def _explain(self, rec) -> None:
        from .incidents import explain_event

        try:
            ex = explain_event(rec, self.registry, self.store, self.event_log, file=self.file, source=self.source)
        except Exception as e:
            msg = e.args[0] if e.args else type(e).__name__
            self.call_from_thread(self._explain_failed, rec, str(msg))
            return
        self._explained[rec.id] = ex
        self.call_from_thread(self._explained_ready, rec)

    def _explained_ready(self, rec) -> None:
        cur = self._current()
        if cur is not None and cur.id == rec.id:
            self._show_event(rec)

    def _explain_failed(self, rec, msg: str) -> None:
        from rich.console import Group

        from .panels import event_header

        cur = self._current()
        if cur is not None and cur.id == rec.id:
            self.query_one("#alert-detail", Panel).show(
                lambda w: Group(event_header(rec), Text(f"\n  can't chart it: {msg}", "#fbbf24")))

    def action_label(self, label: str) -> None:
        rec = self._current()
        if rec is None or self.query_one("#tabs", TabbedContent).active != "alerts":
            return
        lab = None if label == "clear" else label
        self.event_log.set_label(rec.id, lab, monitor_store=self.store)
        self._explained.pop(rec.id, None)
        self._load_alerts()
        word = {"true": "real", "false": "a false alarm", "known": "expected", "clear": "unlabelled"}[label]
        self._status(f"{rec.id[:7]} marked {word}")

    def action_toggle_open(self) -> None:
        self.open_only = not self.open_only
        self._load_alerts()
        self._status()

    def action_cycle_severity(self) -> None:
        self.min_sev = {None: "medium", "medium": "high", "high": None}[self.min_sev]
        self._load_alerts()
        self._status()

    def action_explain(self) -> None:
        self.query_one("#alert-scroll").focus()

    # ------------------------------------------------------------------ assets
    @on(DataTable.RowHighlighted, "#assets-table")
    def _asset_highlighted(self, ev: DataTable.RowHighlighted) -> None:
        if ev.row_key is not None and ev.row_key.value:
            self._show_asset(ev.row_key.value)

    def _show_asset(self, asset_id: str) -> None:
        from rich.console import Group

        from .console import asset_view

        a = self.registry.get(asset_id)
        if a is None:
            return
        pane = self.query_one("#asset-detail", Panel)
        data = self._data.get(asset_id)

        def make(w):
            parts = [asset_view(a)]
            if data is not None and len(data):
                from .termplot import overview_table

                parts.insert(0, overview_table(data.iloc[-2000:], width=max(16, min(60, w - 60)),
                                               title=f"{a.id}  ·  recent data"))
            return Group(*parts)

        pane.show(make)
        if data is None:
            self._load_asset_data(a)

    @work(thread=True, group="asset-data")
    def _load_asset_data(self, a) -> None:
        from .incidents import load_asset_data

        try:
            df = load_asset_data(a, file=self.file)
        except Exception:
            df = None
        self._data[a.id] = df if df is not None else []
        self.call_from_thread(self._show_asset, a.id)

    # ------------------------------------------------------------------ navigation
    def action_tab(self, tab: str) -> None:
        self.query_one("#tabs", TabbedContent).active = tab
        self.query_one(FOCUS[tab]).focus()

    def action_detail(self) -> None:
        tab = self.query_one("#tabs", TabbedContent).active
        target = {"alerts": "#alert-scroll", "assets": "#asset-scroll"}.get(tab)
        if target:
            self.query_one(target).focus()

    @on(TabbedContent.TabActivated)
    def _tab_activated(self, ev: TabbedContent.TabActivated) -> None:
        pane = ev.pane.id if ev.pane is not None else None
        target = FOCUS.get(pane)
        if target and not (self.focused and ev.pane in self.focused.ancestors):
            self.query_one(target).focus()

    @on(DataTable.RowSelected)
    def _row_selected(self, ev: DataTable.RowSelected) -> None:
        self.action_detail()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.action_tab(self.query_one("#tabs", TabbedContent).active)


def run_tui(state_url: str, file: str | None = None, source: str | None = None, refresh: float = 30.0,
            splash: bool = True, sinks: list[str] | None = None, sinks_file: str | None = None) -> int:
    SigintTUI(state_url, file=file, source=source, refresh=refresh, splash=splash, sinks=sinks,
              sinks_file=sinks_file).run()
    return 0
