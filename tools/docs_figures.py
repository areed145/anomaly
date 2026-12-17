"""Build the charts, maps and captured output used by the docs site.

Run from the repository root:  python tools/docs_figures.py [example ...]

Each example script is run as-is. Its call to ``score()`` is intercepted so the scenario, the detections and the
scorecard can be drawn; its printed output is saved next to the charts. Charts are static PNGs drawn light (like the
site's diagrams) with the areed145 chart colours.
"""

from __future__ import annotations

import contextlib
import io
import runpy
import sys
import warnings
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
OUT = ROOT / "docs" / "assets" / "examples"
sys.path.insert(0, str(EX))

# areed145 light tokens
INK, MUTED, LINE, CHIP, BG = "#1c1917", "#6f6a65", "#e4e1dc", "#efede9", "#ffffff"
C1, C2, C3, C4, C5, C6 = "#0063dc", "#e05a8a", "#2e9e6b", "#c2410c", "#7c3aed", "#0d9488"
CHART = [C1, C2, C3, C4, C5, C6]
NO, WARN, OK = "#c62828", "#b45309", "#15803d"
plt.rcParams.update({
    "figure.dpi": 110, "savefig.dpi": 160, "font.size": 10, "font.family": ["DM Sans", "DejaVu Sans"],
    "figure.facecolor": BG, "axes.facecolor": BG, "savefig.facecolor": BG,
    "axes.edgecolor": LINE, "axes.labelcolor": MUTED, "axes.titlecolor": INK, "axes.titlesize": 11.5,
    "axes.titleweight": "bold", "axes.titlelocation": "left", "xtick.color": MUTED, "ytick.color": MUTED,
    "axes.grid": True, "grid.color": LINE, "grid.linewidth": 0.8, "axes.spines.top": False,
    "axes.spines.right": False, "legend.frameon": False, "text.color": INK, "lines.linewidth": 1.6,
})


def _fmt(ax, span: pd.Timedelta):
    if span <= pd.Timedelta("2D"):
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d %H:%M"))
    elif span <= pd.Timedelta("120D"):
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    else:
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))


def save(fig, name: str, sub: str):
    (OUT / sub).mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT / sub / f"{name}.png", bbox_inches="tight", pad_inches=0.15)
    plt.close(fig)


def run_example(script: str) -> dict:
    """Run an example, returning its globals, printed output and the arguments of its score() call."""
    import _util

    captured: dict = {}
    orig = _util.score

    def score(scn, events, after=None, tolerance="1h", only=None):
        captured.update(scn=scn, events=events, after=after, tolerance=tolerance, only=only)
        captured["result"] = orig(scn, events, after=after, tolerance=tolerance, only=only)
        return captured["result"]

    _util.score = score
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            g = runpy.run_path(str(EX / script), run_name="__main__")
    finally:
        _util.score = orig
    g["_captured"] = captured
    g["_stdout"] = buf.getvalue()
    return g


# ---------------------------------------------------------------------------------------------- generic charts
def _det_tag(row) -> str:
    for k in ("tag", "monitor"):
        v = row.get(k)
        if isinstance(v, str) and v:
            return v
    return "detection"


