"""``sigint ops``: the console's actions as one-shot commands that print JSON, for scripts and CI.

A thin wrapper over the operations layer (:class:`sigint.ops.Ops`), the same calls the console makes and ``/ops``
serves, so a script, the console and the API always agree. It works on a local state store (``--state``) or on a
running ``sigint serve`` (``--connect URL``), and needs no server for the local case.

Every action prints JSON on stdout (``view`` prints the panel as text) and exits with:

====  ==============================================================
0     done
1     done, but the check failed (``health --check``, ``sinks test``, ``run`` with a failing asset)
2     bad usage
3     not found (asset, event, job, view)
4     nothing to act on (no data, no fitted monitor, an expired plan)
5     bad value (an unknown status or label)
6     can't reach the server (``--connect``)
====  ==============================================================

Errors print ``{"error": "..."}`` on stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

EXIT_CHECK, EXIT_NOT_FOUND, EXIT_CONFLICT, EXIT_VALUE, EXIT_UNREACHABLE = 1, 3, 4, 5, 6
EXIT_USAGE = 2
BAD_STATES = ("read failing", "monitor errors", "stale")


class UsageError(Exception):
    pass


def add_parser(sub: Any, fmt: Any, state_help: str, src_help: str, sink_help: str) -> None:
    """Add ``sigint ops`` and its actions to ``sub``."""
    o = sub.add_parser("ops", formatter_class=fmt, help="the console's actions as one-shot JSON commands, for scripts",
                       description="Run one console action and print JSON: on a local state store, or on a running "
                                   "`sigint serve` with --connect. Exit codes: 0 done, 1 check failed, 2 usage, "
                                   "3 not found, 4 nothing to act on, 5 bad value, 6 server unreachable.",
                       epilog="Examples: sigint ops events --open --severity high  ·  "
                              "sigint ops label 3f9c2a1 false --note 'compressor wash'  ·  "
                              "sigint ops health --check  ·  sigint --connect https://srv:8000 ops assets")
    # also accepted before `ops` (sigint --connect URL ops ...): SUPPRESS keeps a value given there
    g = o.add_argument_group("where")
    kw: dict[str, Any] = {"default": argparse.SUPPRESS}
    g.add_argument("--state", help=state_help, **kw)
    g.add_argument("--connect", metavar="URL", help="a running `sigint serve` instead of --state (env SIGINT_CONNECT)",
                   **kw)
    g.add_argument("--api-key", help="API key for --connect (default env SIGINT_API_KEY)", **kw)
    g.add_argument("--file", help="CSV/Parquet behind explain, tune and view (default: each asset's own file)", **kw)
    g.add_argument("--source", help=src_help + "; for explain, tune and view", **kw)
    g.add_argument("--sink", action="append", help=sink_help + "; for `sinks`", **kw)
    g.add_argument("--sinks", help="YAML file of sinks, for `sinks`", **kw)
    a = o.add_subparsers(dest="action", metavar="<action>", required=True)

    a.add_parser("info", help="state, version and scheduler")
    p = a.add_parser("assets", help="every asset, or one")
    p.add_argument("id", nargs="?")
    p = a.add_parser("status", help="approve (active), pause or send an asset back to review")
    p.add_argument("id")
    p.add_argument("status", choices=["active", "paused", "review"])
    p = a.add_parser("remove", help="remove an asset and its monitors' state (its events stay)")
    p.add_argument("id")
    p.add_argument("--yes", action="store_true", help="required: removing can't be undone")

    p = a.add_parser("events", help="events, newest first")
    p.add_argument("--open", action="store_true", help="only open events")
    p.add_argument("--severity", choices=["low", "medium", "high"], help="at least this severe")
    p.add_argument("--asset", action="append", help="only these assets (repeatable)")
    p.add_argument("--label", choices=["true", "false", "known", "none"])
    p.add_argument("--since", help="ISO time or a span such as 7D")
    p.add_argument("--monitor")
    p.add_argument("--limit", type=int)
    p = a.add_parser("event", help="one event (4+ characters of its id are enough)")
    p.add_argument("id")
    p = a.add_parser("explain", help="why an event fired: what moved, score breakdown, similar events")
    p.add_argument("id")
    p = a.add_parser("label", help="mark an event real (true), a false alarm (false), expected (known) or clear it")
    p.add_argument("id")
    p.add_argument("label", choices=["true", "false", "known", "clear"])
    p.add_argument("--note", default="")

    p = a.add_parser("health", help="runner health: scheduler, and per asset last pull, lag, state and events")
    p.add_argument("--stale-after", default="6h")
    p.add_argument("--check", action="store_true", help="exit 1 if an asset is stale, failing reads or erroring")
    p = a.add_parser("runs", help="the run log, newest first")
    p.add_argument("-n", type=int, default=20)
    p = a.add_parser("sinks", help="list the sinks, or `sinks test` to send a test alert through each")
    p.add_argument("test", nargs="?", choices=["test"])

    p = a.add_parser("tune", help="back-test an asset's monitor (or a detector on a file) over a threshold grid")
    p.add_argument("target", help="asset:ID or file:PATH (or an asset id)")
    p.add_argument("-i", type=int, default=0, help="which monitor (or detector), from 0")
    p = a.add_parser("threshold", help="save a monitor's threshold")
    p.add_argument("id")
    p.add_argument("monitor")
    p.add_argument("value", type=float)

    p = a.add_parser("onboard", help="find the assets in a source, plan and fit their monitors")
    p.add_argument("source", help=src_help)
    p.add_argument("--hierarchy", help="AF database or element, or a hierarchy CSV")
    p.add_argument("--since", default="30D", help="history to learn from (default 30D)")
    p.add_argument("--only", action="append", help="only these assets (repeatable)")
    p.add_argument("--dry-run", action="store_true", help="plan only: fit and register nothing")

    p = a.add_parser("view", help="any console panel, drawn as text (not JSON)")
    p.add_argument("name", help="home, health, runs, asset, event, sinks, detectors or explore")
    p.add_argument("--width", type=int, default=120)
    p.add_argument("-p", "--param", action="append", default=[], metavar="KEY=VALUE",
                   help="view parameter, e.g. -p id=ESP-01, -p target=asset:ESP-01 -p tab=tune")


def _ops(a) -> Any:
    from .ops import Ops, RemoteOps

    url = a.connect or os.environ.get("SIGINT_CONNECT")
    if url:
        return RemoteOps(url, api_key=a.api_key or os.environ.get("SIGINT_API_KEY"))
    from .headless import state_url

    return Ops(state_url(a.state), file=a.file, source=a.source, sinks=a.sink, sinks_file=a.sinks)


def _dict(x: Any) -> Any:
    return x.to_dict() if hasattr(x, "to_dict") else x


def _act(ops: Any, a) -> tuple[Any, int]:
    """Run the action: (what to print, exit code)."""
    act = a.action
    if act == "info":
        return ops.info(), 0
    if act == "assets":
        if a.id:
            x = ops.asset(a.id)
            if x is None:
                raise KeyError(f"no asset {a.id!r}")
            return x.to_dict(), 0
        return [x.to_dict() for x in ops.assets()], 0
    if act == "status":
        return ops.set_status(a.id, a.status).to_dict(), 0
    if act == "remove":
        if not a.yes:
            raise UsageError("add --yes: removing an asset can't be undone")
        ops.remove(a.id)
        return {"removed": a.id}, 0
    if act == "events":
        recs = ops.events(open_only=a.open, severity=a.severity, asset=a.asset, label=a.label, since=a.since,
                          monitor=a.monitor, limit=a.limit)
        return [r.to_dict() for r in recs], 0
    if act == "event":
        rec = ops.event(a.id)
        if rec is None:
            raise KeyError(f"no event {a.id!r}")
        return rec.to_dict(), 0
    if act == "explain":
        return ops.explain(a.id), 0
    if act == "label":
        if ops.event(a.id) is None:
            raise KeyError(f"no event {a.id!r}")
        return ops.label(a.id, None if a.label == "clear" else a.label, a.note).to_dict(), 0
    if act == "health":
        h = ops.health(a.stale_after)
        bad = [x for x in h.get("assets", []) if x.get("state") in BAD_STATES]
        return h, EXIT_CHECK if a.check and bad else 0
    if act == "runs":
        return ops.runs(a.n), 0
    if act == "sinks":
        if a.test:
            res = ops.test_sinks()
            return res, 0 if res and all(r.get("delivered") for r in res) else EXIT_CHECK
        return ops.sinks(), 0
    if act == "tune":
        target = a.target if ":" in a.target else f"asset:{a.target}"
        bt = ops.tune(target, a.i)
        d = bt.to_dict() if hasattr(bt, "to_dict") else dict(vars(bt))
        return {**d, "monitor": getattr(bt, "monitor", None)}, 0
    if act == "threshold":
        return ops.apply_threshold(a.id, a.monitor, a.value), 0
    if act == "onboard":
        return ops.onboard(a.source, hierarchy=a.hierarchy, since=a.since, only=a.only, dry_run=a.dry_run), 0
    if act == "view":
        from .ops import ansi

        params = dict(kv.split("=", 1) for kv in a.param)
        return ansi(ops.view(a.name, a.width, **params), a.width), 0
    raise SystemExit(f"unknown action {act!r}")  # pragma: no cover - argparse checks


def main(a) -> int:
    from .ops import RemoteError, jsonable

    try:
        out, code = _act(_ops(a), a)
    except UsageError as e:
        return _fail(e, EXIT_USAGE)
    except KeyError as e:
        return _fail(e, EXIT_NOT_FOUND)
    except LookupError as e:
        return _fail(e, EXIT_CONFLICT)
    except ValueError as e:
        return _fail(e, EXIT_VALUE)
    except RemoteError as e:
        return _fail(e, EXIT_UNREACHABLE)
    if isinstance(out, str):
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    else:
        print(json.dumps(jsonable(out), indent=2))
    return code


def _fail(e: Exception, code: int) -> int:
    print(json.dumps({"error": str(e.args[0] if e.args else type(e).__name__)}), file=sys.stderr)
    return code

