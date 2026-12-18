"""Terminal presentation for the console: banner, colours and tables.

Built on `rich <https://github.com/Textualize/rich>`_ (tables, colour, markdown)
and `pyfiglet <https://github.com/pwaller/pyfiglet>`_ (the title lettering).
Colours follow the logo: a green phosphor radar scope with a red contact.

The same tables render in the console's panes and, as HTML, in the diagnostics
UI. Nothing here writes to stdout for ``sigint mcp`` (stdio is the MCP protocol
channel).
"""

from __future__ import annotations

from typing import Any

from rich.console import Console, Group
from rich.markdown import Markdown
from rich.padding import Padding
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

PHOSPHOR = ["#d9f99d", "#bef264", "#86efac", "#4ade80", "#22c55e", "#16a34a", "#15803d"]
CONTACT = "#f87171"
DIM = "#6b7280"
THEME = Theme({
    "sig.title": "bold #4ade80", "sig.accent": "#4ade80", "sig.dim": DIM, "sig.alert": f"bold {CONTACT}",
    "sig.ok": "#4ade80", "sig.warn": "#fbbf24", "sig.bad": CONTACT, "sig.key": "bold #e5e7eb",
    "repr.number": "#93c5fd",
})

console = Console(theme=THEME, highlight=False)

# A radar scope: rings, a sweep and one contact (the "!" is drawn in red).
_SCOPE = [
    "   .-'''''-.   ",
    " .'    |    '. ",
    "/   .  |  .   \\",
    "|------+--\\---|",
    "\\   '  |   \\! /",
    " '.    |    .' ",
    "   '-.....-'   ",
]

# A trace with one anomaly, drawn under the title.
_TRACE = "▁▂▁▃▂▁▂▃▂▁▂▁▃▂▁▂▃▂▁▂▁▂▃▂▁▂▃▂▁▂▁▃▂"
_SPIKE_AT = 22


def _title_lines() -> list[str]:
    try:
        import pyfiglet

        art = pyfiglet.figlet_format("SIGINT", font="ansi_shadow", width=200)
    except Exception:  # pyfiglet missing or font not found: plain fallback
        return ["S I G I N T"]
    return [ln.rstrip() for ln in art.splitlines() if ln.strip()]


def _scope() -> Text:
    out = Text()
    for i, ln in enumerate(_SCOPE):
        for ch in ln:
            if ch == "!":
                out.append("●", style=f"bold {CONTACT}")
            elif ch in "\\" and i in (3, 4):
                out.append(ch, style="bold #bef264")  # the sweep
            else:
                out.append(ch, style="#16a34a")
        if i < len(_SCOPE) - 1:
            out.append("\n")
    return out


def _title() -> Text:
    lines = _title_lines()
    out = Text()
    for i, ln in enumerate(lines):
        out.append(ln, style=f"bold {PHOSPHOR[min(i, len(PHOSPHOR) - 1)]}")
        if i < len(lines) - 1:
            out.append("\n")
    return out


def _trace() -> Text:
    t = Text()
    for i, ch in enumerate(_TRACE):
        if i == _SPIKE_AT:
            t.append("█", style=f"bold {CONTACT}")
        else:
            t.append(ch, style="#22c55e")
    t.append("  ◄ anomaly", style=f"{CONTACT}")
    return t


def banner(subtitle: bool = True) -> Group:
    """The title block: radar scope, SIGINT lettering, a trace with an anomaly and a one-line description."""
    from . import __version__

    head = Table.grid(padding=(0, 2))
    head.add_column(vertical="middle")
    head.add_column(vertical="middle")
    head.add_row(_scope(), _title())
    parts: list[Any] = [Padding(head, (1, 0, 0, 1))]
    if subtitle:
        sub = Text.assemble(("  ", ""), _trace(), "\n  ",
                            ("Anomaly detection for industrial historian data", "sig.key"),
                            (f"  ·  v{__version__}", "sig.dim"), "\n  ",
                            ("PI · ADX/Eventhouse · wells · compressors · pipelines · batch and streaming", "sig.dim"))
        parts.append(Padding(sub, (0, 0, 1, 1)))
    return Group(*parts)