def timeline(scn, events: pd.DataFrame, after, sub: str, max_rows: int = 22):
    truth = scn.truth
    ev = events.copy()
    if len(ev):
        ev["row"] = [_det_tag(r) for _, r in ev.iterrows()]
        if ev["row"].nunique() > max_rows - len(truth):  # collapse to the element (text before the first dot/colon)
            ev["row"] = ev["row"].str.split(r"[.:]", regex=True).str[0]
    t0 = scn.data.index[0]
    if after is not None:
        t0 = pd.Timestamp(after) - (scn.data.index[-1] - pd.Timestamp(after)) * 0.08
    truth = truth[truth["end"] >= t0]
    rows = [(f"injected: {t['id']}", t["start"], t["end"], "#9c9690" if t["kind"] == "operational" else INK,
             t["kind"]) for _, t in truth.iterrows()]
    for _, r in ev.iterrows():
        overl = ((truth["start"] <= r["end"]) & (truth["end"] >= r["start"])).any()
        rows.append((r["row"], r["start"], r["end"], C1 if overl else C2, "det"))
    labels = list(dict.fromkeys(r[0] for r in rows))[: len(truth) + max_rows]
    span = scn.data.index[-1] - t0
    fig, ax = plt.subplots(figsize=(10.5, 0.32 * len(labels) + 1.5))
    for name, s, e, c, _ in rows:
        if name not in labels:
            continue
        w = max(pd.Timestamp(e) - pd.Timestamp(s), span / 250)
        ax.barh(labels.index(name), w, left=s, height=0.62, color=c, lw=0)
    ax.set_yticks(range(len(labels)), labels, fontsize=8.5)
    ax.invert_yaxis()
    ax.axhline(len(truth) - 0.5, color=MUTED, lw=0.8)
    if after is not None:
        ax.axvline(pd.Timestamp(after), color=MUTED, lw=1, ls=":")
    ax.set_xlim(t0, scn.data.index[-1])
    _fmt(ax, span)
    ax.grid(axis="y", visible=False)
    ax.set_title("What was injected (dark) and what was detected")
    ax.legend([plt.Rectangle((0, 0), 1, 1, color=c) for c in (INK, "#9c9690", C1, C2)],
              ["fault or data problem", "planned change", "detection that matches", "detection with no match"],
              ncol=4, loc="upper left", bbox_to_anchor=(0, -0.08 if len(labels) > 10 else -0.16), fontsize=8.5)
    save(fig, "timeline", sub)


def signals(scn, events: pd.DataFrame, sub: str, ids: list[str] | None = None, max_panels: int = 4):
    truth = scn.truth
    if ids:
        truth = truth[truth["id"].isin(ids)]
    else:
        truth = truth[truth["kind"] != "operational"]
    truth = truth.head(max_panels)
    d = scn.data
    fig, axes = plt.subplots(len(truth), 1, figsize=(10.5, 2.3 * len(truth) + 0.4), squeeze=False)
    for ax, (_, t), c in zip(axes[:, 0], truth.iterrows(), CHART):
        tag = next((x for x in t["tags"] if x in d.columns), None)
        if tag is None:
            ax.set_visible(False)
            continue
        dur = max(t["end"] - t["start"], pd.Timedelta("2h"))
        a = max(t["start"] - 1.5 * dur, d.index[0])
        b = min(t["end"] + 1.0 * dur, d.index[-1])
        s = d.loc[a:b, tag].dropna()
        if len(s) > 2500:
            s = s.resample(pd.Timedelta(seconds=max(1, int((b - a).total_seconds() / 1500)))).mean()
        ax.plot(s.index, s, color=c, lw=1.4)
        ax.axvspan(t["start"], min(t["end"], b), color=INK, alpha=0.07, lw=0)
        if len(events):
            hit = events[(events["end"] >= a) & (events["start"] <= b)]
            names = hit.apply(_det_tag, axis=1).astype(str) if len(hit) else pd.Series(dtype=str)
            key = tag.split(".")[0] if "." in tag else tag
            same = hit[names.str.contains(key, regex=False)] if len(hit) else hit
            # prefer detections on this tag or element; otherwise those that start inside the window
            hit = same if len(same) else hit[hit["start"] >= a]
            ymin = ax.get_ylim()[0]
            for _, e in hit.iterrows():
                ax.plot([max(e["start"], a), min(e["end"], b)], [ymin, ymin], color=C1, lw=5, solid_capstyle="butt",
                        clip_on=False)
        ax.set_title(f"{t['id']}: {tag}", fontsize=10.5)
        ax.set_xlim(a, b)
        _fmt(ax, b - a)
    fig.legend([plt.Rectangle((0, 0), 1, 1, color=INK, alpha=0.07), plt.Line2D([], [], color=C1, lw=5)],
               ["injected event window", "detections (bar on the axis)"], ncol=2, loc="lower left", fontsize=8.5,
               bbox_to_anchor=(0.0, -0.02))
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    save(fig, "signals", sub)


