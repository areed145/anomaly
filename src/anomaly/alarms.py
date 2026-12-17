"""Alarm logic and alarm-system analytics (ISA-18.2 / EEMUA 191).

Two halves:

1. **Alarm logic** for any score or process value: setpoint with
   hysteresis (deadband), on-delay and off-delay, so detectors produce clean,
   non-chattering alarms - batch (:func:`alarm_events`) and streaming
   (:class:`AlarmStateMachine`, stateful, serialisable). :func:`deadband_study`
   replays history under different deadbands/delays to show how many alarms
   each setting would have produced (rationalisation what-if).

2. **Alarm KPIs** from an alarm journal (one row per alarm activation):
   average rate per operator per 10 min / hour / day, % of 10-min periods in
   flood, peak rate, top bad actors, chattering and fleeting alarms, stale
   (standing) alarms and priority distribution - with the ISA-18.2 /
   EEMUA 191 targets alongside.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from .base import to_seconds
from .utils import is_time_window


# ---------------------------------------------------------------------------- alarm logic
def _delay_ok(elapsed_s: float, count: int, delay: Any) -> bool:
    if delay is None or delay == 0:
        return True
    if is_time_window(delay):
        return elapsed_s >= pd.Timedelta(delay).total_seconds()
    return count >= int(delay)


class AlarmStateMachine:
    """Streaming HI (or LO) alarm with deadband, on-delay and off-delay.

    ``update(value, t)`` returns ``"raise"``, ``"clear"`` or ``None`` and keeps
    ``active``. Serialisable with ``get_state``/``set_state`` so it can live in a
    :class:`~anomaly.state.Monitor` across runs.

    Parameters
    ----------
    limit:      alarm setpoint.
    deadband:   the value must return past ``limit - deadband`` (HI) to clear.
    on_delay:   condition must hold this long (duration or samples) to raise.
    off_delay:  clear condition must hold this long to clear.
    direction:  ``"high"`` or ``"low"``.
    """

    def __init__(self, limit: float, deadband: float = 0.0, on_delay: Any = 0, off_delay: Any = 0,
                 direction: str = "high"):
        self.limit = limit
        self.deadband = deadband
        self.on_delay = on_delay
        self.off_delay = off_delay
        self.direction = direction
        self.reset()

    def reset(self) -> None:
        self.active = False
        self._pend_since: float | None = None
        self._pend_count = 0

    def get_state(self) -> dict:
        return {"active": self.active, "_pend_since": self._pend_since, "_pend_count": self._pend_count}

    def set_state(self, s: dict) -> None:
        self.__dict__.update(s)

    def _beyond(self, v: float, level: float) -> bool:
        return v > level if self.direction == "high" else v < level

    def update(self, value: float, t: Any = None) -> str | None:
        if value is None or not math.isfinite(value):
            return None
        ts = to_seconds(t)
        if not self.active:
            cond = self._beyond(value, self.limit)
            delay = self.on_delay
        else:
            clear_level = self.limit - self.deadband if self.direction == "high" else self.limit + self.deadband
            cond = not self._beyond(value, clear_level)
            delay = self.off_delay
        if not cond:
            self._pend_since, self._pend_count = None, 0
            return None
        if self._pend_since is None:
            self._pend_since, self._pend_count = ts, 0
        self._pend_count += 1
        elapsed = (ts - self._pend_since) if (ts is not None and self._pend_since is not None) else 0.0
        if _delay_ok(elapsed, self._pend_count, delay):
            self.active = not self.active
            self._pend_since, self._pend_count = None, 0
            return "raise" if self.active else "clear"
        return None


def alarm_events(x: pd.Series, limit: float, deadband: float = 0.0, on_delay: Any = 0, off_delay: Any = 0,
                 direction: str = "high") -> pd.DataFrame:
    """Alarm activations (start, end, duration, peak) from a value or score series."""
    sm = AlarmStateMachine(limit, deadband, on_delay, off_delay, direction)
    rows, start, peak = [], None, None
    times = x.index
    for t, v in zip(times, x.to_numpy(dtype=float), strict=True):
        ev = sm.update(v, t if isinstance(times, pd.DatetimeIndex) else None)
        if sm.active and math.isfinite(v):
            peak = v if peak is None else (max(peak, v) if direction == "high" else min(peak, v))
        if ev == "raise":
            start, peak = t, v
        elif ev == "clear":
            rows.append({"start": start, "end": t, "peak": peak})
            start, peak = None, None
    if start is not None:
        rows.append({"start": start, "end": None, "peak": peak})
    df = pd.DataFrame(rows, columns=["start", "end", "peak"])
    if isinstance(times, pd.DatetimeIndex) and len(df):
        df["duration"] = pd.to_datetime(df["end"]) - pd.to_datetime(df["start"])
    return df


def deadband_study(x: pd.Series, limit: float, deadbands: list[float] | None = None,
                   on_delays: list[Any] | None = None, direction: str = "high") -> pd.DataFrame:
    """How many alarms each (deadband, on-delay) combination would have produced on this history."""
    span = float(np.nanpercentile(x, 99) - np.nanpercentile(x, 1)) or 1.0
    deadbands = deadbands if deadbands is not None else [0, 0.005 * span, 0.01 * span, 0.02 * span, 0.05 * span]
    on_delays = on_delays if on_delays is not None else ([0, "15s", "60s", "5min"]
                                                         if isinstance(x.index, pd.DatetimeIndex) else [0, 2, 5, 10])
    rows = []
    for db in deadbands:
        for od in on_delays:
            ev = alarm_events(x, limit, db, od, 0, direction)
            dur = ev["duration"].dt.total_seconds() if "duration" in ev else pd.Series(dtype=float)
            rows.append({"deadband": db, "on_delay": od, "n_alarms": len(ev),
                         "median_duration_s": float(dur.median()) if len(dur) else None,
                         "time_in_alarm_s": float(dur.sum()) if len(dur) else 0.0})
    out = pd.DataFrame(rows)
    base = out["n_alarms"].iloc[0] or 1
    out["reduction_pct"] = 100 * (1 - out["n_alarms"] / base)
    return out


# ---------------------------------------------------------------------------- alarm KPIs
ISA_TARGETS = {
    "avg_per_10min": "~1 (max 2) per operator",
    "avg_per_hour": "~6 (max 12) per operator",
    "avg_per_day": "~150 (max 300) per operator",
    "pct_10min_in_flood": "< 1 %",
    "peak_per_10min": "<= 10",
    "top10_share_pct": "~1-5 % (bad actors removed)",
    "chattering": "0",
    "stale": "< 5 present at any time",
    "priority_mix": "~80 % low / 15 % medium / 5 % high",
}


def alarm_kpis(log: pd.DataFrame, time_col: str = "timestamp", tag_col: str = "tag", end_col: str | None = "end",
               priority_col: str | None = "priority", operators: int = 1, flood_threshold: int = 10,
               chatter_window: str = "60s", chatter_count: int = 3, fleeting: str = "5s",
               stale_after: str = "24h") -> dict[str, Any]:
    """KPIs for an alarm journal (one row per activation; ``end`` = return-to-normal time if known)."""
    df = log.copy()
    df[time_col] = pd.to_datetime(df[time_col], utc=True)
    df = df.sort_values(time_col)
    if df.empty:
        return {"n_alarms": 0}
    t = df.set_index(time_col)
    span = t.index.max() - t.index.min()
    per10 = t[tag_col].resample("10min").count() / operators
    out: dict[str, Any] = {
        "n_alarms": len(df),
        "period": {"start": str(t.index.min()), "end": str(t.index.max())},
        "avg_per_10min": float(per10.mean()),
        "avg_per_hour": float(len(df) / max(span / pd.Timedelta("1h"), 1e-9) / operators),
        "avg_per_day": float(len(df) / max(span / pd.Timedelta("1D"), 1e-9) / operators),
        "peak_per_10min": int(per10.max()),
        "pct_10min_in_flood": float(100 * (per10 > flood_threshold).mean()),
    }
    # flood episodes
    flood = per10 > flood_threshold
    episodes = []
    if flood.any():
        grp = (flood != flood.shift()).cumsum()
        for _, seg in per10[flood].groupby(grp[flood]):
            episodes.append({"start": str(seg.index[0]), "end": str(seg.index[-1] + pd.Timedelta("10min")),
                             "alarms": int(seg.sum() * operators)})
    out["floods"] = episodes
    counts = df[tag_col].value_counts()
    out["top_bad_actors"] = [{"tag": k, "count": int(v), "share_pct": float(100 * v / len(df))}
                             for k, v in counts.head(10).items()]
    out["top10_share_pct"] = float(100 * counts.head(10).sum() / len(df))
    # chattering: >= chatter_count activations of one tag within chatter_window
    chat = []
    w = pd.Timedelta(chatter_window)
    for tag, g in df.groupby(tag_col):
        ts = g[time_col].sort_values().to_numpy()
        if len(ts) >= chatter_count:
            n = np.searchsorted(ts, ts + w, side="right") - np.arange(len(ts))
            if n.max() >= chatter_count:
                chat.append({"tag": tag, "max_in_window": int(n.max()), "activations": len(ts)})
    out["chattering"] = sorted(chat, key=lambda c: -c["max_in_window"])
    if end_col and end_col in df:
        dur = pd.to_datetime(df[end_col], utc=True) - df[time_col]
        out["fleeting"] = df.loc[dur < pd.Timedelta(fleeting), tag_col].value_counts().head(10).to_dict()
        open_or_long = df[(dur > pd.Timedelta(stale_after)) | df[end_col].isna()]
        out["stale"] = open_or_long[tag_col].value_counts().head(20).to_dict()
        out["suggested_on_delay"] = _suggest_delays(df, dur, tag_col)
    if priority_col and priority_col in df:
        out["priority_mix_pct"] = (100 * df[priority_col].value_counts(normalize=True)).round(1).to_dict()
    out["targets"] = ISA_TARGETS
    return out


def _suggest_delays(df: pd.DataFrame, dur: pd.Series, tag_col: str) -> dict[str, str]:
    """For tags with many short alarms, an on-delay that would remove most of them (ISA-18.2 guidance)."""
    out = {}
    d = pd.DataFrame({"tag": df[tag_col], "dur": dur.dt.total_seconds()})
    for tag, g in d.dropna().groupby("tag"):
        if len(g) < 10:
            continue
        short = (g["dur"] < 60).mean()
        if short > 0.5:
            for cand in (5, 10, 15, 30, 60):
                if (g["dur"] < cand).mean() >= 0.5:
                    out[tag] = f"{cand}s"
                    break
    return out
