"""The event log: every event Sigint's scheduled monitors found, kept between runs.

A monitor's state keeps only what it needs to score the next batch, so without this the events of a run are counted
and forgotten. :class:`EventLog` keeps them at the same store URL as the assets (table ``events``), one record per
event and monitor:

* an event that is still flagged at the end of a run stays **open**, and the next run extends it instead of starting
  a new one (so a fault that spans two runs is one event);
* each record carries its peak score, threshold, severity, the asset's tags and the monitor that found it;
* people can **label** an event ``true`` (a real problem), ``false`` (a false alarm) or ``known`` (expected, e.g.
  planned work). The label is also written to the monitor's own feedback, where
  :meth:`~sigint.state.Monitor.tune_threshold` and the console's Tune tab use it.

What Sigint does not keep here, by design: who was told, who acknowledged, tickets. Those belong downstream (see
*The boundary*); the sinks hand each opened, escalated and closed event over to them.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from .alerts import Alert, severity_of
from .state import StateStore, make_store

LABELS = ("true", "false", "known")
_RANK = {"low": 0, "medium": 1, "high": 2}


@dataclass
class EventRecord:
    id: str
    asset: str
    monitor: str
    monitor_id: str
    start: str
    end: str
    peak_score: float
    peak_time: str | None = None
    threshold: float | None = None
    severity: str = "medium"
    detector: str | None = None
    kind: str | None = None
    tags: list[str] = field(default_factory=list)
    points: int = 0
    open: bool = False
    first_seen: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    label: str | None = None
    label_note: str = ""
    labelled_at: float | None = None

    @property
    def duration(self) -> pd.Timedelta:
        try:
            return pd.Timestamp(self.end) - pd.Timestamp(self.start)
        except (TypeError, ValueError):
            return pd.Timedelta(0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> EventRecord:
        from dataclasses import fields

        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    def to_alert(self, transition: str) -> Alert:
        what = f"{self.asset} / {self.monitor}"
        msg = (f"{'cleared' if transition == 'close' else 'anomaly'} on {what}: peak score {self.peak_score:.2f}"
               + (f" (threshold {self.threshold:.2f})" if self.threshold is not None else ""))
        return Alert(id=self.id, source=what, kind="anomaly", transition=transition, severity=self.severity,
                     start=self.start, end=None if self.open else self.end, peak_score=float(self.peak_score),
                     threshold=self.threshold, message=msg,
                     details={"asset": self.asset, "monitor": self.monitor, "tags": self.tags, "label": self.label})


def _key(asset: str, monitor: str, start: Any) -> str:
    return hashlib.sha1(f"{asset}|{monitor}|{start}".encode()).hexdigest()[:10]


def _ts(v: Any) -> pd.Timestamp | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    t = pd.Timestamp(v)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


class EventLog:
    """Events per asset and monitor, at a state store URL (``EventLog.from_url("sqlite:///state.db")``).

    Parameters
    ----------
    merge_gap: a new event that starts within this long of the end of the same monitor's last event extends it.
    keep:      records kept; the oldest are dropped beyond this.
    sinks:     where opened, escalated and closed events are sent (see :func:`sigint.alerts.sink_from_url`).
    """

    def __init__(self, store: StateStore, merge_gap: str = "1h", keep: int = 20000, sinks: list | None = None):
        self.store, self.merge_gap, self.keep = store, pd.Timedelta(merge_gap), keep
        self.sinks = list(sinks or [])
        self._lock = threading.Lock()

    @classmethod
    def from_url(cls, url: str | None, **kw) -> EventLog:
        return cls(make_store(url, namespace="events"), **kw)

    # ------------------------------------------------------------------ reading
    def all(self) -> list[EventRecord]:
        out = []
        for k in self.store.keys():
            raw = self.store.get(k)
            if raw is not None:
                out.append(EventRecord.from_dict(json.loads(raw)))
        return out

    def get(self, event_id: str) -> EventRecord | None:
        """One record by id, or by a unique prefix of it (as short as git's)."""
        raw = self.store.get(event_id)
        if raw is not None:
            return EventRecord.from_dict(json.loads(raw))
        hits = [k for k in self.store.keys() if k.startswith(event_id)] if len(event_id) >= 4 else []
        if len(hits) == 1:
            return self.get(hits[0])
        return None

    def query(self, asset: str | list[str] | None = None, since: Any = None, severity: str | None = None,
              label: str | None = None, open_only: bool = False, monitor: str | None = None,
              limit: int | None = None) -> list[EventRecord]:
        """Events, newest first. ``since`` is a timestamp or a duration back from now (``"7D"``);
        ``label="none"`` keeps the unlabelled ones; ``severity`` is a minimum."""
        recs = self.all()
        if asset:
            ids = {asset} if isinstance(asset, str) else set(asset)
            recs = [r for r in recs if r.asset in ids]
        if monitor:
            recs = [r for r in recs if r.monitor == monitor]
        if since is not None:
            try:
                cut = pd.Timestamp.now(tz="UTC") - pd.Timedelta(since)
            except ValueError:
                cut = _ts(since)
            recs = [r for r in recs if (_ts(r.end) or _ts(r.start)) >= cut]
        if severity:
            recs = [r for r in recs if _RANK.get(r.severity, 0) >= _RANK[severity]]
        if label:
            recs = [r for r in recs if (r.label or "none") == label]
        if open_only:
            recs = [r for r in recs if r.open]
        recs.sort(key=lambda r: (_ts(r.start), r.peak_score), reverse=True)
        return recs[:limit] if limit else recs

    def frame(self, recs: list[EventRecord] | None = None) -> pd.DataFrame:
        recs = self.all() if recs is None else recs
        return pd.DataFrame([r.to_dict() for r in recs])

    # ------------------------------------------------------------------ writing
    def put(self, rec: EventRecord) -> None:
        rec.updated = time.time()
        self.store.put(rec.id, json.dumps(rec.to_dict(), default=str).encode())

    def record(self, asset: str, monitor: Any, events: pd.DataFrame | None, threshold: Any = None,
               tags: list[str] | None = None, through: Any = None, notify: bool = True
               ) -> list[tuple[str, EventRecord]]:
        """Add one monitor's events from one run. ``through`` is the last timestamp scored: an event that reaches
        it is left open. Returns the transitions, ``("open" | "escalate" | "close", record)``, already sent to
        the sinks (unless ``notify`` is False: a provisional monitor's events are kept but not sent)."""
        name, mid = getattr(monitor, "name", str(monitor)), getattr(monitor, "monitor_id", str(monitor))
        thr = float(threshold) if isinstance(threshold, (int, float, np.floating)) and np.isfinite(threshold) else None
        through_t = _ts(through)
        out: list[tuple[str, EventRecord]] = []
        with self._lock:
            mine = [r for r in self.all() if r.asset == asset and r.monitor == name]
            last = max(mine, key=lambda r: _ts(r.end)) if mine else None
            rows = [] if events is None or len(events) == 0 else events.sort_values("start").to_dict("records")
            for e in rows:
                start, end = _ts(e["start"]), _ts(e["end"])
                peak = float(e.get("peak_score", np.nan))
                peak = 0.0 if not np.isfinite(peak) else peak
                still = through_t is not None and end >= through_t
                if last is not None and (last.open or start - _ts(last.end) <= self.merge_gap) \
                        and start >= _ts(last.start):
                    rec, before = last, last.severity
                    rec.end = str(max(end, _ts(rec.end)))
                    rec.points += int(e.get("n_points", 0) or 0)
                    if peak > rec.peak_score:
                        rec.peak_score, rec.peak_time = peak, str(e.get("peak_time"))
                    rec.severity = severity_of(rec.peak_score, thr if thr is not None else rec.threshold)
                    rec.threshold = thr if thr is not None else rec.threshold
                    was_open, rec.open = rec.open, still
                    if _RANK[rec.severity] > _RANK[before]:
                        out.append(("escalate", rec))
                    if was_open and not still:
                        out.append(("close", rec))
                else:
                    if last is not None and last.open:  # it ended in a gap we did not see flagged
                        last.open = False
                        self.put(last)
                        out.append(("close", last))
                    rec = EventRecord(id=_key(asset, name, start), asset=asset, monitor=name, monitor_id=mid,
                                      start=str(start), end=str(end), peak_score=peak,
                                      peak_time=str(e.get("peak_time")), threshold=thr,
                                      severity=severity_of(peak, thr), detector=getattr(monitor, "detector", None),
                                      kind=getattr(monitor, "kind", None), tags=list(tags or []),
                                      points=int(e.get("n_points", 0) or 0), open=still)
                    out.append(("open", rec))
                    if not still:
                        out.append(("close", rec))
                self.put(rec)
                last = rec
            if not rows and last is not None and last.open and through_t is not None:
                last.open = False  # a whole run without flags closes it
                self.put(last)
                out.append(("close", last))
            self._prune()
        if notify:
            self._emit(out)
        return out

    def set_label(self, event_id: str, label: str | None, note: str = "", monitor_store: StateStore | None = None
                  ) -> EventRecord:
        """Label an event ``true``, ``false`` or ``known`` (``None`` clears it). With ``monitor_store`` the label is
        also given to the monitor, for threshold tuning."""
        if label is not None and label not in LABELS:
            raise ValueError(f"label must be one of {LABELS}")
        rec = self.get(event_id)
        if rec is None:
            raise KeyError(event_id)
        rec.label, rec.label_note, rec.labelled_at = label, note, time.time() if label else None
        self.put(rec)
        if label and monitor_store is not None and monitor_store.get(rec.monitor_id) is not None:
            from .state import Monitor

            Monitor(rec.monitor_id, store=monitor_store).label(rec.start, rec.end, label, note, peak=rec.peak_score)
        return rec

    def similar(self, rec: EventRecord, n: int = 5, signatures: dict[str, dict[str, float]] | None = None
                ) -> list[tuple[EventRecord, float]]:
        """Past events most like ``rec``: the same asset first, then the same monitor elsewhere.

        With ``signatures`` (event id -> {tag: z}), similarity is the cosine of the tag-deviation patterns;
        otherwise it compares monitor, peak and duration."""
        others = [r for r in self.all() if r.id != rec.id and _ts(r.start) < _ts(rec.start)
                  and (r.asset == rec.asset or r.monitor == rec.monitor)]
        out = []
        for r in others:
            if signatures and rec.id in signatures and r.id in signatures:
                a, b = signatures[rec.id], signatures[r.id]
                keys = sorted(set(a) | set(b))
                va, vb = np.array([a.get(k, 0.0) for k in keys]), np.array([b.get(k, 0.0) for k in keys])
                den = np.linalg.norm(va) * np.linalg.norm(vb)
                s = float(va @ vb / den) if den else 0.0
            else:
                s = 0.5 * (r.monitor == rec.monitor) + 0.2 * (r.asset == rec.asset)
                if rec.peak_score and r.peak_score:
                    s += 0.15 * min(r.peak_score, rec.peak_score) / max(r.peak_score, rec.peak_score)
                d0, d1 = rec.duration.total_seconds(), r.duration.total_seconds()
                s += 0.15 * (min(d0, d1) / max(d0, d1) if max(d0, d1) > 0 else 1.0)
            out.append((r, round(s, 3)))
        out.sort(key=lambda x: x[1], reverse=True)
        return out[:n]

    def _prune(self) -> None:
        keys = self.store.keys()
        if len(keys) <= self.keep:
            return
        recs = sorted(self.all(), key=lambda r: _ts(r.end))
        for r in recs[: len(recs) - self.keep]:
            self.store.delete(r.id)

    def _emit(self, transitions: list[tuple[str, EventRecord]]) -> None:
        from .alerts import log

        for tr, rec in transitions:
            a = rec.to_alert(tr)
            for sink in self.sinks:
                try:
                    sink.send(a)
                except Exception as e:  # a broken sink must never stop monitoring
                    log.warning("sink %s failed: %s", type(sink).__name__, e)