def write_output(g: dict, sub: str):
    (OUT / sub).mkdir(parents=True, exist_ok=True)
    (OUT / sub / "output.txt").write_text(g["_stdout"].strip() + "\n")


def generic(script: str, sub: str, ids=None):
    g = run_example(script)
    write_output(g, sub)
    c = g["_captured"]
    if c:
        scn, events = c["scn"], c["events"]
        if c["only"]:
            import dataclasses

            scn = dataclasses.replace(scn, truth=scn.truth[scn.truth["id"].isin(c["only"])].reset_index(drop=True))
        timeline(scn, events, c["after"], sub)
        signals(scn, events, sub, ids=ids)
    return g


# ---------------------------------------------------------------------------------------------- custom charts
def ex01(g, sub):
    d, ev = g["d"], g["ev"]
    tag = "s2_discharge_t" if "s2_discharge_t" in d else d.columns[0]
    s = d[tag].resample("10min").mean()
    fig, ax = plt.subplots(figsize=(10.5, 3.2))
    ax.plot(s.index, s, color=C1)
    for _, e in ev.iterrows():
        ax.axvspan(e["start"], e["end"], color=C2, alpha=0.18, lw=0)
    ax.axvline(g["t_end"], color=MUTED, lw=1, ls=":")
    ax.set_title(f"{tag}: the stateful monitor's alert (pink), after training (dotted line)")
    _fmt(ax, s.index[-1] - s.index[0])
    save(fig, "chart", sub)


def ex11(g, sub):
    q, trend = g["q"], g["trend"]
    fig, ax = plt.subplots(figsize=(10.5, 3.6))
    ax.semilogy(q.index, q.where(q > 0), color=C1, lw=1, label="daily rate")
    ax.semilogy(trend.index, np.exp(trend) if trend.max() < 50 else trend, color=INK, lw=2, label="rolling decline trend")
    for t in g["scn"].truth.itertuples():
        ax.axvspan(t.start, t.end, color=INK, alpha=0.07, lw=0)
    ax.set_title("Rate on a log scale with the decline the monitor expects")
    ax.legend(ncol=2, loc="upper right", fontsize=9)
    _fmt(ax, q.index[-1] - q.index[0])
    save(fig, "chart", sub)


def ex19(g, sub):
    pass  # the output table says it all


def ex23(g, sub):
    log, fl = g["log"], g["fl"]
    rate = log.set_index("timestamp").resample("10min").size()
    fig, ax = plt.subplots(figsize=(10.5, 3.4))
    ax.plot(rate.index, rate, color=C1, lw=1)
    ax.axhline(10, color=MUTED, lw=1, ls=(0, (4, 2)))
    ax.text(rate.index[0], 10.5, " ISA-18.2 flood: more than 10 alarms in 10 minutes", color=MUTED, fontsize=8.5)
    for _, f in fl.iterrows():
        ax.axvspan(f["start"], f["end"] + pd.Timedelta("2h"), color=C2, alpha=0.25, lw=0)
    ax.set_title("Alarms per 10 minutes over the month, floods in pink")
    ax.set_ylabel("alarms / 10 min")
    _fmt(ax, rate.index[-1] - rate.index[0])
    save(fig, "chart", sub)
    t = g["top_alarm"].copy()
    fig, ax = plt.subplots(figsize=(10.5, 0.42 * len(t) + 1.2))
    y = range(len(t))
    ax.barh(list(y), t["score"], color=C1, height=0.55)
    for i, (_, r) in zip(y, t.iterrows()):
        ax.text(r["score"], i, f"  {r['candidate']}", va="center", fontsize=8.5, color=INK)
    ax.set_yticks(list(y), [f"{s:%b %d %H:%M}" for s in t["start"]], fontsize=8.5)
    ax.invert_yaxis()
    ax.set_xlim(0, t["score"].max() * 1.6)
    ax.grid(axis="y", visible=False)
    ax.set_title("Top root candidate for each flood (score)")
    save(fig, "roots", sub)


