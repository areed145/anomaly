"""``sigint tui``: a keyboard console over the same panels the commands print.

Four tabs, each a list on top and a detail pane below:

* **Alerts**: events from the event log; the highlighted one is charted and explained below. ``t`` / ``f`` / ``k``
  label it real, false alarm or expected (``u`` clears), ``o`` shows only open events, ``s`` cycles the minimum
  severity.
* **Health**: the scheduler and every asset's last pull, lag and errors, refreshed on a timer.
* **Assets**: the registry; the highlighted asset's monitors and a sparkline per tag.
* **Runs**: the run log.

``1``-``4`` switch tabs, the arrow keys move, ``enter`` jumps to the detail pane, ``r`` refreshes, ``?``
shows the keys and ``q`` quits. Built on `Textual <https://textual.textualize.io>`_ (``pip install
'sigint-ops[tui]'``); it runs in the terminal, over SSH, with no server.

Like the commands, the console reads data and Sigint's own state. Labelling an event is its only write.
"""

from __future__ import annotations

import io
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


HELP = """[b #4ade80]Keys[/]

  [b]1 2 3 4[/]      Alerts, Health, Assets, Runs
  [b]↑ ↓ PgUp PgDn[/] move in the list
  [b]enter[/]        jump to the detail pane (tab or esc to come back)
  [b]r[/]            refresh now

  [b #4ade80]Alerts[/]
  [b]t[/] real   [b]f[/] false alarm   [b]k[/] expected   [b]u[/] clear label
  [b]o[/]          only open events
  [b]s[/]          minimum severity: any, medium, high
  [b]e[/]          jump to the explanation below the list

  [b]?[/] this help    [b]q[/] quit

Labels go to the monitor too, so [b]sigint tune[/] can use them.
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
    #health-scroll, #runs-scroll {{ height: 1fr; border: round {BORDER}; padding: 0 1; }}
    #status {{ height: 1; padding: 0 1; background: {PANEL}; color: {DIM_C}; }}
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("question_mark", "help", "keys"),
        Binding("1", "tab('alerts')", "alerts"),
        Binding("2", "tab('health')", "health"),
        Binding("3", "tab('assets')", "assets"),
        Binding("4", "tab('runs')", "runs"),
        Binding("r", "refresh", "refresh"),
        Binding("t", "label('true')", "real", show=False),
        Binding("f", "label('false')", "false alarm", show=False),
        Binding("k", "label('known')", "expected", show=False),
        Binding("u", "label('clear')", "clear label", show=False),
        Binding("o", "toggle_open", "open only", show=False),
        Binding("s", "cycle_severity", "severity", show=False),
        Binding("e", "explain", "explain", show=False),
    ]

    def __init__(self, state_url: str, file: str | None = None, source: str | None = None, refresh: float = 30.0,
                 now: Any = None):
        super().__init__()
        from .assets import AssetRegistry
        from .events import EventLog
        from .state import make_store

        self.url, self.file, self.source, self.every, self.now = state_url, file, source, refresh, now
        self.registry, self.store, self.event_log = AssetRegistry.from_url(state_url), make_store(state_url), \
            EventLog.from_url(state_url)
        self.events: list = []
        self.open_only, self.min_sev = False, None
        self._explained: dict[str, Any] = {}
        self._data: dict[str, Any] = {}

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="alerts", id="tabs"):
            with TabPane("1 Alerts", id="alerts"):
                with Vertical():
                    yield DataTable(id="alerts-table", cursor_type="row", zebra_stripes=False)
                    with VerticalScroll(classes="detail", id="alert-scroll"):
                        yield Panel(id="alert-detail")
            with TabPane("2 Health", id="health"):
                with VerticalScroll(id="health-scroll"):
                    yield Panel(id="health-panel")
            with TabPane("3 Assets", id="assets"):
                with Vertical():
                    yield DataTable(id="assets-table", cursor_type="row")
                    with VerticalScroll(classes="detail", id="asset-scroll"):
                        yield Panel(id="asset-detail")
            with TabPane("4 Runs", id="runs"):
                with VerticalScroll(id="runs-scroll"):
                    yield Panel(id="runs-panel")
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
        if self.every:
            self.set_interval(self.every, self.action_refresh)
        at.focus()

    # ------------------------------------------------------------------ data
    def _status(self, msg: str = "") -> None:
        f = []
        if self.open_only:
            f.append("open only")
        if self.min_sev:
            f.append(f"{self.min_sev}+")
        filt = f"  ·  filter: {', '.join(f)}" if f else ""
        line = Text.assemble((f"{len(self.events)} events{filt}", ACCENT))
        if msg:
            line.append("  ·  ", DIM_C)
            line.append(msg, DIM_C)
        self.query_one("#status", Static).update(line)

    def action_refresh(self) -> None:
        self._load_alerts()
        self._load_assets()
        self._draw_health()
        self._draw_runs()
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
                lambda w: Text("Nothing in the event log yet. Events appear here after `sigint assets run` or "
                               "`sigint assets schedule`.", DIM_C))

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
        self.query_one({"alerts": "#alerts-table", "assets": "#assets-table", "health": "#health-scroll",
                        "runs": "#runs-scroll"}[tab]).focus()

    def action_detail(self) -> None:
        tab = self.query_one("#tabs", TabbedContent).active
        target = {"alerts": "#alert-scroll", "assets": "#asset-scroll"}.get(tab)
        if target:
            self.query_one(target).focus()

    @on(TabbedContent.TabActivated)
    def _tab_activated(self, ev: TabbedContent.TabActivated) -> None:
        pane = ev.pane.id if ev.pane is not None else None
        target = {"alerts": "#alerts-table", "assets": "#assets-table", "health": "#health-scroll",
                  "runs": "#runs-scroll"}.get(pane)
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


def run_tui(state_url: str, file: str | None = None, source: str | None = None, refresh: float = 30.0) -> int:
    SigintTUI(state_url, file=file, source=source, refresh=refresh).run()
    return 0
