"""Persist detector state per series so batch and streaming runs can resume.

A :class:`Monitor` binds one *series id* (a tag, or an asset's group of tags)
to a :class:`~sigint.pipeline.Pipeline` and a :class:`StateStore`. Each call
to :meth:`Monitor.process` with new data:

1. loads the saved state (fitted detector, online filter state, a short tail
   of raw history and a high-water mark),
2. drops points already processed (safe to re-send overlapping windows -
   idempotent),
3. scores only the new points - batch detectors get the saved tail as context,
   streaming detectors continue from their saved state,
4. saves the new state.

State is saved in sigint's versioned, pickle-free format
(:mod:`sigint.serialization`), so a shared store cannot be used to run code and
a library upgrade does not silently break saved monitors. Older pickled state
is refused unless you opt in; :func:`migrate_store` converts a trusted store.

So a nightly batch job, a 1-minute polling loop and a streaming service can
all share the same state, and a restart loses nothing.

Stores: :class:`MemoryStore`, :class:`FileStore` (directory of files),
:class:`SQLiteStore` (single file, safe for multiple processes on one host),
:class:`RedisStore` (shared across hosts; needs ``redis``).
"""

from __future__ import annotations

import os
import re
import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import serialization
from .base import DetectionResult, StreamingDetector
from .pipeline import Pipeline
from .thresholds import AlertRateThreshold


class StateStore:
    def get(self, key: str) -> bytes | None:  # pragma: no cover - interface
        raise NotImplementedError

    def put(self, key: str, value: bytes) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def delete(self, key: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def keys(self) -> list[str]:  # pragma: no cover - interface
        raise NotImplementedError

    # ------------------------------------------------------------------ leases
    # A lease is a short-lived claim on a name (for example one asset) so that two processes sharing a store
    # (the console's scheduler and ``sigint serve``, or several fleet workers) never run the same work at once
    # and overwrite each other's monitor state. Leases live apart from ``keys()``. Every store shared between
    # processes overrides these with an atomic version; the in-process fallback below only guards threads.

    def acquire(self, name: str, owner: str, ttl: float) -> bool:
        """Claim ``name`` for ``owner`` for ``ttl`` seconds. True if claimed (or already ours)."""
        with _fallback_lock:
            held = _fallback_leases.get((id(self), name))
            now = time.time()
            if held and held[0] != owner and held[1] > now:
                return False
            _fallback_leases[(id(self), name)] = (owner, now + ttl)
            return True

    def release(self, name: str, owner: str) -> None:
        with _fallback_lock:
            held = _fallback_leases.get((id(self), name))
            if held and held[0] == owner:
                _fallback_leases.pop((id(self), name), None)

    def holder(self, name: str) -> str | None:
        """Who holds ``name`` now, if anyone."""
        with _fallback_lock:
            held = _fallback_leases.get((id(self), name))
            return held[0] if held and held[1] > time.time() else None

    @contextmanager
    def lease(self, name: str, ttl: float = 900.0, owner: str | None = None):
        """``with store.lease("asset/COMP-101") as ok:`` - ``ok`` is False when another owner holds it."""
        owner = owner or lease_owner()
        ok = self.acquire(name, owner, ttl)
        try:
            yield ok
        finally:
            if ok:
                self.release(name, owner)


_fallback_lock = threading.Lock()
_fallback_leases: dict[tuple[int, str], tuple[str, float]] = {}


def _like(t: pd.Timestamp, idx: pd.DatetimeIndex) -> pd.Timestamp:
    """``t`` in the time zone (or naivety) of ``idx``."""
    tz = getattr(idx, "tz", None)
    if tz is not None:
        return t.tz_localize(tz) if t.tzinfo is None else t.tz_convert(tz)
    return t.tz_convert("UTC").tz_localize(None) if t.tzinfo is not None else t


def _drift_reference(pipeline: Pipeline, df: pd.DataFrame) -> Any:
    """Drift reference: the inputs (and, for batch detectors, scores) a model was fitted on. Best-effort."""
    try:
        from .drift import DriftMonitor
        from .preprocessing import operating_mask

        df = df[operating_mask(df, pipeline.operating)]
        inputs = df[p_cols] if (p_cols := pipeline.columns) else df
        ref_scores = None
        if not isinstance(pipeline.detector, StreamingDetector):
            sc = pipeline.score_preprocessed(df)
            ref_scores = sc.max(axis=1) if isinstance(sc, pd.DataFrame) else sc
        thr = pipeline.current_threshold if isinstance(pipeline.current_threshold, (int, float)) \
            else pipeline.detector.default_threshold
        return DriftMonitor().fit(inputs, ref_scores, thr)
    except Exception:
        return None


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float, np.floating)) else None


def lease_owner() -> str:
    """This process and thread, as a lease owner name."""
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


class MemoryStore(StateStore):
    def __init__(self):
        self._d: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            return self._d.get(key)

    def put(self, key, value):
        with self._lock:
            self._d[key] = value

    def delete(self, key):
        with self._lock:
            self._d.pop(key, None)

    def keys(self):
        return list(self._d)


