"""Command line interface: ``sigint <command>``."""

from __future__ import annotations

import argparse
import json
import sys


def _load_config(path: str | None, detector: str | None) -> dict:
    if path:
        import yaml

        with open(path) as f:
            return yaml.safe_load(f)
    return {"detector": detector or "robust_z"}


def _formatter():
    """rich-argparse help in the logo colours, or plain argparse if it is not installed."""
    try:
        from rich_argparse import RichHelpFormatter
    except ImportError:  # pragma: no cover
        return argparse.HelpFormatter
    RichHelpFormatter.styles.update({
        "argparse.args": "#4ade80", "argparse.groups": "bold #bef264", "argparse.metavar": "#86efac",
        "argparse.prog": "bold #4ade80", "argparse.help": "default", "argparse.text": "default",
        "argparse.syntax": "bold #f87171", "argparse.default": "italic #6b7280",
    })
    RichHelpFormatter.group_name_formatter = str.title
    return RichHelpFormatter


def _state_url(url: str | None) -> str:
    import os

    return url or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db")


def _assets_cmd(a) -> int:
    from .assets import AssetRegistry, onboard, run_assets
    from .console import asset_view, assets_table, console, onboard_view, run_line, run_view, runs_table
    from .state import make_store

    url = _state_url(a.state)
    reg, store = AssetRegistry.from_url(url), make_store(url)

    def dump(obj) -> None:
        print(json.dumps(obj, indent=2, default=str))

    if a.cmd == "onboard":
        import pandas as pd

        from .connectors.files import read_timeseries

        if bool(a.file) == bool(a.source):
            console.print("[sig.bad]give a file or --source, not both[/]")
            return 1
        hier = pd.read_csv(a.hierarchy) if a.hierarchy else None
        if a.source:
            from .runner import read_history, source_from_url

            src = source_from_url(a.source)
            if hier is None and hasattr(src, "hierarchy"):
                hier = src.hierarchy(a.root)
            if hier is None:
                console.print("[sig.bad]this source has no AF table: pass --hierarchy with the tags to onboard[/]")
                return 1
            df = read_history(src, list(hier["tag"].astype(str).unique()), since=a.since)
            ref = {"kind": "historian", "ref": src.name}
        else:
            df = read_timeseries(a.file)
            ref = {"kind": "file", "ref": a.file}
        rows = onboard(df, reg, store, hierarchy=hier, sep=a.sep, asset_id=a.asset, template=a.template,
                       train_until=a.train_until, refit=a.refit, dry_run=a.dry_run, source=ref)
        if a.json:
            dump(rows)
        else:
            console.print(onboard_view(rows, dry_run=a.dry_run))
        return 0
    cmd = a.assets_cmd
    if cmd == "list":
        t = reg.table()
        if a.json:
            print(t.to_json(orient="records", indent=2))
        else:
            console.print(assets_table(t))
        return 0
    if cmd in ("show", "approve", "pause", "remove") and a.asset not in reg:
        console.print(f"[sig.bad]no asset named[/] {a.asset!r}. Run `sigint assets list` to see them.")
        return 1
    if cmd == "show":
        asset = reg.get(a.asset)
        if a.json:
            dump(asset.to_dict())
        else:
            console.print(asset_view(asset))
        return 0
    sinks = None
    if cmd in ("run", "schedule"):
        from .alerts import load_sinks

        sinks = [s for _, s in load_sinks(a.sink)] or None
    if cmd in ("run", "schedule") and getattr(a, "source", None):
        from .runner import Runner

        runner = Runner.from_url(url, a.source, sinks=sinks, every=getattr(a, "every", None), overlap=a.overlap,
                                 first_lookback=a.first_lookback, max_window=a.max_window,
                                 max_lookback=a.max_lookback, stale_after=a.stale_after, workers=a.workers,
                                 include_review=a.include_review)
        if cmd == "run":
            rep = runner.run_once(ids=a.asset)
            if a.json:
                dump(rep.to_dict())
            else:
                console.print(run_view(rep.rows, summary=rep.summary()))
            return 0 if not rep.failed else 2
        import signal
        import threading

        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        console.print(f"[sig.title]scheduling[/] every {a.every} from {runner.source.name}  ·  Ctrl-C to stop")
        runner.loop(every=a.every, max_runs=a.max_runs, stop=stop, on_run=lambda rep: console.print(run_line(rep)))
        return 0
    if cmd == "runs":
        from .runner import last_runs

        runs = last_runs(url, a.last)
        if a.json:
            dump(runs)
        else:
            console.print(runs_table(runs))
        return 0
    if cmd == "run":
        from .connectors.files import read_timeseries

        if not a.file:
            console.print("[sig.bad]give a file or --source[/]")
            return 1
        from .events import EventLog

        rows = run_assets(read_timeseries(a.file), reg, store, ids=a.asset, include_review=a.include_review,
                          events=EventLog.from_url(url, sinks=sinks))
        if a.json:
            dump(rows)
        else:
            console.print(run_view(rows))
        return 0 if not any(r["errors"] for r in rows) else 2
    if cmd in ("approve", "pause"):
        asset = reg.set_status(a.asset, "active" if cmd == "approve" else "paused")
        console.print(f"{asset.id}: [sig.key]{asset.status}[/]")
        return 0
    if cmd == "remove":
        reg.delete(a.asset, monitor_store=store)
        console.print(f"removed {a.asset} and its monitors")
        return 0
    return 1