def print_banner(con: Console | None = None) -> None:
    (con or console).print(banner())


# ---------------------------------------------------------------------------- tables
_TIER_STYLE = {"stable": "sig.ok", "beta": "sig.warn", "experimental": "sig.bad"}


def detectors_table(dets: list[dict]) -> Table:
    t = Table(title="Detectors", title_style="sig.title", header_style="sig.key", border_style=DIM,
              show_lines=False, expand=False)
    t.add_column("name", style="sig.accent", no_wrap=True)
    t.add_column("kind", no_wrap=True)
    t.add_column("tags", no_wrap=True)
    t.add_column("fit", justify="center", no_wrap=True)
    t.add_column("what it does", overflow="fold")
    for d in dets:
        t.add_row(d["name"], d["kind"], "multi" if d["multivariate"] else "uni",
                  "●" if d.get("requires_fit") else "", d["summary"])
    t.caption = "● needs fit() on known-good history first"
    t.caption_style = "sig.dim"
    return t


def stability_table(rows) -> Table:
    t = Table(title="Module stability", title_style="sig.title", header_style="sig.key", border_style=DIM)
    t.add_column("tier", no_wrap=True)
    t.add_column("module", style="sig.accent", no_wrap=True)
    t.add_column("why", overflow="fold")
    for r in rows:
        t.add_row(Text(r.tier, style=_TIER_STYLE.get(r.tier, "")), r.module, r.why)
    return t


def _duration(td) -> str:
    secs = int(td.total_seconds())
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    out = "".join(f"{n}{u}" for n, u in ((d, "d"), (h, "h"), (m, "m")) if n)
    return out or f"{sec}s"


def _fmt(v: Any) -> str:
    import pandas as pd

    if v is None:
        return ""
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d %H:%M" if v.second == 0 else "%Y-%m-%d %H:%M:%S")
    if isinstance(v, pd.Timedelta):
        return _duration(v)
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def _num(x: Any) -> str:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return _fmt(x)
    if isinstance(x, int) or float(x).is_integer() and abs(x) >= 1000:
        return f"{int(x):,}"
    return f"{x:.4g}"


def _when(x: Any) -> str:
    return str(x).replace("T", " ")[:16]


def profile_view(prof: dict) -> Group:
    """Summary of :func:`sigint.service.core.profile` output: tags, top correlations and suggestions."""
    parts: list[Any] = []
    tags = prof.get("tags") or {}
    if tags:
        first = next(iter(tags.values()))
        t = Table(title=f"{len(tags)} tags  ·  {_when(first.get('start'))} → {_when(first.get('end'))}",
                  title_style="sig.title", header_style="sig.key", border_style=DIM)
        t.add_column("tag", style="sig.accent", overflow="fold")
        for label in ("rows", "missing", "step", "min", "mean", "max", "flat"):
            t.add_column(label, justify="right", no_wrap=True)
        for name, v in tags.items():
            miss, flat = v.get("missing_fraction") or 0.0, v.get("fraction_unchanged") or 0.0
            step = Text(str(v.get("suggested_freq", "")), "" if v.get("regular", True) else "sig.warn")
            if v.get("n_long_gaps"):
                step.append(f" {v['n_long_gaps']} gaps", "sig.warn")
            t.add_row(name, _num(v.get("n")), Text(f"{miss:.1%}", "sig.warn" if miss > 0.2 else ""), step,
                      _num(v.get("min")), _num(v.get("mean")), _num(v.get("max")),
                      Text(f"{flat:.1%}", "sig.warn" if flat > 0.2 else ""))
        t.caption = "step: median sample interval (amber when irregular)  ·  flat: share of unchanged values"
        t.caption_style = "sig.dim"
        parts.append(t)
    corr = prof.get("top_correlations") or []
    if corr:
        c = Table(title="Strongest correlations", title_style="sig.title", header_style="sig.key", border_style=DIM)
        c.add_column("tag a", style="sig.accent")
        c.add_column("tag b", style="sig.accent")
        c.add_column("r", justify="right")
        for r in corr[:10]:
            c.add_row(str(r.get("a")), str(r.get("b")), f"{r.get('corr', float('nan')):.3f}")
        parts.append(c)
    for tip in prof.get("suggestions") or []:
        parts.append(Text.assemble(("  ➜ ", "sig.accent"), (str(tip), "")))
    return Group(*parts)


