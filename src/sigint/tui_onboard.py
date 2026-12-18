"""Onboarding and scheduling in the console (``sigint``).

``n`` opens :class:`OnboardScreen`, three steps on one screen:

1. **Source.** A historian URL, file or folder; the AF database or element to read the hierarchy from (PI Web API),
   or an AF-style CSV (optional for ADX and for files with ``ASSET.attribute`` tags); and how much history.
2. **Review.** Every asset found, with its template (or the monitors discovery suggests), tag count, mapping-QC
   issues and what discovery made of it. ``space`` leaves an asset out, ``t`` cycles its template through those
   that fit and "discovered" (no template). Nothing is fitted or saved yet.
3. **Fit.** The ticked assets are fitted and registered, with progress, then ``p`` starts the scheduler.

``p`` on the main screen opens :class:`ScheduleScreen` (source and cadence) or stops a running scheduler. The
scheduler runs in the console's process and stops when it quits; for production run
``sigint serve --source URL`` headless.

Like the rest of the console, this writes only Sigint's own state: the asset registry and fitted monitors.
"""

from __future__ import annotations

from typing import Any

from rich.console import Group
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, ContentSwitcher, DataTable, Footer, Header, Input, Label, Static

from .tui import ACCENT, BG, BORDER, DIM_C, PANEL, Panel

WARN, BAD = "#fbbf24", "#f87171"

INTRO = Text.assemble(
    ("Onboard assets\n\n", f"bold {ACCENT}"),
    "Point Sigint at a historian and an AF hierarchy. It reads the history, finds the assets, checks the mapping, "
    "runs discovery on each one and proposes monitors: an asset template where the attributes fit one, otherwise "
    "the monitors discovery suggests. You review the plan before anything is fitted or saved.\n\n",
    ("Source  ", "bold"), ("pi+https://server/piwebapi?auth=kerberos · adx://cluster/db?auth=managed_identity · "
                          "a CSV/Parquet file or a folder of them\n", DIM_C),
    ("AF  ", "bold"), ("for PI Web API, the AF database or element to onboard (\\\\server\\database[\\element]); "
                      "or a CSV with element, attribute, tag[, template]; optional for an ADX AF table or a file "
                      "whose tags are named ASSET.attribute\n", DIM_C),
)


def _short(n: int, what: str) -> str:
    return f"{n} {what}{'s' if n != 1 else ''}"


