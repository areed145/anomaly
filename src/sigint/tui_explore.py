"""Explore: charts, profile, discovery and tuning for one asset or one file, inside the console.

``x`` on the main screen opens :class:`ExploreScreen` for the highlighted asset (Assets or Alerts tab) or, with no
asset, for the console's ``--file``. Four tabs:

1. **Chart**: every tag with anomalies marked. ``m`` cycles the layout (charts, overview, overlay, heatmap,
   histogram), ``c`` adds the score under each chart, ``d`` cycles the detector that marks anomalies, ``w`` narrows
   the time window.
2. **Profile**: sampling, gaps, range and flat stretches per tag.
3. **Discover**: units, lead/lag, control loops and key variables, mapped from the data.
4. **Tune**: an alert-rate back-test over a threshold grid. For an asset it re-scores a registered monitor with its
   fitted model and its labels; ``n`` moves to the next monitor and ``a`` saves the suggested threshold. For a file
   it back-tests the detector; ``n`` moves to the next one.

``esc`` or ``q`` goes back. Only ``a`` writes, and only Sigint's own state (the monitor's threshold).

Every panel is drawn by the console's operations layer (:meth:`sigint.ops.Ops.view` with ``"explore"``), which
loads the data once and keeps the detections, profile, process map and back-tests; with ``sigint --connect URL``
the server does that work and sends the panels back.
"""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Static, TabbedContent, TabPane

from .ops import DETECTORS, WINDOWS
from .tui import ACCENT, BG, BORDER, DIM_C, PANEL, Panel

TABS = ("chart", "profile", "discover", "tune")


