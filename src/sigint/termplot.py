"""Terminal charts for the ``sigint`` command: time series, anomaly scores, overviews, heatmaps and histograms.

Everything is drawn with :mod:`rich` text, so it needs no plotting library and works over SSH:

* :func:`line_chart`: braille line chart (2×4 dots per character) of one or more series, with flagged points in red,
  event bands shaded, horizontal reference lines (thresholds) and time-aware axes.
* :func:`sparkline`: one-line trend with flagged buckets in red, for the overview table.
* :func:`overview_table`: one row per tag (sparkline, range, last value, flagged share, events).
* :func:`heatmap`: day × time-of-day profile, the shape of a normal day and where it broke.
* :func:`histogram`: the value distribution with the flagged share of each bin.

Long series are bucketed to the chart's pixel columns with a min/max envelope, so a one-sample spike in a year of
1-minute data still shows. The bucketing is vectorised with numpy and costs one pass over the data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from rich.console import Group
from rich.table import Table
from rich.text import Text

# Colours follow sigint.console: phosphor greens with the red contact for anomalies.
SERIES_COLORS = ["#4ade80", "#36e8ff", "#fbbf24", "#a78bfa", "#93c5fd", "#e5e7eb", "#2dd4bf", "#d9f99d"]
ANOMALY = "#f87171"
THRESHOLD = "#fbbf24"
AXIS = "#6b7280"
BAND_BG = "#2b1719"
SPARK = "▁▂▃▄▅▆▇█"

_BRAILLE_BITS = np.array([[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]], dtype=np.uint8)


# ---------------------------------------------------------------------------- data helpers
def _as_float_index(idx: pd.Index) -> tuple[np.ndarray, bool]:
    """Index as float positions (ns since epoch for time) and whether it is a time index."""
    if isinstance(idx, pd.DatetimeIndex):
        i8 = idx.tz_convert("UTC").tz_localize(None) if idx.tz is not None else idx
        return i8.as_unit("ns").asi8.astype(np.float64), True
    try:
        return np.asarray(idx, dtype=np.float64), False
    except (TypeError, ValueError):
        return np.arange(len(idx), dtype=np.float64), False


@dataclass
class Buckets:
    """A series reduced to ``n`` equal-width columns of the x range: min, max, first, last and any flag."""

    lo: np.ndarray
    hi: np.ndarray
    first: np.ndarray
    last: np.ndarray
    flag: np.ndarray
    mean: np.ndarray


def bucket(x: np.ndarray, y: np.ndarray, x0: float, x1: float, n: int, flags: np.ndarray | None = None,
           max_gap: float | None = None) -> Buckets:
    """Reduce sorted samples ``(x, y)`` to ``n`` columns over ``[x0, x1]``.

    Empty columns are filled by linear interpolation unless the samples either side are more than ``max_gap``
    apart (then they stay NaN and the line breaks, so data gaps show as gaps).
    """
    ok = np.isfinite(y) & (x >= x0) & (x <= x1)
    fl = flags[ok] if flags is not None else None
    x, y = x[ok], y[ok]
    nan = np.full(n, np.nan)
    if len(x) == 0:
        return Buckets(nan, nan.copy(), nan.copy(), nan.copy(), np.zeros(n, bool), nan.copy())
    span = (x1 - x0) or 1.0
    col = np.minimum(((x - x0) / span * n).astype(np.int64), n - 1)
    starts = np.searchsorted(col, np.arange(n), side="left")
    ends = np.searchsorted(col, np.arange(n), side="right")
    filled = ends > starts
    s = starts[filled]
    lo, hi, first, last, mean = nan.copy(), nan.copy(), nan.copy(), nan.copy(), nan.copy()
    lo[filled] = np.minimum.reduceat(y, s)
    hi[filled] = np.maximum.reduceat(y, s)
    first[filled] = y[s]
    last[filled] = y[ends[filled] - 1]
    mean[filled] = np.add.reduceat(y, s) / (ends[filled] - s)
    flag = np.zeros(n, bool)
    if fl is not None and fl.any():
        flag[filled] = np.logical_or.reduceat(fl, s)
    if not filled.all() and len(x) > 1:
        centers = x0 + (np.arange(n) + 0.5) / n * span
        empty = np.flatnonzero(~filled)
        val = np.interp(centers[empty], x, y)
        j = np.searchsorted(x, centers[empty])
        inside = (j > 0) & (j < len(x))
        if max_gap is not None:
            jj = np.clip(j, 1, len(x) - 1)
            inside &= (x[jj] - x[jj - 1]) <= max_gap
        empty, val = empty[inside], val[inside]
        for arr in (lo, hi, first, last, mean):
            arr[empty] = val
    return Buckets(lo, hi, first, last, flag, mean)


def _median_step(x: np.ndarray) -> float | None:
    if len(x) < 3:
        return None
    d = np.diff(x)
    d = d[d > 0]
    return float(np.median(d)) if len(d) else None


# ---------------------------------------------------------------------------- number and time formatting
def fmt_num(v: float) -> str:
    if v is None or not np.isfinite(v):
        return "–"
    a = abs(v)
    if a >= 1e5:
        return f"{v:.3g}" if a < 1e9 else f"{v:.2e}"
    if a >= 100:
        return f"{v:,.0f}"
    if a >= 1:
        return f"{v:.2f}".rstrip("0").rstrip(".") if a < 10 else f"{v:.1f}".rstrip("0").rstrip(".")
    if a == 0:
        return "0"
    return f"{v:.3g}"


def nice_ticks(lo: float, hi: float, n: int) -> np.ndarray:
    """About ``n`` round numbers between ``lo`` and ``hi``."""
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        return np.array([lo])
    raw = (hi - lo) / max(n, 1)
    mag = 10 ** np.floor(np.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = np.ceil(lo / step) * step
    return np.arange(start, hi + step * 1e-9, step)


_TIME_STEPS = [("1s", 1), ("5s", 5), ("15s", 15), ("30s", 30), ("1min", 60), ("5min", 300), ("15min", 900),
               ("30min", 1800), ("1h", 3600), ("2h", 7200), ("3h", 10800), ("6h", 21600), ("12h", 43200),
               ("1D", 86400), ("2D", 172800), ("7D", 604800), ("14D", 1209600), ("MS", 2629746),
               ("QS", 7889238), ("YS", 31556952)]


def time_ticks(t0: pd.Timestamp, t1: pd.Timestamp, width: int) -> tuple[list[pd.Timestamp], str]:
    """Round tick times for a ``width``-character axis, and the strftime format for their labels."""
    span = (t1 - t0).total_seconds()
    # label format first (it decides the spacing)
    if span <= 120:
        fmt = "%H:%M:%S"
    elif span <= 86400 * 1.5:
        fmt = "%H:%M"
    elif span <= 86400 * 20:
        fmt = "%m-%d %H:%M"
    elif span <= 86400 * 500:
        fmt = "%Y-%m-%d"
    else:
        fmt = "%Y-%m"
    spacing = len(t0.strftime(fmt)) + 4
    want = max(2, width // spacing)
    freq = next((f for f, s in _TIME_STEPS if span / s <= want), "YS")
    if fmt == "%m-%d %H:%M" and freq in ("1D", "2D", "7D", "14D"):
        fmt = "%m-%d"
    if freq in ("MS", "QS", "YS"):
        ticks = list(pd.date_range(t0.normalize(), t1, freq=freq))
    elif freq in ("7D", "14D"):
        ticks = list(pd.date_range((t0 - pd.Timedelta(days=t0.dayofweek)).normalize(), t1, freq=freq))
    else:
        ticks = list(pd.date_range(t0.ceil(freq), t1, freq=freq))
    return [t for t in ticks if t0 <= t <= t1], fmt


# ---------------------------------------------------------------------------- braille canvas
class Canvas:
    """A grid of braille cells, ``w`` × ``h`` characters (``2w`` × ``4h`` dots), each cell with one colour."""

    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.bits = np.zeros((h, w), np.uint8)
        self.layer = np.full((h, w), -1, np.int16)  # highest layer drawn into each cell
        self.styles: list[str] = []
        self.bg = np.zeros(w, bool)  # columns shaded as event bands

    def add_layer(self, style: str) -> int:
        self.styles.append(style)
        return len(self.styles) - 1

    def vspan(self, px: int, py0: int, py1: int, layer: int) -> None:
        """Dots in column ``px`` from row ``py0`` to ``py1`` (dot coordinates, row 0 at the top)."""
        if py0 > py1:
            py0, py1 = py1, py0
        py0, py1 = max(py0, 0), min(py1, self.h * 4 - 1)
        if py0 > py1 or not 0 <= px < self.w * 2:
            return
        cx, sx = divmod(px, 2)
        rows = np.arange(py0, py1 + 1)
        cy, sy = np.divmod(rows, 4)
        np.bitwise_or.at(self.bits, (cy, np.full_like(cy, cx)), _BRAILLE_BITS[sy, sx])
        cells = np.unique(cy)
        self.layer[cells, cx] = np.maximum(self.layer[cells, cx], layer)

    def hline(self, py: int, layer: int, dotted: bool = True) -> None:
        if not 0 <= py < self.h * 4:
            return
        cy, sy = divmod(py, 4)
        for px in range(0, self.w * 2, 3 if dotted else 1):
            cx, sx = divmod(px, 2)
            self.bits[cy, cx] |= _BRAILLE_BITS[sy, sx]
            self.layer[cy, cx] = max(self.layer[cy, cx], layer)

    def row_text(self, r: int) -> Text:
        out = Text()
        run, style = [], None
        for c in range(self.w):
            b = int(self.bits[r, c])
            ch = chr(0x2800 + b) if b else " "
            st = self.styles[self.layer[r, c]] if b and self.layer[r, c] >= 0 else ""
            if self.bg[c]:
                st = f"{st} on {BAND_BG}".strip()
            if st != style and run:
                out.append("".join(run), style or "")
                run = []
            style = st
            run.append(ch)
        if run:
            out.append("".join(run), style or "")
        return out


# ---------------------------------------------------------------------------- line chart
@dataclass
class Trace:
    """One line on a chart."""

    series: pd.Series
    name: str = ""
    color: str | None = None
    flags: pd.Series | None = None  # True where the point is anomalous (drawn in red)


@dataclass
class Chart:
    """Options for :func:`line_chart`."""

    width: int = 100
    height: int = 10
    title: str | Text | None = None
    bands: Sequence[tuple[Any, Any]] = ()  # (start, end) event windows, shaded
    hlines: Sequence[tuple[float, str]] = ()  # (value, label) reference lines, e.g. the threshold
    y_range: tuple[float, float] | None = None
    x_range: tuple[Any, Any] | None = None
    legend: bool = True
    x_axis: bool = True
    stats: bool = True
    gutter: int = 0  # minimum y-axis label width, so stacked charts line up
    extra: list[Any] = field(default_factory=list)


def _x_of(v: Any, is_time: bool) -> float:
    if is_time:
        ts = pd.Timestamp(v)
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        return float(ts.as_unit("ns").value)
    return float(v)


def line_chart(traces: Sequence[Trace] | Trace | pd.Series, opts: Chart | None = None, **kw) -> Group:
    """A braille line chart of one or more series sharing an x axis.

    Flagged points are red, ``bands`` (event windows) are shaded with a red strip under the plot, and ``hlines``
    draw dotted reference lines (amber) such as a detector threshold. Returns a rich renderable.
    """
    opts = opts or Chart(**kw)
    if isinstance(traces, pd.Series):
        traces = [Trace(traces, str(traces.name or ""))]
    elif isinstance(traces, Trace):
        traces = [traces]
    traces = [t for t in traces if t.series is not None and len(t.series)]
    if not traces:
        return Group(Text("no data in range", style=AXIS))

    xs, ys, is_time = [], [], True
    for t in traces:
        s = t.series.sort_index()
        x, it = _as_float_index(s.index)
        is_time &= it
        xs.append(x)
        ys.append(pd.to_numeric(s, errors="coerce").to_numpy(np.float64))
    if opts.x_range is not None:
        x0, x1 = (_x_of(v, is_time) for v in opts.x_range)
    else:
        x0 = min(float(np.nanmin(x)) for x in xs if len(x))
        x1 = max(float(np.nanmax(x)) for x in xs if len(x))
    if x1 <= x0:
        x1 = x0 + 1.0
    finite = [y[np.isfinite(y) & (x >= x0) & (x <= x1)] for x, y in zip(xs, ys)]
    vals = np.concatenate([f for f in finite if len(f)] or [np.array([0.0])])
    hl = [v for v, _ in opts.hlines if v is not None and np.isfinite(v)]
    if opts.y_range is not None:
        y0, y1 = opts.y_range
    else:
        y0, y1 = float(np.min(vals)), float(np.max(vals))
        if hl:
            y0, y1 = min(y0, *hl), max(y1, *hl)
        pad = (y1 - y0) * 0.04 or (abs(y0) * 0.05 or 1.0)
        y0, y1 = y0 - pad, y1 + pad

    ticks = nice_ticks(y0, y1, max(2, opts.height // 2 if opts.height > 6 else 2))
    labels = [fmt_num(v) for v in ticks]
    gutter = max([len(s) for s in labels] + [len(fmt_num(y0)), opts.gutter - 1, 1]) + 1
    right = max([len(lab_) + 1 for v, lab_ in opts.hlines if lab_] + [0])
    w = max(10, opts.width - gutter - 1 - right)
    h = max(2, opts.height)
    cv = Canvas(w, h)
    rows_px = h * 4 - 1

    def py(v):
        return np.rint((y1 - v) / (y1 - y0) * rows_px)

    for vv, _ in opts.hlines:
        if vv is not None and np.isfinite(vv):
            cv.hline(int(py(vv)), cv.add_layer(THRESHOLD))
    drawn = []
    for i, (t, x, y) in enumerate(zip(traces, xs, ys)):
        fl = None
        if t.flags is not None:
            fl = t.flags.reindex(t.series.sort_index().index).fillna(False).to_numpy(bool)
        b = bucket(x, y, x0, x1, w * 2, fl, max_gap=(_median_step(x) or 0) * 5 or None)
        layer = cv.add_layer(t.color or SERIES_COLORS[i % len(SERIES_COLORS)])
        lo, hi, last = py(b.lo), py(b.hi), py(b.last)
        prev = np.nan
        for px in range(w * 2):
            if not np.isfinite(lo[px]):
                prev = np.nan
                continue
            a, z = lo[px], hi[px]
            if np.isfinite(prev):  # join to the previous column's last value
                a, z = max(a, prev), min(z, prev)
            cv.vspan(px, int(a), int(z), layer)
            prev = last[px]
        drawn.append((b, lo, hi))
    if any(b.flag.any() for b, _, _ in drawn):
        bad = cv.add_layer(f"bold {ANOMALY}")
        for b, lo, hi in drawn:
            for px in np.flatnonzero(b.flag & np.isfinite(lo)):
                cv.vspan(int(px), int(lo[px]), int(hi[px]), bad)
    for a, z in opts.bands:
        bx0 = int((_x_of(a, is_time) - x0) / (x1 - x0) * w)
        bx1 = int(np.ceil((_x_of(z, is_time) - x0) / (x1 - x0) * w))
        if bx1 >= 0 and bx0 < w:
            cv.bg[max(bx0, 0):max(min(bx1, w), max(bx0, 0) + 1)] = True

    # y axis: a tick label on the row nearest each tick
    tick_rows = {}
    for v, lab in zip(ticks, labels):
        r = int(py(v)) // 4
        if 0 <= r < h and r not in tick_rows:
            tick_rows[r] = lab
    lines: list[Any] = []
    if opts.title is not None:
        lines.append(opts.title if isinstance(opts.title, Text) else Text(str(opts.title), style="sig.title"))
    for r in range(h):
        lab = tick_rows.get(r)
        line = Text((lab or "").rjust(gutter - 1) + " ", style=AXIS)
        line.append("┤" if lab else "│", style=AXIS)
        line.append_text(cv.row_text(r))
        hl_lab = next((lab_ for v, lab_ in opts.hlines if v is not None and np.isfinite(v)
                       and int(py(v)) // 4 == r and lab_), None)
        if hl_lab:
            line.append(f" {hl_lab}", style=THRESHOLD)
        lines.append(line)
    if opts.bands:
        strip = Text(" " * gutter + " ", style=AXIS)
        strip.append("".join("▀" if b else " " for b in cv.bg), style=ANOMALY)
        lines.append(strip)
    if opts.x_axis:
        lines.extend(_x_axis(x0, x1, w, gutter, is_time, traces[0].series.index))
    if opts.legend and (len(traces) > 1 or any(t.flags is not None for t in traces) or opts.bands):
        leg = Text(" " * (gutter + 1))
        if len(traces) > 1:
            for i, t in enumerate(traces):
                leg.append("━━ ", style=t.color or SERIES_COLORS[i % len(SERIES_COLORS)])
                leg.append(f"{t.name}   ")
        if any(t.flags is not None and t.flags.any() for t in traces):
            leg.append("⣿ ", style=f"bold {ANOMALY}")
            leg.append("flagged   ", style=AXIS)
        if opts.bands:
            leg.append("▀ ", style=ANOMALY)
            leg.append(f"{len(opts.bands)} event{'s' if len(opts.bands) != 1 else ''}   ", style=AXIS)
        if opts.hlines:
            leg.append("┄ ", style=THRESHOLD)
            leg.append("threshold", style=AXIS)
        lines.append(leg)
    lines.extend(opts.extra)
    return Group(*lines)


def _x_axis(x0: float, x1: float, w: int, gutter: int, is_time: bool, index: pd.Index) -> list[Text]:
    axis = ["─"] * w
    lab = [" "] * (w + 12)
    if is_time:
        tz = index.tz if isinstance(index, pd.DatetimeIndex) else None

        def to_ts(v):
            ts = pd.Timestamp(int(v))
            return ts.tz_localize("UTC").tz_convert(tz) if tz is not None else ts

        t0, t1 = to_ts(x0), to_ts(x1)
        ticks, fmt = time_ticks(t0, t1, w)
        pos = [(_x_of(t, True), t.strftime(fmt)) for t in ticks]
        # tz-aware ticks: _x_of already converts to UTC ns, matching x0/x1
    else:
        pos = [(v, fmt_num(v)) for v in nice_ticks(x0, x1, max(2, w // 10))]
    last_end = -2
    for v, s in pos:
        c = int(round((v - x0) / (x1 - x0) * (w - 1)))
        if not 0 <= c < w:
            continue
        axis[c] = "┬"
        start = max(0, min(c - len(s) // 2, w + 12 - len(s)))
        if start <= last_end + 1:
            continue
        lab[start:start + len(s)] = list(s)
        last_end = start + len(s)
    return [Text(" " * (gutter - 1) + " └" + "".join(axis), style=AXIS),
            Text(" " * (gutter + 1) + "".join(lab).rstrip(), style=AXIS)]


# ---------------------------------------------------------------------------- sparkline and overview
def sparkline(series: pd.Series, width: int = 40, flags: pd.Series | None = None,
              x_range: tuple[Any, Any] | None = None, color: str = "#22c55e") -> Text:
    """One-line trend: bucket means as ▁..█, flagged buckets in red, empty buckets as spaces."""
    s = series.sort_index()
    x, is_time = _as_float_index(s.index)
    y = pd.to_numeric(s, errors="coerce").to_numpy(np.float64)
    if x_range is not None:
        x0, x1 = (_x_of(v, is_time) for v in x_range)
    elif len(x):
        x0, x1 = float(x.min()), float(x.max())
    else:
        return Text(" " * width)
    fl = flags.reindex(s.index).fillna(False).to_numpy(bool) if flags is not None else None
    b = bucket(x, y, x0, x1 if x1 > x0 else x0 + 1, width, fl, max_gap=(_median_step(x) or 0) * 5 or None)
    m = b.mean
    ok = np.isfinite(m)
    out = Text()
    if not ok.any():
        return Text(" " * width)
    lo, hi = np.nanmin(b.lo), np.nanmax(b.hi)
    lvl = np.zeros(width, int)
    if hi > lo:
        lvl[ok] = np.clip(((m[ok] - lo) / (hi - lo) * (len(SPARK) - 1)).round().astype(int), 0, len(SPARK) - 1)
    for i in range(width):
        if not ok[i]:
            out.append(" ")
        elif b.flag[i]:
            out.append(SPARK[max(lvl[i], 2)], style=f"bold {ANOMALY}")
        else:
            out.append(SPARK[lvl[i]], style=color)
    return out


def overview_table(df: pd.DataFrame, flags: pd.DataFrame | pd.Series | None = None,
                   events: dict[str, int] | None = None, width: int = 48, title: str | None = None) -> Table:
    """One row per tag: sparkline over the shared time range, min/max/last, flagged share and event count."""
    x_range = (df.index.min(), df.index.max()) if len(df) else None
    t = Table(title=title, title_style="sig.title", header_style="sig.key", border_style=AXIS, expand=False)
    t.add_column("tag", style="sig.accent", no_wrap=True, overflow="ellipsis", max_width=32)
    t.add_column("trend", no_wrap=True)
    for c in ("min", "max", "last"):
        t.add_column(c, justify="right", no_wrap=True)
    if flags is not None:
        t.add_column("flagged", justify="right", no_wrap=True)
    if events is not None:
        t.add_column("events", justify="right", no_wrap=True)
    for c in df.columns:
        s = pd.to_numeric(df[c], errors="coerce")
        f = None
        if isinstance(flags, pd.DataFrame):
            f = flags[c] if c in flags.columns else flags.any(axis=1)
        elif isinstance(flags, pd.Series):
            f = flags
        valid = s.dropna()
        row = [str(c), sparkline(s, width, f, x_range), fmt_num(valid.min() if len(valid) else np.nan),
               fmt_num(valid.max() if len(valid) else np.nan), fmt_num(valid.iloc[-1] if len(valid) else np.nan)]
        if flags is not None:
            share = float(f.reindex(s.index).fillna(False).mean()) if f is not None and len(s) else 0.0
            row.append(Text(f"{share:.1%}", "sig.alert" if share else "sig.dim"))
        if events is not None:
            n = events.get(str(c), 0)
            row.append(Text(str(n), "sig.alert" if n else "sig.dim"))
        t.add_row(*row)
    return t


# ---------------------------------------------------------------------------- heatmap
def _lerp(c0: str, c1: str, f: float) -> str:
    a = [int(c0[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * f):02x}" for x, y in zip(a, b))


def _scale(stops: Sequence[str], f: float) -> str:
    f = min(max(f, 0.0), 1.0) * (len(stops) - 1)
    i = min(int(f), len(stops) - 2)
    return _lerp(stops[i], stops[i + 1], f - i)


HEAT = ["#0b1f14", "#14532d", "#16a34a", "#4ade80", "#d9f99d"]
HEAT_HOT = ["#2a0f12", "#7f1d1d", "#dc2626", "#f87171", "#fecaca"]


def heatmap(series: pd.Series, flags: pd.Series | None = None, width: int = 96, max_days: int = 62,
            title: str | Text | None = None) -> Group:
    """Day × time-of-day heatmap of a time-indexed series: each row a day, each column a slice of the day.

    Two days share a text row (upper and lower half-blocks). Cells holding a flagged point use a red scale, so a
    repeating daily pattern and the days it broke stand out together.
    """
    s = pd.to_numeric(series, errors="coerce").dropna().sort_index()
    if not isinstance(s.index, pd.DatetimeIndex) or s.empty:
        return Group(Text("heatmap needs a time index with data", style=AXIS))
    days = s.index.normalize().unique()[-max_days:]
    s = s[s.index.normalize() >= days[0]]
    step = _median_step(_as_float_index(s.index)[0]) or 3.6e12
    per_day = max(1, int(round(86400e9 / step)))
    gutter = 7
    cols = max(8, min(width - gutter - 1, per_day))
    secs = (s.index - s.index.normalize()).total_seconds().to_numpy()
    col = np.minimum((secs / 86400 * cols).astype(int), cols - 1)
    day_idx = pd.Index(days).get_indexer(s.index.normalize())
    grid = np.full((len(days), cols), np.nan)
    cnt = np.zeros_like(grid)
    np.add.at(cnt, (day_idx, col), 1)
    sums = np.zeros_like(grid)
    np.add.at(sums, (day_idx, col), s.to_numpy())
    with np.errstate(invalid="ignore"):
        grid = np.where(cnt > 0, sums / np.where(cnt > 0, cnt, 1), np.nan)
    hot = np.zeros_like(grid, bool)
    if flags is not None:
        f = flags.reindex(s.index).fillna(False).to_numpy(bool)
        np.logical_or.at(hot, (day_idx[f], col[f]), True)
    lo, hi = np.nanpercentile(grid, 1), np.nanpercentile(grid, 99)
    rng = (hi - lo) or 1.0

    def color(d: int, c: int) -> str | None:
        if d >= len(days) or not np.isfinite(grid[d, c]):
            return None
        return _scale(HEAT_HOT if hot[d, c] else HEAT, (grid[d, c] - lo) / rng)

    lines: list[Any] = []
    if title is not None:
        lines.append(title if isinstance(title, Text) else Text(str(title), style="sig.title"))
    for d in range(0, len(days), 2):
        label = days[d].strftime("%m-%d")
        line = Text(label.rjust(gutter - 1) + " ", style=AXIS)
        for c in range(cols):
            top, bot = color(d, c), color(d + 1, c)
            if top and bot:
                line.append("▀", style=f"{top} on {bot}")
            elif top:
                line.append("▀", style=top)
            elif bot:
                line.append("▄", style=bot)
            else:
                line.append(" ")
        lines.append(line)
    # time-of-day axis
    axis = [" "] * (cols + 6)
    for hr in range(0, 24, 3 if cols >= 48 else 6):
        c = int(hr / 24 * cols)
        lab = f"{hr:02d}:00"
        if c + len(lab) <= len(axis):
            axis[c:c + len(lab)] = list(lab)
    lines.append(Text(" " * gutter + "".join(axis).rstrip(), style=AXIS))
    key = Text(" " * gutter)
    key.append(fmt_num(lo) + " ", style=AXIS)
    for i in range(12):
        key.append("█", style=_scale(HEAT, i / 11))
    key.append(" " + fmt_num(hi), style=AXIS)
    if hot.any():
        key.append("   ")
        for i in range(6):
            key.append("█", style=_scale(HEAT_HOT, i / 5))
        key.append(" flagged", style=AXIS)
    key.append(f"   two days per row (upper, lower) · {cols} slices per day", style=AXIS)
    lines.append(key)
    return Group(*lines)


# ---------------------------------------------------------------------------- histogram
def histogram(series: pd.Series, flags: pd.Series | None = None, bins: int = 12, width: int = 60,
              title: str | Text | None = None) -> Group:
    """Horizontal histogram; the flagged part of each bin is drawn in red at the end of its bar."""
    s = pd.to_numeric(series, errors="coerce")
    ok = s.notna()
    v = s[ok].to_numpy()
    if not len(v):
        return Group(Text("no data", style=AXIS))
    f = flags.reindex(s.index).fillna(False).to_numpy(bool)[ok.to_numpy()] if flags is not None else np.zeros(len(v), bool)
    lo, hi = np.percentile(v, 0), np.percentile(v, 100)
    edges = np.linspace(lo, hi if hi > lo else lo + 1, bins + 1)
    n_all, _ = np.histogram(v, edges)
    n_bad, _ = np.histogram(v[f], edges)
    labels = [f"{fmt_num(edges[i])} – {fmt_num(edges[i + 1])}" for i in range(bins)]
    lw = max(len(x) for x in labels)
    cw = len(f"{n_all.max():,}")
    fw = len(f" ({n_bad.max():,} flagged)") if n_bad.any() else 0
    bar_w = max(10, width - lw - cw - fw - 4)
    top = n_all.max() or 1
    lines: list[Any] = []
    if title is not None:
        lines.append(title if isinstance(title, Text) else Text(str(title), style="sig.title"))
    med = float(np.median(v))
    for i in range(bins):
        eighths = n_all[i] / top * bar_w * 8
        bad = n_bad[i] / top * bar_w * 8
        full, rem = divmod(int(round(eighths)), 8)
        bar = "█" * full + (" ▏▎▍▌▋▊▉"[rem] if rem else "")
        nbad = min(len(bar), int(np.ceil(bad / 8))) if n_bad[i] else 0
        line = Text(labels[i].rjust(lw) + " ", style=AXIS)
        mark = "▸" if edges[i] <= med < edges[i + 1] or (i == bins - 1 and med == edges[-1]) else "│"
        line.append(mark, style="sig.key" if mark == "▸" else AXIS)
        line.append(bar[:len(bar) - nbad], style="#22c55e")
        line.append(bar[len(bar) - nbad:], style=f"bold {ANOMALY}")
        line.append(f" {n_all[i]:,}".ljust(cw + 1), style=AXIS)
        if n_bad[i]:
            line.append(f" ({n_bad[i]:,} flagged)", style=ANOMALY)
        lines.append(line)
    lines.append(Text(" " * (lw + 1) + f"▸ median {fmt_num(med)}  ·  mean {fmt_num(float(np.mean(v)))}  ·  "
                      f"std {fmt_num(float(np.std(v)))}  ·  n {len(v):,}", style=AXIS))
    return Group(*lines)


# ---------------------------------------------------------------------------- summary line
def stats_line(s: pd.Series, name: str, flags: pd.Series | None = None, unit: str = "") -> Text:
    """Tag name with min / mean / max / last and the flagged count."""
    v = pd.to_numeric(s, errors="coerce").dropna()
    out = Text.assemble((name, "sig.title"))
    if unit:
        out.append(f" ({unit})", style=AXIS)
    if len(v):
        out.append("   min ", style=AXIS)
        out.append(fmt_num(v.min()), style="sig.key")
        out.append("  mean ", style=AXIS)
        out.append(fmt_num(v.mean()), style="sig.key")
        out.append("  max ", style=AXIS)
        out.append(fmt_num(v.max()), style="sig.key")
        out.append("  last ", style=AXIS)
        out.append(fmt_num(v.iloc[-1]), style="sig.key")
    if flags is not None:
        n = int(flags.reindex(s.index).fillna(False).sum())
        out.append(f"   {n:,} flagged", style="sig.alert" if n else "sig.dim")
    return out