def detect_view(res, events, threshold: Any) -> Group:
    n = int(res.any_flag.sum())
    n_ev = len(events)
    style = "sig.alert" if n_ev else "sig.ok"
    head = Text.assemble((f"{n_ev} event{'s' if n_ev != 1 else ''}", style), "  ",
                         (f"{n} anomalous point{'s' if n != 1 else ''}", "sig.key"),
                         ("  ·  threshold ", "sig.dim"), (_fmt(threshold), "sig.key"))
    parts: list[Any] = [head]
    if n_ev:
        import pandas as pd

        times = [c for c in events.columns if pd.api.types.is_datetime64_any_dtype(events[c])]
        years = {ts.year for c in times for ts in events[c].dropna()}
        short = len(years) == 1  # one year: drop it from the cells and say it once in the header
        t = Table(header_style="sig.key", border_style=DIM)
        for c in events.columns:
            label = str(c).replace("_", " ") + (f" ({next(iter(years))})" if short and c == "start" else "")
            t.add_column(label, style="sig.accent" if c == "start" else "", no_wrap=c in times,
                         justify="right" if c in ("n_points", "peak_score", "duration") else "left")
        for row in events.itertuples(index=False):
            t.add_row(*[(v.strftime("%m-%d %H:%M") if short and isinstance(v, pd.Timestamp) else _fmt(v)) for v in row])
        parts.append(t)
    return Group(*parts)


# ---------------------------------------------------------------------------- assets
_STATUS_STYLE = {"active": "sig.ok", "review": "sig.warn", "paused": "sig.dim", "fitted": "sig.ok", "error": "sig.bad",
                 "unfitted": "sig.dim", "added": "sig.ok", "refitted": "sig.ok", "planned": "sig.accent"}


def _status(s: str) -> Text:
    return Text(str(s), _STATUS_STYLE.get(str(s).split(" ")[0], ""))


def onboard_view(rows: list[dict], dry_run: bool = False) -> Group:
    """Result of :func:`sigint.assets.onboard`: one row per asset found."""
    t = Table(title=f"{len(rows)} asset{'s' if len(rows) != 1 else ''} found" + ("  ·  dry run" if dry_run else ""),
              title_style="sig.title", header_style="sig.key", border_style=DIM)
    for c in ("asset", "action", "status", "template", "tags", "monitors", "why review"):
        t.add_column(c, style="sig.accent" if c == "asset" else "", justify="right" if c in ("tags", "monitors") else
                     "left", overflow="fold", no_wrap=c in ("asset", "action"))
    for r in rows:
        mon = str(r["monitors"]) if "fitted" not in r or dry_run else f"{r['fitted']}/{r['monitors']}"
        t.add_row(r["asset"], _status(r["action"]), _status(r["status"]), r["template"] or Text("generic", "sig.dim"),
                  str(r["tags"]), mon, "; ".join(r.get("reasons") or []))
    t.caption = "monitors: fitted / planned  ·  generic = monitors chosen by discovery, no asset template"
    t.caption_style = "sig.dim"
    parts: list[Any] = [t]
    n_rev = sum(r["status"] == "review" for r in rows)
    if n_rev and not dry_run:
        parts.append(Text.assemble(("  ➜ ", "sig.accent"), f"{n_rev} asset(s) wait for review: ",
                                   "review them on the console's Assets tab (",
                                   ("sigint", "sig.key"), ", then ", ("4", "sig.key"), "), and press ",
                                   ("a", "sig.key"), " to approve"))
    return Group(*parts)


