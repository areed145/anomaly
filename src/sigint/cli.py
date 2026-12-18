"""Command line: ``sigint`` opens the keyboard console; ``sigint serve`` runs Sigint headless.

There are two ways to run Sigint:

* **Interactive**: ``sigint`` opens the console (:mod:`sigint.tui`). Everything an engineer does by hand happens
  there: onboard assets, start the scheduler, read and label alerts, chart tags, tune, discover, test sinks.
* **Headless**: ``sigint serve`` runs the REST API, and with ``--source`` the scheduler, and with ``--ui`` the
  read-only diagnostics UI (:mod:`sigint.headless`); ``--once`` makes one pass for cron and CI. Scripts use the
  JSON operations API at ``/ops``. ``sigint mcp`` serves the same functions to agents.

``sigint --connect URL`` opens the console against a running ``sigint serve``, through ``/ops``. ``sigint ops ACTION``
runs one console action and prints JSON, locally or with ``--connect`` (:mod:`sigint.cli_ops`).
"""

from __future__ import annotations

import argparse
import sys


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


STATE_HELP = "state store URL (default env SIGINT_STATE_URL, else sqlite:///sigint_state.db)"
SRC_HELP = ("historian: pi+https://server/piwebapi?auth=kerberos, adx://cluster/database?auth=managed_identity, "
            "or a file or directory path")
SINK_HELP = ("forward opened, escalated and closed events: log, jsonl:PATH, https://..., teams+https://..., "
             "slack+https://..., mqtt://host/topic, kafka://host/topic (repeatable; env SIGINT_SINKS)")


def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    fmt = _formatter()
    ap = argparse.ArgumentParser(
        prog="sigint", formatter_class=fmt,
        description="Anomaly detection for industrial historian data. Run `sigint` for the keyboard console, or "
                    "`sigint serve` to run headless.",
        epilog="Console keys: 1-7 tabs, n onboard, p scheduler, x explore, ? help, q quit. "
               "Docs: https://areed145.github.io/sigint/")
    ap.add_argument("-V", "--version", action="version", version=f"sigint {__version__}")
    con = ap.add_argument_group("console (the default)")
    con.add_argument("--state", default=None, help=STATE_HELP)
    con.add_argument("--file", help="CSV/Parquet to chart and explore (default: the file each asset was onboarded from)")
    con.add_argument("--source", help=SRC_HELP + "; for charts, and the default for onboarding and the scheduler")
    con.add_argument("--sink", action="append", help=SINK_HELP + "; used by the console's scheduler and Sinks tab")
    con.add_argument("--sinks", help="YAML file: sinks: [{name: ops-teams, url: teams+https://...}, ...]")
    con.add_argument("--refresh", type=float, default=30.0, help="seconds between automatic refreshes (default 30)")
    con.add_argument("--no-splash", action="store_true", help="skip the banner at launch")
    con.add_argument("--connect", metavar="URL",
                     help="drive a running `sigint serve` at URL instead of a local state store (env SIGINT_CONNECT)")
    con.add_argument("--api-key", help="API key for --connect (default env SIGINT_API_KEY)")

    sub = ap.add_subparsers(dest="cmd", metavar="<command>", title="commands")
    s = sub.add_parser("serve", formatter_class=fmt,
                       help="run headless: the REST API, the scheduler with --source, the diagnostics UI with --ui",
                       description="Run Sigint as a service. Always serves the REST API; with --source it also "
                                   "pulls every active asset on a fixed cadence and forwards events to the sinks; "
                                   "with --ui it serves the read-only diagnostics UI at /ui.",
                       epilog="Examples: sigint serve  ·  sigint serve --ui  ·  "
                              "sigint serve --source pi+https://srv/piwebapi --every 15min --sink teams+https://... --ui"
                              "  ·  sigint serve --source data/ --once. Scripts: JSON at /ops (see /docs).")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--state", default=None, help=STATE_HELP)
    s.add_argument("--ui", action="store_true", help="also serve the diagnostics UI at /ui")
    sc = s.add_argument_group("scheduler (with --source)")
    sc.add_argument("--source", help=SRC_HELP + "; each asset is read since its own cursor")
    sc.add_argument("--every", default="15min", help="cadence, aligned to the clock (default 15min)")
    sc.add_argument("--sink", action="append", help=SINK_HELP)
    sc.add_argument("--overlap", default="1h", help="re-read this much before each cursor for late data")
    sc.add_argument("--first-lookback", default="1D", help="first read of a new asset goes back this far")
    sc.add_argument("--max-window", default="1D", help="largest range read in one request")
    sc.add_argument("--max-lookback", default="7D", help="never read further back than this")
    sc.add_argument("--stale-after", default="6h", help="report an asset stale after this long without data")
    sc.add_argument("--workers", type=int, default=4, help="assets read in parallel")
    sc.add_argument("--include-review", action="store_true", help="also run assets waiting for review")
    sc.add_argument("--once", action="store_true",
                    help="make one pass, print the run report as JSON and exit (2 if an asset failed); for cron and CI")

    from .cli_ops import add_parser as add_ops

    add_ops(sub, fmt, STATE_HELP, SRC_HELP, SINK_HELP)

    m = sub.add_parser("mcp", formatter_class=fmt, help="run headless for agents: the MCP server",
                       description="Serve Sigint's functions to LLM agents over MCP (stdio by default).")
    m.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8001)
    return ap


def _wants_help(argv: list[str]) -> bool:
    return bool(argv) and argv[0] in ("-h", "--help", "help")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()
    if _wants_help(argv):
        from .console import print_banner

        print_banner()
        ap.print_help()
        return 0
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .headless import once, serve

        kw = dict(overlap=a.overlap, first_lookback=a.first_lookback, max_window=a.max_window,
                  max_lookback=a.max_lookback, stale_after=a.stale_after, workers=a.workers,
                  include_review=a.include_review)
        if a.once:
            if not a.source:
                ap.error("serve --once needs --source")
            return once(url=a.state, source=a.source, sinks=a.sink, **kw)
        return serve(host=a.host, port=a.port, url=a.state, source=a.source, every=a.every, ui=a.ui, sinks=a.sink,
                     **kw)

    if a.cmd == "ops":
        from .cli_ops import main as ops_main

        return ops_main(a)

    if a.cmd == "mcp":
        from .service.mcp_server import main as mcp_main

        mcp_main(a.transport, a.host, a.port)
        return 0

    return console(a)


def console(a) -> int:
    import os

    from .headless import state_url

    try:
        from .tui import run_tui
    except ImportError as e:  # pragma: no cover - optional dependency
        from .console import console as con

        con.print(f"[sig.bad]the console needs Textual:[/] pip install 'sigint-ops[tui]'  ({e}). "
                  "To run headless instead: sigint serve")
        return 1
    ops = None
    connect = a.connect or os.environ.get("SIGINT_CONNECT")
    if connect:
        from .ops import RemoteOps

        ops = RemoteOps(connect, api_key=a.api_key or os.environ.get("SIGINT_API_KEY"))
    return run_tui(state_url(a.state), file=a.file, source=a.source, refresh=a.refresh, splash=not a.no_splash,
                   sinks=a.sink, sinks_file=a.sinks, ops=ops)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
