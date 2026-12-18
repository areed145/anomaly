"""Look back at what the scheduled monitors found: the data around an event, why it fired, what it resembles, and
how a different threshold or detector would have behaved on the same history.

These are the engines behind ``sigint alerts``, ``sigint tune`` and ``sigint health``; :mod:`sigint.panels` draws
their results. Everything here reads data and Sigint's own state. The only write is ``apply_threshold``, which
changes a monitor's threshold (Sigint's own output), never a measurement or a setpoint.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .events import EventLog, EventRecord, _ts


# ---------------------------------------------------------------------------- data around an event
def _utc_index(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty or not isinstance(df.index, pd.DatetimeIndex):
        return df
    idx = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
    return df.set_axis(idx).sort_index()


def event_span(rec: EventRecord, pad: Any = None, baseline: Any = None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """The range to read for an event: a baseline before it (for deviations) and some context after."""
    start, end = _ts(rec.start), _ts(rec.end)
    dur = max(end - start, pd.Timedelta("1h"))
    pad = pd.Timedelta(pad) if pad is not None else max(2 * dur, pd.Timedelta("6h"))
    base = pd.Timedelta(baseline) if baseline is not None else max(4 * dur, pd.Timedelta("12h"))
    return start - base - pad, end + pad


def load_asset_data(asset: Any, tags: list[str] | None = None, file: str | None = None, source: Any = None,
                    start: Any = None, end: Any = None) -> pd.DataFrame:
    """The asset's tags from a file, a historian source, or the file it was onboarded from, as a UTC-indexed frame.

    Raises ``LookupError`` when none of those is available."""
    import os

    tags = list(tags or asset.tags.values())
    if source is not None:
        from .runner import source_from_url

        src = source_from_url(source) if isinstance(source, str) else source
        df = src.read(tags, _ts(start), _ts(end))
    else:
        path = file
        if path is None and (asset.source or {}).get("kind") == "file" and os.path.exists(asset.source.get("ref", "")):
            path = asset.source["ref"]
        if path is None:
            raise LookupError(f"no data for {asset.id}: pass a file or --source (it was onboarded from "
                              f"{(asset.source or {}).get('ref') or 'an unknown source'})")
        from .connectors.files import read_timeseries

        df = read_timeseries(path)
    df = _utc_index(df)
    df = df[[t for t in tags if t in df.columns]]
    df = df.apply(lambda c: c if c.dtype.kind in "fiub" else pd.to_numeric(c, errors="coerce"))
    if start is not None:
        df = df[df.index >= _ts(start)]
    if end is not None:
        df = df[df.index <= _ts(end)]
    return df


def monitor_inputs(asset: Any, entry: Any, raw: pd.DataFrame, store: Any) -> pd.DataFrame:
    """What the monitor sees: the asset template's frame (roles and derived signals) or the raw tags."""
    from .assets import align_tz
    from .templates import AssetMonitor

    x = align_tz(raw, asset.tz)
    if asset.template and entry.source != "discovered":
        am = AssetMonitor(asset.id, asset.template, asset.tag_map, setpoints=asset.setpoints, params=asset.params,
                          store=store)
        x = am.frame(x)
    return x


def rescore(asset: Any, entry: Any, raw: pd.DataFrame, store: Any):
    """Score ``raw`` with a registered monitor's fitted pipeline, without touching its saved state."""
    from .state import Monitor

    mon = Monitor(entry.monitor_id, store=store)
    pipe = copy.deepcopy(mon.pipeline)
    x = monitor_inputs(asset, entry, raw, store)
    res = pipe.detect(x)
    for attr in ("scores", "flags"):
        setattr(res, attr, _utc_index(getattr(res, attr)) if isinstance(getattr(res, attr), pd.DataFrame)
                else _utc_series(getattr(res, attr)))
    if isinstance(res.details.get("explain"), pd.DataFrame):
        res.details["explain"] = _utc_index(res.details["explain"])
    return res, _utc_index(x)