class OnboardScreen(Screen):
    DEFAULT_CSS = f"""
    OnboardScreen {{ background: {BG}; }}
    #ob-switch {{ height: 1fr; }}
    #step-source {{ padding: 1 2; }}
    #step-source Input {{ width: 100; margin-bottom: 1; }}
    #step-source Label {{ color: #e5e7eb; text-style: bold; }}
    #ob-intro {{ width: 110; margin-bottom: 1; }}
    #ob-msg {{ height: auto; margin-top: 1; }}
    #plan-table {{ height: auto; max-height: 45%; border: round {BORDER}; }}
    #plan-table:focus {{ border: round {ACCENT}; }}
    #plan-scroll, #fit-scroll {{ height: 1fr; border: round {BORDER}; padding: 0 1; }}
    .ob-buttons {{ height: auto; padding: 0 1; }}
    .ob-buttons Button {{ margin-right: 2; }}
    #ob-step {{ height: 1; padding: 0 1; background: {PANEL}; color: {ACCENT}; }}
    """
    BINDINGS = [
        Binding("escape", "back", "back"),
        Binding("space", "toggle", "include", show=False),
        Binding("t", "cycle_template", "template", show=False),
        Binding("f", "fit", "fit", show=False),
        Binding("p", "schedule", "schedule", show=False),
    ]

    def __init__(self, source: str = "", hierarchy: str = "", since: str = "30D"):
        super().__init__()
        self.defaults = (source, hierarchy, since)
        self.data = self.hier = self.ref = None
        self.source = ""
        self.plan: list[tuple[Any, bool]] = []
        self.include: dict[str, bool] = {}
        self.override: dict[str, str] = {}  # asset -> template, "" = discovered; absent = matched
        self.matched: dict[str, str | None] = {}  # the template onboarding picked by itself
        self.busy = False
        self.done = False

    def compose(self) -> ComposeResult:
        src, hier, since = self.defaults
        yield Header(show_clock=True)
        yield Static(id="ob-step")
        with ContentSwitcher(initial="step-source", id="ob-switch"):
            with VerticalScroll(id="step-source"):
                yield Static(INTRO, id="ob-intro")
                yield Label("Source")
                yield Input(value=src, placeholder="historian URL, file or folder", id="ob-source")
                yield Label("AF")
                yield Input(value=hier, placeholder="\\\\server\\database, or a hierarchy CSV (optional)",
                            id="ob-hier")
                yield Label("History to learn from")
                yield Input(value=since, placeholder="30D", id="ob-since")
                with Horizontal(classes="ob-buttons"):
                    yield Button("Find assets", id="ob-plan", variant="success")
                    yield Button("Cancel", id="ob-cancel")
                yield Static(id="ob-msg")
            with Vertical(id="step-review"):
                yield DataTable(id="plan-table", cursor_type="row")
                with VerticalScroll(id="plan-scroll"):
                    yield Panel(id="plan-detail")
                with Horizontal(classes="ob-buttons"):
                    yield Button("Fit and register  (f)", id="ob-fit", variant="success")
                    yield Button("Back  (esc)", id="ob-back")
            with Vertical(id="step-fit"):
                with VerticalScroll(id="fit-scroll"):
                    yield Panel(id="fit-panel")
                with Horizontal(classes="ob-buttons"):
                    yield Button("Start scheduling  (p)", id="ob-sched", variant="success", disabled=True)
                    yield Button("Done  (esc)", id="ob-done")
        yield Footer()

    def on_mount(self) -> None:
        self.app.sub_title = "onboarding"
        t = self.query_one("#plan-table", DataTable)
        for c in ("use", "asset", "template", "tags", "monitors", "discovery", "qc", "notes"):
            t.add_column(c, key=c)
        self._step("1 / 3  source", "enter a source, then Find assets")
        self.query_one("#ob-source", Input).focus()

    # ------------------------------------------------------------------ helpers
    def _step(self, title: str, hint: str = "") -> None:
        self.query_one("#ob-step", Static).update(Text.assemble((f"Onboard  ·  step {title}", f"bold {ACCENT}"),
                                                                ("   " + hint if hint else "", DIM_C)))

    def _msg(self, text: str, style: str = DIM_C) -> None:
        self.query_one("#ob-msg", Static).update(Text(text, style))

    def _show(self, step: str) -> None:
        self.query_one("#ob-switch", ContentSwitcher).current = step

    # ------------------------------------------------------------------ step 1: plan
    @on(Button.Pressed, "#ob-plan")
    @on(Input.Submitted)
    def _plan(self) -> None:
        if self.busy:
            return
        src = self.query_one("#ob-source", Input).value.strip()
        if not src:
            self._msg("give a source first", WARN)
            return
        self.busy = True
        self._msg("reading history…")
        self._plan_worker(src, self.query_one("#ob-hier", Input).value.strip() or None,
                          self.query_one("#ob-since", Input).value.strip() or "30D")

    @work(thread=True, exclusive=True, group="onboard")
    def _plan_worker(self, src: str, hier: str | None, since: str) -> None:
        from .assets import plan_onboarding
        from .runner import onboarding_history

        app: Any = self.app
        try:
            data, h, ref = onboarding_history(src, hier, since=since)
            if data is None or data.empty:
                raise ValueError(f"no data in the last {since} from {src}")
            self.app.call_from_thread(self._msg, f"read {len(data):,} rows × {data.shape[1]} tags  ·  checking the "
                                                 "mapping and running discovery…")
            plan = plan_onboarding(data, app.registry, app.store, hierarchy=h,
                                   progress=lambda el, i, n: self.app.call_from_thread(
                                       self._msg, f"discovering {el}  ({i + 1}/{n})…"))
        except Exception as e:
            msg = e.args[0] if e.args else type(e).__name__
            self.app.call_from_thread(self._plan_failed, str(msg))
            return
        self.data, self.hier, self.ref, self.source = data, h, ref, src
        self.app.call_from_thread(self._plan_ready, plan)

    def _plan_failed(self, msg: str) -> None:
        self.busy = False
        self._msg(f"can't plan: {msg}", BAD)

    def _plan_ready(self, plan: list) -> None:
        self.busy = False
        self.plan = plan
        if not plan:
            self._msg("no assets found: give an AF hierarchy, or name tags ASSET.attribute", WARN)
            return
        self.include = {a.id: not registered for a, registered in plan}
        self.matched = {a.id: a.template for a, _ in plan}
        self._fill_plan()
        self._show("step-review")
        self.query_one("#plan-table", DataTable).focus()

    # ------------------------------------------------------------------ step 2: review
    def _row(self, a, registered: bool) -> list:
        use = self.include.get(a.id, False)
        d = a.discovery or {}
        if d.get("error"):
            disc = Text("failed", WARN)
        else:
            kinds = d.get("kinds") or {}
            disc = Text(", ".join(f"{v} {k}" for k, v in list(kinds.items())[:3]) or "–", DIM_C)
            if d.get("loops"):
                disc.append(f" · {_short(len(d['loops']), 'loop')}", DIM_C)
        q = a.qc or {}
        hi = int((q.get("by_severity") or {}).get("high", 0))
        qc = Text(str(q.get("n_issues", 0)), BAD if hi else (WARN if q.get("n_issues") else DIM_C))
        note = "registered: skipped" if registered else "; ".join(a.reasons)
        tmpl = Text(a.template or "discovered", ACCENT if a.template else WARN)
        if a.id in self.override:
            tmpl.append(" (set)", DIM_C)
        return [Text("[x]" if use else "[ ]", ACCENT if use else DIM_C), Text(a.id, ACCENT if use else DIM_C), tmpl,
                str(len(a.tags)), str(len(a.monitors)), disc, qc, Text(note, WARN if a.reasons else DIM_C)]

    def _fill_plan(self) -> None:
        t = self.query_one("#plan-table", DataTable)
        keep = t.cursor_row
        t.clear()
        for a, registered in self.plan:
            t.add_row(*self._row(a, registered), key=a.id)
        if self.plan:
            t.move_cursor(row=min(keep or 0, len(self.plan) - 1))
            self._detail(self.plan[t.cursor_row][0])
        n = sum(self.include.values())
        self._step("2 / 3  review", f"{_short(len(self.plan), 'asset')} found, {n} to onboard  ·  space include/skip"
                                    "  ·  t template  ·  f fit and register")

    def _current(self) -> tuple[Any, bool] | None:
        t = self.query_one("#plan-table", DataTable)
        if not self.plan or t.cursor_row is None or t.cursor_row >= len(self.plan):
            return None
        return self.plan[t.cursor_row]

    def _detail(self, a) -> None:
        from .assets import fitting_templates
        from .console import asset_view

        opts = fitting_templates(list(a.tags))
        line = Text.assemble(("templates that fit: ", DIM_C), (", ".join(opts) or "none", "bold"),
                             ("   ·   t cycles: matched → other templates that fit → discovered (none)", DIM_C))
        self.query_one("#plan-detail", Panel).show(lambda w: Group(asset_view(a), Text(""), line))

    @on(DataTable.RowHighlighted, "#plan-table")
    def _highlighted(self, ev: DataTable.RowHighlighted) -> None:
        cur = self._current()
        if cur is not None:
            self._detail(cur[0])

    def action_toggle(self) -> None:
        cur = self._current()
        if cur is None or self.query_one("#ob-switch", ContentSwitcher).current != "step-review":
            return
        a, registered = cur
        if registered:
            self.notify(f"{a.id} is already registered; remove it first to onboard it again", severity="warning")
            return
        self.include[a.id] = not self.include.get(a.id, False)
        self._fill_plan()

    def action_cycle_template(self) -> None:
        from .assets import fitting_templates

        cur = self._current()
        if cur is None or self.busy or self.query_one("#ob-switch", ContentSwitcher).current != "step-review":
            return
        a = cur[0]
        auto = self.matched.get(a.id)  # None = matched; then the other templates that fit; "" = discovered
        opts: list[str | None] = [None, *[x for x in fitting_templates(list(a.tags)) if x != auto]]
        if auto is not None:
            opts.append("")
        if len(opts) == 1:
            self.notify(f"{a.id}: no other template fits these attributes", severity="warning")
            return
        now = self.override.get(a.id)
        nxt = opts[(opts.index(now) + 1) % len(opts)] if now in opts else opts[1]
        if nxt is None:
            self.override.pop(a.id, None)
        else:
            self.override[a.id] = nxt
        self.busy = True
        what = "discovered monitors" if nxt == "" else (nxt or "the matched template")
        self.notify(f"{a.id}: re-planning with {what}")
        self._replan(a, nxt)

    @work(thread=True, exclusive=True, group="onboard")
    def _replan(self, a, template: str | None) -> None:
        from .assets import onboard_asset

        app: Any = self.app
        try:
            new = onboard_asset(a.id, self.data, a.tags, app.store, template_hint=a.template_hint, template=template,
                                fit=False, qc=a.qc)
        except Exception as e:
            self.app.call_from_thread(self._replan_done, None, f"{type(e).__name__}: {e}")
            return
        self.app.call_from_thread(self._replan_done, new, "")

    def _replan_done(self, new, err: str) -> None:
        self.busy = False
        if new is None:
            self.notify(err, severity="error")
            return
        self.plan = [(new, reg) if a.id == new.id else (a, reg) for a, reg in self.plan]
        self._fill_plan()

    # ------------------------------------------------------------------ step 3: fit
    @on(Button.Pressed, "#ob-fit")
    def action_fit(self) -> None:
        if self.busy or self.query_one("#ob-switch", ContentSwitcher).current != "step-review":
            return
        only = [a.id for a, _ in self.plan if self.include.get(a.id)]
        if not only:
            self.notify("nothing ticked to onboard", severity="warning")
            return
        self.busy = True
        self._show("step-fit")
        self._step("3 / 3  fit", f"fitting {_short(len(only), 'asset')}…")
        self.query_one("#fit-panel", Panel).show(lambda w: Text("starting…", DIM_C))
        self._fit_worker(only)

    @work(thread=True, exclusive=True, group="onboard")
    def _fit_worker(self, only: list[str]) -> None:
        from .assets import onboard

        app: Any = self.app
        done: list[str] = []

        def progress(el, i, n):
            done.append(el)
            self.app.call_from_thread(self.query_one("#fit-panel", Panel).show, lambda w: Text.assemble(
                (f"fitting {el}  ({i + 1}/{n})\n\n", f"bold {ACCENT}"),
                ("done: " + ", ".join(done[:-1]) if len(done) > 1 else "", DIM_C)))

        try:
            rows = onboard(self.data, app.registry, app.store, hierarchy=self.hier, only=only,
                           templates={k: v for k, v in self.override.items() if k in only}, source=self.ref,
                           progress=progress)
        except Exception as e:
            self.app.call_from_thread(self._fit_failed, f"{type(e).__name__}: {e}")
            return
        self.app.call_from_thread(self._fit_done, rows)

    def _fit_failed(self, msg: str) -> None:
        self.busy = False
        self._step("3 / 3  fit", "failed")
        self.query_one("#fit-panel", Panel).show(lambda w: Text(f"onboarding failed: {msg}", BAD))

    def _fit_done(self, rows: list[dict]) -> None:
        from .console import onboard_view

        self.busy = False
        self.done = True
        app: Any = self.app
        if not app.source:
            app.source = self.source  # for charts
        app.last_source = self.source
        fitted = sum(r.get("fitted", 0) for r in rows)
        self._step("3 / 3  done", f"{_short(len(rows), 'asset')} registered, {fitted} monitors fitted  ·  "
                                  "p start scheduling  ·  esc back to the console")
        self.query_one("#fit-panel", Panel).show(lambda w: onboard_view(rows))
        b = self.query_one("#ob-sched", Button)
        b.disabled = False
        b.focus()

    # ------------------------------------------------------------------ navigation
    @on(Button.Pressed, "#ob-sched")
    def action_schedule(self) -> None:
        if not self.done:
            return
        self.dismiss(True)
        app: Any = self.app
        app.push_screen(ScheduleScreen(self.source, getattr(app, "last_every", "15min")))

    @on(Button.Pressed, "#ob-cancel")
    @on(Button.Pressed, "#ob-back")
    @on(Button.Pressed, "#ob-done")
    def action_back(self) -> None:
        if self.busy:
            self.notify("still working…", severity="warning")
            return
        cur = self.query_one("#ob-switch", ContentSwitcher).current
        if cur == "step-review":
            self._show("step-source")
            self._step("1 / 3  source", "change the source, then Find assets")
            self.query_one("#ob-source", Input).focus()
        else:
            self.dismiss(self.done)