def assets_table(df) -> Table:
    t = Table(title=f"Asset registry  ·  {len(df)} assets", title_style="sig.title", header_style="sig.key",
              border_style=DIM)
    for c in ("asset", "status", "template", "tags", "monitors", "methods", "qc issues", "last run", "events"):
        t.add_column(c, style="sig.accent" if c == "asset" else "", no_wrap=c in ("asset", "status"),
                     overflow="fold",
                     justify="right" if c in ("tags", "monitors", "methods", "qc issues", "events") else "left")
    for r in df.itertuples(index=False):
        mon = Text(f"{r.fitted}/{r.monitors}", "sig.bad" if r.errors else "")
        t.add_row(r.asset, _status(r.status), r.template, str(r.tags), mon, str(r.methods),
                  Text(str(r.qc_issues), "sig.warn" if r.qc_issues else ""), _when(r.last_run or "")[:16],
                  Text(str(r.open_events), "sig.alert" if r.open_events else ""))
    t.caption = "monitors: fitted / total (red when any failed)  ·  events: from the last run"
    t.caption_style = "sig.dim"
    return t


def asset_view(a) -> Group:
    """One asset: header, monitor inventory, methods, discovery and QC."""
    head = Text.assemble((a.id, "sig.title"), "  ", _status(a.status), ("  ·  template ", "sig.dim"),
                         (a.template or "generic", "sig.key"))
    if a.template and a.coverage is not None:
        head.append(f" ({a.coverage:.0%} of tags)", "sig.dim")
    head.append(f"  ·  {len(a.tags)} tags", "sig.dim")
    parts: list[Any] = [head]
    for r in a.reasons:
        parts.append(Text.assemble(("  ! ", "sig.warn"), r))
    m = Table(title="Monitors", title_style="sig.title", header_style="sig.key", border_style=DIM)
    for c in ("monitor", "source", "detector", "kind", "inputs", "threshold", "status"):
        m.add_column(c, style="sig.accent" if c == "monitor" else "", overflow="fold",
                     justify="right" if c == "threshold" else "left")
    attr_of = {str(t): str(k) for k, t in (a.tags or {}).items()}  # tag -> its attribute name
    for e in a.monitors:
        cols = e.columns or []
        inputs = ", ".join(attr_of.get(c, c.split(".", 1)[-1]) for c in cols[:4]) + \
            (f" +{len(cols) - 4}" if len(cols) > 4 else "")
        st = _status(e.status)
        if e.error:
            st.append(f" {e.error[:60]}", "sig.dim")
        m.add_row(e.name, e.source, e.detector, e.kind, inputs or "all", _fmt(e.threshold), st)
    parts.append(m)
    if a.methods:
        t = Table(title="Analysis methods", title_style="sig.title", header_style="sig.key", border_style=DIM)
        for c in ("method", "gives", "ready"):
            t.add_column(c, style="sig.accent" if c == "method" else "", overflow="fold")
        for x in a.methods:
            t.add_row(x["method"], x["gives"], Text("yes", "sig.ok") if x["ready"] else
                      Text("needs " + ", ".join(x["missing"]), "sig.dim"))
        parts.append(t)
    d = a.discovery or {}
    if d.get("error"):
        parts.append(Text.assemble(("  discovery: ", "sig.dim"), (d["error"], "sig.warn")))
    elif d:
        kinds = ", ".join(f"{v} {k}" for k, v in (d.get("kinds") or {}).items())
        parts.append(Text.assemble(("  discovery: ", "sig.dim"), f"{kinds} @ {d.get('freq')}",
                                   ("  ·  running when ", "sig.dim"), str(d.get("running_rule") or "always"),
                                   ("  ·  loops ", "sig.dim"), str(len(d.get("loops") or {}))))
    q = a.qc or {}
    if q.get("n_issues"):
        t = Table(title=f"Mapping QC  ·  {q['n_issues']} issue(s)", title_style="sig.title", header_style="sig.key",
                  border_style=DIM)
        for c in ("attribute", "check", "severity", "detail", "suggestion"):
            t.add_column(c, overflow="fold")
        for i in q.get("issues", []):
            t.add_row(str(i.get("attribute")), str(i.get("check")),
                      Text(str(i.get("severity")), {"high": "sig.bad", "medium": "sig.warn"}.get(i.get("severity"), "")),
                      str(i.get("detail")), str(i.get("suggestion")))
        parts.append(t)
    if a.last_run:
        lr = a.last_run
        parts.append(Text.assemble(("  last run ", "sig.dim"), _when(lr.get("at")), ("  ·  data through ", "sig.dim"),
                                   _when(lr.get("through")), ("  ·  ", "sig.dim"),
                                   (f"{lr.get('events', 0)} events", "sig.alert" if lr.get("events") else "sig.ok")))
    return Group(*parts)


