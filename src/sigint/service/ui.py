"""The diagnostics UI: ``sigint serve --ui`` serves it at ``/ui``.

A small, read-only window onto a headless Sigint, for an engineer checking on it from a browser: what is monitored,
what fired and why, whether the scheduler is keeping up. It shows the same panels as the keyboard console
(:mod:`sigint.panels`), rendered to HTML on the server, so there is no JavaScript, no build step and nothing to
install beyond the service extra. Pages refresh themselves every minute.

Pages: Home, Alerts (and one event, explained), Health, Assets (and one asset), Runs.

Nothing here writes. Labelling, onboarding and tuning happen in the console; acting on alerts happens downstream,
where the sinks forward them. When ``SIGINT_API_KEY`` is set, open ``/ui?key=...`` once: the key is kept in a
cookie for the session.
"""

from __future__ import annotations

import html
import io
import os
from typing import Any

from fastapi import APIRouter, Cookie, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

PAGES = (("", "Home"), ("alerts", "Alerts"), ("health", "Health"), ("assets", "Assets"), ("runs", "Runs"))

CSS = """
:root { --bg:#181b1f; --panel:#111217; --border:#2c3036; --text:#e5e7eb; --dim:#9fa1ab; --accent:#4ade80; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text); font-family:"DM Sans",system-ui,sans-serif; }
header { display:flex; align-items:center; gap:14px; padding:10px 20px; background:var(--panel);
         border-bottom:1px solid var(--border); }
header img { height:26px; }
header .name { font-weight:700; letter-spacing:.04em; }
header .pill { font-size:11px; padding:2px 8px; border:1px solid var(--accent); color:var(--accent); border-radius:99px; }
header nav { display:flex; gap:4px; margin-left:18px; }
header nav a { color:var(--dim); text-decoration:none; padding:6px 12px; border-radius:6px; font-size:14px; }
header nav a:hover { color:var(--text); background:#1f2329; }
header nav a.on { color:var(--accent); background:#16261d; }
header .right { margin-left:auto; color:var(--dim); font-size:12px; text-align:right; }
header .right a { color:var(--dim); }
main { padding:16px 20px 40px; }
.note { color:var(--dim); font-size:13px; margin:0 0 10px; }
.term { display:block; margin:0 0 12px; background:var(--bg); border:1px solid var(--border); border-radius:8px; }
.list { border-collapse:collapse; font-size:14px; margin:4px 0 16px; }
.list td, .list th { padding:5px 14px 5px 0; text-align:left; border-bottom:1px solid var(--border); }
.list th { color:var(--dim); font-weight:500; }
.list a { color:var(--accent); text-decoration:none; font-family:"JetBrains Mono",ui-monospace,monospace; }
.sched { color:var(--dim); }
.sched.running { color:var(--accent); }
.sched.failed { color:#f87171; }
"""


_SVG = """<svg class="term" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg"
 style="width:100%;max-width:{width}px">
<style>
.{unique_id}-matrix {{ font-family: Menlo, "DejaVu Sans Mono", "Cascadia Mono", monospace;
  font-size: {char_height}px; line-height: {line_height}px; font-variant-east-asian: full-width; }}
{styles}
</style>
<defs><clipPath id="{unique_id}-clip-terminal"><rect x="0" y="0" width="{terminal_width}" height="{terminal_height}"/>
</clipPath>{lines}</defs>
<g transform="translate({terminal_x}, {terminal_y})" clip-path="url(#{unique_id}-clip-terminal)">
{backgrounds}<g class="{unique_id}-matrix">{matrix}</g></g></svg>"""


def render_html(renderable: Any, width: int = 140) -> str:
    """A rich renderable in Sigint's theme as inline SVG: every character sits on its cell, so the braille charts
    and shaded event windows line up whatever fonts the browser has."""
    from rich.console import Console
    from rich.terminal_theme import TerminalTheme

    from ..console import THEME

    con = Console(record=True, theme=THEME, width=width, file=io.StringIO(), force_terminal=True,
                  color_system="truecolor", highlight=False)
    con.print(renderable)
    theme = TerminalTheme((24, 27, 31), (229, 231, 235), [(17, 18, 23)] * 8, [(159, 161, 171)] * 8)
    return con.export_svg(theme=theme, code_format=_SVG, title="")