class ScheduleScreen(ModalScreen):
    """Source and cadence for the in-console scheduler."""

    DEFAULT_CSS = f"""
    ScheduleScreen {{ align: center middle; background: {BG} 60%; }}
    #sched-box {{ width: 90; height: auto; padding: 1 3; background: {PANEL}; border: round {ACCENT}; }}
    #sched-box Input {{ margin-bottom: 1; }}
    #sched-box Label {{ text-style: bold; }}
    #sched-msg {{ height: auto; }}
    .ob-buttons {{ height: auto; }}
    .ob-buttons Button {{ margin-right: 2; }}
    """
    BINDINGS = [Binding("escape", "cancel", "cancel")]

    def __init__(self, source: str = "", every: str = "15min"):
        super().__init__()
        self.source, self.every = source, every

    def compose(self) -> ComposeResult:
        with Vertical(id="sched-box"):
            yield Static(Text.assemble(("Start scheduling\n\n", f"bold {ACCENT}"),
                                       ("Every active asset is read from the source on this cadence, from its own "
                                        "cursor, and its monitors run on the new data. The scheduler runs inside "
                                        "this console and stops when it quits.\n", DIM_C)))
            yield Label("Source")
            yield Input(value=self.source, placeholder="historian URL, file or folder", id="sched-source")
            yield Label("Every")
            yield Input(value=self.every, placeholder="15min", id="sched-every")
            with Horizontal(classes="ob-buttons"):
                yield Button("Start", id="sched-start", variant="success")
                yield Button("Cancel", id="sched-cancel")
            yield Static(id="sched-msg")

    def on_mount(self) -> None:
        self.query_one("#sched-every" if self.source else "#sched-source", Input).focus()

    @on(Button.Pressed, "#sched-start")
    @on(Input.Submitted)
    def _start(self) -> None:
        import pandas as pd

        src = self.query_one("#sched-source", Input).value.strip()
        every = self.query_one("#sched-every", Input).value.strip() or "15min"
        try:
            if pd.Timedelta(every) <= pd.Timedelta(0):
                raise ValueError
        except ValueError:
            self.query_one("#sched-msg", Static).update(Text(f"not a cadence: {every!r} (try 1min, 15min, 1h)", BAD))
            return
        if not src:
            self.query_one("#sched-msg", Static).update(Text("give a source", BAD))
            return
        app: Any = self.app
        err = app.start_scheduler(src, every)
        if err:
            self.query_one("#sched-msg", Static).update(Text(err, BAD))
            return
        self.dismiss(True)

    @on(Button.Pressed, "#sched-cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)
