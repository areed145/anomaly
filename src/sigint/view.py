"""``sigint view``: look at tags in the terminal, with what a detector flagged drawn on top.

:func:`render` turns a wide frame (one column per tag) and an optional :class:`~sigint.base.DetectionResult` into a
rich renderable: an overview table of sparklines, one braille chart per tag (or all tags overlaid), the anomaly score
under each chart with its threshold, day × time-of-day heatmaps, histograms and the events table. The command line
wraps it; notebooks and scripts can call it directly::

    from sigint.view import render, select_tags
    from sigint.console import console
    console.print(render(df, detect(df, "robust_z")))

It only reads data and draws Sigint's own findings over it; nothing is written back.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from rich.console import Group
from rich.rule import Rule
from rich.text import Text

from . import termplot as tp

GUTTER = 8  # y-axis label width shared by stacked charts
MODES = ("charts", "overview", "overlay", "heatmap", "hist")


@dataclass
class ViewOptions:
    mode: str = "charts"
    width: int = 100
    height: int = 10
    scores: bool = False
    normalize: bool = False
    events: bool = True
    max_charts: int = 8
    max_events: int = 15
    bins: int = 12


def select_tags(columns, patterns: list[str] | None) -> list[str]:
    """Columns matching any pattern (exact name, or a glob like ``*_temp``), in the order given; all when none."""
    cols = [str(c) for c in columns]
    if not patterns:
        return cols
    out: list[str] = []
    for p in (x.strip() for pat in patterns for x in pat.split(",")):
        if not p:
            continue
        hits = [p] if p in cols else fnmatch.filter(cols, p)
        if not hits:
            raise KeyError(f"no tag matches {p!r}")
        out.extend(h for h in hits if h not in out)
    return out


def window(df: pd.DataFrame, start: Any = None, end: Any = None, last: str | None = None) -> pd.DataFrame:
    """Rows between ``start`` and ``end`` (timestamps), or the final ``last`` of the data (e.g. ``"6h"``)."""
    if df.empty:
        return df
    tz = getattr(df.index, "tz", None)

    def ts(v):
        t = pd.Timestamp(v)
        if tz is not None and t.tzinfo is None:
            t = t.tz_localize(tz)
        return t

    if last:
        df = df[df.index >= df.index.max() - pd.Timedelta(last)]
    if start is not None:
        df = df[df.index >= ts(start)]
    if end is not None:
        df = df[df.index <= ts(end)]
    return df


def detect(df: pd.DataFrame, detector: str | None = "robust_z", config: dict | None = None,
           train_fraction: float | None = None):
    """Run a detector (or pipeline config) over ``df`` the way ``sigint detect`` does."""
    from .pipeline import Pipeline

    pipe = Pipeline.from_config(config or {"detector": detector or "robust_z"})
    if train_fraction:
        pipe.fit(df.iloc[: max(1, int(len(df) * train_fraction))])
    elif pipe.detector.requires_fit:
        pipe.fit(df)
    return pipe.detect(df)


def _per_tag(obj, tag: str, index: pd.Index | None = None) -> pd.Series | None:
    """The column of a per-tag frame for ``tag``, or the shared series for a multivariate result."""
    if obj is None:
        return None
    if isinstance(obj, pd.DataFrame):
        if tag in obj.columns:
            return obj[tag]
        hit = [c for c in obj.columns if str(c).startswith(f"{tag}_") or str(c).endswith(f"_{tag}")]
        if len(hit) == 1:
            return obj[hit[0]]
        return obj.max(axis=1) if not pd.api.types.is_bool_dtype(obj.dtypes.iloc[0]) else obj.any(axis=1)
    return obj


def _events(res) -> pd.DataFrame:
    if res is None:
        return pd.DataFrame()
    ev = res.details.get("events")
    return ev if isinstance(ev, pd.DataFrame) else res.events()


def _tag_events(res, tags: list[str]) -> dict[str, int]:
    from .utils import to_events

    out = {}
    for t in tags:
        f = _per_tag(res.flags, t, None)
        out[t] = len(to_events(f.fillna(False).astype(bool))) if f is not None else 0
    return out


def _tag_bands(res, tag: str, ev: pd.DataFrame) -> list[tuple[Any, Any]]:
    """Event windows for one tag: from its own flags when the detector scores tags separately."""
    if isinstance(res.flags, pd.DataFrame) and tag in res.flags.columns:
        from .utils import to_events

        return _bands(to_events(res.flags[tag].fillna(False).astype(bool)))
    return _bands(ev)


def _bands(ev: pd.DataFrame) -> list[tuple[Any, Any]]:
    if ev is None or ev.empty or "start" not in ev:
        return []
    return list(zip(ev["start"], ev["end"]))


def render(df: pd.DataFrame, res=None, opts: ViewOptions | None = None, title: str | None = None) -> Group:
    """Everything ``sigint view`` draws, for the tags in ``df`` and the detection result ``res`` (may be None)."""
    o = opts or ViewOptions()
    tags = [str(c) for c in df.columns]
    df = df.copy()
    df.columns = tags
    parts: list[Any] = []
    ev = _events(res)
    head = Text.assemble((title or "view", "sig.title"))
    if len(df):
        head.append(f"  ·  {len(tags)} tag{'s' if len(tags) != 1 else ''}  ·  {len(df):,} rows  ·  ", "sig.dim")
        head.append(f"{_when(df.index.min())} → {_when(df.index.max())}", "sig.key")
    if res is not None:
        n_ev = len(ev)
        head.append("  ·  ", "sig.dim")
        head.append(f"{n_ev} event{'s' if n_ev != 1 else ''}", "sig.alert" if n_ev else "sig.ok")
        if res.threshold is not None:
            head.append(f"  ·  threshold {tp.fmt_num(float(res.threshold))}", "sig.dim")
    parts.append(head)
    if df.empty:
        parts.append(Text("no rows in range", "sig.warn"))
        return Group(*parts)

    mode = o.mode
    if mode == "charts" and len(tags) > o.max_charts:
        mode = "overview"
        note = (f"{len(tags)} tags: showing the overview. Pick tags with -t (names or globs like 'stage1_*'), "
                f"or raise --max-charts.")
        parts.append(Text.assemble(("  ➜ ", "sig.accent"), (note, "sig.dim")))
    flags_all = res.flags if res is not None else None
    bands = _bands(ev)
    x_range = (df.index.min(), df.index.max())

    if mode == "overview":
        parts.append(tp.overview_table(df, flags_all, _tag_events(res, tags) if res is not None else None,
                                       width=max(16, min(60, o.width - 70))))
    elif mode == "overlay":
        data = df
        if o.normalize:
            data = (df - df.mean()) / df.std().replace(0, 1)
        traces = [tp.Trace(data[t], t, flags=_per_tag(flags_all, t, df.index)) for t in tags]
        chart = tp.line_chart(traces, tp.Chart(width=o.width, height=max(o.height, 12), bands=bands,
                                               x_axis=not o.scores, gutter=GUTTER,
                                               title=Text("all tags" + ("  (z-scored)" if o.normalize else ""),
                                                          "sig.title")))
        parts.append(chart)
        if o.scores and res is not None:
            parts.append(_score_chart(res.max_score, res, o, x_range, "max score", bands))
    else:
        for i, t in enumerate(tags):
            s = df[t]
            f = _per_tag(flags_all, t, df.index)
            if i:
                parts.append(Text(""))
            parts.append(tp.stats_line(s, t, f))
            if mode == "heatmap":
                parts.append(tp.heatmap(s, f, width=o.width))
            elif mode == "hist":
                parts.append(tp.histogram(s, f, bins=o.bins, width=o.width))
            else:
                tb = _tag_bands(res, t, ev) if res is not None else []
                parts.append(tp.line_chart(tp.Trace(s, t, color=tp.SERIES_COLORS[0], flags=f),
                                           tp.Chart(width=o.width, height=o.height, bands=tb, x_range=x_range,
                                                    gutter=GUTTER,
                                                    x_axis=not (o.scores and res is not None),
                                                    legend=not (o.scores and res is not None))))
                if o.scores and res is not None:
                    parts.append(_score_chart(_per_tag(res.scores, t, df.index), res, o, x_range, "score", tb))
    if o.events and res is not None and len(ev):
        from .console import detect_view

        parts.append(Rule(style="sig.dim"))
        shown = ev
        if o.max_events and len(ev) > o.max_events and "peak_score" in ev:
            shown = ev.loc[ev["peak_score"].astype(float).nlargest(o.max_events).index].sort_values("start")
        parts.append(detect_view(res, shown, res.threshold))
        if len(shown) < len(ev):
            parts.append(Text(f"  the {len(shown)} strongest of {len(ev)} events; --max-events shows more, "
                              "`sigint detect --out` writes every score", "sig.dim"))
    return Group(*parts)


def _score_chart(score: pd.Series | None, res, o: ViewOptions, x_range, label: str, bands):
    if score is None:
        return Text("")
    thr = res.threshold
    thr_v = float(thr) if isinstance(thr, (int, float, np.floating)) and np.isfinite(thr) else None
    flags = score >= thr_v if thr_v is not None else None
    # keep the threshold readable: huge peaks are clipped at the top instead of flattening everything else
    sv = pd.to_numeric(score, errors="coerce").dropna()
    y_range = None
    if len(sv):
        lo = float(min(sv.min(), 0.0))
        top = float(sv.max())
        cap = max((thr_v or 0) * 4, float(sv.quantile(0.9)) * 1.5)
        if top > cap > lo:
            y_range = (lo, cap)
    return tp.line_chart(tp.Trace(score, label, color="#93c5fd", flags=flags),
                         tp.Chart(width=o.width, height=max(3, o.height // 2), x_range=x_range, gutter=GUTTER,
                                  hlines=[(thr_v, "")] if thr_v is not None else [], bands=bands, y_range=y_range,
                                  title=Text(f"  {label}" + ("  (peaks clipped)" if y_range else ""), "sig.dim")))


def _when(v: Any) -> str:
    return str(v).replace("T", " ")[:16]