def run_view(rows: list[dict], summary: dict | None = None) -> Table:
    n_ev = sum(r["events"] for r in rows)
    title = f"Run  ·  {len(rows)} assets  ·  {n_ev} events"
    if summary:
        title += f"  ·  {summary['seconds']}s  ·  {summary['source']}"
    t = Table(title=title, title_style="sig.title", header_style="sig.key", border_style=DIM)
    hist = any("rows_read" in r for r in rows)
    cols = ["asset", "status", "monitors run"] + (["rows read"] if hist else []) + ["events", "alerts", "errors", "note"]
    for c in cols:
        t.add_column(c, style="sig.accent" if c == "asset" else "", overflow="fold",
                     justify="right" if c in ("monitors run", "rows read", "events", "alerts", "errors") else "left")
    for r in rows:
        note = Text(r.get("note") or "", "sig.dim")
        if r.get("stale"):
            note = Text.assemble(("stale ", "sig.warn"), note)
        if r.get("read_error"):
            note = Text(r["read_error"][:80], "sig.bad")
        cells = [r["asset"], _status(r["status"]), str(r["ran"])] + ([str(r.get("rows_read", 0))] if hist else [])
        cells += [Text(str(r["events"]), "sig.alert" if r["events"] else ""), str(r["alerts"]),
                  Text(str(r["errors"]), "sig.bad" if r["errors"] else ""), note]
        t.add_row(*cells)
    return t


def run_line(rep) -> Text:
    """One line per scheduled run."""
    s = rep.summary()
    out = Text.assemble((_when(s["started"]), "sig.key"), f"  {s['ran']}/{s['assets']} assets  ",
                        (f"{s['events']} events", "sig.alert" if s["events"] else "sig.ok"), f"  {s['seconds']}s")
    if s["failed"]:
        out.append(f"  failed: {', '.join(s['failed'][:6])}", "sig.bad")
    if s["stale"]:
        out.append(f"  stale: {', '.join(s['stale'][:6])}", "sig.warn")
    return out


def runs_table(runs: list[dict]) -> Table:
    t = Table(title=f"Last {len(runs)} runs", title_style="sig.title", header_style="sig.key", border_style=DIM)
    for c in ("started", "seconds", "assets", "ran", "events", "failed", "stale", "source"):
        t.add_column(c, overflow="fold", justify="right" if c in ("seconds", "assets", "ran", "events") else "left")
    for r in runs:
        t.add_row(_when(r["started"]), str(r["seconds"]), str(r["assets"]), str(r["ran"]),
                  Text(str(r["events"]), "sig.alert" if r["events"] else ""),
                  Text(", ".join(r["failed"]) or "–", "sig.bad" if r["failed"] else "sig.dim"),
                  Text(", ".join(r["stale"]) or "–", "sig.warn" if r["stale"] else "sig.dim"), r["source"])
    return t


def markdown(text: str) -> Markdown:
    return Markdown(text)
