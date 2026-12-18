"""Terminal panels for the operating views: alerts, one event and why it fired, runner health, threshold tuning,
discovery maps and sink checks.

Each function takes plain results (from :mod:`sigint.events`, :mod:`sigint.incidents`, :mod:`sigint.discovery`)
and returns a rich renderable, so the same panel sits in a pane of the console (``sigint``), renders as HTML in
the diagnostics UI (``sigint serve --ui``), or prints in a notebook with ``console.print(...)``.
Nothing here reads a store or writes anything.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from rich.console import Group
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from . import termplot as tp
from .console import CONTACT, DIM, _duration

SEV_STYLE = {"high": f"bold {CONTACT}", "medium": "#fbbf24", "low": "#86efac"}
SEV_MARK = {"high": "●", "medium": "●", "low": "●"}
LABEL_STYLE = {"true": f"bold {CONTACT}", "false": "#93c5fd", "known": DIM}
STATE_STYLE = {"ok": "sig.ok", "stale": "sig.warn", "read failing": "sig.bad", "monitor errors": "sig.bad",
               "paused": "sig.dim", "waiting for data": "sig.dim"}
GUTTER = 8


def _ts(v: Any) -> pd.Timestamp | None:
    if v is None or v == "" or (isinstance(v, float) and np.isnan(v)):
        return None
    t = pd.Timestamp(v)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _when(v: Any, year: bool = False) -> str:
    t = _ts(v)
    if t is None:
        return "–"
    return t.strftime("%Y-%m-%d %H:%M" if year else "%m-%d %H:%M")


def _ago(td: pd.Timedelta | None) -> str:
    if td is None or pd.isna(td):
        return "–"
    if td < pd.Timedelta(0):
        return "in " + _duration(-td)
    return _duration(td) + " ago" if td >= pd.Timedelta("1min") else "just now"


def bar(frac: float, width: int = 20, style: str = "sig.accent", back: str = "#1f2937") -> Text:
    """A horizontal bar ``frac`` (0..1) of ``width`` cells, with eighth-cell resolution."""
    frac = float(min(max(frac if np.isfinite(frac) else 0.0, 0.0), 1.0))
    eighths = int(round(frac * width * 8))
    full, part = divmod(eighths, 8)
    out = Text("█" * full, style)
    if part and full < width:
        out.append(" ▏▎▍▌▋▊▉"[part], style)
        full += 1
    out.append("·" * (width - full), back)
    return out


def severity(s: str) -> Text:
    return Text(f"{SEV_MARK.get(s, '●')} {s}", SEV_STYLE.get(s, ""))


def label_text(label: str | None) -> Text:
    if not label:
        return Text("–", "sig.dim")
    return Text({"true": "real", "false": "false alarm", "known": "expected"}.get(label, label),
                LABEL_STYLE.get(label, ""))


# ---------------------------------------------------------------------------- alerts
def timeline(recs: list, width: int = 80, max_rows: int = 10, t0: Any = None, t1: Any = None) -> Table:
    """One row per asset over the shared range: each event a block, coloured by severity (open ones bright)."""
    starts = [_ts(r.start) for r in recs]
    ends = [_ts(r.end) for r in recs]
    t0 = _ts(t0) or min(starts)
    t1 = _ts(t1) or max(ends)
    if t1 <= t0:
        t1 = t0 + pd.Timedelta("1h")
    span = (t1 - t0) / width
    by: dict[str, list] = {}
    for r in recs:
        by.setdefault(r.asset, []).append(r)
    order = sorted(by, key=lambda a: (-max(_rank(r.severity) for r in by[a]), -len(by[a]), a))[:max_rows]
    t = Table.grid(padding=(0, 1))
    t.add_column(style="sig.accent", no_wrap=True, min_width=8)
    t.add_column(no_wrap=True)
    t.add_column(justify="right", style="sig.dim", no_wrap=True)
    for a in order:
        cells = [(" ", "")] * width
        rank = [-1] * width
        for r in by[a]:
            i0 = int(max(0, min(width - 1, (_ts(r.start) - t0) / span)))
            i1 = int(max(0, min(width - 1, (_ts(r.end) - t0) / span)))
            for i in range(i0, i1 + 1):
                k = _rank(r.severity)
                if k > rank[i]:
                    rank[i] = k
                    cells[i] = ("█" if r.open else "▆", SEV_STYLE.get(r.severity, ""))
        line = Text()
        for i, (ch, st) in enumerate(cells):
            line.append(ch if ch != " " else ("┊" if i % 10 == 0 else "·"), st or "#374151")
        t.add_row(a, line, str(len(by[a])))
    axis = Text(" " * 0)
    mid = t0 + (t1 - t0) / 2
    left, centre, right = _when(t0), _when(mid), _when(t1)
    gap = max(1, (width - len(left) - len(centre) - len(right)) // 2)
    axis.append(left + " " * gap + centre + " " * max(1, width - len(left) - gap - len(centre) - len(right)) + right,
                "sig.dim")
    t.add_row("", axis, "")
    return t


def _rank(s: str) -> int:
    return {"low": 0, "medium": 1, "high": 2}.get(s, 0)


def alerts_view(recs: list, width: int = 120, title: str = "Alerts", total: int | None = None,
                show_timeline: bool = True, max_rows: int | None = 40, selected: str | None = None) -> Group:
    """The alert list: a summary line, an asset × time strip of what fired, and the events table."""
    n_open = sum(r.open for r in recs)
    by_sev = {s: sum(r.severity == s for r in recs) for s in ("high", "medium", "low")}
    head = Text.assemble((title, "sig.title"), ("  ·  ", "sig.dim"),
                         (f"{len(recs)} event{'s' if len(recs) != 1 else ''}", "sig.key"))
    if total is not None and total != len(recs):
        head.append(f" of {total}", "sig.dim")
    head.append("  ·  ", "sig.dim")
    head.append(f"{n_open} open", "sig.alert" if n_open else "sig.ok")
    for s, n in by_sev.items():
        if n:
            head.append("  ·  ", "sig.dim")
            head.append(f"{n} {s}", SEV_STYLE[s])
    unl = sum(not r.label for r in recs)
    if recs:
        head.append(f"  ·  {unl} unlabelled", "sig.dim")
    parts: list[Any] = [head]
    if not recs:
        parts.append(Text("  nothing fired in this range", "sig.ok"))
        return Group(*parts)
    if show_timeline:
        parts.append(Text(""))
        parts.append(timeline(recs, width=max(30, width - 20)))
        parts.append(Text.assemble(("  █ open  ▆ closed  ·  ", "sig.dim"), ("● high  ", SEV_STYLE["high"]),
                                   ("● medium  ", SEV_STYLE["medium"]), ("● low", SEV_STYLE["low"])))
        parts.append(Text(""))
    years = {(_ts(r.start) or pd.Timestamp(0)).year for r in recs}
    t = Table(header_style="sig.key", border_style=DIM, expand=False)
    for c, kw in (("id", {"style": "sig.accent", "no_wrap": True}), ("asset", {"no_wrap": True}),
                  ("monitor", {"no_wrap": True, "overflow": "ellipsis", "max_width": 26}), ("severity", {"no_wrap": True}),
                  (f"start ({next(iter(years))})" if len(years) == 1 else "start", {"no_wrap": True}),
                  ("lasted", {"justify": "right", "no_wrap": True}),
                  ("peak / threshold", {"justify": "right", "no_wrap": True}), ("state", {"no_wrap": True}),
                  ("label", {"no_wrap": True})):
        t.add_column(c, **kw)
    shown = recs[:max_rows] if max_rows else recs
    for r in shown:
        dur = r.duration
        peak = Text(tp.fmt_num(r.peak_score), SEV_STYLE.get(r.severity, ""))
        if r.threshold:
            peak.append(f" / {tp.fmt_num(r.threshold)}", "sig.dim")
        state = Text("open", "sig.alert") if r.open else Text("closed", "sig.dim")
        t.add_row(Text(r.id[:7], "reverse sig.accent" if selected and r.id.startswith(selected) else "sig.accent"),
                  r.asset, r.monitor, severity(r.severity),
                  _when(r.start, year=len(years) > 1), _duration(dur) if dur > pd.Timedelta(0) else "1 pt", peak,
                  state, label_text(r.label))
    parts.append(t)
    if len(shown) < len(recs):
        parts.append(Text(f"  the newest {len(shown)} of {len(recs)}",
                          "sig.dim"))
    return Group(*parts)


def event_header(rec) -> Text:
    head = Text.assemble((rec.id[:7], "bold sig.accent"), "  ", (rec.asset, "sig.title"), (" / ", "sig.dim"),
                         (rec.monitor, "sig.key"), "  ", severity(rec.severity), "  ",
                         ("open" if rec.open else "closed", "sig.alert" if rec.open else "sig.dim"))
    head.append(f"\n  {_when(rec.start, True)} → {_when(rec.end, True)}  ·  lasted {_duration(rec.duration)}"
                f"  ·  peak {tp.fmt_num(rec.peak_score)}", "sig.dim")
    if rec.threshold:
        head.append(f" against threshold {tp.fmt_num(rec.threshold)} ({rec.peak_score / rec.threshold:.1f}×)",
                    "sig.dim")
    if rec.detector:
        head.append(f"  ·  {rec.detector}", "sig.dim")
    if rec.label:
        head.append("\n  labelled ", "sig.dim")
        head.append_text(label_text(rec.label))
        if rec.label_note:
            head.append(f": {rec.label_note}", "sig.dim")
    return head


def event_chart(rec, data: pd.DataFrame, score: pd.Series | None = None, threshold: float | None = None,
                tags: list[str] | None = None, width: int = 110, height: int = 6, max_tags: int = 4) -> Group:
    """The event in context: its window shaded on the tags that moved most, and the monitor's score below."""
    parts: list[Any] = []
    if data is None or data.empty:
        return Group(Text("  no data around this event", "sig.warn"))
    band = [(_ts(rec.start), _ts(rec.end))]
    x_range = (data.index.min(), data.index.max())
    cols = [c for c in (tags or list(data.columns)) if c in data.columns][:max_tags]
    for i, c in enumerate(cols):
        s = pd.to_numeric(data[c], errors="coerce")
        inside = (s.index >= band[0][0]) & (s.index <= band[0][1])
        flags = pd.Series(inside, index=s.index)
        last = i == len(cols) - 1 and score is None
        parts.append(tp.line_chart(tp.Trace(s, str(c), color=tp.SERIES_COLORS[i % len(tp.SERIES_COLORS)], flags=flags),
                                   tp.Chart(width=width, height=height, bands=band, x_range=x_range, gutter=GUTTER,
                                            x_axis=last, legend=False, stats=False,
                                            title=Text(f"  {c}", "sig.key"))))
    if score is not None and len(score):
        thr = threshold if threshold is not None and np.isfinite(threshold) else None
        sv = pd.to_numeric(score, errors="coerce")
        y_range = None
        if len(sv.dropna()) and thr:
            top = float(sv.max())
            cap = max(thr * 4, float(sv.quantile(0.9)) * 1.5)
            if top > cap:
                y_range = (float(min(sv.min(), 0.0)), cap)
        parts.append(tp.line_chart(tp.Trace(sv, "score", color="#93c5fd", flags=sv >= thr if thr else None),
                                   tp.Chart(width=width, height=max(3, height // 2 + 1), bands=band, x_range=x_range,
                                            gutter=GUTTER, hlines=[(thr, "")] if thr else [], y_range=y_range,
                                            legend=False, stats=False,
                                            title=Text(f"  {rec.monitor} score" + ("  (peaks clipped)" if y_range
                                                                                     else ""), "sig.dim"))))
    return Group(*parts)


def explain_view(ex, width: int = 110, chart: bool = True, height: int = 6) -> Group:
    """Why an event fired: the chart, the inputs that moved (first movers first), the detector's breakdown of the
    score, matching fault signatures and the most similar past events."""
    rec = ex.event
    parts: list[Any] = [event_header(rec)]
    for n in ex.notes:
        parts.append(Text(f"  ! {n}", "sig.warn"))
    dev = ex.deviations
    top = []
    if dev is not None and not dev.empty:
        dev = dev.assign(_peak=dev["z_peak"].abs()).sort_values("_peak", ascending=False)
        top = list(dev["tag"].head(4))
    if chart:
        parts.append(Text(""))
        parts.append(event_chart(rec, ex.data, ex.score, ex.threshold, tags=top or None, width=width, height=height))
    bw = max(10, min(30, width - 84))
    if dev is not None and not dev.empty:
        start = _ts(rec.start)
        t = Table(title="What moved  ·  largest first", title_style="sig.title", title_justify="left",
                  header_style="sig.key", border_style=DIM)
        for c, kw in (("tag", {"style": "sig.accent", "overflow": "fold", "max_width": 30}), ("", {"no_wrap": True}),
                      ("peak deviation", {"no_wrap": True}), ("mean", {"justify": "right", "no_wrap": True}),
                      ("first past 3σ", {"justify": "right", "no_wrap": True}),
                      ("baseline", {"justify": "right"}), ("during", {"justify": "right"})):
            t.add_column(c, **kw)
        zmax = float(dev["_peak"].max()) or 1.0
        for r in dev.head(8).itertuples():
            z = float(r.z_peak)
            st = f"bold {CONTACT}" if abs(z) >= 4 else ("#fbbf24" if abs(z) >= 3 else "sig.dim")
            zb = bar(abs(z) / zmax, bw, st)
            zb.append(f" {z:+.1f}σ", st)
            fd = _ts(r.first_deviation) if not pd.isna(r.first_deviation) else None
            moved = Text("–", "sig.dim") if fd is None else Text(
                ("at start" if abs((fd - start).total_seconds()) < 60 else
                 (_duration(start - fd) + " before" if fd < start else _duration(fd - start) + " after")),
                "sig.alert" if fd is not None and fd < start else "")
            t.add_row(str(r.tag), Text("▲" if z > 0 else "▼", st), zb, f"{r.z_mean:+.1f}", moved,
                      tp.fmt_num(r.baseline), tp.fmt_num(r.event_mean))
        t.caption = ("σ: robust standard deviations from the tag's own pre-event baseline  ·  a tag past 3σ before the "
                     "event started (red) is often the cause")
        t.caption_style = "sig.dim"
        t.caption_justify = "left"
        parts.append(t)
    if ex.contributions:
        c = ex.contributions
        if any(k.startswith("proxy_") for k in c):
            line = Text.assemble(("  score breakdown  ", "sig.title"), ("expected ", "sig.dim"),
                                 tp.fmt_num(c.get("proxy_expected_mean", np.nan)), ("  actual ", "sig.dim"),
                                 tp.fmt_num(c.get("proxy_actual_mean", np.nan)), ("  residual ", "sig.dim"),
                                 (tp.fmt_num(c.get("proxy_residual_mean", np.nan)), "sig.alert"))
            parts.append(line)
        else:
            t = Table(title=f"Score breakdown  ·  {rec.monitor}", title_style="sig.title", title_justify="left",
                      header_style="sig.key", border_style=DIM)
            t.add_column("input", style="sig.accent", overflow="fold", max_width=30)
            t.add_column("share of the score", no_wrap=True)
            for k, v in sorted(c.items(), key=lambda kv: -kv[1]):
                b = bar(v, bw + 10, "#93c5fd")
                b.append(f" {v:.0%}", "sig.key")
                t.add_row(k, b)
            parts.append(t)
    if ex.signatures:
        t = Table(title="Matching fault signatures", title_style="sig.title", title_justify="left",
                  header_style="sig.key", border_style=DIM)
        t.add_column("signature", overflow="fold")
        t.add_column("match", justify="right", no_wrap=True)
        t.add_column("check", overflow="fold", style="sig.dim")
        for s in ex.signatures[:4]:
            t.add_row(s["name"], f"{s['score']:.0%}", "; ".join(s.get("checks", [])[:2]))
        parts.append(t)
    if ex.similar:
        t = Table(title="Similar past events", title_style="sig.title", title_justify="left", header_style="sig.key",
                  border_style=DIM)
        for c in ("id", "asset", "monitor", "start", "lasted", "peak", "label", "similarity"):
            t.add_column(c, style="sig.accent" if c == "id" else "", no_wrap=c != "monitor",
                         justify="right" if c in ("lasted", "peak") else "left")
        for r, s in ex.similar:
            sb = bar(max(s, 0.0), 10, "sig.accent")
            sb.append(f" {s:.2f}", "sig.dim")
            t.add_row(r.id[:7], r.asset, r.monitor, _when(r.start), _duration(r.duration), tp.fmt_num(r.peak_score),
                      label_text(r.label), sb)
        parts.append(t)
    elif rec:
        parts.append(Text("  no earlier events on this asset or monitor to compare with", "sig.dim"))
    return Group(*parts)


# ---------------------------------------------------------------------------- runner health
def _lag_style(lag: pd.Timedelta | None, stale: pd.Timedelta) -> str:
    if lag is None:
        return "sig.dim"
    if lag > stale:
        return "sig.bad"
    if lag > stale / 2:
        return "sig.warn"
    return "sig.ok"


def health_view(h: dict, width: int = 120) -> Group:
    """Scheduler status, run history sparklines and one row per asset with its last pull, lag and errors."""
    s = h["scheduler"]
    counts = h["counts"]
    head = Text.assemble(("Runner health", "sig.title"), ("  ·  ", "sig.dim"), (_when(h["now"], True), "sig.key"))
    for state in ("ok", "stale", "read failing", "monitor errors", "waiting for data", "paused"):
        if counts.get(state):
            head.append("  ·  ", "sig.dim")
            head.append(f"{counts[state]} {state}", STATE_STYLE.get(state, ""))
    parts: list[Any] = [head, Text("")]
    g = Table.grid(padding=(0, 2))
    g.add_column(style="sig.dim", no_wrap=True)
    g.add_column(no_wrap=True)
    if s.get("last"):
        overdue = s.get("missed", 0) > 0
        state = Text(s["state"], "sig.bad" if overdue else "sig.ok")
        g.add_row("scheduler", Text.assemble(state, ("  ·  every ", "sig.dim"),
                                             (_duration(s["every"]) if s.get("every") is not None else "–", "sig.key"),
                                             ("  ·  from ", "sig.dim"), (str(s.get("source") or "–"), "sig.key")))
        g.add_row("last run", Text.assemble((_when(s["last"], True), "sig.key"), (f"  {_ago(s['age'])}", "sig.dim"),
                                            ("  ·  took ", "sig.dim"), (f"{s.get('last_seconds', 0):.1f}s", "sig.key")))
        secs = pd.Series(list(reversed(s["seconds"])), dtype=float)
        evs = pd.Series(list(reversed(s["events"])), dtype=float)
        sw = max(10, min(60, width - 40))
        if len(secs) > 1:
            g.add_row("run time", Text.assemble(tp.sparkline(secs.set_axis(range(len(secs))), sw, color="#93c5fd"),
                                                (f"  {secs.min():.1f}–{secs.max():.1f}s over {len(secs)} runs",
                                                 "sig.dim")))
            g.add_row("events/run", Text.assemble(tp.sparkline(evs.set_axis(range(len(evs))), sw, color=CONTACT),
                                                  (f"  {int(evs.sum())} in {len(evs)} runs", "sig.dim")))
        if s.get("failed_runs"):
            g.add_row("failures", Text(f"{s['failed_runs']} of the last {min(20, s['runs'])} runs had a failed asset",
                                       "sig.bad"))
    else:
        g.add_row("scheduler", Text("no runs logged yet: press p in the console, or run "
                                    "`sigint serve --source URL`", "sig.warn"))
    parts.append(g)
    t = Table(header_style="sig.key", border_style=DIM, title="Assets", title_style="sig.title",
              title_justify="left")
    for c, kw in (("asset", {"style": "sig.accent", "no_wrap": True}), ("state", {"no_wrap": True}),
                  ("last data", {"no_wrap": True}), ("lag", {"no_wrap": True}),
                  ("monitors", {"justify": "right", "no_wrap": True}),
                  ("rows", {"justify": "right", "no_wrap": True}), ("open", {"justify": "right", "no_wrap": True}),
                  ("24h", {"justify": "right", "no_wrap": True}), ("detail", {"overflow": "fold"})):
        t.add_column(c, **kw)
    stale = h["stale_after"]
    lags = [a["lag"] for a in h["assets"] if a["lag"] is not None]
    lag_max = max([stale * 1.5, *lags]) if lags else stale
    bw = 12
    for a in sorted(h["assets"], key=lambda a: (a["state"] == "ok", a["state"] == "paused", a["asset"])):
        st = _lag_style(a["lag"], stale)
        lag = bar((a["lag"] / lag_max) if a["lag"] is not None else 0.0, bw, st)
        lag.append(f" {_duration(a['lag']) if a['lag'] is not None else '–'}", st)
        mon = Text(f"{a['fitted']}/{a['monitors']}", "sig.bad" if a["errors"] else "")
        detail = Text(a["read_error"][:90], "sig.bad") if a.get("read_error") else Text(
            f"cursor {_when(a['cursor'])}" if a.get("cursor") else "", "sig.dim")
        t.add_row(a["asset"], Text(a["state"], STATE_STYLE.get(a["state"], "")), _when(a["last_data"]), lag, mon,
                  str(a["rows_read"] if a["rows_read"] is not None else "–"),
                  Text(str(a["open_events"]), "sig.alert" if a["open_events"] else "sig.dim"),
                  Text(str(a["events_24h"]), "sig.key" if a["events_24h"] else "sig.dim"), detail)
    t.caption = (f"lag: time since the source last returned data (red past {_duration(stale)} without data)  ·  "
                 "rows: read in the last run  ·  open / 24h: events")
    t.caption_style = "sig.dim"
    t.caption_justify = "left"
    parts.append(t)
    return Group(*parts)


# ---------------------------------------------------------------------------- home
def home_view(h: dict, recs: list, state_url: str = "", width: int = 120, latest: int = 6, keys: bool = True) -> Group:
    """The console's front page: the banner, then the site at a glance (assets, runner, events) and the latest
    events. ``h`` is :func:`sigint.incidents.health`, ``recs`` the event log's records (any order)."""
    from .console import banner

    s = h["scheduler"]
    assets = h["assets"]
    now = h["now"]
    g = Table.grid(padding=(0, 2))
    g.add_column(style="sig.dim", no_wrap=True)
    g.add_column()
    if state_url:
        g.add_row("state", Text(state_url, "sig.key"))
    by_status: dict[str, int] = {}
    for a in assets:
        by_status[a["status"]] = by_status.get(a["status"], 0) + 1
    fitted, total = sum(a["fitted"] for a in assets), sum(a["monitors"] for a in assets)
    line = Text.assemble((f"{len(assets)}", "sig.key"), (" registered", "sig.dim"))
    for st in ("active", "review", "paused"):
        if by_status.get(st):
            line.append("  ·  ", "sig.dim")
            line.append(f"{by_status[st]} {st}", {"active": "sig.ok", "review": "sig.warn"}.get(st, "sig.dim"))
    line.append("  ·  ", "sig.dim")
    line.append(f"{fitted}/{total} monitors fitted", "sig.bad" if fitted < total else "sig.dim")
    g.add_row("assets", line if assets else Text("none yet: onboard them in the console (sigint, then n)", "sig.warn"))
    if s.get("last"):
        overdue = s.get("missed", 0) > 0
        g.add_row("runner", Text.assemble((s["state"], "sig.bad" if overdue else "sig.ok"),
                                          ("  ·  every ", "sig.dim"),
                                          (_duration(s["every"]) if s.get("every") is not None else "–", "sig.key"),
                                          ("  ·  last run ", "sig.dim"), (_ago(s["age"]), "sig.key"),
                                          ("  ·  from ", "sig.dim"), (str(s.get("source") or "–"), "sig.key")))
    else:
        g.add_row("runner", Text("no runs logged yet: press p to schedule (or run `sigint serve --source URL`)",
                                  "sig.warn"))
    if assets:
        health_line = Text()
        for state in ("ok", "stale", "read failing", "monitor errors", "waiting for data", "paused"):
            if h["counts"].get(state):
                if health_line:
                    health_line.append("  ·  ", "sig.dim")
                health_line.append(f"{h['counts'][state]} {state}", STATE_STYLE.get(state, ""))
        g.add_row("health", health_line)
    day = now - pd.Timedelta("1D")
    open_ = [r for r in recs if r.open]
    recent = [r for r in recs if (_ts(r.end) or now) >= day]
    ev = Text.assemble((f"{len(recs)}", "sig.key"), (" in the log", "sig.dim"), ("  ·  ", "sig.dim"),
                       (f"{len(open_)} open", "sig.alert" if open_ else "sig.dim"), ("  ·  ", "sig.dim"),
                       (f"{len(recent)} in the last 24h", "sig.key" if recent else "sig.dim"))
    hi = sum(r.severity == "high" for r in open_)
    if hi:
        ev.append("  ·  ", "sig.dim")
        ev.append(f"{hi} high and open", "sig.alert")
    g.add_row("events", ev)
    attention = [a for a in assets if a["state"] not in ("ok", "paused")]
    if attention:
        g.add_row("attention", Text(",  ".join(f"{a['asset']} {a['state']}" for a in attention[:8])
                                    + ("  …" if len(attention) > 8 else ""), "sig.warn"))
    parts: list[Any] = [banner(), Rule(style=DIM), g, Text("")]
    newest = sorted(recs, key=lambda r: (_ts(r.start) or now), reverse=True)[:latest]
    if newest:
        t = Table(header_style="sig.key", border_style=DIM, title="Latest events", title_style="sig.title",
                  title_justify="left", box=None, padding=(0, 2, 0, 0))
        for c in ("id", "asset", "monitor", "severity", "start", "lasted", "state", "label"):
            t.add_column(c, no_wrap=True)
        for r in newest:
            t.add_row(Text(r.id[:7], "sig.accent"), r.asset, r.monitor, severity(r.severity), _when(r.start),
                      _duration(r.duration), Text("open", "sig.alert") if r.open else Text("closed", "sig.dim"),
                      label_text(r.label))
        parts.append(t)
    if keys:
        parts.append(Text("\nn onboard  ·  p schedule  ·  x explore  ·  2 alerts  ·  3 health  ·  4 assets  ·  "
                          "5 runs  ·  6 sinks  ·  ? keys  ·  q quit", "sig.dim"))
    return Group(*parts)


# ---------------------------------------------------------------------------- tuning
def tune_view(bt, width: int = 110) -> Group:
    """A threshold sweep on history: alerts per day, time in alarm and labelled hits for each threshold, with the
    score distribution and the chosen threshold."""
    head = Text.assemble(("Tune", "sig.title"), ("  ·  ", "sig.dim"), (bt.name, "sig.key"), ("  ·  ", "sig.dim"),
                         f"{bt.days:.1f} days scored")
    if bt.current is not None:
        head.append(f"  ·  current threshold {tp.fmt_num(bt.current)}", "sig.dim")
    n_lab = len(bt.labels)
    head.append(f"  ·  {n_lab} labelled event{'s' if n_lab != 1 else ''}", "sig.dim" if n_lab else "sig.warn")
    parts: list[Any] = [head]
    df = bt.rows
    if df.empty:
        parts.append(Text("  no scores to tune on", "sig.warn"))
        return Group(*parts)
    bw = max(10, min(28, width - 82))
    pmax = max(float(df["per_day"].max()), 1e-9)
    t = Table(header_style="sig.key", border_style=DIM)
    for c, kw in (("threshold", {"justify": "right", "no_wrap": True}), ("alerts", {"justify": "right"}),
                  ("per day", {"no_wrap": True}), ("in alarm", {"justify": "right"}),
                  ("real caught", {"justify": "right"}), ("false raised", {"justify": "right"}), ("", {})):
        t.add_column(c, **kw)
    for r in df.itertuples():
        pick = bt.recommended is not None and np.isclose(r.threshold, bt.recommended)
        thr = Text(tp.fmt_num(r.threshold), "bold sig.accent" if pick else ("sig.key" if r.current else ""))
        pd_bar = bar(r.per_day / pmax, bw, "sig.alert" if r.per_day > 1 else "sig.accent")
        pd_bar.append(f" {r.per_day:.2f}", "")
        caught = Text(f"{r.true_caught}/{r.true_total}" if r.true_total else "–",
                      "sig.ok" if r.true_total and r.true_caught == r.true_total else
                      ("sig.bad" if r.true_total else "sig.dim"))
        wrong = Text(f"{r.false_raised}/{r.false_total}" if r.false_total else "–",
                     "sig.bad" if r.false_raised else ("sig.ok" if r.false_total else "sig.dim"))
        note = Text()
        if r.current:
            note.append("current ", "sig.key")
        if pick:
            note.append("◀ suggested", "bold sig.accent")
        t.add_row(thr, str(r.events), pd_bar, f"{r.time_in_alarm:.2%}", caught, wrong, note)
    parts.append(t)
    if bt.recommended is not None:
        parts.append(Text.assemble(("  ➜ ", "sig.accent"), ("suggested threshold ", ""),
                                   (tp.fmt_num(bt.recommended), "bold sig.accent"), (f": {bt.why}", "sig.dim")))
    elif bt.why:
        parts.append(Text.assemble(("  ➜ ", "sig.warn"), (bt.why, "sig.dim")))
    s = bt.score
    if len(s):
        hl = [(float(x), "") for x in ([bt.recommended] if bt.recommended is not None else [])]
        if bt.current is not None and (bt.recommended is None or not np.isclose(bt.current, bt.recommended)):
            hl.append((float(bt.current), ""))
        top = float(s.max())
        cap = max([*(v for v, _ in hl), float(s.quantile(0.99))]) * 1.6
        y_range = (float(min(s.min(), 0.0)), cap) if top > cap else None
        flags = s >= (bt.recommended if bt.recommended is not None else (bt.current or np.inf))
        parts.append(tp.line_chart(tp.Trace(s, "score", color="#93c5fd", flags=flags),
                                   tp.Chart(width=width, height=7, hlines=hl, y_range=y_range, gutter=GUTTER,
                                            legend=False, stats=False,
                                            title=Text("  score over the history, dotted: suggested and current "
                                                       "thresholds" + ("  (peaks clipped)" if y_range else ""),
                                                       "sig.dim"))))
    return Group(*parts)


def compare_view(bts: list, width: int = 24) -> Table:
    """Several detectors side by side, each at its suggested threshold."""
    t = Table(title="Detectors compared at their suggested thresholds", title_style="sig.title", title_justify="left",
              header_style="sig.key", border_style=DIM)
    for c in ("detector", "threshold", "alerts / day", "in alarm", "real caught", "false raised"):
        t.add_column(c, style="sig.accent" if c == "detector" else "", no_wrap=True,
                     justify="left" if c in ("detector", "alerts / day") else "right")
    rows = []
    for b in bts:
        if b.recommended is None or b.rows.empty:
            rows.append((b, None))
        else:
            rows.append((b, b.rows.loc[np.isclose(b.rows["threshold"], b.recommended)].iloc[0]))
    pmax = max([float(r["per_day"]) for _, r in rows if r is not None] + [1e-9])
    for b, r in rows:
        if r is None:
            t.add_row(b.name, "–", Text("no threshold under the target", "sig.dim"), "–", "–", "–")
            continue
        pb = bar(float(r["per_day"]) / pmax, width, "sig.accent")
        pb.append(f" {r['per_day']:.2f}")
        t.add_row(b.name, tp.fmt_num(b.recommended), pb, f"{r['time_in_alarm']:.2%}",
                  f"{int(r['true_caught'])}/{int(r['true_total'])}" if r["true_total"] else "–",
                  f"{int(r['false_raised'])}/{int(r['false_total'])}" if r["false_total"] else "–")
    return t


# ---------------------------------------------------------------------------- discovery
def _div(v: float) -> str:
    """Diverging colour for a correlation: blue negative, dark zero, green positive."""
    if not np.isfinite(v):
        return "#111827"
    if v >= 0:
        return tp._scale(["#111827", "#14532d", "#22c55e", "#bef264"], v)
    return tp._scale(["#111827", "#1e3a8a", "#3b82f6", "#bfdbfe"], -v)


def corr_matrix(df: pd.DataFrame, units: dict[str, list[str]], max_tags: int = 40) -> Group:
    """Correlation matrix ordered by discovered unit, two characters per cell, unit blocks outlined by labels."""
    order = [t for g in units.values() for t in g if t in df.columns]
    order += [t for t in df.columns if t not in order]
    order = order[:max_tags]
    c = df[order].corr().to_numpy()
    unit_of = {t: u for u, g in units.items() for t in g}
    name_w = min(28, max(len(str(t)) for t in order))
    rows: list[Any] = []
    prev = None
    for i, t in enumerate(order):
        u = unit_of.get(t, "–")
        if u != prev:
            rows.append(Text(f"{'':>{name_w}}  {u}", "sig.title"))
            prev = u
        line = Text(f"{str(t)[:name_w]:>{name_w}} ", "sig.accent")
        for j in range(len(order)):
            line.append("██", _div(c[i, j]))
        rows.append(line)
    key = Text(f"{'':>{name_w}} ", "")
    for v in np.linspace(-1, 1, 11):
        key.append("██", _div(v))
    key.append("  -1 … 0 … +1 correlation", "sig.dim")
    rows.append(key)
    return Group(*rows)


def leadlag_view(edges: pd.DataFrame, freq: str | None, n: int = 15, width: int = 40) -> Table:
    """Strongest lead/lag links: who moves first and by how much, as a bar from 0 to the lag."""
    t = Table(title="Lead / lag  ·  who moves first", title_style="sig.title", title_justify="left",
              header_style="sig.key", border_style=DIM)
    for c, kw in (("leads", {"style": "sig.accent", "overflow": "fold", "max_width": 28}), ("", {"no_wrap": True}),
                  ("follows", {"overflow": "fold", "max_width": 28}), ("lag", {"no_wrap": True}),
                  ("corr", {"justify": "right", "no_wrap": True})):
        t.add_column(c, **kw)
    if edges is None or edges.empty:
        return t
    key = "strength" if "strength" in edges else "corr"
    e = edges.assign(_lead=edges["lag"].abs() > 0, _k=edges[key].abs()) \
        .sort_values(["_lead", "_k"], ascending=False).head(n)
    lmax = max(int(e["lag"].abs().max()), 1)
    step = pd.Timedelta(freq) if freq else None
    for r in e.itertuples():
        lag = int(r.lag)
        st = "sig.accent" if r.corr > 0 else "#93c5fd"
        b = bar(abs(lag) / lmax, width // 2, st)
        when = (_duration(step * abs(lag)) if step is not None else f"{abs(lag)} samples") if lag else "together"
        b.append(f" {when}", "sig.dim" if not lag else "")
        t.add_row(str(r.source), Text("→" if lag else "↔", st), str(r.target), b, f"{r.corr:+.2f}")
    t.caption = "green: move the same way  ·  blue: opposite  ·  evidence from behaviour, not a confirmed connection"
    t.caption_style = "sig.dim"
    t.caption_justify = "left"
    return t


def loops_view(pm, df: pd.DataFrame, width: int = 110, max_loops: int = 3, height: int = 5) -> Group:
    """Each control loop found: its PV, SP and OP, a fitted model where there is one, and PV against SP over time."""
    parts: list[Any] = []
    if not pm.loops:
        return Group(Text("  no control loops found by name or behaviour", "sig.dim"))
    t = Table(title=f"Control loops  ·  {len(pm.loops)} found", title_style="sig.title", title_justify="left",
              header_style="sig.key", border_style=DIM)
    for c in ("loop", "pv", "sp", "op", "gain", "time constant", "dead time", "fit"):
        t.add_column(c, style="sig.accent" if c == "loop" else "", overflow="fold",
                     justify="right" if c in ("gain", "time constant", "dead time") else "left")
    models = pm.models if isinstance(pm.models, pd.DataFrame) else pd.DataFrame()
    step = pd.Timedelta(pm.freq) if pm.freq else None

    def span(m, key):
        v = m.get(key)
        if isinstance(v, pd.Timedelta) and not pd.isna(v):
            return _duration(v) if v > pd.Timedelta(0) else "0"
        n = m.get(f"{key}_samples")
        if n is None or not np.isfinite(n):
            return "–"
        return _duration(step * float(n)) if step is not None else tp.fmt_num(float(n))

    for name, lp in pm.loops.items():
        hit = models[models["kind"] == f"loop {name}"] if len(models) and "kind" in models else pd.DataFrame()
        m = hit.iloc[0].to_dict() if len(hit) else {}
        r2 = m.get("r2_sim")
        fit = Text("–", "sig.dim") if r2 is None or not np.isfinite(r2) else Text(
            f"r² {r2:.2f}" + ("" if m.get("ok") else "  indicative"), "sig.ok" if m.get("ok") else "sig.warn")
        t.add_row(name, str(lp.get("pv", "–")), str(lp.get("sp", "–")), str(lp.get("op", "–")),
                  tp.fmt_num(m["gain"]) if m.get("gain") is not None else "–", span(m, "tau"), span(m, "deadtime"),
                  fit)
    t.caption = "first-order-plus-dead-time model of op → pv; amber fits are indicative (closed loop, little excitation)"
    t.caption_style = "sig.dim"
    t.caption_justify = "left"
    parts.append(t)
    for name, lp in list(pm.loops.items())[:max_loops]:
        traces = []
        if lp.get("pv") in df:
            traces.append(tp.Trace(df[lp["pv"]], f"pv {lp['pv']}", color=tp.SERIES_COLORS[0]))
        if lp.get("sp") in df:
            traces.append(tp.Trace(df[lp["sp"]], f"sp {lp['sp']}", color="#fbbf24"))
        if traces:
            parts.append(tp.line_chart(traces, tp.Chart(width=width, height=height, gutter=GUTTER, stats=False,
                                                        title=Text(f"  {name}: pv against sp", "sig.key"))))
        if lp.get("op") in df:
            parts.append(tp.line_chart(tp.Trace(df[lp["op"]], f"op {lp['op']}", color="#93c5fd"),
                                       tp.Chart(width=width, height=max(3, height - 2), gutter=GUTTER, stats=False,
                                                legend=False, title=Text(f"  {name}: output", "sig.dim"))))
    return Group(*parts)


def key_variables_view(pm, n: int = 10, width: int = 30) -> Table:
    kv = pm.key_variables(n)
    t = Table(title="Key variables", title_style="sig.title", title_justify="left", header_style="sig.key",
              border_style=DIM)
    for c in ("tag", "score", "role", "unit"):
        t.add_column(c, style="sig.accent" if c == "tag" else "", overflow="fold")
    smax = float(kv["key_score"].max()) if len(kv) else 1.0
    for tag, r in kv.iterrows():
        b = bar(float(r["key_score"]) / (smax or 1.0), width, "sig.accent")
        b.append(f" {r['key_score']:.2f}", "sig.dim")
        t.add_row(str(tag), b, str(r.get("role", "")), str(r.get("unit") or "–"))
    return t


def discover_view(pm, df: pd.DataFrame, sections: list[str] | None = None, width: int = 110, top: int = 15) -> Group:
    """The process map from :func:`sigint.discovery.discover`, drawn: units as a correlation matrix, lead/lag as a
    ranked ladder, loops with their trends, and the key variables."""
    sections = sections or ["clusters", "leadlag", "loops", "key"]
    kinds = pm.tags["kind"].value_counts().to_dict() if "kind" in pm.tags else {}
    head = Text.assemble(("Process map", "sig.title"), ("  ·  ", "sig.dim"), f"{len(pm.tags)} tags @ {pm.freq}",
                         ("  ·  ", "sig.dim"), ", ".join(f"{v} {k}" for k, v in kinds.items()),
                         ("  ·  ", "sig.dim"), f"{len(pm.units)} units, {len(pm.loops)} loops, "
                                               f"{len(pm.edges)} links")
    parts: list[Any] = [head]
    run = pm.running or {}
    if run.get("rule"):
        parts.append(Text(f"  running when {run['rule']}  (down {100 * run.get('down_fraction', 0):.1f}% of the time)",
                          "sig.dim"))
    for n in pm.notes:
        parts.append(Text(f"  note: {n}", "sig.dim"))
    d = df.copy()
    d.columns = [str(c) for c in d.columns]
    for s in sections:
        parts.append(Rule(style="sig.dim"))
        if s == "clusters":
            parts.append(Text("Units  ·  tags that move together", "sig.title"))
            meas = [t for g in pm.units.values() for t in g]
            parts.append(corr_matrix(d[[t for t in meas if t in d]] if meas else d, pm.units))
        elif s == "leadlag":
            parts.append(leadlag_view(pm.edges, pm.freq, n=top, width=max(20, width - 70)))
        elif s == "loops":
            parts.append(loops_view(pm, d, width=width))
        elif s == "key":
            parts.append(key_variables_view(pm, n=top, width=max(10, min(30, width - 70))))
    parts.append(Text("  Relationships here are inferred from behaviour: evidence for the asset model, not changes "
                      "to it.", "sig.dim"))
    return Group(*parts)


# ---------------------------------------------------------------------------- sinks
def sinks_view(results: list[dict]) -> Table:
    ok = sum(r["delivered"] for r in results)
    t = Table(title=f"Sink test  ·  {ok}/{len(results)} delivered", title_style="sig.title", header_style="sig.key",
              border_style=DIM)
    for c in ("sink", "type", "result", "time", "error"):
        t.add_column(c, style="sig.accent" if c == "sink" else "", overflow="fold", no_wrap=c != "error",
                     justify="right" if c == "time" else "left")
    for r in results:
        t.add_row(r["sink"], r["type"], Text("✓ delivered", "sig.ok") if r["delivered"] else Text("✗ failed", "sig.bad"),
                  f"{r['ms']:.0f} ms", Text(r["error"], "sig.bad") if r["error"] else Text("–", "sig.dim"))
    if results:
        t.caption = f"test alert {results[0]['alert_id']}: kind=test, severity=low, so receivers can filter it out"
        t.caption_style = "sig.dim"
        t.caption_justify = "left"
    return t