def _page(title: str, active: str, body: str, status: dict | None = None, refresh: int = 60) -> HTMLResponse:
    from .. import __version__

    nav = "".join(f'<a href="/ui/{p}"{" class=on" if p == active else ""}>{name}</a>' for p, name in PAGES)
    s = status or {}
    state = s.get("scheduler", "off")
    if state == "running":
        sched = f'● scheduling every {html.escape(str(s.get("every")))} from {html.escape(str(s.get("source")))}'
    elif state == "failed":
        sched = f"■ scheduler failed: {html.escape(str(s.get('error')))}"
    else:
        sched = "○ scheduler off in this process"
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{refresh}">
<title>{html.escape(title)} · Sigint</title><link rel="icon" href="/static/favicon.svg">
<style>{CSS}</style></head>
<body><header><img src="/static/logo.svg" alt=""><span class="name">Sigint</span><span class="pill">diagnostics</span>
<nav>{nav}</nav><div class="right"><span class="sched {state}">{sched}</span><br>
v{__version__} · <a href="/docs">API</a></div></header>
<main>{body}</main></body></html>"""
    return HTMLResponse(doc)


def mount_ui(app: FastAPI, state_url: str | None = None, status: Any = None, prefix: str = "/ui") -> None:
    """Add the diagnostics pages to ``app`` under ``prefix``."""
    from ..assets import AssetRegistry
    from ..events import EventLog
    from ..state import make_store

    url = state_url or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db")
    router = APIRouter(prefix=prefix, include_in_schema=False)

    def stat() -> dict:
        return status() if callable(status) else {}

    def guard(request: Request, key: str | None, cookie: str | None) -> bool:
        """True if the page may be served; with ``?key=`` the caller is redirected to set the cookie."""
        want = os.environ.get("SIGINT_API_KEY")
        if not want:
            return True
        if want in (key, cookie, request.headers.get("x-api-key")):
            return True
        raise HTTPException(401, "open /ui?key=YOUR_SIGINT_API_KEY once to sign in")

    def with_cookie(resp: HTMLResponse, key: str | None) -> HTMLResponse:
        if key and key == os.environ.get("SIGINT_API_KEY"):
            resp.set_cookie("sigint_ui_key", key, httponly=True, samesite="strict")
        return resp

    def data():
        from ..runner import last_runs

        return AssetRegistry.from_url(url), EventLog.from_url(url), last_runs(url, 50)

    @router.get("", response_class=HTMLResponse)
    @router.get("/", response_class=HTMLResponse)
    def home(request: Request, key: str | None = None, sigint_ui_key: str | None = Cookie(default=None),
             w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from ..incidents import health
        from ..panels import home_view

        reg, log, runs = data()
        h = health(reg, runs, log)
        body = render_html(home_view(h, log.all(), url, width=w, keys=False), w)
        return with_cookie(_page("Home", "", body, stat()), key)

    @router.get("/alerts", response_class=HTMLResponse)
    def alerts(request: Request, key: str | None = None, sigint_ui_key: str | None = Cookie(default=None),
               w: int = Query(140, ge=60, le=300), open: bool = False, severity: str | None = None,
               asset: str | None = None, limit: int = Query(60, ge=1, le=1000)):
        guard(request, key, sigint_ui_key)
        from ..panels import alerts_view

        _, log, _ = data()
        recs = log.query(asset=[asset] if asset else None, severity=severity, open_only=open)
        rows = "".join(
            f'<tr><td><a href="{prefix}/alerts/{html.escape(r.id)}">{html.escape(r.id[:7])}</a></td>'
            f"<td>{html.escape(r.asset)}</td><td>{html.escape(r.monitor)}</td><td>{html.escape(r.severity)}</td>"
            f"<td>{'open' if r.open else 'closed'}</td><td>{html.escape(r.label or '–')}</td></tr>"
            for r in recs[:limit])
        links = (f'<table class="list"><tr><th>event</th><th>asset</th><th>monitor</th><th>severity</th><th>state</th>'
                 f"<th>label</th></tr>{rows}</table>") if recs else ""
        filt = ('<p class="note">Filter with <code>?open=true</code>, <code>?severity=medium</code>, '
                '<code>?asset=ID</code>. Open an event for its chart and why it fired.</p>')
        body = filt + render_html(alerts_view(recs, width=w, max_rows=limit, total=len(log.store.keys())), w) + links
        return with_cookie(_page("Alerts", "alerts", body, stat()), key)

    @router.get("/alerts/{event_id}", response_class=HTMLResponse)
    def event(event_id: str, request: Request, key: str | None = None,
              sigint_ui_key: str | None = Cookie(default=None), w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from rich.console import Group
        from rich.text import Text

        from ..incidents import explain_event
        from ..panels import event_header, explain_view

        reg, log, _ = data()
        rec = log.get(event_id)
        if rec is None:
            raise HTTPException(404, f"no event {event_id!r}")
        try:
            ex = explain_event(rec, reg, make_store(url), log)
            view = explain_view(ex, width=w - 2, height=6)
        except Exception as e:  # no data reachable from here: show what the log knows
            msg = e.args[0] if e.args else type(e).__name__
            view = Group(event_header(rec), Text(f"\n  can't chart it from this process: {msg}", "#fbbf24"))
        return _page(f"Event {rec.id[:7]}", "alerts", render_html(view, w), stat(), refresh=300)

    @router.get("/health", response_class=HTMLResponse)
    def health_page(request: Request, key: str | None = None, sigint_ui_key: str | None = Cookie(default=None),
                    w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from ..incidents import health
        from ..panels import health_view

        reg, log, runs = data()
        body = render_html(health_view(health(reg, runs, log), width=w), w)
        return with_cookie(_page("Health", "health", body, stat(), refresh=30), key)

    @router.get("/assets", response_class=HTMLResponse)
    def assets(request: Request, key: str | None = None, sigint_ui_key: str | None = Cookie(default=None),
               w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from ..console import assets_table

        reg, _, _ = data()
        all_ = reg.all()
        if not all_:
            body = '<p class="note">No assets registered yet. Onboard them in the console: run <code>sigint</code>, ' \
                   'press <code>n</code>.</p>'
        else:
            links = " · ".join(f'<a href="{prefix}/assets/{html.escape(a.id)}">{html.escape(a.id)}</a>' for a in all_)
            body = render_html(assets_table(reg.table()), w) + f'<p class="note">Open one: {links}</p>'
        return with_cookie(_page("Assets", "assets", body, stat()), key)

    @router.get("/assets/{asset_id}", response_class=HTMLResponse)
    def asset(asset_id: str, request: Request, key: str | None = None,
              sigint_ui_key: str | None = Cookie(default=None), w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from ..console import asset_view

        reg, _, _ = data()
        a = reg.get(asset_id)
        if a is None:
            raise HTTPException(404, f"no asset {asset_id!r}")
        return _page(a.id, "assets", render_html(asset_view(a), w), stat(), refresh=300)

    @router.get("/runs", response_class=HTMLResponse)
    def runs(request: Request, key: str | None = None, sigint_ui_key: str | None = Cookie(default=None),
             w: int = Query(140, ge=60, le=300)):
        guard(request, key, sigint_ui_key)
        from rich.text import Text

        from ..console import runs_table

        _, _, rs = data()
        view = runs_table(rs) if rs else Text("no runs logged yet", "#6b7280")
        return with_cookie(_page("Runs", "runs", render_html(view, w), stat()), key)

    app.include_router(router)

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse(f"{prefix}/")