def ex24(g, sub):
    pred, lab, u = g["pred"], g["lab"], g["u"]
    fig, ax = plt.subplots(figsize=(10.5, 3.6))
    ax.plot(pred.index, pred["prediction"], color=C1, lw=1.4, label="soft sensor (continuous)")
    ext = pred["prediction"].where(pred["extrapolating"].astype(bool))
    ax.plot(ext.index, ext, color=WARN, lw=2.2, label="outside training range")
    ax.scatter(lab.index, lab, s=22, color=INK, zorder=3, label="lab sample")
    rej = u[~u["accepted"]]
    ax.scatter(rej["time"], rej["sample"], s=60, facecolor="none", edgecolor=NO, lw=1.6, zorder=4,
               label="lab result rejected or flagged")
    ax.set_title("Bottoms RVP: soft sensor between lab samples")
    ax.set_ylabel("psi")
    ax.legend(ncol=4, loc="upper left", bbox_to_anchor=(0, -0.1), fontsize=8.5)
    _fmt(ax, pred.index[-1] - pred.index[0])
    save(fig, "chart", sub)


def ex28(g, sub):
    tr = g["trend"]
    fig, ax = plt.subplots(figsize=(10.5, 4))
    for lo, hi, c in [(80, 101, OK), (60, 80, WARN), (40, 60, C4), (0, 40, NO)]:
        ax.axhspan(lo, hi, color=c, alpha=0.06, lw=0)
    for y, lab in [(90, "good"), (70, "watch"), (50, "poor"), (20, "critical")]:
        ax.text(tr.index[0], y, f" {lab}", color=MUTED, fontsize=8.5, va="center")
    for col, c in zip(["U1", "U2", "U3", "Filter", "Aftercooler"], CHART):
        ax.plot(tr.index, tr[col], color=c, lw=2, label=col, marker="o", ms=3)
    ax.plot(tr.index, tr["Station"], color=INK, lw=2.4, ls=(0, (4, 2)), label="Station (roll-up)")
    ax.set_ylim(0, 102)
    ax.set_ylabel("health score")
    ax.set_title("Daily health per entity, scored with data up to each day")
    ax.legend(ncol=6, loc="upper left", bbox_to_anchor=(0, -0.1), fontsize=8.5)
    _fmt(ax, tr.index[-1] - tr.index[0])
    save(fig, "trend", sub)