def _view_cmd(a) -> int:
    import os
    import time

    import pandas as pd
    from rich.console import Console

    from .console import THEME, console
    from .view import ViewOptions, detect, render, select_tags, window

    def load():
        if bool(a.file) == bool(a.source):
            raise SystemExit("sigint view: give a file or --source, not both")
        patterns = list(a.tags or [])
        if a.asset:
            from .assets import AssetRegistry

            reg = AssetRegistry.from_url(_state_url(a.state))
            if a.asset not in reg:
                raise SystemExit(f"sigint view: no asset named {a.asset!r}. Run `sigint assets list` to see them.")
            patterns = patterns or list(reg.get(a.asset).tags.values())
        if a.source:
            from .runner import read_history, source_from_url

            if not patterns:
                raise SystemExit("sigint view: with --source, name the tags with -t or --asset")
            df = read_history(source_from_url(a.source), [p for x in patterns for p in x.split(",")], since=a.since)
        else:
            from .connectors.files import read_timeseries

            df = read_timeseries(a.file)
        df = df.apply(lambda c: c if c.dtype.kind in "fiub" else pd.to_numeric(c, errors="coerce"))
        df = df[select_tags(df.columns, patterns)]
        if a.resample:
            df = df.resample(a.resample).mean()
        return window(df, a.start, a.end, a.last)

    def frame(con_width: int):
        try:
            df = load()
        except KeyError as e:
            raise SystemExit(f"sigint view: {e.args[0]}") from None
        res = None
        if not a.no_detect and len(df):
            res = detect(df, a.detector, _load_config(a.config, a.detector) if a.config else None, a.train_fraction)
        mode = next((m for m in ("overview", "overlay", "heatmap", "hist") if getattr(a, m)), "charts")
        opts = ViewOptions(mode=mode, width=a.width or con_width, height=a.height, scores=a.scores,
                           normalize=a.normalize, events=not a.no_events, max_charts=a.max_charts, bins=a.bins,
                           max_events=a.max_events)
        return render(df, res, opts, title=a.file or a.asset or "view")

    if a.save:
        rec = Console(theme=THEME, record=True, width=a.width or 120, force_terminal=True, color_system="truecolor",
                      file=open(os.devnull, "w"))
        rec.print(frame(rec.width))
        if a.save.endswith(".svg"):
            rec.save_svg(a.save, title=f"sigint view {a.file or a.asset or ''}".strip())
        elif a.save.endswith((".html", ".htm")):
            rec.save_html(a.save)
        else:
            rec.save_text(a.save)
        console.print(f"[sig.dim]saved to[/] {a.save}")
        return 0
    if a.width:
        console.width = a.width
    if not a.follow:
        console.print(frame(console.width))
        return 0
    from rich.live import Live

    with Live(frame(console.width), console=console, auto_refresh=False, screen=False) as live:
        n = 0
        try:
            while a.max_refreshes is None or n < a.max_refreshes:
                time.sleep(a.follow)
                live.update(frame(console.width), refresh=True)
                n += 1
        except KeyboardInterrupt:
            pass
    return 0


def _wants_banner(argv: list[str]) -> bool:
    return not argv or argv[0] in ("-h", "--help", "help")