def _utc_series(s: pd.Series) -> pd.Series:
    if s is None or not isinstance(s.index, pd.DatetimeIndex):
        return s
    return s.set_axis(s.index.tz_localize("UTC") if s.index.tz is None else s.index.tz_convert("UTC"))


# ---------------------------------------------------------------------------- explain one event
@dataclass
class Explanation:
    event: EventRecord
    data: pd.DataFrame  # what the monitor saw, around the event
    deviations: pd.DataFrame  # sigint.diagnose.tag_deviations
    contributions: dict[str, float] = field(default_factory=dict)  # detector's per-input share of the score
    score: pd.Series | None = None
    threshold: float | None = None
    similar: list[tuple[EventRecord, float]] = field(default_factory=list)
    signatures: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        dev = self.deviations.copy()
        if "first_deviation" in dev:
            dev["first_deviation"] = dev["first_deviation"].astype(str)
        return {"event": self.event.to_dict(), "deviations": dev.to_dict("records"),
                "contributions": self.contributions, "threshold": self.threshold,
                "similar": [{"id": r.id, "asset": r.asset, "monitor": r.monitor, "start": r.start,
                             "peak_score": r.peak_score, "label": r.label, "similarity": s} for r, s in self.similar],
                "signatures": self.signatures, "notes": self.notes}


def _contributions(res, start, end) -> dict[str, float]:
    """Share of the score each input carried during the event."""
    from .diagnose import _contrib

    c = _contrib(res.details.get("explain"), start, end, top=8) if res is not None else None
    if not c and res is not None and isinstance(res.scores, pd.DataFrame):
        seg = res.scores.loc[start:end].select_dtypes("number")
        if not seg.empty:
            m = seg.clip(lower=0).mean().sort_values(ascending=False).head(8)
            c = {str(k): float(v) for k, v in m.items() if np.isfinite(v)}
    if not c or any(k.startswith("proxy_") for k in c):
        return c or {}
    tot = sum(abs(v) for v in c.values()) or 1.0
    return {k: abs(v) / tot for k, v in c.items()}


def explain_event(rec: EventRecord, registry: Any, store: Any, log: EventLog, file: str | None = None,
                  source: Any = None, n_similar: int = 5, data: pd.DataFrame | None = None) -> Explanation:
    """Which inputs drove an event, how the score built up, and the past events it most resembles."""
    from .diagnose import match_signatures, tag_deviations

    asset = registry.get(rec.asset)
    if asset is None:
        raise KeyError(f"asset {rec.asset!r} is no longer registered")
    entry = next((m for m in asset.monitors if m.name == rec.monitor), None)
    t0, t1 = event_span(rec)
    past = [r for r in log.query(asset=rec.asset) if r.id != rec.id and _ts(r.start) < _ts(rec.start)]
    lo = min([t0, *[event_span(r)[0] for r in past[:50]]])
    raw = data if data is not None else load_asset_data(asset, file=file, source=source, start=lo, end=t1)
    raw = _utc_index(raw)
    notes: list[str] = []
    res, x = None, raw
    if entry is not None:
        try:
            res, x = rescore(asset, entry, raw[(raw.index >= lo) & (raw.index <= t1)], store)
        except Exception as e:  # explain what we can without the detector
            notes.append(f"could not re-score with {rec.monitor}: {type(e).__name__}: {e}"[:160])
            x = _utc_index(raw)
    start, end = _ts(rec.start), _ts(rec.end)
    near = x[(x.index >= t0) & (x.index <= t1)]
    dev = tag_deviations(near, start, end) if len(near) else pd.DataFrame()
    contrib = _contributions(res, start, end)
    score = None
    if res is not None:
        score = res.max_score
        score = score[(score.index >= t0) & (score.index <= t1)]
    thr = float(res.threshold) if res is not None and isinstance(res.threshold, (int, float, np.floating)) else \
        rec.threshold

    def sig(r: EventRecord) -> dict[str, float]:
        a, b = event_span(r)
        seg = x[(x.index >= a) & (x.index <= b)]
        d = tag_deviations(seg, r.start, r.end) if len(seg) else pd.DataFrame()
        return {} if d.empty else {str(t): float(z) for t, z in zip(d["tag"], d["z_mean"]) if np.isfinite(z)}

    sigs = {rec.id: {str(t): float(z) for t, z in zip(dev["tag"], dev["z_mean"])} if not dev.empty else {}}
    for r in past[:50]:
        if _ts(r.start) >= x.index.min() if len(x) else False:
            sigs[r.id] = sig(r)
    similar = log.similar(rec, n=n_similar, signatures=sigs if len(sigs) > 1 else None)
    matches: list[dict] = []
    if asset.template and not dev.empty:
        from .templates import TEMPLATES

        finding = {"monitor": rec.monitor,
                   "largest_deviations": [{"tag": r.tag, "direction": r.direction, "z": r.z_mean}
                                          for r in dev.sort_values("abs_z", ascending=False).head(8).itertuples()],
                   "first_movers": [{"tag": r.tag, "z": r.z_mean} for r in dev.dropna(subset=["first_deviation"])
                                    .head(3).itertuples()]}
        matches = match_signatures(finding, TEMPLATES.get(asset.template, {}).get("signatures", []))
    return Explanation(rec, near, dev, contrib, score, thr, similar, matches, notes)