def ex29(g, sub):
    d, m = g["d"], g["m"]
    hp = d["HDR.p"].resample("10min").min()
    flow = d["HDR.flow"].resample("1h").mean()
    floor, margin = g["floor"], g["margin"]
    fig, axs = plt.subplots(3, 1, figsize=(10.5, 7.6), sharex=True)
    ax = axs[0]
    ax.plot(hp.index, hp, color=C1, lw=1.1, label="header pressure, 10-min minimum")
    ax.axhline(m["low_alarm"], color=WARN, lw=1.2, ls="--")
    ax.axhline(m["low_low"], color=NO, lw=1.2, ls="--")
    ax.text(hp.index[0], m["low_alarm"] + 1, " low-air alarm 90", color=WARN, fontsize=8.5)
    ax.text(hp.index[0], m["low_low"] + 1, " low-air shutdown 80", color=NO, fontsize=8.5)
    ax.set_ylim(75, 125)
    ax.set_title("Header pressure holds until the last day, then a single trip takes it through both limits")
    ax.set_ylabel("psig")
    ax = axs[1]
    ax.plot(flow.index, flow, color=MUTED, lw=1, label="metered demand, hourly")
    fl = floor.loc[:"2026-03-15 07:00"]  # stop before the trip and low-air shutdown
    ax.plot(fl.index, fl, color=C2, lw=2.2, label="demand floor (leaks + continuous users)")
    a, b = m["shutdown"]
    ax.axvspan(a, b, color=CHIP, lw=0)
    ax.text(a, 60, " plant shutdown", color=MUTED, fontsize=8.5)
    ax.set_ylabel("scfm")
    ax.set_title("The floor climbs about 75 scfm in a week while production doesn't change")
    ax.legend(loc="upper left", fontsize=8.5)
    ax = axs[2]
    ax.fill_between(margin.index, 0, margin, where=margin >= 0, color=C3, alpha=0.25, lw=0)
    ax.fill_between(margin.index, 0, margin, where=margin < 0, color=NO, alpha=0.2, lw=0)
    ax.plot(margin.index, margin, color=INK, lw=1)
    ax.axhline(0, color=INK, lw=0.8)
    ax.set_ylabel("scfm")
    ax.set_title("N+1 margin: capacity left at peak demand if the largest unit trips (below zero = no spare)")
    _fmt(ax, hp.index[-1] - hp.index[0])
    fig.tight_layout()
    save(fig, "air-system", sub)
    # dryer zoom
    z = d.loc["2026-03-10 10:00":"2026-03-11 10:00"]
    fig, axs = plt.subplots(2, 1, figsize=(10.5, 4.6), sharex=True, gridspec_kw={"height_ratios": [1, 2]})
    axs[0].step(z.index, z["DRY.tower"], color=C1, lw=0.8, where="post")
    axs[0].set_yticks([0, 1], ["A", "B"])
    axs[0].set_title("Dryer tower on line: switching stops at 12:00")
    axs[1].plot(z.index, z["DRY.dew_point"], color=C2, lw=1.4)
    axs[1].axhline(m["dew_limit"], color=WARN, ls="--", lw=1.2)
    axs[1].text(z.index[0], m["dew_limit"] + 2, " dew point spec -40 F", color=WARN, fontsize=8.5)
    axs[1].set_ylabel("pressure dew point, F")
    axs[1].set_title("The dew point leaves spec 1.4 h later and climbs to +28 F")
    _fmt(axs[1], z.index[-1] - z.index[0])
    fig.tight_layout()
    save(fig, "dryer", sub)


def ex30(g, sub):
    d, m = g["d"], g["m"]
    c = d.resample("30min").mean()
    ratio = (c["C.discharge_p"] + 14.7) / (c["C.suction_p"] + 14.7)
    a, b = m["surge"]["surge_flow_at_ratio1"], m["surge"]["surge_slope"]
    fig, ax = plt.subplots(figsize=(10.5, 5))
    day = (c.index - c.index[0]) / pd.Timedelta("1D")
    sc = ax.scatter(c["C.flow"], ratio, c=day, cmap=matplotlib.colors.LinearSegmentedColormap.from_list(
        "syn", ["#01c7fc", "#ffbc1c", "#e63b7a"]), s=10, lw=0)
    r = np.linspace(1.9, 3.1, 50)
    ax.plot(a + b * (r - 1), r, color=NO, lw=2)
    ax.plot(1.1 * (a + b * (r - 1)), r, color=WARN, lw=1.4, ls="--")
    ax.text(a + b * (3.0 - 1) - 1, 3.02, "surge line", color=NO, ha="right", fontsize=9)
    ax.text(1.1 * (a + b * (2.75 - 1)) + 0.4, 2.73, "control line\n(10 % margin)", color=WARN, fontsize=9, va="top")
    ax.set_xlabel("flow through the machine, MMscfd")
    ax.set_ylabel("pressure ratio")
    ax.set_title("C-301 on its compressor map: as suction pressure falls, it runs back to the control line")
    cb = fig.colorbar(sc, ax=ax, pad=0.01)
    cb.set_label("day", color=MUTED)
    cb.outline.set_visible(False)
    save(fig, "surge-map", sub)
    fig, axs = plt.subplots(1, 2, figsize=(10.5, 3.8))
    rl = d["R.rod_load"].resample("1h").median()
    axs[0].plot(rl.index, rl, color=C1)
    axs[0].axhline(100, color=NO, ls="--", lw=1.2)
    axs[0].axhline(90, color=WARN, ls="--", lw=1)
    axs[0].set_title("R-101 rod load, % of rating")
    _fmt(axs[0], rl.index[-1] - rl.index[0])
    sp = d["S.separator_dp"].resample("1h").median()
    axs[1].plot(sp.index, sp, color=C2)
    axs[1].axhline(15, color=NO, ls="--", lw=1.2)
    axs[1].set_title("S-201 oil separator dP, psi")
    _fmt(axs[1], sp.index[-1] - sp.index[0])
    for ax in axs:
        ax.tick_params(axis="x", labelrotation=30)
    fig.tight_layout()
    save(fig, "limits", sub)


