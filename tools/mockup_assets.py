# ruff: noqa: E501  (inline HTML and CSS for the mockup)
"""Render the proposed asset-registry screen from a real onboarding run.

Run from the repository root:  python tools/mockup_assets.py

It onboards two simulated sites (an ESP pad with an AF hierarchy, and a compressor station with tag names only)
into a throwaway registry, runs the second half of each history through them, and draws the registry as HTML in
the theme of the other proposed screens. Playwright captures it light and dark into docs/assets/screens.
Only the scan schedule and the timestamps in the header are filled in by hand.
"""

from __future__ import annotations

import html
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "screens"
DETAIL = "U1"  # the asset opened in the lower panel


def build_registry(url: str):
    from sigint.assets import AssetRegistry, onboard, run_assets
    from sigint.scenarios import compressor_station, esp_wells
    from sigint.state import make_store

    reg, store = AssetRegistry.from_url(url), make_store(url)
    e = esp_wells()
    onboard(e.data.loc[:"2026-01-26"], reg, store, hierarchy=e.hierarchy())
    run_assets(e.data.loc["2026-01-26":], reg, store)
    c = compressor_station()
    cut = c.data.index[len(c.data) // 2]
    onboard(c.data.loc[:cut], reg, store)
    run_assets(c.data.loc[cut:], reg, store, include_review=True)
    return reg


E = html.escape


def chip(text: str, tone: str) -> str:
    return f'<span class="chip {tone}"><i></i>{E(text)}</span>'


def short(cols, n=3) -> str:
    cols = [str(c).split(".", 1)[-1] for c in (cols or [])]
    if not cols:
        return "all tags"
    return ", ".join(cols[:n]) + (f" +{len(cols) - n}" if len(cols) > n else "")


def page(reg, theme: str) -> str:
    assets = reg.all()
    n_tags = sum(len(a.tags) for a in assets)
    n_tmpl = sum(bool(a.template) for a in assets)
    mons = [m for a in assets for m in a.monitors]
    fitted = sum(m.status == "fitted" for m in mons)
    review = [a for a in assets if a.status == "review"]
    rows = []
    order = sorted(assets, key=lambda a: (a.status != "review", -(a.last_run or {}).get("events", 0)))
    for a in order:
        lr = a.last_run or {}
        f = sum(m.status == "fitted" for m in a.monitors)
        err = any(m.status == "error" for m in a.monitors)
        tmpl = (f'<span class="tmpl">{E(a.template.replace("_", " "))}</span>' if a.template
                else '<span class="tmpl gen">generic</span>')
        st = chip(a.status, {"active": "ok", "review": "warn", "paused": "mute"}[a.status])
        ready = sum(m["ready"] for m in a.methods)
        ev = lr.get("events", 0)
        sel = " sel" if a.id == DETAIL else ""
        rows.append(f"""<tr class="{sel}"><td><b>{E(a.id)}</b></td><td>{tmpl}</td><td class="num">{len(a.tags)}</td>
          <td class="num{' bad' if err else ''}">{f}/{len(a.monitors)}</td><td class="num">{ready or '–'}</td>
          <td class="num{' warnt' if a.qc.get('n_issues') else ''}">{a.qc.get('n_issues', 0) or '–'}</td>
          <td>{st}</td><td class="num">{ev}</td></tr>""")
    cards = []
    for a in review:
        why = "<br>".join(E(r) for r in a.reasons)
        q = (a.qc.get("issues") or [{}])[0]
        ev = f'<div class="ev">{E(q.get("attribute", ""))}: {E(q.get("detail", ""))}</div>' if q else ""
        cards.append(f"""<div class="rq"><div class="rqh"><b>{E(a.id)}</b>{chip('review', 'warn')}</div>
          <div class="why">{why}</div>{ev}
          <div class="btns"><span class="btn pri">Approve</span><span class="btn">Open</span>
          <span class="btn">Set template</span></div></div>""")
    d = reg.get(DETAIL)
    inv = []
    for m in d.monitors:
        st = chip(m.status, {"fitted": "ok", "error": "bad", "unfitted": "mute"}[m.status])
        thr = "–" if m.threshold is None else f"{m.threshold:.3g}"
        name = m.name.removeprefix("auto:").replace(f"{d.id}.", "")
        inv.append(f"""<tr><td class="mono">{E(name)}</td><td>{E(m.source)}</td><td class="mono">{E(m.detector)}</td>
          <td>{E(m.kind)}</td><td class="mono small nw">{E(short(m.columns, 2))}</td><td class="num">{thr}</td><td>{st}</td>
          <td class="num">{(d.last_run or {}).get('monitors', {}).get(m.name, {}).get('events', 0)}</td></tr>""")
    meth = "".join(
        f'<div class="meth"><span class="mono">{E(x["method"])}</span><span class="g">{E(x["gives"])}</span>'
        f'{chip("ready", "ok") if x["ready"] else chip("needs " + ", ".join(x["missing"]), "mute")}</div>'
        for x in d.methods) or '<div class="g">No extra methods: no template matched.</div>'
    disc = d.discovery
    kinds = " · ".join(f"{v} {k}" for k, v in (disc.get("kinds") or {}).items())
    units = " · ".join(f"{u} ({n})" for u, n in (disc.get("units") or {}).items())
    key = ", ".join(k.split(".", 1)[-1] for k in disc.get("key_variables", [])[:4])
    nav = "".join(f'<span class="nav{" on" if n == "Assets" else ""}">{n}</span>'
                  for n in ("Health", "Alerts", "Assets", "Deferment", "Data quality", "Monitors"))
    return f"""<!DOCTYPE html><html class="{theme}"><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=DM+Sans:opsz,wght@9..40,400;9..40,500;9..40,600;9..40,700&family=DM+Mono:wght@400;500&display=block" rel="stylesheet">
<style>{CSS}</style></head><body>
<header><img src="logo.svg"><span class="brand">Sigint</span>{nav}<span class="sp"></span>
<span class="pill">Permian · all sites</span><span class="pill mono">Dec 16 22:30 CST</span></header>
<main>
<div class="note">Proposed screen · data from the ESP pad and compressor station examples</div>
<h1>Asset registry</h1>
<p class="sub">{len(assets)} assets found in {n_tags} tags by <code>sigint onboard</code>, with no hand-written configuration.
A re-scan adds new assets; everything already here is left alone.</p>
<div class="kpis">
 <div class="kpi"><div class="k">Assets</div><div class="v">{len(assets)}</div><div class="s">{n_tmpl} by template · {len(assets) - n_tmpl} generic</div></div>
 <div class="kpi"><div class="k">Monitors fitted</div><div class="v">{fitted}<small>/{len(mons)}</small></div><div class="s">{len(mons) - fitted} failed to fit</div></div>
 <div class="kpi"><div class="k">Waiting for review</div><div class="v warnv">{len(review)}</div><div class="s">guessed template, dead tag</div></div>
 <div class="kpi"><div class="k">Last scan</div><div class="v mono">22:00</div><div class="s">0 new assets · next scan 04:00 <em>(illustrative)</em></div></div>
</div>
<div class="cols">
 <div class="card tbl"><table><thead><tr><th>Asset</th><th>Template</th><th class="num">Tags</th><th class="num">Monitors</th>
  <th class="num">Methods</th><th class="num">QC</th><th>Status</th><th class="num">Events, last run</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
 <div class="side"><div class="sh">Review queue</div>{''.join(cards)}
  <div class="sh2">Why an asset waits</div><ul class="g"><li>a high-severity mapping issue</li>
  <li>a template guessed from tag names that fits under 80% of the tags</li><li>no monitor could be fitted</li></ul></div>
</div>
<div class="card detail">
 <div class="dh"><div><h2>{E(d.id)} <span class="tmpl gen">generic</span> {chip(d.status, 'ok')}</h2>
  <div class="g">{len(d.tags)} tags · {kinds} at {E(str(disc.get('freq')))} · units: {E(units)} · key variables: {E(key)}</div></div>
  <div class="btns"><span class="btn">Refit</span><span class="btn">Pause</span><span class="btn">Apply a template</span><span class="btn pri">Add monitor</span></div></div>
 <div class="dcols"><div><div class="sh">Monitors</div><table class="inv"><thead><tr><th>Monitor</th><th>Source</th><th>Detector</th><th>Kind</th>
  <th>Inputs</th><th class="num">Threshold</th><th>Status</th><th class="num">Events</th></tr></thead><tbody>{''.join(inv)}</tbody></table></div>
  <div><div class="sh">Analysis methods</div>{meth}<div class="sh" style="margin-top:22px">Tags</div>
  <div class="tags">{''.join(f'<span class="tag mono">{E(t)}</span>' for t in d.tags.values())}</div></div></div>
</div>
</main></body></html>"""


CSS = """
:root{--bg:#111217;--card:#181b1f;--line:#2a2d33;--ink:#e6e7ea;--mut:#9aa0a6;--acc:#33dcf2;--accbg:#0f3a40;--pill:#22252b;
--ok:#3fb950;--warn:#f0883e;--bad:#f85149;--chipbg:#1f2227;--sel:#16262b;--th:#1c1f24}
html.light{--bg:#f4f3f0;--card:#ffffff;--line:#e4e1dc;--ink:#1c1917;--mut:#6f6a65;--acc:#0063dc;--accbg:#e3eefc;--pill:#ebe9e5;
--ok:#15803d;--warn:#c2410c;--bad:#c62828;--chipbg:#ffffff;--sel:#e9f1fd;--th:#efede9}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 'DM Sans',sans-serif;width:1280px}
.mono,code{font-family:'DM Mono',monospace}code{font-size:13px;background:var(--pill);padding:1px 6px;border-radius:5px}
header{display:flex;align-items:center;gap:6px;padding:14px 24px;border-bottom:1px solid var(--line)}
header img{width:32px;height:32px;border-radius:8px}.brand{font-weight:700;font-size:18px;margin:0 30px 0 8px}
.nav{padding:6px 12px;border-radius:999px;color:var(--mut)}.nav.on{color:var(--acc);background:var(--accbg)}.sp{flex:1}
.pill{background:var(--pill);border-radius:999px;padding:5px 12px;color:var(--mut);font-size:13px;margin-left:8px}
main{padding:22px 24px 30px;position:relative}.note{position:absolute;right:24px;top:22px;color:var(--mut);font-size:12px}
h1{font-size:27px;margin:6px 0 4px}.sub{color:var(--mut);margin:0 0 20px}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:16px}
.kpi,.card,.side{background:var(--card);border:1px solid var(--line);border-radius:12px}.kpi{padding:16px}
.k{text-transform:uppercase;letter-spacing:.06em;font-size:12px;color:var(--mut)}.v{font-size:30px;font-weight:600;margin:6px 0 2px}
.v small{font-size:18px;color:var(--mut)}.warnv{color:var(--warn)}.s{color:var(--mut);font-size:13px}.s em{font-style:normal;opacity:.75}
.cols{display:grid;grid-template-columns:1fr 330px;gap:16px;margin-bottom:16px;align-items:start}
table{width:100%;border-collapse:collapse}th{background:var(--th);text-align:left;font-weight:500;text-transform:uppercase;
letter-spacing:.05em;font-size:11.5px;color:var(--mut);padding:9px 12px}td{padding:7px 12px;border-top:1px solid var(--line);font-size:14px}
.tbl{overflow:hidden}.num{text-align:right;font-family:'DM Mono',monospace}td.num{font-size:13.5px}td.bad{color:var(--bad)}td.warnt{color:var(--warn)}
tr.sel td{background:var(--sel)}.tmpl{font-size:13px;padding:2px 8px;border-radius:6px;background:var(--accbg);color:var(--acc)}
.tmpl.gen{background:var(--pill);color:var(--mut)}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--chipbg);border-radius:999px;
padding:1px 10px 1px 8px;font-size:13px;font-weight:500;white-space:nowrap}.chip i{width:7px;height:7px;border-radius:50%;display:block}
.chip.ok i{background:var(--ok)}.chip.warn i{background:var(--warn)}.chip.bad i{background:var(--bad)}.chip.mute i{background:var(--mut)}
.chip.mute{color:var(--mut)}
.side{padding:16px}.sh{font-weight:600;margin-bottom:10px}.sh2{font-weight:600;margin:16px 0 4px;font-size:14px}
.side ul{margin:0;padding-left:18px;font-size:13px}.g{color:var(--mut);font-size:13.5px}
.rq{border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:10px}.rqh{display:flex;justify-content:space-between;align-items:center}
.why{font-size:13.5px;margin:6px 0 4px}.ev{font-size:12.5px;color:var(--mut);font-family:'DM Mono',monospace}
.btns{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}.btn{border:1px solid var(--line);border-radius:8px;padding:5px 12px;font-size:13.5px;font-weight:500}
.btn.pri{background:var(--acc);border-color:var(--acc);color:#05161a}html.light .btn.pri{color:#fff}
.detail{padding:18px}.dh{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;margin-bottom:14px}
.dh .btns{margin-top:0}h2{margin:0 0 4px;font-size:21px;display:flex;align-items:center;gap:10px}
.dcols{display:grid;grid-template-columns:minmax(0,1fr) 280px;gap:24px}.dcols>div{min-width:0}.inv{border:1px solid var(--line);border-radius:10px;overflow:hidden;border-collapse:separate;border-spacing:0}
.inv td{font-size:13.5px;white-space:nowrap}.small{font-size:12.5px}.nw{white-space:nowrap}
.meth{border:1px solid var(--line);border-radius:10px;padding:10px;margin-bottom:8px;display:flex;flex-direction:column;gap:4px;align-items:flex-start;font-size:13.5px}
.tags{display:flex;flex-wrap:wrap;gap:6px}.tag{font-size:12px;background:var(--pill);border-radius:6px;padding:2px 7px}
"""


def main() -> None:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp:
        reg = build_registry(f"sqlite:///{tmp}/state.db")
        (Path(tmp) / "logo.svg").write_bytes((ROOT / "docs/assets/logo/logo.svg").read_bytes())
        with sync_playwright() as p:
            try:
                b = p.chromium.launch()
            except Exception:  # a pre-installed browser from another Playwright version
                b = p.chromium.launch(executable_path="/opt/pw-browsers/chromium")
            for theme in ("dark", "light"):
                f = Path(tmp) / f"{theme}.html"
                f.write_text(page(reg, theme))
                pg = b.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=2)
                pg.goto(f.as_uri())
                pg.wait_for_timeout(800)
                pg.screenshot(path=str(OUT / f"proposed-assets-{theme}.png"), full_page=True)
            b.close()
    print("wrote", *(OUT / f"proposed-assets-{t}.png" for t in ("dark", "light")))


if __name__ == "__main__":
    main()