class ExploreScreen(Screen):
    DEFAULT_CSS = f"""
    ExploreScreen {{ background: {BG}; }}
    ExploreScreen TabbedContent {{ height: 1fr; }}
    ExploreScreen Tabs {{ background: {PANEL}; }}
    ExploreScreen VerticalScroll {{ height: 1fr; border: round {BORDER}; padding: 0 1; }}
    ExploreScreen VerticalScroll:focus {{ border: round {ACCENT}; }}
    #ex-status {{ height: 1; padding: 0 1; background: {PANEL}; color: {DIM_C}; }}
    """
    BINDINGS = [
        Binding("escape", "back", "back"),
        Binding("q", "back", "back", show=False),
        Binding("1", "tab('chart')", "chart"),
        Binding("2", "tab('profile')", "profile"),
        Binding("3", "tab('discover')", "discover"),
        Binding("4", "tab('tune')", "tune"),
        Binding("m", "mode", "layout"),
        Binding("c", "scores", "scores"),
        Binding("d", "detector", "detector"),
        Binding("w", "window", "window"),
        Binding("n", "next", "next monitor"),
        Binding("a", "apply", "apply suggested"),
    ]

    def __init__(self, ops: Any, asset_id: str | None = None, file: str | None = None):
        super().__init__()
        self.ops, self.asset_id, self.file = ops, asset_id, file
        self.target = f"asset:{asset_id}" if asset_id else (f"file:{file}" if file else "file")
        self.data: dict | None = None  # what the data is: tags, rows, start, end
        self.error: str | None = None
        self.mode, self.show_scores, self.det_i, self.win_i = "charts", False, 0, 0
        self.tune_i = 0
        self.drawn: set[str] = set()  # tabs drawn at least once
        self._tune: dict[int, Any] = {}
        self._tune_n: int | None = None
        self.applied: dict[str, float] = {}

    # ------------------------------------------------------------------ layout
    @property
    def title_text(self) -> str:
        return self.asset_id or self.file or "data"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="ex-chart", id="ex-tabs"):
            for i, t in enumerate(TABS, 1):
                with TabPane(f"{i} {t.title()}", id=f"ex-{t}"):
                    with VerticalScroll(id=f"ex-{t}-scroll"):
                        yield Panel(id=f"ex-{t}-panel")
        yield Static(id="ex-status")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = f"explore · {self.title_text}"
        for t in TABS:
            self._panel(t).show(lambda w: Text("loading the data…", DIM_C))
        self.query_one("#ex-chart-scroll").focus()
        self._load()

    def _panel(self, tab: str) -> Panel:
        return self.query_one(f"#ex-{tab}-panel", Panel)

    def _status(self, msg: str = "") -> None:
        t = Text(f"{self.title_text}", ACCENT)
        if self.data:
            t.append(f"  ·  {len(self.data['tags'])} tags, {self.data['rows']:,} rows", DIM_C)
        t.append(f"  ·  layout {self.mode}  ·  detector {DETECTORS[self.det_i]}", DIM_C)
        if WINDOWS[self.win_i]:
            t.append(f"  ·  last {WINDOWS[self.win_i]}", DIM_C)
        if msg:
            t.append(f"  ·  {msg}", "#fbbf24")
        self.query_one("#ex-status", Static).update(t)

    @property
    def active(self) -> str:
        return self.query_one("#ex-tabs", TabbedContent).active.removeprefix("ex-")

    # ------------------------------------------------------------------ data
    @work(thread=True, exclusive=True, group="ex-load")
    def _load(self) -> None:
        try:
            info = self.ops.explore(self.target)
        except Exception as e:
            self.app.call_from_thread(self._failed, str(e.args[0] if e.args else type(e).__name__))
            return
        self.data = info
        self.app.call_from_thread(self._loaded)

    def _failed(self, msg: str) -> None:
        self.error = msg
        for t in TABS:
            self._panel(t).show(lambda w, m=msg: Text(f"can't explore this: {m}", "#fbbf24"))
        self._status()

    def _loaded(self) -> None:
        self._status()
        self._draw(self.active)

    # ------------------------------------------------------------------ drawing
    def _draw(self, tab: str) -> None:
        if self.data is None:
            return
        if tab == "tune" and self.tune_i not in self._tune:
            self._panel("tune").show(lambda w: Text("back-testing on history…", DIM_C))
            self._backtest(self.tune_i)
            return
        wait = {"discover": "mapping the process from the data…", "profile": "profiling…"}.get(tab)
        p = {"target": self.target, "tab": tab}
        if tab == "chart":
            p.update(mode=self.mode, scores=self.show_scores, detector=self.det_i, window=self.win_i)
        if tab == "tune":
            p["tune"] = self.tune_i
        self._panel(tab).fetch(self.ops, "explore", wait=Text(wait, DIM_C) if wait else None,
                               done=lambda t=tab: self.drawn.add(t), **p)

    @work(thread=True, exclusive=True, group="ex-tune")
    def _backtest(self, i: int) -> None:
        try:
            bt = self.ops.tune(self.target, i)
        except Exception as e:
            bt = f"can't back-test this: {e.args[0] if e.args else type(e).__name__}"
        self._tune[i] = bt
        self.app.call_from_thread(self._tuned, i)

    def _tuned(self, i: int) -> None:
        if i != self.tune_i or self.active != "tune":
            return
        bt = self._tune[i]
        if isinstance(bt, str):
            self._panel("tune").show(lambda w: Text(bt, "#fbbf24"))
            return
        self._draw("tune")

    # ------------------------------------------------------------------ keys
    def on_tabbed_content_tab_activated(self, ev: TabbedContent.TabActivated) -> None:
        tab = (ev.pane.id or "").removeprefix("ex-") if ev.pane is not None else ""
        if tab in TABS:
            self.query_one(f"#ex-{tab}-scroll").focus()
            if self.error is None:
                self._draw(tab)

    def action_tab(self, tab: str) -> None:
        self.query_one("#ex-tabs", TabbedContent).active = f"ex-{tab}"

    def action_back(self) -> None:
        self.dismiss(self.applied)

    def _redraw_chart(self) -> None:
        self._status()
        if self.data is not None:
            self._draw("chart")

    def action_mode(self) -> None:
        from .view import MODES

        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        self._redraw_chart()

    def action_scores(self) -> None:
        self.show_scores = not self.show_scores
        self._redraw_chart()

    def action_detector(self) -> None:
        self.det_i = (self.det_i + 1) % len(DETECTORS)
        self._redraw_chart()

    def action_window(self) -> None:
        self.win_i = (self.win_i + 1) % len(WINDOWS)
        self._redraw_chart()

    def action_next(self) -> None:
        if self.active != "tune" or self.data is None:
            return
        if self._tune_n is None:
            try:
                self._tune_n = self.ops.tune_count(self.target)
            except Exception:
                self._tune_n = 1
        self.tune_i = (self.tune_i + 1) % max(1, self._tune_n)
        self._draw("tune")

    def action_apply(self) -> None:
        if self.active != "tune" or not self.asset_id:
            return
        bt = self._tune.get(self.tune_i)
        if bt is None or isinstance(bt, str) or bt.recommended is None or not getattr(bt, "monitor", None):
            self._status("no suggested threshold to save")
            return
        try:
            self.ops.apply_threshold(self.asset_id, bt.monitor, bt.recommended)
        except Exception as e:
            self._status(f"can't save it: {e.args[0] if e.args else type(e).__name__}")
            return
        self.applied[bt.monitor] = bt.recommended
        self._status(f"saved threshold {bt.recommended:g} on {self.asset_id} / {bt.monitor}")