def ex31(g, sub):
    al, env, m = g["al"], g["env"], g["m"]
    tags = [("R.temp", "reactor temperature, F"), ("J.valve", "jacket valve, %")]
    phases = sorted(set(al.index.get_level_values("phase")))
    fig, axs = plt.subplots(len(tags), 1, figsize=(10.5, 6.4), sharex=True)
    for ax, (tag, lab) in zip(axs, tags):
        e = env["B"][tag]
        off = 0
        ticks = []
        for ph in phases:
            n = len(e.loc[ph])
            x = np.arange(n) + off
            ax.fill_between(x, e.loc[ph, "lo"], e.loc[ph, "hi"], color=C1, alpha=0.12, lw=0)
            ax.plot(x, e.loc[ph, "mean"], color=C1, lw=1.6, label="grade B golden batch" if ph == 1 else None)
            for bid, col, name in [("B0041", C2, "B0041 overshoot"), ("B0060", C4, "B0060 fouled jacket")]:
                y = al.loc[(bid, ph), tag].to_numpy()
                ax.plot(x, y, color=col, lw=1.2, label=name if ph == 1 else None)
            ticks.append((off + n / 2, m["phases"][ph]))
            off += n
            ax.axvline(off - 0.5, color=LINE, lw=1)
        ax.set_ylabel(lab)
        ax.set_xticks([t for t, _ in ticks], [n for _, n in ticks])
        ax.grid(axis="x", visible=False)
    axs[0].set_title("On the recipe clock B0060 matches the golden batch; its fouling shows in phase length instead")
    axs[0].legend(loc="upper right", fontsize=8.5, ncol=3)
    fig.tight_layout()
    save(fig, "envelope", sub)
    dur = g["dur"]
    x = np.arange(len(dur))
    fig, ax = plt.subplots(figsize=(10.5, 3.8))
    ax.bar(x, dur["heat"], color=[C2 if i >= 31 else C1 for i in x], width=0.75)
    ax.axvline(m["grade_b_from"] - 1.5, color=MUTED, lw=1, ls="--")
    ax.text(m["grade_b_from"] - 1.3, dur["heat"].max() * 0.95, "grade B", color=MUTED, fontsize=9)
    ax.set_xticks(x[::5], dur.index[::5])
    ax.set_ylabel("heat-up, h")
    ax.set_title("Heat-up time per batch: jacket fouling from B0032 adds a little every batch")
    ax.grid(axis="x", visible=False)
    save(fig, "drift", sub)


