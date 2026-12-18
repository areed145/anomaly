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

from .tui import ACCENT, BG, BORDER, DIM_C, PANEL, Panel

DETECTORS = ("robust_z", "ewma", "pca", "mahalanobis", "isolation_forest", "matrix_profile")
WINDOWS = (None, "7D", "3D", "1D", "6h")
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

    def __init__(self, url: str, asset_id: str | None = None, file: str | None = None, source: str | None = None,
                 registry: Any = None, store: Any = None, event_log: Any = None):
        super().__init__()
        self.url, self.asset_id, self.file, self.source = url, asset_id, file, source
        self.registry, self.store, self.event_log = registry, store, event_log
        self.data: Any = None
        self.error: str | None = None
        self.mode, self.show_scores, self.det_i, self.win_i = "charts", False, 0, 0
        self.tune_i = 0
        self._res: dict[tuple, Any] = {}
        self._profile = self._pm = None
        self._tune: dict[int, Any] = {}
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
        if self.data is not None and len(self.data):
            t.append(f"  ·  {self.data.shape[1]} tags, {len(self._window())} rows", DIM_C)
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
        import pandas as pd

        try:
            if self.asset_id:
                from .incidents import load_asset_data

                a = self.registry.get(self.asset_id)
                if self.source:
                    end = pd.Timestamp.now(tz="UTC")
                    df = load_asset_data(a, source=self.source, start=end - pd.Timedelta("30D"), end=end)
                else:
                    df = load_asset_data(a, file=self.file)
            elif self.file:
                from .connectors.files import read_timeseries

                df = read_timeseries(self.file)
                df = df.apply(lambda c: c if c.dtype.kind in "fiub" else pd.to_numeric(c, errors="coerce"))
            else:
                raise LookupError("nothing to explore: highlight an asset on the Assets tab, or start the console "
                                  "with --file")
            df = df.dropna(axis=1, how="all")
            if not len(df) or not df.shape[1]:
                raise LookupError("no data in range")
        except Exception as e:
            self.app.call_from_thread(self._failed, str(e.args[0] if e.args else type(e).__name__))
            return
        self.data = df
        self.app.call_from_thread(self._loaded)

    def _failed(self, msg: str) -> None:
        self.error = msg
        for t in TABS:
            self._panel(t).show(lambda w, m=msg: Text(f"can't explore this: {m}", "#fbbf24"))
        self._status()

    def _loaded(self) -> None:
        self._status()
        self._draw(self.active)

    def _window(self):
        from .view import window

        return window(self.data, last=WINDOWS[self.win_i]) if WINDOWS[self.win_i] else self.data

    # ------------------------------------------------------------------ drawing
    def _draw(self, tab: str) -> None:
        if self.data is None:
            return
        {"chart": self._draw_chart, "profile": self._draw_profile, "discover": self._draw_discover,
         "tune": self._draw_tune}[tab]()

    def _draw_chart(self) -> None:
        from .view import ViewOptions, detect, render

        df = self._window()
        key = (DETECTORS[self.det_i], WINDOWS[self.win_i])
        if key not in self._res:
            try:
                self._res[key] = detect(df, DETECTORS[self.det_i], train_fraction=0.3)
            except Exception as e:
                self._res[key] = None
                self._status(f"{DETECTORS[self.det_i]} failed: {e}")
        res = self._res[key]

        def make(w):
            opts = ViewOptions(mode=self.mode, width=w, height=8, scores=self.show_scores,
                               normalize=self.mode == "overlay", max_charts=40)
            return render(df, res, opts, title=self.title_text)

        self._panel("chart").show(make)

    def _draw_profile(self) -> None:
        if self._profile is None:
            from .service.core import profile

            self._profile = profile(self.data)
        from .console import profile_view

        prof = self._profile
        self._panel("profile").show(lambda w: profile_view(prof))

    def _draw_discover(self) -> None:
        if self._pm is None:
            self._panel("discover").show(lambda w: Text("mapping the process from the data…", DIM_C))
            self._discover()
            return
        pm, d = self._pm
        from .panels import discover_view

        self._panel("discover").show(lambda w: discover_view(pm, d, width=w - 2, top=15))

    @work(thread=True, exclusive=True, group="ex-discover")
    def _discover(self) -> None:
        import pandas as pd

        from .discovery import discover
        from .preprocessing import resample

        try:
            df = self.data
            pm = discover(df, max_lag="2h")
            d = resample(df, pm.freq, method="time_weighted", max_gap=pd.Timedelta(pm.freq) * 20) if pm.freq else df
        except Exception as e:
            msg = str(e.args[0] if e.args else type(e).__name__)
            self.app.call_from_thread(
                lambda: self._panel("discover").show(lambda w: Text(f"discovery failed: {msg}", "#fbbf24")))
            return
        self._pm = (pm, d)
        self.app.call_from_thread(self._draw_discover)

    def _monitors(self) -> list:
        a = self.registry.get(self.asset_id) if self.asset_id else None
        return [m for m in a.monitors if m.status == "fitted"] if a else []

    def _draw_tune(self) -> None:
        if self.tune_i not in self._tune:
            self._panel("tune").show(lambda w: Text("back-testing on history…", DIM_C))
            self._backtest(self.tune_i)
            return
        bt = self._tune[self.tune_i]
        from rich.console import Group

        from .panels import tune_view

        if isinstance(bt, str):
            self._panel("tune").show(lambda w: Text(bt, "#fbbf24"))
            return
        hint = Text("  n next monitor  ·  a save the suggested threshold" if self.asset_id else
                    "  n next detector", DIM_C)
        self._panel("tune").show(lambda w: Group(tune_view(bt, width=w - 2), hint))

    @work(thread=True, exclusive=True, group="ex-tune")
    def _backtest(self, i: int) -> None:
        from .incidents import backtest_detector, backtest_monitor

        try:
            if self.asset_id:
                mons = self._monitors()
                if not mons:
                    raise LookupError(f"{self.asset_id} has no fitted monitor to tune")
                entry = mons[i % len(mons)]
                bt = backtest_monitor(self.registry.get(self.asset_id), entry, self.data, self.store, self.event_log)
            else:
                bt = backtest_detector(self.data, DETECTORS[i % len(DETECTORS)], train_fraction=0.3)
        except Exception as e:
            bt = f"can't back-test this: {e.args[0] if e.args else type(e).__name__}"
        self._tune[i] = bt
        self.app.call_from_thread(self._tuned, i)

    def _tuned(self, i: int) -> None:
        if i == self.tune_i and self.active == "tune":
            self._draw_tune()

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

    def action_mode(self) -> None:
        from .view import MODES

        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]
        self._status()
        self._draw_chart() if self.data is not None else None

    def action_scores(self) -> None:
        self.show_scores = not self.show_scores
        self._draw_chart() if self.data is not None else None

    def action_detector(self) -> None:
        self.det_i = (self.det_i + 1) % len(DETECTORS)
        self._status()
        self._draw_chart() if self.data is not None else None

    def action_window(self) -> None:
        self.win_i = (self.win_i + 1) % len(WINDOWS)
        self._status()
        self._draw_chart() if self.data is not None else None

    def action_next(self) -> None:
        if self.active != "tune" or self.data is None:
            return
        n = len(self._monitors()) if self.asset_id else len(DETECTORS)
        self.tune_i = (self.tune_i + 1) % max(1, n)
        self._draw_tune()

    def action_apply(self) -> None:
        if self.active != "tune" or not self.asset_id:
            return
        bt = self._tune.get(self.tune_i)
        if bt is None or isinstance(bt, str) or bt.recommended is None:
            self._status("no suggested threshold to save")
            return
        from .incidents import apply_threshold

        entry = self._monitors()[self.tune_i % len(self._monitors())]
        apply_threshold(self.registry, self.store, self.asset_id, entry.name, bt.recommended)
        self.applied[entry.name] = bt.recommended
        self._status(f"saved threshold {bt.recommended:g} on {self.asset_id} / {entry.name}")