# ---------------------------------------------------------------------------- try a threshold on history
@dataclass
class Backtest:
    name: str  # detector or monitor
    current: float | None
    days: float
    score: pd.Series
    rows: pd.DataFrame  # one row per threshold
    labels: list[dict] = field(default_factory=list)
    recommended: float | None = None
    why: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "current": self.current, "days": round(self.days, 2),
                "rows": self.rows.to_dict("records"), "recommended": self.recommended, "why": self.why,
                "labels": len(self.labels)}


def _overlaps(ev: pd.DataFrame, a: pd.Timestamp, b: pd.Timestamp) -> bool:
    return bool(((ev["start"] <= b) & (ev["end"] >= a)).any()) if len(ev) else False


def sweep(score: pd.Series, thresholds: list[float], labels: list[dict] | None = None, merge_gap: Any = None,
          min_duration: Any = None, target_per_day: float = 1.0, current: float | None = None,
          name: str = "score") -> Backtest:
    """Alerts each threshold would have raised on ``score``, and how many labelled events it would catch or
    wrongly raise. ``labels`` are ``{"start", "end", "label"}`` (``true`` / ``false`` / ``known``)."""
    from .utils import to_events

    s = _utc_series(pd.to_numeric(score, errors="coerce")).dropna()
    days = max((s.index.max() - s.index.min()) / pd.Timedelta("1D"), 1e-9) if isinstance(s.index, pd.DatetimeIndex) \
        and len(s) else max(len(s) / 1440, 1e-9)
    labs = [{**lab, "start": _ts(lab["start"]), "end": _ts(lab["end"])} for lab in labels or []]
    n_true = sum(lab["label"] == "true" for lab in labs)
    n_false = sum(lab["label"] in ("false", "known") for lab in labs)
    rows = []
    for thr in sorted(set(float(t) for t in thresholds)):
        ev = to_events(s >= thr, s, merge_gap=merge_gap, min_duration=min_duration)
        caught = sum(lab["label"] == "true" and _overlaps(ev, lab["start"], lab["end"]) for lab in labs)
        wrong = sum(lab["label"] in ("false", "known") and _overlaps(ev, lab["start"], lab["end"]) for lab in labs)
        share = float((s >= thr).mean()) if len(s) else 0.0
        rows.append({"threshold": thr, "events": len(ev), "per_day": len(ev) / days, "time_in_alarm": share,
                     "true_caught": caught, "true_total": n_true, "false_raised": wrong, "false_total": n_false,
                     "current": current is not None and np.isclose(thr, current)})
    df = pd.DataFrame(rows)
    rec, why = None, ""
    if len(df):
        if n_true or n_false:
            ok = df[(df["true_caught"] == n_true)] if n_true else df
            clean = ok[ok["false_raised"] == 0]
            pick = clean if len(clean) else ok
            pick = pick[pick["per_day"] <= target_per_day] if (pick["per_day"] <= target_per_day).any() else pick
            if len(pick):
                rec = float(pick["threshold"].iloc[0])
                why = ("" if len(clean) else "no threshold tried both catches the real events and stays quiet on the "
                       "false alarms; ") + (f"catches {int(pick['true_caught'].iloc[0])}/{n_true} real events, raises "
                       f"{int(pick['false_raised'].iloc[0])}/{n_false} labelled false alarms, "
                       f"{pick['per_day'].iloc[0]:.2f} alerts/day")
        else:
            ok = df[df["per_day"] <= target_per_day]
            if len(ok):
                rec = float(ok["threshold"].iloc[0])
                why = f"lowest threshold at or under {target_per_day:g} alert/day ({ok['per_day'].iloc[0]:.2f}/day)"
            else:
                why = f"every threshold tried raises more than {target_per_day:g} alert/day: try higher ones"
    return Backtest(name, current, float(days), s, df, labs, rec, why)