class FileStore(StateStore):
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _p(self, key: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_." else f"%{ord(ch):02x}" for ch in key)
        return self.dir / f"{safe}.state"

    def get(self, key):
        p = self._p(key)
        return p.read_bytes() if p.exists() else None

    def put(self, key, value):
        p = self._p(key)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(value)
        tmp.replace(p)  # atomic

    def delete(self, key):
        self._p(key).unlink(missing_ok=True)

    def keys(self):
        import urllib.parse

        return sorted(urllib.parse.unquote(p.stem) for p in self.dir.glob("*.state"))

    def _lease_path(self, name: str) -> Path:
        d = self.dir / "_leases"
        d.mkdir(exist_ok=True)
        return d / (self._p(name).stem + ".lock")

    def _read_lease(self, p: Path) -> tuple[str, float] | None:
        try:
            owner, _, exp = p.read_text().rpartition("|")
            return owner, float(exp)
        except (OSError, ValueError):
            return None

    def acquire(self, name, owner, ttl):
        p = self._lease_path(name)
        for _ in range(3):
            held = self._read_lease(p) if p.exists() else None
            if held is not None:
                if held[0] == owner or held[1] <= time.time():
                    p.unlink(missing_ok=True)  # ours (renew) or expired: take it over below
                else:
                    return False
            try:
                fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue  # someone else got there first: look again
            with os.fdopen(fd, "w") as f:
                f.write(f"{owner}|{time.time() + ttl}")
            return True
        return False

    def release(self, name, owner):
        p = self._lease_path(name)
        held = self._read_lease(p) if p.exists() else None
        if held and held[0] == owner:
            p.unlink(missing_ok=True)

    def holder(self, name):
        p = self._lease_path(name)
        held = self._read_lease(p) if p.exists() else None
        return held[0] if held and held[1] > time.time() else None


class SQLiteStore(StateStore):
    def __init__(self, path: str | Path = "sigint_state.db", table: str = "state"):
        if not table.isidentifier():
            raise ValueError(f"invalid table name {table!r}")
        self.path = str(path)
        self.table = table
        with self._conn() as c:
            c.execute(f"CREATE TABLE IF NOT EXISTS {table} (key TEXT PRIMARY KEY, value BLOB, updated REAL)")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def get(self, key):
        with self._conn() as c:
            row = c.execute(f"SELECT value FROM {self.table} WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key, value):
        with self._conn() as c:
            c.execute(f"INSERT OR REPLACE INTO {self.table} VALUES (?,?,?)", (key, value, time.time()))

    def delete(self, key):
        with self._conn() as c:
            c.execute(f"DELETE FROM {self.table} WHERE key=?", (key,))

    def keys(self):
        with self._conn() as c:
            return [r[0] for r in c.execute(f"SELECT key FROM {self.table} ORDER BY key")]

    def _lease_conn(self):
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.execute("CREATE TABLE IF NOT EXISTS _leases (name TEXT PRIMARY KEY, owner TEXT, expires REAL)")
        return c

    def acquire(self, name, owner, ttl):
        c = self._lease_conn()
        try:
            c.execute("BEGIN IMMEDIATE")  # one writer at a time across processes
            now = time.time()
            row = c.execute("SELECT owner, expires FROM _leases WHERE name=?", (name,)).fetchone()
            if row and row[0] != owner and row[1] > now:
                c.execute("COMMIT")
                return False
            c.execute("INSERT OR REPLACE INTO _leases VALUES (?,?,?)", (name, owner, now + ttl))
            c.execute("COMMIT")
            return True
        finally:
            c.close()

    def release(self, name, owner):
        c = self._lease_conn()
        try:
            c.execute("DELETE FROM _leases WHERE name=? AND owner=?", (name, owner))
        finally:
            c.close()

    def holder(self, name):
        c = self._lease_conn()
        try:
            row = c.execute("SELECT owner, expires FROM _leases WHERE name=?", (name,)).fetchone()
        finally:
            c.close()
        return row[0] if row and row[1] > time.time() else None


class RedisStore(StateStore):  # pragma: no cover - needs a server
    def __init__(self, url: str = "redis://localhost:6379/0", prefix: str = "sigint:"):
        import redis

        self.r = redis.Redis.from_url(url)
        self.prefix = prefix

    def get(self, key):
        return self.r.get(self.prefix + key)

    def put(self, key, value):
        self.r.set(self.prefix + key, value)

    def delete(self, key):
        self.r.delete(self.prefix + key)

    def keys(self):
        return [k.decode()[len(self.prefix):] for k in self.r.scan_iter(self.prefix + "*")]

    def acquire(self, name, owner, ttl):
        k = "sigint-lease:" + name
        if self.r.set(k, owner, nx=True, px=int(ttl * 1000)):
            return True
        if (self.r.get(k) or b"").decode() == owner:  # ours: renew
            self.r.pexpire(k, int(ttl * 1000))
            return True
        return False

    def release(self, name, owner):
        # delete only if still ours, atomically
        self.r.eval("if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0",
                    1, "sigint-lease:" + name, owner)

    def holder(self, name):
        v = self.r.get("sigint-lease:" + name)
        return v.decode() if v else None


def make_store(url: str | None, namespace: str | None = None) -> StateStore:
    """``memory://``, ``file:///path/dir``, ``sqlite:///path.db`` or ``redis://host:6379/0``.

    ``namespace`` keeps a second kind of record (for example the asset registry) apart from monitor
    state at the same URL: its own SQLite table, sub-directory or Redis key prefix, so
    ``store.keys()`` on the monitor store never lists it.
    """
    if namespace is not None and not namespace.isidentifier():
        raise ValueError(f"invalid namespace {namespace!r}")
    if not url or url.startswith("memory"):
        return MemoryStore()
    if url.startswith("sqlite:///"):
        return SQLiteStore(url[len("sqlite:///"):], table=namespace or "state")
    if url.startswith("redis://") or url.startswith("rediss://"):
        return RedisStore(url, prefix=f"sigint-{namespace}:" if namespace else "sigint:")
    path = url[len("file://"):] if url.startswith("file://") else url
    return FileStore(Path(path) / f"_{namespace}" if namespace else path)


def migrate_store(store: StateStore) -> dict[str, str]:
    """Rewrite every legacy pickled monitor in a *trusted* store in the versioned format.

    Returns ``{series_id: "migrated" | "current" | "failed: ..."}``. Only run this on a
    store whose contents you trust: it loads the old pickles to convert them.
    """
    out = {}
    for key in store.keys():
        raw = store.get(key)
        if raw is None:
            continue
        if not serialization.is_legacy_pickle(raw):
            out[key] = "current"
            continue
        try:
            store.put(key, serialization.dumps(serialization.loads(raw, allow_pickle=True)))
            out[key] = "migrated"
        except Exception as e:  # report and carry on with the rest
            out[key] = f"failed: {e!r}"[:200]
    return out


class Monitor:
    """Stateful, resumable anomaly monitoring of one series id.

    Parameters
    ----------
    series_id:  key in the store (e.g. ``"COMP-101"`` or a PI path).
    pipeline:   a :class:`Pipeline`, a pipeline config dict, or a detector spec.
                Only used the first time; afterwards the stored pipeline wins
                (pass ``reset=True`` to replace it).
    store:      a :class:`StateStore` (default in-memory).
    lookback:   raw history kept as context for batch detectors (count or
                duration). Defaults to twice the detector's window.
    fit_on_first: fit the detector on the first batch it sees when it needs fitting
                (otherwise call :meth:`fit` explicitly with known-good data).
    alerts:     ``AlertManager`` options (e.g. ``{"clear_after": "15min"}``) to turn
                results into open/escalate/close alerts; state is persisted.
    sinks:      where alerts go (not persisted - pass them on every construction).
    keep_recent: rows of recent inputs/scores kept for drift checks and threshold tuning.
    settle:     allowed lateness (count of rows or a duration such as ``"15min"``). Rows
                newer than the latest raw timestamp minus ``settle`` are held back
                until a later call, so values a historian delivers late (PI interface
                buffering after a comms outage, slow tags beside fast ones) are scored
                with the rest. Raw values older than what was already scored are only
                used as context and counted in ``details["late_points"]``.
    max_wait:   how long to hold back new rows while one of the monitor's tags is behind the
                others (default ``"1h"``, the runner's re-read overlap; ``None`` turns it off).
                A tag is behind when its newest value is older than the newest value of any
                watched tag by more than 1.5 times that tag's own usual update interval, so a
                slow-polled tag (hourly, daily) never holds anything back, but a fast tag whose
                interface is buffering does. Rows are scored once every tag has caught up, or
                once they are ``max_wait`` old, whichever comes first. ``details["waiting_on"]``
                names the tags being waited for.

    Also: :meth:`drift_report` (is the model still valid?), :meth:`add_maintenance`
    (suppress scoring in a window), :meth:`label` + :meth:`tune_threshold`
    (feedback from operators/agents).
    """

    def __init__(self, series_id: str, pipeline: Any = None, store: StateStore | None = None,
                 lookback: Any = None, fit_on_first: bool = True, reset: bool = False,
                 alerts: dict | None = None, sinks: list | None = None, keep_recent: int = 5000,
                 allow_pickle: bool | None = None, settle: Any = None, max_wait: Any = "1h"):
        self.series_id = series_id
        self.store = store or MemoryStore()
        self.fit_on_first = fit_on_first
        self.sinks = sinks or []
        self.keep_recent = keep_recent
        raw = None if reset else self.store.get(series_id)
        if raw is not None:
            self.state = serialization.loads(raw, allow_pickle=allow_pickle)
            if serialization.is_legacy_pickle(raw):
                self.store.put(series_id, serialization.dumps(self.state))  # migrate on first trusted load
        else:
            if pipeline is None:
                raise ValueError(f"no saved state for {series_id!r}; a pipeline is required")
            if not isinstance(pipeline, Pipeline):
                pipeline = Pipeline.from_config(pipeline) if isinstance(pipeline, dict) and "detector" in pipeline \
                    else Pipeline(detector=pipeline)
            self.state = {
                "pipeline": pipeline,
                "tail": None,
                "watermark": None,
                "lookback": lookback if lookback is not None else pipeline.lookback,
                "n_processed": 0,
                "created": time.time(),
                "updated": None,
            }
        self.state.setdefault("labels", [])
        self.state.setdefault("recent", None)
        self.state.setdefault("drift", None)
        self.state.setdefault("shadow", None)
        self.state.setdefault("calib", None)
        if settle is not None:
            self.state["settle"] = settle
        self.state.setdefault("settle", None)
        if "max_wait" not in self.state or max_wait != "1h":
            self.state["max_wait"] = max_wait
        if alerts is not None and self.state.get("alert_cfg") != alerts:
            self.state["alert_cfg"] = alerts
            self.state.setdefault("alert_state", {})

    @property
    def pipeline(self) -> Pipeline:
        return self.state["pipeline"]

    def save(self) -> None:
        self.state["updated"] = time.time()
        self.store.put(self.series_id, serialization.dumps(self.state))

    @contextmanager
    def _hold(self, wait: float = 30.0):
        """Hold this monitor's lease while changing its state, so a label or tune made in the console and a
        scheduled run in another process can't overwrite each other. Waits up to ``wait`` seconds."""
        name, owner, t0 = f"monitor/{self.series_id}", lease_owner(), time.time()
        while not self.store.acquire(name, owner, ttl=max(120.0, wait * 4)):
            if time.time() - t0 > wait:
                raise RuntimeError(f"monitor {self.series_id!r} is busy in another process "
                                   f"({self.store.holder(name)}); try again")
            time.sleep(0.2)
        try:
            yield
        finally:
            self.store.release(name, owner)

    def _reload(self) -> None:
        """Pick up changes another process saved since this monitor was loaded (call under ``_hold``)."""
        raw = self.store.get(self.series_id)
        if raw is not None:
            fresh = serialization.loads(raw)
            if (fresh.get("updated") or 0) > (self.state.get("updated") or 0):
                for k in ("settle", "max_wait", "alert_cfg"):
                    if k in self.state:
                        fresh[k] = self.state[k]
                fresh.setdefault("labels", [])
                fresh.setdefault("recent", None)
                self.state = fresh

    def fit(self, X: pd.Series | pd.DataFrame) -> Monitor:
        with self._hold():
            return self._fit(X)

    def _fit(self, X: pd.Series | pd.DataFrame) -> Monitor:
        """Fit on known-good history. Also primes the context tail and sets the high-water
        mark to the end of ``X`` (streaming state has already consumed it)."""
        raw = X.to_frame(X.name or "value") if isinstance(X, pd.Series) else X
        raw = raw.sort_index()
        train = raw
        real = [lab for lab in self.state.get("labels", []) if lab.get("label") == "true"]
        if real and isinstance(raw.index, pd.DatetimeIndex):  # never learn a confirmed fault as normal
            drop = np.zeros(len(raw), dtype=bool)
            for lab in real:
                a, b = _like(pd.Timestamp(lab["start"]), raw.index), _like(pd.Timestamp(lab["end"]), raw.index)
                drop |= np.asarray((raw.index >= a) & (raw.index <= b))
            if drop.any() and (~drop).sum() >= 0.5 * len(raw):
                train = raw[~drop]
        self.pipeline.fit(train)
        df = self.pipeline.preprocess(raw)
        if len(df):
            if self.pipeline.resample:
                last_raw = raw.dropna(how="all").index.max()
                df = df[df.index + pd.Timedelta(self.pipeline.resample["freq"]) <= last_raw]
            self.state["watermark"] = df.index[-1] if len(df) else None
        self.state["tail"] = self._trim(raw, self.state["watermark"])
        self.state["drift"] = _drift_reference(self.pipeline, df)
        self.state["recent"] = None
        self.save()
        return self

    # ------------------------------------------------------------------ feedback, maintenance, drift
    def add_maintenance(self, start: Any, end: Any, note: str = "") -> None:
        with self._hold():
            self._reload()
            return self._add_maintenance(start, end, note)

    def _add_maintenance(self, start: Any, end: Any, note: str = "") -> None:
        """Suppress scoring (scores = 0) between start and end - planned work, known outages."""
        self.pipeline.suppress = [*(self.pipeline.suppress or []), {"start": str(start), "end": str(end),
                                                                     "note": note}]
        self.save()

    def label(self, start: Any, end: Any, label: str, note: str = "", peak: float | None = None) -> None:
        with self._hold():
            self._reload()
            return self._label(start, end, label, note, peak)

    def _label(self, start: Any, end: Any, label: str, note: str = "", peak: float | None = None) -> None:
        """Record feedback on an event: ``true`` (real), ``false`` (false alarm) or ``known`` (expected).

        The event's peak score is kept with the label (``peak``, or read from recent scores), so the label still
        counts in :meth:`tune_threshold` after those scores have aged out."""
        if label not in ("true", "false", "known"):
            raise ValueError("label must be 'true', 'false' or 'known'")
        if peak is None:
            peak = self._peak_in(start, end)
        self.state["labels"].append({"start": str(start), "end": str(end), "label": label, "note": note,
                                     "at": time.time(), "peak": None if peak is None else float(peak)})
        self.save()

    def _peak_in(self, start: Any, end: Any) -> float | None:
        rec = self.state.get("recent")
        if rec is None or "__score__" not in rec or not len(rec):
            return None
        sc = rec["__score__"]
        try:
            a, b = pd.Timestamp(start), pd.Timestamp(end)
            if isinstance(sc.index, pd.DatetimeIndex):
                a, b = _like(a, sc.index), _like(b, sc.index)
            seg = sc.loc[a:b]
        except (TypeError, ValueError, KeyError):
            return None
        seg = seg[np.isfinite(seg.to_numpy(dtype=float))]
        return float(seg.max()) if len(seg) else None

    def tune_threshold(self, apply: bool = True, margin: float = 1.05, max_step: float = 2.0) -> dict[str, Any]:
        with self._hold():
            self._reload()
            return self._tune_threshold(apply, margin, max_step)

    def _tune_threshold(self, apply: bool = True, margin: float = 1.05, max_step: float = 2.0) -> dict[str, Any]:
        """Move the threshold just above false-alarm peaks while staying below true-event peaks.

        Every label counts, using the peak kept when it was labelled (or recent scores). One tune never moves
        the threshold by more than ``max_step`` times, up or down, so a single extreme false alarm can't make the
        monitor deaf. When false and real peaks overlap, real events win: the threshold stays below the lowest
        real peak and ``conflict`` is set. A threshold set by the alert budget stays a budget threshold (only its
        value moves), so it is still recalibrated when the monitor is refitted."""
        p = self.pipeline
        cur = p.current_threshold if isinstance(p.current_threshold, (int, float)) else p.detector.default_threshold
        cur = float(cur)
        peaks: dict[str, list[float]] = {"true": [], "false": []}
        for lab in self.state["labels"]:
            if lab["label"] not in peaks:
                continue
            pk = lab.get("peak")
            pk = pk if pk is not None else self._peak_in(lab["start"], lab["end"])
            if pk is not None and np.isfinite(pk):
                peaks[lab["label"]].append(float(pk))
        if not peaks["true"] and not peaks["false"]:
            return {"changed": False, "reason": "no labelled events with scores", "old_threshold": cur,
                    "new_threshold": cur}
        new = cur
        if peaks["false"]:
            new = max(cur, max(peaks["false"]) * margin)
        conflict = bool(peaks["true"] and peaks["false"] and min(peaks["true"]) <= max(peaks["false"]))
        if peaks["true"]:
            new = min(new, min(peaks["true"]) / margin)
        capped = False
        if cur > 0 and (new > cur * max_step or new < cur / max_step):
            new, capped = float(np.clip(new, cur / max_step, cur * max_step)), True
        out = {"old_threshold": cur, "new_threshold": new, "changed": bool(new != cur), "capped": capped,
               "conflict": conflict, "false_peaks": peaks["false"], "true_peaks": peaks["true"]}
        if apply and new != cur:
            cal = getattr(p, "calibrated_threshold", None)
            if (p.threshold is None or p.threshold is cal) and cal is not None and cal.value_ is not None:
                cal.value_ = float(new)
                cal.info_ = {**(cal.info_ or {}), "tuned_from_labels": True, "threshold": float(new)}
            else:
                p.threshold = float(new)
            self.save()
        return out

    def drift_report(self) -> dict[str, Any]:
        dm = self.state.get("drift")
        rec = self.state.get("recent")
        if dm is None:
            return {"status": "no_reference", "recommendation": "call fit() on known-good history"}
        if rec is None:
            return {"status": "insufficient_data"}
        inputs = rec.drop(columns="__score__", errors="ignore")
        return dm.check(inputs, rec["__score__"] if "__score__" in rec else None)

    def info(self) -> dict[str, Any]:
        p = self.pipeline
        info = {
            "series_id": self.series_id,
            "detector": repr(p.detector),
            "fitted": p.detector.is_fitted,
            "watermark": None if self.state["watermark"] is None else str(self.state["watermark"]),
            "n_processed": self.state["n_processed"],
            "created": self.state["created"],
            "updated": self.state["updated"],
        }
        if isinstance(p.detector, StreamingDetector):
            info["online_state"] = p.detector.get_state()
        return info

    def process(self, X: pd.Series | pd.DataFrame) -> DetectionResult:
        with self._hold():
            return self._process(X)

    def _process(self, X: pd.Series | pd.DataFrame) -> DetectionResult:
        """Score only the points newer than anything seen before, then persist state."""
        st = self.state
        p = self.pipeline
        new = X.to_frame(X.name or "value") if isinstance(X, pd.Series) else X
        new = new.sort_index()
        new = new[~new.index.duplicated(keep="last")]
        wm = st["watermark"]
        tail = st["tail"]
        n_late = int((new.index <= wm).sum()) if wm is not None and len(new) else 0
        raw = new if tail is None else pd.concat([tail, new])
        raw = raw[~raw.index.duplicated(keep="last")].sort_index()

        df = p.preprocess(raw)
        if p.resample:  # only emit complete grid cells
            last_raw = raw.dropna(how="all").index.max()
            df = df[df.index + pd.Timedelta(p.resample["freq"]) <= last_raw]
        emit = df.index > wm if wm is not None else pd.Series(True, index=df.index).to_numpy()
        settle = st.get("settle")
        if settle is not None and len(df):
            if isinstance(settle, (int, float)):
                emit = emit & (np.arange(len(df)) < len(df) - int(settle))
            else:
                last_raw = raw.dropna(how="all").index.max()
                emit = emit & (df.index <= last_raw - pd.Timedelta(settle))
        cut, waiting = self._tags_cutoff(raw)
        if cut is not None and len(df):
            step = pd.Timedelta(p.resample["freq"]) if p.resample else pd.Timedelta(0)
            emit = emit & (df.index + step <= cut)
        emit_idx = df.index[emit]

        det = p.detector
        if not det.is_fitted and det.requires_fit:
            if not self.fit_on_first:
                raise RuntimeError("detector requires fit(); call Monitor.fit(history) first")
            p.fit(raw)

        if len(emit_idx) == 0:
            res = DetectionResult(scores=pd.Series(dtype=float), flags=pd.Series(dtype=bool), threshold=None)
            res.details["events"] = res.events()
        elif isinstance(det, StreamingDetector):
            res = p.detect_preprocessed(df.loc[emit_idx])  # state continues, no replay
        else:
            full = p.detect_preprocessed(df)  # context from the tail, report only new points
            res = DetectionResult(scores=full.scores.loc[emit_idx], flags=full.flags.loc[emit_idx],
                                  threshold=full.threshold)
            if "explain" in full.details and hasattr(full.details["explain"], "loc"):
                res.details["explain"] = full.details["explain"].reindex(emit_idx)
            res.details["events"] = res.events(**p.events)

        if len(emit_idx):
            self._carry_events(res, emit_idx)
            st["watermark"] = emit_idx[-1]
            st["n_processed"] += len(emit_idx)
            # recent inputs + scores for drift checks / threshold tuning
            from .preprocessing import operating_mask

            inputs = df.loc[emit_idx, p.columns] if p.columns else df.loc[emit_idx]
            sc = res.max_score.reindex(emit_idx)
            chunk = inputs.assign(__score__=sc.to_numpy())[operating_mask(df.loc[emit_idx], p.operating).to_numpy()]
            prev = st.get("recent")
            st["recent"] = (chunk if prev is None else pd.concat([prev, chunk])).iloc[-self.keep_recent:]
            if p.provisional:  # too little history to trust the threshold: keep events, raise no alerts
                res.details["provisional"] = True
                self._learn_threshold(sc, df.loc[emit_idx])
            elif st.get("alert_cfg") is not None:
                from .alerts import AlertManager

                am = AlertManager(sinks=self.sinks, **st["alert_cfg"])
                am.set_state(st.get("alert_state", {}))
                ev = res.details.get("events")
                details = {"events": len(ev) if ev is not None else 0}
                res.details["alerts"] = [a.to_dict() for a in am.update(self.series_id, res, details=details)]
                st["alert_state"] = am.get_state()
        res.details["late_points"] = n_late
        res.details["waiting_on"] = waiting
        if st.get("shadow") is not None and len(emit_idx):
            res.details["shadow"] = self._shadow_step(raw, emit_idx, res)
        st["tail"] = self._trim(raw, st["watermark"])
        self.save()
        return res

    # ------------------------------------------------------------------ provisional thresholds
    def _learn_threshold(self, scores: pd.Series, df: pd.DataFrame, max_points: int = 20000) -> None:
        """Keep live scores while the threshold is provisional, and recalibrate once there are enough days."""
        from .preprocessing import operating_mask

        p = self.pipeline
        cal = p.calibrated_threshold
        sc = scores.where(operating_mask(df, p.operating).to_numpy(), 0.0)
        buf = self.state.get("calib")
        buf = sc if buf is None else pd.concat([buf, sc])
        buf = buf[~buf.index.duplicated(keep="last")]
        if len(buf) > max_points and isinstance(buf.index, pd.DatetimeIndex):
            span = buf.index[-1] - buf.index[0]
            width = max(span / max_points, pd.Timedelta("1s"))
            buf = buf.resample(width).max().dropna()  # keep the peaks, which are what calibration reads
        self.state["calib"] = buf
        days = cal._days(buf) if isinstance(buf.index, pd.DatetimeIndex) and len(buf) > 1 else 0.0
        if days >= cal.min_days:
            new = AlertRateThreshold(per_day=cal.per_day, merge_gap=cal.merge_gap, min_duration=cal.min_duration,
                                     base_quantile=cal.base_quantile, min_events=cal.min_events, floor=cal.floor,
                                     samples_per_day=cal.samples_per_day, min_days=cal.min_days)
            try:
                new.calibrate(buf)
            except ValueError:
                return
            new.info_["from_live_scores"] = True
            p.calibrated_threshold = new
            self.state["calib"] = None

    # ------------------------------------------------------------------ shadow mode
    def start_shadow(self, history: pd.Series | pd.DataFrame, pipeline: Any = None, note: str = "") -> dict[str, Any]:
        """Fit a candidate model and run it beside the live one without raising anything.

        ``pipeline`` is a :class:`Pipeline` or config (default: the live pipeline's config, refitted on
        ``history``, for example recent known-good data after a drift report). From the next :meth:`process`
        the candidate scores the same points as the live model; its events are only counted. Compare with
        :meth:`shadow_report`, then :meth:`promote_shadow` or :meth:`drop_shadow`."""
        with self._hold():
            self._reload()
            cfg = pipeline if pipeline is not None else self.pipeline.to_config()
            cand = cfg if isinstance(cfg, Pipeline) else Pipeline.from_config(cfg) if isinstance(cfg, dict) \
                and "detector" in cfg else Pipeline(detector=cfg)
            raw = history.to_frame(history.name or "value") if isinstance(history, pd.Series) else history
            raw = raw.sort_index()
            cand.fit(raw)
            self.state["shadow"] = {"pipeline": cand, "drift": _drift_reference(cand, cand.preprocess(raw)),
                                    "started": time.time(), "note": note,
                                    "fitted_through": str(raw.index.max()), "first": None, "last": None,
                                    "points": 0, "flagged": 0, "live_flagged": 0, "events": [], "live_events": []}
            self.save()
            return self.shadow_report()

    def _shadow_step(self, raw: pd.DataFrame, emit_idx: pd.Index, live: DetectionResult) -> dict[str, Any]:
        from .utils import to_events

        sh = self.state["shadow"]
        cand: Pipeline = sh["pipeline"]
        try:
            cdf = cand.preprocess(raw)
            lo, hi = emit_idx[0], emit_idx[-1]
            if isinstance(cand.detector, StreamingDetector):
                r = cand.detect_preprocessed(cdf.loc[lo:hi])
            else:
                r = cand.detect_preprocessed(cdf)
            flags = r.any_flag.loc[lo:hi]
            scores = r.max_score.loc[lo:hi]
        except Exception as e:  # a broken candidate must never stop the live monitor
            sh["error"] = f"{type(e).__name__}: {e}"[:300]
            return {"error": sh["error"]}
        ev = to_events(flags, scores, **(cand.events or {}))
        lev = live.details.get("events")
        sh["first"] = sh["first"] or str(lo)
        sh["last"] = str(hi)
        sh["points"] += int(len(flags))
        sh["flagged"] += int(flags.sum())
        sh["live_flagged"] += int(live.any_flag.sum())
        for dest, frame in (("events", ev), ("live_events", lev)):
            if frame is not None and len(frame):
                sh[dest] = (sh[dest] + [[str(a), str(b), float(pk)] for a, b, pk in
                                        zip(frame["start"], frame["end"], frame["peak_score"])])[-500:]
        return {"events": int(len(ev)), "points": int(len(flags))}

    def shadow_report(self, min_days: float = 3.0, tolerance: float = 1.5) -> dict[str, Any]:
        """How the shadow candidate compares with the live model over the same points.

        ``recommendation`` is ``promote`` once the shadow has run ``min_days``, raises no more events than
        ``tolerance`` times the alert budget (or than the live model, if that is over budget) and spends no
        more time in alarm than the live model; ``reject`` when it fails both; otherwise ``watch``."""
        sh = self.state.get("shadow")
        if sh is None:
            return {"status": "none"}
        p = self.pipeline
        days = 0.0
        if sh["first"] and sh["last"]:
            days = (pd.Timestamp(sh["last"]) - pd.Timestamp(sh["first"])) / pd.Timedelta("1D")
        budget = float(p.alerts_per_day or (1 / 7))
        n_sh, n_live = len(sh["events"]), len(sh["live_events"])

        def per_day(n: int) -> float | None:
            return n / days if days > 0 else None

        def overlap(a, b):
            if not a:
                return None
            hits = sum(any(pd.Timestamp(x0) <= pd.Timestamp(y1) and pd.Timestamp(y0) <= pd.Timestamp(x1)
                           for y0, y1, _ in b) for x0, x1, _ in a)
            return hits / len(a)

        rate_sh, rate_live = per_day(n_sh), per_day(n_live)
        share_sh = sh["flagged"] / sh["points"] if sh["points"] else None
        share_live = sh["live_flagged"] / sh["points"] if sh["points"] else None
        # a model stuck in one long alarm raises few events but is useless: count time in alarm too
        within = rate_sh is not None and rate_sh <= max(budget * tolerance, rate_live or 0.0)
        quieter = share_sh is not None and share_live is not None and share_sh <= share_live
        if "error" in sh:
            rec = "reject"
        elif days < min_days:
            rec = "watch"
        elif within and quieter:
            rec = "promote"
        elif not within and not quieter:
            rec = "reject"
        else:
            rec = "watch"
        cand = sh["pipeline"]
        return {"status": "running", "days": round(days, 3), "note": sh.get("note", ""),
                "fitted_through": sh.get("fitted_through"), "points": sh["points"],
                "shadow": {"events": n_sh, "per_day": rate_sh, "alarm_share": share_sh,
                           "threshold": _num(cand.current_threshold),
                           "provisional": cand.provisional, "screened": (cand.screen_info or {}).get("excluded", [])},
                "live": {"events": n_live, "per_day": rate_live, "alarm_share": share_live,
                         "threshold": _num(p.current_threshold)},
                "budget_per_day": budget,
                "live_events_also_in_shadow": overlap(sh["live_events"], sh["events"]),
                "shadow_events_also_live": overlap(sh["events"], sh["live_events"]),
                "error": sh.get("error"), "recommendation": rec}

    def promote_shadow(self) -> dict[str, Any]:
        """Make the shadow candidate the live model. Monitor state (tail, watermark, alerts, labels) is kept."""
        with self._hold():
            self._reload()
            sh = self.state.get("shadow")
            if sh is None:
                raise RuntimeError("no shadow model to promote")
            report = self.shadow_report()
            self.state["pipeline"] = sh["pipeline"]
            self.state["lookback"] = sh["pipeline"].lookback
            self.state["drift"] = sh.get("drift")
            self.state["shadow"] = None
            self.state["calib"] = None
            self.state["recent"] = None  # recent scores came from the old model
            self.state.setdefault("history", []).append({"promoted": time.time(), "report": report})
            self.save()
            return report

    def drop_shadow(self) -> None:
        with self._hold():
            self._reload()
            self.state["shadow"] = None
            self.save()

    def _watched_columns(self, raw: pd.DataFrame) -> list[str]:
        p = self.pipeline
        cols = [c for c in (p.columns or list(raw.columns)) if c in raw.columns]
        if p.operating:  # tags named in the operating expression gate scoring too
            names = set(re.findall(r"[A-Za-z_][A-Za-z0-9_.]*|`[^`]+`", str(p.operating)))
            cols += [c for c in raw.columns if (c in names or f"`{c}`" in names) and c not in cols]
        return cols

    def _tags_cutoff(self, raw: pd.DataFrame) -> tuple[Any, list[str]]:
        """Latest time every watched tag has reported up to, floored at ``max_wait`` before the newest value.

        Returns ``(None, [])`` when no tag is behind (or the check does not apply)."""
        wait = self.state.get("max_wait")
        if not wait or not isinstance(raw.index, pd.DatetimeIndex) or raw.shape[1] < 2 or not len(raw):
            return None, []
        cols = self._watched_columns(raw)
        if len(cols) < 2:
            return None, []
        sub = raw[cols]
        seen = sub.notna()
        if not seen.any().any():
            return None, []
        newest = sub.index[seen.any(axis=1).to_numpy()].max()
        cut, behind = newest, []
        for c in cols:
            ts = sub.index[seen[c].to_numpy()]
            if not len(ts):
                continue
            last = ts[-1]
            usual = pd.Series(ts[1:] - ts[:-1]).median() if len(ts) > 3 else pd.Timedelta(0)
            if newest - last > usual * 1.5:
                behind.append(str(c))
                cut = min(cut, last)
        if not behind:
            return None, []
        return max(cut, newest - pd.Timedelta(wait)), behind

    def _carry_events(self, res: DetectionResult, emit_idx: pd.Index, max_carry: int = 20000) -> None:
        """Group events across batch edges, so ``min_duration`` and ``merge_gap`` mean the same at any cadence.

        A run of flags still going at the end of one batch is kept (flags and scores) and grouped with the next
        batch, so an event is found once it lasts ``min_duration`` even when no single batch is that long. Only
        events that reach into this batch are reported, with ``n_points`` counting this batch's points, so the
        event log extends an open event rather than counting it twice."""
        from .utils import is_time_window, to_events

        kw = dict(self.pipeline.events or {})
        flags = res.any_flag.reindex(emit_idx).fillna(False).astype(bool)
        cur = pd.DataFrame({"flag": flags.to_numpy(), "score": res.max_score.reindex(emit_idx).to_numpy(dtype=float)},
                           index=emit_idx)
        carry = self.state.get("ev_carry")
        both = cur if carry is None or not len(carry) else pd.concat([carry[carry.index < emit_idx[0]], cur])
        if carry is not None and len(carry) and both["flag"].any():
            ev = to_events(both["flag"], both["score"], **kw)
            ev = ev[pd.to_datetime(ev["end"]) >= emit_idx[0]] if len(ev) else ev
            if len(ev):
                new_flags = both["flag"].loc[emit_idx[0]:]
                ev = ev.assign(n_points=[int(new_flags.loc[max(pd.Timestamp(s), emit_idx[0]):e].sum())
                                         for s, e in zip(ev["start"], ev["end"])])
            res.details["events"] = ev.reset_index(drop=True)
        # keep the flagged run reaching the end (it may still grow), else the last merge_gap of points
        gap = kw.get("merge_gap")
        span = pd.Timedelta(gap) if gap is not None and is_time_window(gap) else pd.Timedelta(0)
        runs = to_events(both["flag"], both["score"], merge_gap=gap)
        start = both.index[-1] - span
        if len(runs) and pd.Timestamp(runs["end"].iloc[-1]) >= both.index[-1] - span:
            start = min(start, pd.Timestamp(runs["start"].iloc[-1]))
        self.state["ev_carry"] = both.loc[start:].iloc[-max_carry:]

    def _trim(self, raw: pd.DataFrame, wm: Any) -> pd.DataFrame:
        lb = self.state["lookback"]
        if wm is None:
            return raw
        keep_after = raw[raw.index > wm]
        upto = raw[raw.index <= wm]
        if isinstance(lb, (int, float)):
            ctx = upto.iloc[-int(lb):]
        else:
            ctx = upto[upto.index > upto.index.max() - pd.Timedelta(lb)] if len(upto) else upto
        parts = [ctx, keep_after]
        if self.pipeline.resample:
            # raw points around the next (not yet complete) grid cell
            parts.append(raw[raw.index >= wm - pd.Timedelta(self.pipeline.resample["freq"])])
        out = pd.concat(parts)
        return out[~out.index.duplicated(keep="last")].sort_index()

    def delete(self) -> None:
        self.store.delete(self.series_id)


for _name in ("fit", "process", "label", "tune_threshold", "add_maintenance"):
    getattr(Monitor, _name).__doc__ = getattr(Monitor, f"_{_name}").__doc__