def network_map(sub: str, leak_true: float = 5.0, leak_est: float | None = 4.6):
    """Schematic map of the gathering network (positions are illustrative; trunk length is to scale)."""
    fig, ax = plt.subplots(figsize=(10.5, 5))
    ax.set_aspect("equal")
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    M1, M2, J, P = np.array([0, 3.0]), np.array([4.5, -3.2]), np.array([8, 0.6]), np.array([11.5, 0.6])
    rng = np.random.default_rng(3)
    for name, M, wells, ang0 in [("M1", M1, ["G01", "G02", "G03", "G04", "G05"], 100),
                                 ("M2", M2, ["G06", "G07", "G08", "G09", "G10"], 190)]:
        for i, w in enumerate(wells):
            a = np.deg2rad(ang0 + i * 38)
            p = M + 2.1 * np.array([np.cos(a), np.sin(a)]) + rng.normal(0, 0.15, 2)
            ax.plot(*zip(p, M), color=MUTED, lw=1)
            ax.scatter(*p, s=46, color=C2, zorder=3, edgecolor="white", lw=1.2)
            ax.text(p[0], p[1] + 0.32, w, ha="center", fontsize=8, color=INK)
        ax.scatter(*M, s=150, marker="s", color=C1, zorder=4, edgecolor="white", lw=1.5)
        ax.text(M[0] + 0.35, M[1] + (0.35 if name == "M1" else -0.25), f"manifold {name}", ha="left",
                va="bottom" if name == "M1" else "top", fontsize=9, color=INK, fontweight="bold")
    ax.plot(*zip(M1, J), color=C1, lw=4, solid_capstyle="round")
    ax.plot(*zip(M2, J), color=C1, lw=3, solid_capstyle="round")
    ax.plot(*zip(J, P), color=C1, lw=5, solid_capstyle="round")
    ax.scatter(*J, s=110, color=C1, zorder=4, edgecolor="white", lw=1.5)
    ax.text(J[0], J[1] + 0.45, "junction J", ha="center", fontsize=9, fontweight="bold")
    ax.scatter(*P, s=260, marker="h", color=INK, zorder=4)
    ax.text(P[0], P[1] - 0.75, "gas plant", ha="center", fontsize=9, fontweight="bold")
    if leak_true is not None:
        L = M1 + (J - M1) * leak_true / 8.0
        ax.scatter(*L, s=200, marker="X", color=NO, zorder=5, edgecolor="white", lw=1.2)
        ax.annotate(f"leak, true {leak_true:.1f} mi", L, xytext=(L[0] - 1.2, L[1] - 1.3), fontsize=8.5,
                    color=NO, arrowprops={"arrowstyle": "-", "color": NO, "lw": 0.8})
        if leak_est is not None:
            E = M1 + (J - M1) * leak_est / 8.0
            ax.scatter(*E, s=70, marker="o", facecolor="none", edgecolor=C4, lw=2, zorder=6)
            ax.annotate(f"located at {leak_est:.1f} mi", E, xytext=(E[0] - 1.0, E[1] + 1.3), fontsize=8.5, color=C4,
                        arrowprops={"arrowstyle": "-", "color": C4, "lw": 0.8})
    mid = (M1 + J) / 2
    ax.text(mid[0] + 1.6, mid[1] - 0.05, "trunk M1 → J, 8 mi", fontsize=8.5, color=MUTED, rotation=-17)
    ax.legend([plt.Line2D([], [], marker="o", ls="", color=C2), plt.Line2D([], [], marker="s", ls="", color=C1),
               plt.Line2D([], [], color=C1, lw=3)], ["well (rate, tubing and flowline P/T, choke)",
                                                     "manifold (pressure)", "trunk line"],
              ncol=3, loc="upper left", bbox_to_anchor=(0, 0.02), fontsize=8.5)
    ax.set_title("Gathering network (schematic; only the M1 trunk is to scale)")
    save(fig, "map", sub)