def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    fmt = _formatter()
    ap = argparse.ArgumentParser(
        prog="sigint", formatter_class=fmt,
        description="Anomaly detection for industrial historian data: batch, streaming, stateful, multivariate.",
        epilog="Run `sigint <command> --help` for a command's options. Docs: https://areed145.github.io/sigint/")
    ap.add_argument("-V", "--version", action="version", version=f"sigint {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>", title="commands")
    _add = sub.add_parser

    def add_parser(name, **kw):
        kw.setdefault("formatter_class", fmt)
        kw.setdefault("description", kw.get("help"))
        return _add(name, **kw)

    sub.add_parser = add_parser  # every subcommand gets the coloured help

    d = sub.add_parser("detect", help="run a pipeline over a CSV/Parquet file")
    d.add_argument("file")
    d.add_argument("--config", help="pipeline YAML/JSON")
    d.add_argument("--detector", help="detector name when no config is given")
    d.add_argument("--train-fraction", type=float, default=None)
    d.add_argument("--out", help="write scores/flags CSV here")
    d.add_argument("--state", help="state store URL; with --series-id runs incrementally (resumable)")
    d.add_argument("--series-id")

    p = sub.add_parser("profile", help="profile tags in a file")
    p.add_argument("file")

    p.add_argument("--json", action="store_true", help="print the raw profile as JSON")

    li = sub.add_parser("list", help="list detectors")
    li.add_argument("--json", action="store_true", help="print as JSON")
    st = sub.add_parser("stability", help="list modules as stable, beta or experimental")
    st.add_argument("--json", action="store_true", help="print as JSON")
    sub.add_parser("about", help="show the banner and version")

    state_help = "state store URL (default env SIGINT_STATE_URL, else sqlite:///sigint_state.db)"
    src_help = ("historian: pi+https://server/piwebapi?auth=kerberos, adx://cluster/database?auth=managed_identity, "
                "or a file or directory path")
    o = sub.add_parser("onboard", help="find assets in a file or historian, choose and fit their monitors, register them",
                       epilog="Run it again on newer data to pick up new assets: registered ones are skipped.")
    o.add_argument("file", nargs="?", help="CSV/Parquet history, one column per tag (or use --source)")
    o.add_argument("--source", help=src_help + "; tags come from --hierarchy or the ADX AF table")
    o.add_argument("--since", default="30D", help="with --source: history to read and fit on (default 30D)")
    o.add_argument("--root", help="with an ADX source: only AF elements under this path")
    o.add_argument("--hierarchy", help="AF-style mapping CSV with element, attribute, tag[, template] columns")
    o.add_argument("--sep", help="tag-name separator between asset and attribute (default: detected)")
    o.add_argument("--asset", help="treat the whole file as this one asset")
    o.add_argument("--template", help="with --asset: use this template instead of matching one")
    o.add_argument("--train-until", help="fit on history up to this time (default: all of it)")
    o.add_argument("--refit", action="store_true", help="rebuild assets that are already registered")
    o.add_argument("--dry-run", action="store_true", help="show the plan without fitting or saving")
    o.add_argument("--state", default=None, help=state_help)
    o.add_argument("--json", action="store_true", help="print the result as JSON")

    a_ = sub.add_parser("assets", help="list, inspect, run and manage registered assets")
    a_.add_argument("--state", default=None, help=state_help)
    asub = a_.add_subparsers(dest="assets_cmd", required=True, metavar="<action>", title="actions")
    al = asub.add_parser("list", help="every registered asset with its status and monitor counts",
                         formatter_class=fmt)
    al.add_argument("--json", action="store_true")
    ash = asub.add_parser("show", help="one asset: tags, monitors, methods, discovery and QC", formatter_class=fmt)
    ash.add_argument("asset")
    ash.add_argument("--json", action="store_true")
    ar = asub.add_parser("run", help="feed new data to every active asset, from a file or once from a historian",
                         formatter_class=fmt)
    ar.add_argument("file", nargs="?", help="CSV/Parquet with new data (or use --source)")
    ar.add_argument("--source", help=src_help + "; reads each asset since its own cursor")
    ar.add_argument("--asset", action="append", help="only this asset (repeatable)")
    ar.add_argument("--include-review", action="store_true", help="also run assets waiting for review")
    ar.add_argument("--json", action="store_true")
    sc = asub.add_parser("schedule", help="run every active asset against a historian on a fixed cadence",
                         formatter_class=fmt,
                         epilog="Runs until stopped (Ctrl-C or SIGTERM). For cron, use `sigint assets run --source`.")
    sc.add_argument("--source", required=True, help=src_help)
    sc.add_argument("--every", default="15min", help="cadence, aligned to the clock (default 15min)")
    sc.add_argument("--max-runs", type=int, default=None, help="stop after this many runs")
    rn = asub.add_parser("runs", help="recent scheduled runs: duration, events, failed and stale assets",
                         formatter_class=fmt)
    rn.add_argument("--last", type=int, default=20)
    rn.add_argument("--json", action="store_true")
    for p_ in (ar, sc):
        p_.add_argument("--overlap", default="1h", help="re-read this much before each cursor for late data")
        p_.add_argument("--first-lookback", default="1D", help="first read of a new asset goes back this far")
        p_.add_argument("--max-window", default="1D", help="largest range read in one request")
        p_.add_argument("--max-lookback", default="7D", help="never read further back than this")
        p_.add_argument("--stale-after", default="6h", help="report an asset stale after this long without data")
        p_.add_argument("--workers", type=int, default=4, help="assets read in parallel")
    sc.add_argument("--include-review", action="store_true", help="also run assets waiting for review")
    from .cli_ops import SINK_HELP, add_parsers

    for p_ in (ar, sc):
        p_.add_argument("--sink", action="append", help=SINK_HELP)
    for verb, what in (("approve", "mark an asset active after review"), ("pause", "stop running an asset")):
        x = asub.add_parser(verb, help=what, formatter_class=fmt)
        x.add_argument("asset")
    rm = asub.add_parser("remove", help="delete an asset and its monitors' state", formatter_class=fmt)
    rm.add_argument("asset")

    v = sub.add_parser(
        "view", help="chart tags in the terminal with anomalies marked: trends, scores, overview, heatmaps, histograms",
        epilog="Examples: sigint view data.csv -t 'stage1_*' --scores  ·  sigint view data.csv --overview  ·  "
               "sigint view data.csv -t flow --heatmap  ·  sigint view --source pi+https://srv/piwebapi -t FI-101 "
               "--since 2D --follow 60")
    v.add_argument("file", nargs="?", help="CSV/Parquet, wide or long (or use --source)")
    v.add_argument("-t", "--tags", action="append", help="tag name or glob, comma lists allowed, repeatable "
                   "(default: every tag)")
    v.add_argument("--source", help=src_help)
    v.add_argument("--since", default="7D", help="with --source: history to read (default 7D)")
    v.add_argument("--asset", help="the tags of this registered asset")
    v.add_argument("--state", default=None, help=state_help + " (for --asset)")
    vw = v.add_argument_group("time range")
    vw.add_argument("--start", help="first timestamp to show")
    vw.add_argument("--end", help="last timestamp to show")
    vw.add_argument("--last", help="only the final stretch of the data, e.g. 6h or 3D")
    vw.add_argument("--resample", help="average to this interval first, e.g. 5min")
    vd = v.add_argument_group("detection")
    vd.add_argument("--detector", default="robust_z", help="detector that marks anomalies (default robust_z)")
    vd.add_argument("--config", help="pipeline YAML/JSON instead of --detector")
    vd.add_argument("--train-fraction", type=float, default=None, help="fit on this leading share of the range")
    vd.add_argument("--no-detect", action="store_true", help="just plot the data")
    vl = v.add_argument_group("layout (default: one chart per tag)")
    lay = vl.add_mutually_exclusive_group()
    lay.add_argument("--overview", action="store_true", help="one sparkline row per tag (default above --max-charts)")
    lay.add_argument("--overlay", action="store_true", help="every tag on one chart")
    lay.add_argument("--heatmap", action="store_true", help="day by time-of-day heatmap per tag")
    lay.add_argument("--hist", action="store_true", help="value histogram per tag, flagged share in red")
    vl.add_argument("--scores", action="store_true", help="anomaly score under each chart, with the threshold")
    vl.add_argument("--normalize", action="store_true", help="with --overlay: z-score each tag")
    vl.add_argument("--height", type=int, default=10, help="chart height in lines (default 10)")
    vl.add_argument("--width", type=int, default=None, help="chart width in characters (default: terminal)")
    vl.add_argument("--bins", type=int, default=12, help="histogram bins (default 12)")
    vl.add_argument("--max-charts", type=int, default=8, help="above this many tags, show the overview (default 8)")
    vl.add_argument("--no-events", action="store_true", help="leave out the events table")
    vl.add_argument("--max-events", type=int, default=15, help="events table rows, strongest first (default 15)")
    vo = v.add_argument_group("output")
    vo.add_argument("--follow", type=float, default=None, metavar="SECONDS",
                    help="re-read and redraw every SECONDS until Ctrl-C (live tail)")
    vo.add_argument("--max-refreshes", type=int, default=None, help=argparse.SUPPRESS)
    vo.add_argument("--save", help="write the view to .svg, .html or .txt instead of the terminal")

    add_parsers(sub, fmt, state_help, src_help)

    s = sub.add_parser("serve", help="run the REST service")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--state", default=None, help="state store URL (env SIGINT_STATE_URL)")

    m = sub.add_parser("mcp", help="run the MCP server for agents")
    m.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8001)

    b = sub.add_parser("benchmark", help="run public benchmarks (downloads data on first use)")
    b.add_argument("--datasets", default="nab,skab",
                   help="comma list: tsbad_u, tsbad_m, tsbad_u_tuning, tsbad_m_tuning, ucr, tep, skab, nab, synthetic")
    b.add_argument("--detectors", default=None, help="comma list of suite names (default: all)")
    b.add_argument("--cache", default=None, help="data cache dir (default ~/.cache/sigint)")
    b.add_argument("--out", default="benchmark_results")
    b.add_argument("--limit", type=int, default=None, help="max series per dataset (quick runs)")
    b.add_argument("--tuned", action="store_true",
                   help="add the settings chosen on the TSB-AD tuning split (suffix _tuned) to the suites")
    b.add_argument("--jobs", type=int, default=1, help="score this many series in parallel processes")
    b.add_argument("--check", default=None, help="baseline JSON; exit 1 if any score drops more than --tolerance")
    b.add_argument("--tolerance", type=float, default=0.02, help="allowed drop in a gated metric (default 0.02)")
    b.add_argument("--write-baseline", default=None, help="write the gated metrics of this run to a JSON file")

    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    if _wants_banner(argv):
        from .console import print_banner

        print_banner()
        ap.print_help()
        return 0
    a = ap.parse_args(argv)

    if a.cmd == "about":
        from .console import print_banner

        print_banner()
        return 0

    if a.cmd == "list":
        from .registry import describe_detectors

        dets = describe_detectors()
        if a.json:
            print(json.dumps(dets, indent=2, default=str))
            return 0
        from .console import console, detectors_table

        console.print(detectors_table(dets))
        return 0

    if a.cmd == "stability":
        from .stability import stability_table as table

        df = table()
        if a.json:
            print(df.to_json(orient="records", indent=2))
            return 0
        from .console import console, stability_table

        console.print(stability_table(df.itertuples(index=False)))
        return 0

    if a.cmd == "profile":
        from .connectors.files import read_timeseries
        from .service.core import profile

        prof = profile(read_timeseries(a.file))
        if a.json:
            print(json.dumps(prof, indent=2, default=str))
            return 0
        from .console import console, profile_view

        console.print(profile_view(prof))
        return 0

    if a.cmd == "detect":
        from .connectors.files import read_timeseries
        from .pipeline import Pipeline
        from .state import Monitor, make_store

        df = read_timeseries(a.file)
        cfg = _load_config(a.config, a.detector)
        if a.state and a.series_id:
            mon = Monitor(a.series_id, Pipeline.from_config(cfg), store=make_store(a.state))
            res = mon.process(df)
        else:
            pipe = Pipeline.from_config(cfg)
            if a.train_fraction:
                pipe.fit(df.iloc[: int(len(df) * a.train_fraction)])
            elif pipe.detector.requires_fit:
                pipe.fit(df)
            res = pipe.detect(df)
        ev = res.details.get("events", res.events())
        from .console import console, detect_view

        console.print(detect_view(res, ev, res.threshold))
        if a.out:
            res.to_frame().to_csv(a.out)
            console.print(f"[sig.dim]scores and flags written to[/] {a.out}")
        return 0

    if a.cmd == "view":
        return _view_cmd(a)

    if a.cmd in ("onboard", "assets"):
        return _assets_cmd(a)

    if a.cmd in ("alerts", "health", "tune", "discover", "sinks", "tui"):
        from .cli_ops import run

        return run(a)

    if a.cmd == "serve":
        import os

        import uvicorn

        if a.state:
            os.environ["SIGINT_STATE_URL"] = a.state
        uvicorn.run("sigint.service.app:app", host=a.host, port=a.port)
        return 0

    if a.cmd == "mcp":
        from .service.mcp_server import main as mcp_main

        mcp_main(a.transport, a.host, a.port)
        return 0

    if a.cmd == "benchmark":
        from .benchmarks.run import run_cli

        return run_cli(a)
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