def threshold_grid(score: pd.Series, current: float | None = None, n: int = 8) -> list[float]:
    """Thresholds worth trying: around the current one, else across the upper quantiles of the score."""
    s = pd.to_numeric(score, errors="coerce").dropna()
    if current is not None and np.isfinite(current) and current > 0:
        return [round(current * f, 4) for f in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0)][:n]
    if s.empty:
        return [1.0]
    qs = np.quantile(s, [0.9, 0.95, 0.98, 0.99, 0.995, 0.999, 0.9995, 1.0])
    return sorted({float(np.round(q, 4)) for q in qs})[:n]


def backtest_detector(df: pd.DataFrame, detector: str | dict, thresholds: list[float] | None = None,
                      train_fraction: float | None = 0.3, labels: list[dict] | None = None,
                      target_per_day: float = 1.0, events: dict | None = None) -> Backtest:
    """Fit ``detector`` on the first ``train_fraction`` of ``df``, score the rest, and sweep thresholds."""
    from .pipeline import Pipeline

    cfg = detector if isinstance(detector, dict) and "detector" in detector else {"detector": detector}
    if events:
        cfg = {**cfg, "events": events}
    pipe = Pipeline.from_config(cfg)
    n = int(len(df) * train_fraction) if train_fraction else 0
    if n:
        pipe.fit(df.iloc[:n])
    elif pipe.detector.requires_fit:
        pipe.fit(df)
    test = df.iloc[n:] if n else df
    res = pipe.detect(test)
    cur = float(res.threshold) if isinstance(res.threshold, (int, float, np.floating)) else None
    name = cfg["detector"] if isinstance(cfg["detector"], str) else cfg["detector"].get("name", "detector")
    return sweep(res.max_score, thresholds or threshold_grid(res.max_score, cur), labels,
                 merge_gap=pipe.events.get("merge_gap"), min_duration=pipe.events.get("min_duration"),
                 target_per_day=target_per_day, current=cur, name=str(name))


def backtest_monitor(asset: Any, entry: Any, raw: pd.DataFrame, store: Any, log: EventLog | None = None,
                     thresholds: list[float] | None = None, target_per_day: float = 1.0) -> Backtest:
    """Re-score history with a registered monitor's fitted model and sweep its threshold, using the labels on its
    events (from ``sigint alerts label``) and on the monitor itself."""
    from .state import Monitor

    res, _ = rescore(asset, entry, raw, store)
    mon = Monitor(entry.monitor_id, store=store)
    labels = [dict(lab) for lab in mon.state.get("labels", [])]
    if log is not None:
        seen = {(lab["start"], lab["end"]) for lab in labels}
        labels += [{"start": r.start, "end": r.end, "label": r.label} for r in log.query(asset=asset.id,
                   monitor=entry.name) if r.label and (r.start, r.end) not in seen]
    cur = float(res.threshold) if isinstance(res.threshold, (int, float, np.floating)) else None
    ev = mon.pipeline.events or {}
    return sweep(res.max_score, thresholds or threshold_grid(res.max_score, cur), labels,
                 merge_gap=ev.get("merge_gap"), min_duration=ev.get("min_duration"),
                 target_per_day=target_per_day, current=cur, name=f"{asset.id} / {entry.name}")