def field_map(sub: str):
    """Schematic layout of the gas-lift field: 24 wells on pads around the compression station."""
    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    ax.set_aspect("equal")
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    glc = np.array([0.0, 0.0])
    special = {"GL-02": ("choke freeze", C4), "GL-07": ("valve stuck open", NO), "GL-13": ("heading", C5),
               "GL-19": ("frozen transmitter", "#9c9690")}
    pads = [np.array(p) for p in [(-6, 2.5), (-3, -3.5), (3.5, 3.2), (6.5, -2.2)]]
    for k, pad in enumerate(pads):
        ax.plot(*zip(glc, pad), color=C1, lw=2.5)
        for i in range(6):
            n = k * 6 + i + 1
            w = f"GL-{n:02d}"
            p = pad + np.array([(i % 3 - 1) * 1.1, (i // 3 - 0.5) * 1.2])
            ax.plot(*zip(pad, p), color=MUTED, lw=0.8)
            lab, c = special.get(w, ("", C2))
            ax.scatter(*p, s=60 if lab else 40, color=c, zorder=3, edgecolor="white", lw=1.2)
            ax.text(p[0], p[1] + 0.32, w, ha="center", fontsize=7.5)
            if lab:
                ax.text(p[0], p[1] - 0.55, lab, ha="center", fontsize=7.5, color=c, fontweight="bold")
    ax.scatter(*glc, s=320, marker="h", color=INK, zorder=4)
    ax.text(0, -0.85, "lift-gas compression\n(units A, B, C)", ha="center", fontsize=8.5, fontweight="bold")
    ax.text(0.2, 0.55, "unit B trips Feb 10", fontsize=8, color=NO)
    ax.set_title("Gas-lift field (schematic): lift-gas header to four pads of six wells")
    save(fig, "map", sub)


def facilities_map(sub: str):
    fig, ax = plt.subplots(figsize=(10.5, 4))
    ax.set_aspect("equal")
    ax.grid(False)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    hdr = np.array([9.0, 0])
    cpfs = {"CPF-A": (np.array([0, 2.2]), "relief valve passing"), "CPF-B": (np.array([0, 0]), "APC, unmetered loss"),
            "CPF-C": (np.array([0, -2.2]), "water-injection pump trip")}
    for (name, (p, note)), c in zip(cpfs.items(), CHART):
        ax.plot([p[0], 5, hdr[0]], [p[1], p[1] * 0.4, 0], color=c, lw=3)
        ax.scatter(*p, s=280, marker="s", color=c, zorder=3, edgecolor="white", lw=1.5)
        ax.text(p[0] - 0.6, p[1], f"{name}\n{note}", ha="right", va="center", fontsize=8.5)
        ax.text(p[0] + 0.4, p[1] + 0.35, "inlet · fuel · flare · export", fontsize=7.5, color=MUTED)
    ax.scatter(*hdr, s=300, marker="h", color=INK, zorder=4)
    ax.plot([hdr[0], 12], [0, 0], color=INK, lw=4)
    ax.text(hdr[0], -0.8, "sales header", ha="center", fontsize=9, fontweight="bold")
    ax.text(12, 0.35, "offtake (restricted Jul 11)", ha="right", fontsize=8, color=NO)
    ax.set_xlim(-6, 12.5)
    ax.set_title("Three facilities into one sales header (schematic)")
    save(fig, "map", sub)


# ---------------------------------------------------------------------------------------------- driver
EXAMPLES = {
    "01_quickstart.py": ("01-quickstart", ex01, None),
    "10_three_stage_compressor.py": ("10-three-stage-compressor", None, None),
    "11_well_decline.py": ("11-well-decline", ex11, None),
    "13_pump_train.py": ("13-pump-train", None, None),
    "14_esp_wells.py": ("14-esp-wells", None, None),
    "15_allocation.py": ("15-allocation", None, None),
    "16_column_unit.py": ("16-column-unit", None, None),
    "18_pipeline_linepack.py": ("18-pipeline-linepack", None, None),
    "19_metadata_qc.py": ("19-metadata-qc", ex19, None),
    "20_equipment_health.py": ("20-equipment-health", None, None),
    "21_flow_assurance.py": ("21-flow-assurance", None, None),
    "22_leak_detection.py": ("22-leak-detection", None, None),
    "23_alarm_floods.py": ("23-alarm-floods", ex23, None),
    "24_soft_sensor.py": ("24-soft-sensor", ex24, None),
    "25_energy.py": ("25-energy", None, None),
    "26_emissions.py": ("26-emissions", None, None),
    "28_health_scores.py": ("28-health-scores", ex28, None),
    "29_instrument_air.py": ("29-instrument-air", ex29, None),
    "30_compressor_types.py": ("30-compressor-types", ex30, None),
    "31_batch_process.py": ("31-batch-process", ex31, None),
}


def main(argv: list[str]):
    only = set(argv)
    for script, (sub, extra, ids) in EXAMPLES.items():
        if only and not any(o in script for o in only):
            continue
        print(f"-> {script}", flush=True)
        g = generic(script, sub, ids)
        if extra:
            extra(g, sub)
    if not only or "maps" in only:
        network_map("22-leak-detection")
        network_map("21-flow-assurance", leak_true=None)
        network_map("27-deferment", leak_true=None)
        field_map("12-gas-lift-field")
        facilities_map("17-multi-facility")


if __name__ == "__main__":
    main(sys.argv[1:])
