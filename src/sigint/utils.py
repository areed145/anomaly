"""Small shared helpers."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

try:  # optional JIT acceleration for the few recursive loops
    from numba import njit  # type: ignore
except Exception:  # pragma: no cover - numba optional

    def njit(*args, **kwargs):  # type: ignore
        if args and callable(args[0]):
            return args[0]
        return lambda f: f


MAD_TO_SIGMA = 1.4826
IQR_TO_SIGMA = 1.0 / 1.349


def as_series(x: Any) -> pd.Series:
    if isinstance(x, pd.DataFrame):
        if x.shape[1] != 1:
            raise ValueError("expected a single column")
        x = x.iloc[:, 0]
    if not isinstance(x, pd.Series):
        x = pd.Series(np.asarray(x, dtype=float))
    if x.dtype == object or not np.issubdtype(x.dtype, np.number):
        x = pd.to_numeric(x, errors="coerce")
    return x.astype(float)


def as_frame(x: Any) -> pd.DataFrame:
    if isinstance(x, pd.Series):
        return as_series(x).to_frame(x.name or "value")
    if not isinstance(x, pd.DataFrame):
        arr = np.asarray(x, dtype=float)
        if arr.ndim == 1:
            arr = arr[:, None]
        return pd.DataFrame(arr)
    return x.apply(pd.to_numeric, errors="coerce").astype(float)


def robust_location_scale(x: np.ndarray, min_scale: float = 1e-12) -> tuple[float, float]:
    """Median and MAD-based sigma, ignoring NaNs."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return 0.0, 1.0
    med = float(np.median(x))
    mad = float(np.median(np.abs(x - med))) * MAD_TO_SIGMA
    if mad <= min_scale:
        # fall back to IQR then std so near-constant signals don't explode
        q1, q3 = np.percentile(x, [25, 75])
        mad = (q3 - q1) * IQR_TO_SIGMA
        if mad <= min_scale:
            mad = float(np.std(x))
    return med, max(mad, min_scale)


def robust_z(x: np.ndarray | pd.Series, ref: np.ndarray | None = None) -> np.ndarray:
    arr = np.asarray(x, dtype=float)
    med, sc = robust_location_scale(arr if ref is None else ref)
    return (arr - med) / sc


def is_time_window(window: Any) -> bool:
    return isinstance(window, (str, pd.Timedelta, pd.DateOffset)) or hasattr(window, "total_seconds")


def check_window(window: Any, index: pd.Index) -> Any:
    if is_time_window(window) and not isinstance(index, pd.DatetimeIndex):
        raise ValueError(f"time-based window {window!r} requires a DatetimeIndex")
    return window


def to_events(
    flags: pd.Series,
    scores: pd.Series | None = None,
    merge_gap: Any = None,
    min_duration: Any = None,
) -> pd.DataFrame:
    """Group consecutive True flags into events.

    ``merge_gap`` / ``min_duration`` accept a number of samples or a
    time-delta string (``"15min"``) when the index is a DatetimeIndex.
    """
    cols = ["start", "end", "n_points", "peak_score", "peak_time", "duration"]
    flags = flags.fillna(False).astype(bool)
    if not flags.any():
        return pd.DataFrame(columns=cols)
    idx = flags.index
    pos = np.flatnonzero(flags.to_numpy())
    # split into runs of consecutive positions
    breaks = np.flatnonzero(np.diff(pos) > 1) + 1
    runs = [(r[0], r[-1]) for r in np.split(pos, breaks)]

    def gap_ok(a_end: int, b_start: int) -> bool:
        if merge_gap is None:
            return False
        if is_time_window(merge_gap):
            return (idx[b_start] - idx[a_end]) <= pd.Timedelta(merge_gap)
        return (b_start - a_end) <= int(merge_gap)

    merged: list[list[int]] = []
    for s, e in runs:
        if merged and gap_ok(merged[-1][1], s):
            merged[-1][1] = e
        else:
            merged.append([s, e])

    sc = scores.to_numpy(dtype=float) if scores is not None else np.ones(len(flags))
    rows = []
    for s, e in merged:
        seg = sc[s : e + 1]
        k = int(np.nanargmax(seg)) if np.isfinite(seg).any() else 0
        dur = idx[e] - idx[s] if isinstance(idx, pd.DatetimeIndex) else e - s + 1
        rows.append([idx[s], idx[e], e - s + 1, float(np.nanmax(seg)) if np.isfinite(seg).any() else np.nan,
                     idx[s + k], dur])
    ev = pd.DataFrame(rows, columns=cols)
    if min_duration is not None:
        if is_time_window(min_duration):
            ev = ev[ev["duration"] >= pd.Timedelta(min_duration)]
        else:
            ev = ev[ev["n_points"] >= int(min_duration)]
    return ev.reset_index(drop=True)


def sliding_mean_std(x: np.ndarray, m: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean and std of every length-``m`` window (vectorised, O(n))."""
    c1 = np.concatenate([[0.0], np.cumsum(x)])
    c2 = np.concatenate([[0.0], np.cumsum(x * x)])
    mu = (c1[m:] - c1[:-m]) / m
    var = (c2[m:] - c2[:-m]) / m - mu * mu
    return mu, np.sqrt(np.maximum(var, 0.0))
