"""The operating commands: ``sigint alerts``, ``health``, ``tune``, ``discover``, ``sinks`` and ``tui``.

Each command loads what it needs, builds a panel from :mod:`sigint.panels` and prints it (or ``--json``). The
keyboard console (:mod:`sigint.tui`) shows the same panels.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

SINK_HELP = ("forward opened, escalated and closed events: log, jsonl:PATH, https://..., teams+https://..., "
             "slack+https://..., mqtt://host/topic, kafka://host/topic (repeatable; env SIGINT_SINKS)")


def _state_url(url: str | None) -> str:
    return url or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db")


def _dump(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _show(renderable, a, title: str) -> None:
    """Print to the terminal, or write ``--save`` (.svg, .html or .txt)."""
    from rich.console import Console

    from .console import THEME, console

    save = getattr(a, "save", None)
    width = getattr(a, "width", None)
    if save:
        rec = Console(theme=THEME, record=True, width=width or 120, force_terminal=True, color_system="truecolor",
                      file=open(os.devnull, "w"))
        rec.print(renderable)
        if save.endswith(".svg"):
            rec.save_svg(save, title=title)
        elif save.endswith((".html", ".htm")):
            rec.save_html(save)
        else:
            rec.save_text(save)
        console.print(f"[sig.dim]saved to[/] {save}")
        return
    if width:
        console.width = width
    console.print(renderable)


def _live(frame, every: float | None, max_refreshes: int | None = None) -> int:
    """Draw ``frame()`` once, or redraw it every ``every`` seconds until Ctrl-C."""
    import time

    from .console import console

    if not every:
        console.print(frame())
        return 0
    from rich.live import Live

    with Live(frame(), console=console, auto_refresh=False, screen=False) as live:
        n = 0
        try:
            while max_refreshes is None or n < max_refreshes:
                time.sleep(every)
                live.update(frame(), refresh=True)
                n += 1
        except KeyboardInterrupt:
            pass
    return 0


def _width(a) -> int:
    from .console import console

    return getattr(a, "width", None) or console.width


# ---------------------------------------------------------------------------- parsers
def add_parsers(sub, fmt, state_help: str, src_help: str) -> None:
    def out_opts(p, follow: bool = False):
        g = p.add_argument_group("output")
        g.add_argument("--json", action="store_true", help="print the result as JSON")
        g.add_argument("--width", type=int, default=None, help="width in characters (default: terminal)")
        g.add_argument("--save", help="write the view to .svg, .html or .txt instead of the terminal")
        if follow:
            g.add_argument("--follow", type=float, default=None, metavar="SECONDS",
                           help="redraw every SECONDS until Ctrl-C")
            g.add_argument("--max-refreshes", type=int, default=None, help=argparse.SUPPRESS)

    def data_opts(p):
        g = p.add_argument_group("data (to draw and re-score events)")
        g.add_argument("--file", help="CSV/Parquet with the asset's tags (default: the file it was onboarded from)")
        g.add_argument("--source", help=src_help)

    al = sub.add_parser("alerts", help="what the scheduled monitors found: list events, chart one, explain it, label it",
                        epilog="Examples: sigint alerts  ·  sigint alerts --open --severity medium  ·  "
                               "sigint alerts show 3f2a91c  ·  sigint alerts explain 3f2a91c  ·  "
                               "sigint alerts label 3f2a91c false --note 'compressor wash'")
    al.add_argument("--state", default=None, help=state_help)
    asub = al.add_subparsers(dest="alerts_cmd", metavar="<action>", title="actions")
    ls = asub.add_parser("list", help="events, newest first, with an asset × time strip (the default action)",
                         formatter_class=fmt)
    ls.add_argument("--state", default=argparse.SUPPRESS, help=state_help)
    for p in (al, ls):
        f = p.add_argument_group("filters")
        f.add_argument("--asset", action="append", help="only this asset (repeatable)")
        f.add_argument("--monitor", help="only this monitor")
        f.add_argument("--since", help="only events since a time or a duration back from now, e.g. 7D")
        f.add_argument("--severity", choices=["low", "medium", "high"], help="at least this severity")
        f.add_argument("--open", action="store_true", help="only events still open")
        f.add_argument("--label", choices=["true", "false", "known", "none"], help="only events with this label")
        f.add_argument("--limit", type=int, default=40, help="table rows (default 40)")
        f.add_argument("--no-timeline", action="store_true", help="leave out the asset × time strip")
        out_opts(p, follow=True)
    for verb, what in (("show", "one event: the tags around it with its window shaded, and why it fired"),
                       ("explain", "why an event fired: inputs that moved first, score breakdown, similar past events")):
        x = asub.add_parser(verb, help=what, formatter_class=fmt)
        x.add_argument("event", help="event id (the first 4+ characters are enough)")
        x.add_argument("--state", default=argparse.SUPPRESS, help=state_help)
        data_opts(x)
        x.add_argument("--height", type=int, default=6, help="chart height in lines (default 6)")
        x.add_argument("--similar", type=int, default=5, help="similar past events to list (default 5)")
        out_opts(x)
    lb = asub.add_parser("label", help="mark an event real (true), a false alarm (false) or expected (known)",
                         formatter_class=fmt,
                         epilog="The label goes to the monitor too: `sigint tune --asset ID --monitor NAME` uses it.")
    lb.add_argument("event")
    lb.add_argument("label", choices=["true", "false", "known", "clear"])
    lb.add_argument("--note", default="", help="why, for whoever reads it next")
    lb.add_argument("--state", default=argparse.SUPPRESS, help=state_help)

    h = sub.add_parser("health", help="runner health: scheduler, last pull per asset, lag, stale assets, errors",
                       epilog="Run beside `sigint assets schedule` with --follow 30 for a live status screen.")
    h.add_argument("--state", default=None, help=state_help)
    h.add_argument("--stale-after", default="6h", help="call an asset stale after this long without data (default 6h)")
    h.add_argument("--runs", type=int, default=40, help="runs of history to read (default 40)")
    h.add_argument("--now", default=None, help=argparse.SUPPRESS)
    out_opts(h, follow=True)

    t = sub.add_parser("tune", help="try thresholds or detectors on history and see the alert rate before saving one",
                       epilog="Examples: sigint tune data.csv -t flow --detector robust_z,mad  ·  "
                              "sigint tune --asset U1 --monitor process_pca  ·  "
                              "sigint tune --asset U1 --monitor process_pca --apply suggested")
    t.add_argument("file", nargs="?", help="CSV/Parquet history; with --asset, the asset's history (default: the file "
                   "it was onboarded from, or --source)")
    t.add_argument("-t", "--tags", action="append", help="tags or globs to score (default: every tag)")
    t.add_argument("--detector", default="robust_z", help="detector(s) to try, comma list (default robust_z)")
    t.add_argument("--config", help="pipeline YAML/JSON instead of --detector")
    t.add_argument("--train-fraction", type=float, default=0.3, help="fit on this leading share (default 0.3)")
    t.add_argument("--asset", help="tune a registered monitor on this asset instead")
    t.add_argument("--monitor", help="with --asset: the monitor to tune (default: the one with most events)")
    t.add_argument("--state", default=None, help=state_help)
    t.add_argument("--source", help=src_help)
    t.add_argument("--since", default="30D", help="with --source: history to read (default 30D)")
    t.add_argument("--threshold", help="thresholds to try, comma list (default: a grid around the current one)")
    t.add_argument("--target-rate", type=float, default=1.0, help="alerts per day you can live with (default 1)")
    t.add_argument("--apply", metavar="VALUE", help="with --asset: save this threshold, or `suggested`")
    out_opts(t)

    d = sub.add_parser("discover", help="map the process from data: units, lead/lag, control loops, key variables",
                       epilog="Examples: sigint discover data.csv  ·  sigint discover data.csv --loops  ·  "
                              "sigint discover --asset U1 --leadlag --top 20")
    d.add_argument("file", nargs="?", help="CSV/Parquet history (or --source / --asset)")
    d.add_argument("-t", "--tags", action="append", help="tags or globs (default: every tag)")
    d.add_argument("--asset", help="the tags of this registered asset")
    d.add_argument("--state", default=None, help=state_help)
    d.add_argument("--source", help=src_help)
    d.add_argument("--since", default="14D", help="with --source: history to read (default 14D)")
    d.add_argument("--last", help="only the final stretch of the data, e.g. 7D")
    d.add_argument("--max-lag", default="2h", help="longest lead/lag to look for (default 2h)")
    d.add_argument("--top", type=int, default=15, help="links and key variables to list (default 15)")
    sec = d.add_argument_group("sections (default: all)")
    for s, what in (("clusters", "units: correlation matrix ordered by unit"), ("leadlag", "who moves first"),
                    ("loops", "control loops with pv/sp/op trends"), ("key", "key variables")):
        sec.add_argument(f"--{s}", action="store_true", help=what)
    out_opts(d)

    s = sub.add_parser("sinks", help="check where alerts are forwarded")
    ssub = s.add_subparsers(dest="sinks_cmd", required=True, metavar="<action>", title="actions")
    st = ssub.add_parser("test", help="send a test alert through each sink and report delivery", formatter_class=fmt,
                         epilog="Example: sigint sinks test --sink jsonl:alerts.jsonl --sink teams+https://...")
    st.add_argument("--sink", action="append", help=SINK_HELP)
    st.add_argument("--sinks", help="YAML file: sinks: [{name: ops-teams, url: teams+https://...}, ...]")
    st.add_argument("--json", action="store_true")
    st.add_argument("--width", type=int, default=None, help=argparse.SUPPRESS)

    tu = sub.add_parser("tui", help="keyboard console: alerts, event charts, health and assets in one screen",
                        epilog="Keys: 1-5 switch tabs, arrows move, enter opens, t/f/k label, r refresh, ? help, q quit."
                               " Needs `pip install sigint-ops[tui]`.")
    tu.add_argument("--state", default=None, help=state_help)
    data_opts(tu)
    tu.add_argument("--refresh", type=float, default=30.0, help="seconds between automatic refreshes (default 30)")
    tu.add_argument("--no-splash", action="store_true", help="skip the banner at launch")


# ---------------------------------------------------------------------------- commands
def run(a) -> int:
    if getattr(a, "width", None) and not getattr(a, "save", None):
        from .console import console

        console.width = a.width
    return {"alerts": alerts_cmd, "health": health_cmd, "tune": tune_cmd, "discover": discover_cmd,
            "sinks": sinks_cmd, "tui": tui_cmd}[a.cmd](a)


def _filters(a) -> dict:
    return {"asset": a.asset, "monitor": a.monitor, "since": a.since, "severity": a.severity,
            "label": a.label, "open_only": a.open}


def alerts_cmd(a) -> int:
    from .assets import AssetRegistry
    from .console import console
    from .events import EventLog
    from .panels import alerts_view, explain_view
    from .state import make_store

    url = _state_url(a.state)
    log = EventLog.from_url(url)
    cmd = a.alerts_cmd or "list"
    if cmd == "list":
        def frame():
            recs = log.query(**_filters(a))
            return alerts_view(recs, width=_width(a), max_rows=a.limit, show_timeline=not a.no_timeline,
                               total=len(log.store.keys()))

        if a.json:
            _dump([r.to_dict() for r in log.query(**_filters(a))][: a.limit])
            return 0
        if a.save:
            _show(frame(), a, "sigint alerts")
            return 0
        return _live(frame, a.follow, a.max_refreshes)
    rec = log.get(a.event)
    if rec is None:
        console.print(f"[sig.bad]no event[/] {a.event!r}. Run `sigint alerts` to see them.")
        return 1
    if cmd == "label":
        lab = None if a.label == "clear" else a.label
        rec = log.set_label(rec.id, lab, a.note, monitor_store=make_store(url))
        from .panels import label_text

        console.print(f"{rec.id[:7]} {rec.asset} / {rec.monitor}:", label_text(rec.label))
        return 0
    from .incidents import explain_event

    try:
        ex = explain_event(rec, AssetRegistry.from_url(url), make_store(url), log, file=a.file, source=a.source,
                           n_similar=a.similar)
    except (LookupError, KeyError) as e:
        console.print(f"[sig.bad]{e.args[0]}[/]")
        return 1
    if a.json:
        _dump(ex.to_dict())
        return 0
    view = explain_view(ex, width=_width(a) - 2, height=a.height)
    _show(view, a, f"sigint alerts {cmd} {rec.id[:7]}")
    return 0


def health_cmd(a) -> int:
    from .assets import AssetRegistry
    from .events import EventLog
    from .incidents import health
    from .panels import health_view
    from .runner import last_runs

    url = _state_url(a.state)

    def data():
        return health(AssetRegistry.from_url(url), last_runs(url, a.runs), EventLog.from_url(url), now=a.now,
                      stale_after=a.stale_after)

    if a.json:
        h = data()
        h["scheduler"].pop("seconds", None)
        h["scheduler"].pop("events", None)
        _dump(h)
        return 0
    if a.save:
        _show(health_view(data(), width=a.width or 120), a, "sigint health")
        return 0
    return _live(lambda: health_view(data(), width=_width(a)), a.follow, a.max_refreshes)


def _read_file(path: str):
    import pandas as pd

    from .connectors.files import read_timeseries

    df = read_timeseries(path)
    return df.apply(lambda c: c if c.dtype.kind in "fiub" else pd.to_numeric(c, errors="coerce"))


def tune_cmd(a) -> int:
    from rich.console import Group

    from .console import console
    from .incidents import apply_threshold, backtest_detector, backtest_monitor
    from .panels import tune_view
    from .view import select_tags

    thresholds = [float(x) for x in a.threshold.split(",")] if a.threshold else None
    if a.asset:
        from .assets import AssetRegistry
        from .events import EventLog
        from .incidents import load_asset_data
        from .state import make_store

        url = _state_url(a.state)
        reg, store, log = AssetRegistry.from_url(url), make_store(url), EventLog.from_url(url)
        asset = reg.get(a.asset)
        if asset is None:
            console.print(f"[sig.bad]no asset named[/] {a.asset!r}. Run `sigint assets list` to see them.")
            return 1
        fitted = [m for m in asset.monitors if m.status == "fitted"]
        if a.monitor:
            entry = next((m for m in fitted if m.name == a.monitor), None)
        else:
            counts = {m.name: len(log.query(asset=asset.id, monitor=m.name)) for m in fitted}
            entry = max(fitted, key=lambda m: counts.get(m.name, 0)) if fitted else None
        if entry is None:
            names = ", ".join(m.name for m in fitted)
            console.print(f"[sig.bad]{a.asset} has no fitted monitor {a.monitor!r}[/]. Monitors: {names}")
            return 1
        try:
            if a.source:
                import pandas as pd

                end = pd.Timestamp.now(tz="UTC")
                raw = load_asset_data(asset, source=a.source, start=end - pd.Timedelta(a.since), end=end)
            else:
                raw = load_asset_data(asset, file=a.file)
        except LookupError as e:
            console.print(f"[sig.bad]{e.args[0]}[/]")
            return 1
        bt = backtest_monitor(asset, entry, raw, store, log, thresholds, a.target_rate)
        if a.apply:
            value = bt.recommended if a.apply == "suggested" else float(a.apply)
            if value is None:
                console.print("[sig.bad]no suggested threshold to apply[/]")
                return 1
            apply_threshold(reg, store, asset.id, entry.name, value)
        if a.json:
            _dump({**bt.to_dict(), "applied": a.apply and value})
            return 0
        view = tune_view(bt, width=_width(a) - 2)
        if a.apply:
            from rich.text import Text

            view = Group(view, Text.assemble(("  saved ", "sig.ok"), (f"threshold {value:g}", "sig.key"),
                                             f" on {asset.id} / {entry.name}"))
        _show(view, a, "sigint tune")
        return 0
    if not a.file:
        console.print("[sig.bad]give a file, or --asset with a registered asset[/]")
        return 1
    df = _read_file(a.file)
    try:
        df = df[select_tags(df.columns, a.tags)]
    except KeyError as e:
        console.print(f"[sig.bad]{e.args[0]}[/]")
        return 1
    if a.config:
        import yaml

        with open(a.config) as f:
            dets: list = [yaml.safe_load(f)]
    else:
        dets = [d.strip() for d in a.detector.split(",") if d.strip()]
    try:
        bts = [backtest_detector(df, d, thresholds, a.train_fraction, target_per_day=a.target_rate) for d in dets]
    except KeyError as e:
        console.print(f"[sig.bad]{e.args[0]}[/]")
        return 1
    if a.json:
        _dump([b.to_dict() for b in bts])
        return 0
    from rich.rule import Rule

    parts: list = []
    for i, b in enumerate(bts):
        if i:
            parts.append(Rule(style="sig.dim"))
        parts.append(tune_view(b, width=_width(a) - 2))
    if len(bts) > 1:
        from .panels import compare_view

        parts.append(Rule(style="sig.dim"))
        parts.append(compare_view(bts))
    _show(Group(*parts), a, "sigint tune")
    return 0


def discover_cmd(a) -> int:
    from .console import console
    from .discovery import discover
    from .panels import discover_view
    from .view import select_tags, window

    patterns = list(a.tags or [])
    if a.asset:
        from .assets import AssetRegistry

        reg = AssetRegistry.from_url(_state_url(a.state))
        if a.asset not in reg:
            console.print(f"[sig.bad]no asset named[/] {a.asset!r}")
            return 1
        asset = reg.get(a.asset)
        patterns = patterns or list(asset.tags.values())
        if not a.file and not a.source and (asset.source or {}).get("kind") == "file":
            a.file = asset.source.get("ref")
    if a.source:
        from .runner import read_history, source_from_url

        if not patterns:
            console.print("[sig.bad]with --source, name the tags with -t or --asset[/]")
            return 1
        df = read_history(source_from_url(a.source), [p for x in patterns for p in x.split(",")], since=a.since)
    elif a.file:
        df = _read_file(a.file)
    else:
        console.print("[sig.bad]give a file, --source or --asset[/]")
        return 1
    try:
        df = df[select_tags(df.columns, patterns)]
    except KeyError as e:
        console.print(f"[sig.bad]{e.args[0]}[/]")
        return 1
    df = window(df, last=a.last)
    pm = discover(df, max_lag=a.max_lag)
    if a.json:
        _dump(pm.to_dict())
        return 0
    sections = [s for s in ("clusters", "leadlag", "loops", "key") if getattr(a, s)] or None
    import pandas as pd

    from .preprocessing import resample

    d = resample(df, pm.freq, method="time_weighted", max_gap=pd.Timedelta(pm.freq) * 20) if pm.freq else df
    _show(discover_view(pm, d, sections, width=_width(a) - 2, top=a.top), a, "sigint discover")
    return 0


def sinks_cmd(a) -> int:
    from .alerts import check_sinks, load_sinks
    from .console import console
    from .panels import sinks_view

    try:
        sinks = load_sinks(a.sink, a.sinks)
    except (ValueError, KeyError, OSError) as e:
        console.print(f"[sig.bad]{e}[/]")
        return 1
    if not sinks:
        console.print("[sig.bad]no sinks: pass --sink URL (repeatable), --sinks FILE or set SIGINT_SINKS[/]")
        return 1
    res = check_sinks(sinks)
    if a.json:
        _dump(res)
    else:
        console.print(sinks_view(res))
    return 0 if all(r["delivered"] for r in res) else 2


def tui_cmd(a) -> int:
    try:
        from .tui import run_tui
    except ImportError as e:  # pragma: no cover - optional dependency
        from .console import console

        console.print(f"[sig.bad]the keyboard console needs Textual:[/] pip install 'sigint-ops[tui]'  ({e})")
        return 1
    return run_tui(_state_url(a.state), file=a.file, source=a.source, refresh=a.refresh,
                   splash=not a.no_splash)