def apply_threshold(registry: Any, store: Any, asset_id: str, monitor: str, value: float) -> None:
    """Save ``value`` as the monitor's threshold (and on the asset record, so ``assets show`` lists it)."""
    from .state import Monitor

    a = registry.get(asset_id)
    entry = next((m for m in a.monitors if m.name == monitor), None) if a else None
    if entry is None:
        raise KeyError(f"{asset_id} has no monitor {monitor!r}")
    mon = Monitor(entry.monitor_id, store=store)
    mon.pipeline.threshold = float(value)
    mon.save()
    entry.threshold = float(value)
    registry.put(a)


# ---------------------------------------------------------------------------- runner health
def health(registry: Any, runs: list[dict], log: EventLog | None = None, now: Any = None,
           stale_after: str = "6h") -> dict[str, Any]:
    """Scheduler and per-asset health from the registry, the run log (newest first) and the event log."""
    now = _ts(now) if now is not None else pd.Timestamp.now(tz="UTC")
    stale = pd.Timedelta(stale_after)
    sched: dict[str, Any] = {"runs": len(runs), "state": "never run"}
    if runs:
        last = _ts(runs[0]["started"])
        every = next((r.get("every") for r in runs if r.get("every")), None)
        if every is None and len(runs) > 2:
            gaps = pd.Series([_ts(a["started"]) - _ts(b["started"]) for a, b in zip(runs, runs[1:])])
            every = gaps.median()
        step = pd.Timedelta(every) if every is not None else None
        age = now - last
        missed = int(age / step) - 1 if step is not None and step > pd.Timedelta(0) else 0
        state = "on schedule" if step is None or missed < 1 else f"overdue: {missed} run{'s' if missed > 1 else ''} missed"
        if step is None:
            state = "manual runs"
        fails = [r for r in runs[:20] if r.get("failed")]
        sched = {"runs": len(runs), "last": str(last), "age": age, "every": step, "missed": max(0, missed),
                 "state": state, "source": runs[0].get("source"), "seconds": [r.get("seconds", 0) for r in runs[:40]],
                 "events": [r.get("events", 0) for r in runs[:40]], "failed_runs": len(fails),
                 "last_seconds": runs[0].get("seconds")}
    last_row: dict[str, dict] = {}
    for r in runs:
        for row in r.get("rows", []):
            last_row.setdefault(row["asset"], {**row, "run": r["started"]})
    open_by = {}
    day_by = {}
    if log is not None:
        for e in log.all():
            open_by[e.asset] = open_by.get(e.asset, 0) + int(e.open)
            if (_ts(e.end) or now) >= now - pd.Timedelta("1D"):
                day_by[e.asset] = day_by.get(e.asset, 0) + 1
    assets = []
    for a in registry.all():
        row = last_row.get(a.id, {})
        last_data = _ts(a.last_data) if a.last_data else None
        lag = now - last_data if last_data is not None else None
        errs = sum(m.status == "error" for m in a.monitors) + int((a.last_run or {}).get("errors", 0) or 0)
        if a.status == "paused":
            state = "paused"
        elif row.get("read_error"):
            state = "read failing"
        elif errs:
            state = "monitor errors"
        elif lag is not None and lag > stale or row.get("stale"):
            state = "stale"
        elif last_data is None:
            state = "waiting for data"
        else:
            state = "ok"
        assets.append({"asset": a.id, "status": a.status, "state": state, "last_data": last_data, "lag": lag,
                       "last_run": (a.last_run or {}).get("at"), "cursor": a.cursor,
                       "monitors": len(a.monitors), "fitted": sum(m.status == "fitted" for m in a.monitors),
                       "errors": errs, "read_error": row.get("read_error"), "rows_read": row.get("rows_read"),
                       "open_events": open_by.get(a.id, 0), "events_24h": day_by.get(a.id, 0)})
    counts: dict[str, int] = {}
    for x in assets:
        counts[x["state"]] = counts.get(x["state"], 0) + 1
    return {"now": now, "scheduler": sched, "assets": assets, "counts": counts, "stale_after": stale}
