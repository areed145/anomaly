"""Preprocessing for historian (PI-style) data.

Historian data is usually *irregular*: PI uses exception reporting and
swinging-door compression, so a quiet signal may have one sample an hour and
a noisy one a sample a second. Different tags rarely share timestamps. The
helpers here turn that into something detectors can use:

* :func:`clean_pi_values` - digital/system states ("I/O Timeout", "Shutdown",
  ...) and bad-quality values become NaN.
* :func:`infer_sampling` - characterise the sampling of a series.
* :func:`resample` - time-weighted (trapezoidal) averaging, the same idea as PI's
  time-weighted summaries, plus step/last/mean/median/min/max, with gap masking
  so long outages are not silently interpolated across.
* :func:`long_to_wide` - (timestamp, tag, value) rows -> one column per tag.
* :func:`find_gaps` - list data outages.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

PI_SYSTEM_STATES = {
    "bad", "bad input", "bad data", "bad output", "i/o timeout", "comm fail", "shutdown",
    "pt created", "no data", "no sample", "calc failed", "calc timeout", "scan off", "scan timeout",
    "configure", "over range", "under range", "intf shut", "access denied", "invalid data",
    "doubtful", "equip fail", "arc off-line", "not connect", "unit down", "out of serv",
    "failed", "error", "set to bad", "bad quality", "no result", "trace", "manual",
}


def clean_pi_values(x: pd.Series | pd.DataFrame, extra_states: set[str] | None = None) -> pd.Series | pd.DataFrame:
    """Convert PI system/digital states and non-numeric strings to NaN."""
    if isinstance(x, pd.DataFrame):
        return x.apply(lambda c: clean_pi_values(c, extra_states))
    states = PI_SYSTEM_STATES | {s.lower() for s in (extra_states or set())}
    if x.dtype == object:
        x = x.map(lambda v: np.nan if isinstance(v, str) and v.strip().lower() in states else v)
    out = pd.to_numeric(x, errors="coerce").astype(float)
    out[~np.isfinite(out.to_numpy())] = np.nan
    return out


def infer_sampling(index: pd.DatetimeIndex) -> dict[str, Any]:
    """Describe sampling: median/p95 interval, regularity and a suggested grid."""
    if len(index) < 3:
        return {"n": len(index), "median": None, "p95": None, "regular": False, "suggested_freq": None}
    dt = np.diff(index.as_unit("ns").asi8) / 1e9
    dt = dt[dt > 0]
    med = float(np.median(dt))
    p05, p95 = np.percentile(dt, [5, 95])
    regular = bool(p95 <= 1.05 * med and p05 >= 0.95 * med)
    return {
        "n": len(index),
        "median": pd.Timedelta(seconds=med),
        "p05": pd.Timedelta(seconds=float(p05)),
        "p95": pd.Timedelta(seconds=float(p95)),
        "regular": regular,
        "suggested_freq": _nice_freq(med),
        "span": index[-1] - index[0],
    }


_NICE = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 4 * 3600, 6 * 3600,
         12 * 3600, 86400, 7 * 86400]


def _nice_freq(seconds: float) -> str:
    best = min(_NICE, key=lambda s: abs(np.log(max(seconds, 1e-3) / s)))
    return f"{best}s" if best < 60 else (f"{best // 60}min" if best < 3600 else
                                          (f"{best // 3600}h" if best < 86400 else f"{best // 86400}D"))


def long_to_wide(df: pd.DataFrame, time_col: str = "timestamp", tag_col: str = "tag",
                 value_col: str = "value") -> pd.DataFrame:
    """Pivot (timestamp, tag, value) rows into an irregular wide frame (NaN where a tag has no sample)."""
    d = df[[time_col, tag_col, value_col]].copy()
    d[time_col] = pd.to_datetime(d[time_col], utc=True)
    d[value_col] = clean_pi_values(d[value_col])
    wide = d.pivot_table(index=time_col, columns=tag_col, values=value_col, aggfunc="last")
    wide.columns.name = None
    return wide.sort_index()


def find_gaps(s: pd.Series, max_gap: str | pd.Timedelta) -> pd.DataFrame:
    """Intervals where consecutive valid samples are further apart than ``max_gap``."""
    s = s.dropna()
    if len(s) < 2:
        return pd.DataFrame(columns=["start", "end", "duration"])
    t = s.index
    dt = t[1:] - t[:-1]
    m = dt > pd.Timedelta(max_gap)
    return pd.DataFrame({"start": t[:-1][m], "end": t[1:][m], "duration": dt[m]}).reset_index(drop=True)


def resample(
    x: pd.Series | pd.DataFrame,
    freq: str,
    method: str = "time_weighted",
    max_gap: str | pd.Timedelta | None = None,
    step: bool = False,
    label: str = "left",
) -> pd.Series | pd.DataFrame:
    """Resample irregular data onto a regular grid.

    Parameters
    ----------
    freq:   grid spacing, e.g. ``"1min"``, ``"1h"``, ``"1D"``.
    method: ``time_weighted`` (trapezoidal integral / interval, like PI
            time-weighted averages), ``interpolate`` (value at grid point),
            ``last`` (step / sample-and-hold, for digital or setpoint tags),
            or any pandas aggregation (``mean``, ``median``, ``min``, ``max``,
            ``std``, ``count``).
    max_gap: grid cells inside a raw-data gap longer than this become NaN
            instead of being bridged by interpolation.
    step:   treat values as piecewise constant (for ``time_weighted`` /
            ``interpolate``), i.e. PI "step" tags.
    """
    if isinstance(x, pd.DataFrame):
        if x.columns.has_duplicates:
            raise ValueError(f"duplicate column names: {list(x.columns[x.columns.duplicated()])}")
        cols = {c: resample(x[c], freq, method, max_gap, step, label) for c in x.columns}
        return pd.DataFrame(cols)
    s = x.dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if not isinstance(s.index, pd.DatetimeIndex):
        raise ValueError("resample requires a DatetimeIndex")
    if s.empty:
        return pd.Series(dtype=float, name=x.name)
    start = s.index[0].floor(freq)
    end = s.index[-1].ceil(freq)
    if end == start:
        end = start + pd.Timedelta(freq)
    grid = pd.date_range(start, end, freq=freq)
    if method in ("time_weighted", "twa"):
        out = _time_weighted(s, grid, step=step)
    elif method == "interpolate":
        out = _interp_at(s, grid[:-1], step=step)
    elif method == "last":
        out = s.resample(freq, label=label).last().reindex(grid[:-1]).ffill()
    else:
        out = getattr(s.resample(freq, label=label), method)().reindex(grid[:-1])
    out = pd.Series(np.asarray(out, dtype=float), index=grid[:-1], name=x.name)
    if max_gap is not None:
        out[_in_gap(s.index, grid, pd.Timedelta(max_gap))] = np.nan
    return out


def _interp_at(s: pd.Series, at: pd.DatetimeIndex, step: bool = False) -> np.ndarray:
    t = s.index.as_unit("ns").asi8.astype(float)
    v = s.to_numpy(dtype=float)
    q = at.as_unit("ns").asi8.astype(float)
    if step:
        i = np.searchsorted(t, q, side="right") - 1
        out = np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)
    else:
        out = np.interp(q, t, v, left=np.nan, right=np.nan)
    return out


def _time_weighted(s: pd.Series, grid: pd.DatetimeIndex, step: bool = False) -> np.ndarray:
    """Exact time-weighted mean of the (linearly or step) interpolated signal per grid cell."""
    t = s.index.as_unit("ns").asi8.astype(float)
    v = s.to_numpy(dtype=float)
    e = grid.as_unit("ns").asi8.astype(float)
    # evaluate the signal on the union of sample times and cell edges
    allt = np.union1d(t, e)
    allt = allt[(allt >= t[0]) & (allt <= t[-1])]
    if step:
        i = np.searchsorted(t, allt, side="right") - 1
        allv = v[np.clip(i, 0, None)]
        seg = allv[:-1] * np.diff(allt)
    else:
        allv = np.interp(allt, t, v)
        seg = 0.5 * (allv[:-1] + allv[1:]) * np.diff(allt)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    ec = np.clip(e, t[0], t[-1])
    integ = np.interp(ec, allt, cum) if len(allt) > 1 else np.zeros_like(ec)
    width = np.diff(ec)
    with np.errstate(invalid="ignore", divide="ignore"):
        avg = np.diff(integ) / width
    # a cell covering a single sample (zero width after clipping) -> that sample value
    zero = width <= 0
    if zero.any():
        avg[zero] = _interp_at(s, grid[:-1][zero], step=True)
    return avg


def _in_gap(raw: pd.DatetimeIndex, grid: pd.DatetimeIndex, max_gap: pd.Timedelta) -> np.ndarray:
    """Cells with no raw sample inside whose surrounding raw samples are > max_gap apart."""
    t = raw.as_unit("ns").asi8
    e = grid.as_unit("ns").asi8
    lo, hi = e[:-1], e[1:]
    first_in = np.searchsorted(t, lo, side="left")
    has_sample = (first_in < len(t)) & (t[np.clip(first_in, 0, len(t) - 1)] < hi)
    prev_i = np.clip(first_in - 1, 0, len(t) - 1)
    next_i = np.clip(np.searchsorted(t, hi, side="left"), 0, len(t) - 1)
    span = t[next_i] - t[prev_i]
    return (~has_sample) & (span > max_gap.value)


def operating_mask(df: pd.DataFrame, expr: str | None) -> pd.Series:
    """Evaluate an operating-state expression such as ``"speed > 500 and flow > 0"``.

    Used to suppress alarms while equipment is shut in / offline. Rows where the
    expression cannot be evaluated (NaN inputs) count as *not* operating.
    """
    if not expr:
        return pd.Series(True, index=df.index)
    m = df.eval(expr)
    return pd.Series(m, index=df.index).fillna(False).astype(bool)
