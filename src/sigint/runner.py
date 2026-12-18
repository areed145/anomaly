"""Scheduled runs of registered assets against a historian: PI Web API, ADX / Fabric Eventhouse or files.

:class:`Runner` reads each asset's tags from a :class:`Source` since that asset's own cursor (the newest
timestamp it has read), feeds them to the asset's monitors and moves the cursor on. Every run is logged.

* **Overlap.** Each read starts ``overlap`` before the cursor, so values a historian delivers late (PI
  interface buffering, slow ingestion into ADX) are still seen. Monitors score each timestamp once, so
  re-reading is safe.
* **Catch-up.** After an outage the gap is read in windows of at most ``max_window``, oldest first, back to
  ``max_lookback`` at most.
* **Retries.** A failed read is retried with backoff. If it still fails, the asset's cursor stays where it
  was and the next run tries again; other assets carry on.
* **Staleness.** An asset whose source has returned nothing for ``stale_after`` is reported as stale, so a dead
  interface is not mistaken for a quiet plant.
* **Run log.** Every run is saved (time, duration, assets run, failed, stale, events) beside the registry, so a
  missed or failing schedule can be seen and alerted on.

Use :meth:`Runner.run_once` from cron or a Kubernetes CronJob, or :meth:`Runner.loop` (``sigint serve
--source``) as a long-running process.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

import pandas as pd

from .assets import Asset, AssetRegistry, run_asset, runnable
from .state import MemoryStore, StateStore, make_store


class Source(Protocol):
    """Anything that returns a wide frame (UTC timestamps, one column per tag) for tags and a time range."""

    name: str

    def read(self, tags: list[str], start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame: ...


class FrameSource:
    """An in-memory frame (tests, notebooks)."""

    name = "frame"

    def __init__(self, data: pd.DataFrame):
        self.data = data.sort_index()

    def read(self, tags, start, end):
        d = _utc(self.data)
        d = d.loc[(d.index >= start) & (d.index <= end), [t for t in tags if t in d.columns]]
        return d


class FileSource:
    """A CSV/Parquet file, or a directory of them, re-read every run (for exports dropped on a share)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.name = f"file:{self.path}"
        self._cache: tuple[Any, pd.DataFrame] | None = None
        self._lock = threading.Lock()

    def _load(self) -> pd.DataFrame:
        from .connectors.files import read_timeseries

        files = sorted(p for p in self.path.iterdir() if p.suffix in (".csv", ".parquet", ".pq")) \
            if self.path.is_dir() else [self.path]
        key = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
        with self._lock:  # re-read only when a file is added or changes
            if self._cache is not None and self._cache[0] == key:
                return self._cache[1]
            frame = self._read(files, read_timeseries)
            self._cache = (key, frame)
            return frame

    @staticmethod
    def _read(files, read_timeseries) -> pd.DataFrame:
        frames = [read_timeseries(p) for p in files]
        if not frames:
            return pd.DataFrame()
        d = pd.concat(frames).sort_index()
        return d[~d.index.duplicated(keep="last")]

    def read(self, tags, start, end):
        return FrameSource(self._load()).read(tags, start, end)


class PISource:
    """PI Web API: raw recorded values, tags given as PI point or AF attribute paths."""

    def __init__(self, client: Any = None, base_url: str | None = None, af: str | None = None, **client_kw):
        if client is None:
            from .connectors.pi_webapi import PIWebAPIClient

            client = PIWebAPIClient(base_url, **client_kw)
        self.client, self.af = client, af
        self.name = f"pi:{getattr(client, 'base', base_url)}"

    def read(self, tags, start, end):
        return _utc(self.client.recorded_frame(list(tags), start=start, end=end))

    def hierarchy(self, root: str | None = None) -> pd.DataFrame:
        """The AF element tree under ``root`` (``\\\\server\\database[\\element...]``, default the URL's ``af``)."""
        return self.client.af_hierarchy(root or self.af)


class KustoTimeSeries:
    """ADX / Fabric Eventhouse: raw values, or server-side bins when ``interval`` is set."""

    def __init__(self, source: Any = None, cluster: str | None = None, database: str | None = None,
                 interval: str | None = None, **kw):
        if source is None:
            from .connectors.kusto import KustoSource

            source = KustoSource(cluster, database, **kw)
        self.source = source
        self.interval = interval
        self.name = f"adx:{getattr(source, 'cluster', cluster)}/{getattr(source, 'database', database)}"

    def read(self, tags, start, end):
        if self.interval:
            return _utc(self.source.binned(list(tags), start, end, interval=self.interval))
        return _utc(self.source.raw(list(tags), start, end))

    def hierarchy(self, root: str | None = None) -> pd.DataFrame:
        return self.source.hierarchy(root)


def source_from_url(url: str) -> Source:
    """Build a source from a URL.

    * ``pi+https://server/piwebapi?auth=kerberos`` (``auth`` = kerberos, ntlm or basic; ``verify=false``;
      user and password from ``SIGINT_PI_USER`` / ``SIGINT_PI_PASSWORD``; ``af=\\\\server\\database`` for the AF
      hierarchy to onboard from)
    * ``adx://cluster.region.kusto.windows.net/database?auth=managed_identity&interval=1m`` (also
      ``table``, ``time``, ``tag``, ``value`` columns of the time-series table)
    * ``file:///path/to/export.csv`` or a plain path to a file or directory
    """
    import os

    u = urlparse(url)
    q = {k: v[-1] for k, v in parse_qs(u.query).items()}
    if u.scheme.startswith("pi+"):
        base = f"{u.scheme[3:]}://{u.netloc}{u.path}"
        kw: dict[str, Any] = {"auth": q.get("auth"), "af": q.get("af")}
        if q.get("verify", "").lower() in ("0", "false", "no"):
            kw["verify"] = False
        if os.environ.get("SIGINT_PI_USER"):
            kw.update(username=os.environ["SIGINT_PI_USER"], password=os.environ.get("SIGINT_PI_PASSWORD"))
        return PISource(base_url=base, **kw)
    if u.scheme in ("adx", "kusto"):
        from .connectors.kusto import KustoSchema

        schema_kw = {k: q[k2] for k, k2 in (("ts_table", "table"), ("ts_time", "time"), ("ts_tag", "tag"),
                                              ("ts_value", "value")) if k2 in q}
        return KustoTimeSeries(cluster=f"https://{u.netloc}", database=u.path.strip("/"),
                               interval=q.get("interval"), auth=q.get("auth", "az_cli"),
                               schema=KustoSchema(**schema_kw) if schema_kw else None)
    if u.scheme == "file":
        return FileSource(u.path)
    if u.scheme in ("", None) or len(u.scheme) == 1:  # a path (or a Windows drive letter)
        return FileSource(url)
    raise ValueError(f"unknown source {url!r}: use pi+https://..., adx://cluster/database or a file path")


@dataclass
class RunReport:
    """What one scheduled run did."""

    started: str
    seconds: float
    source: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    every: str | None = None

    @property
    def failed(self) -> list[str]:
        return [r["asset"] for r in self.rows if r.get("read_error") or r.get("errors")]

    @property
    def stale(self) -> list[str]:
        return [r["asset"] for r in self.rows if r.get("stale")]

    @property
    def busy(self) -> list[str]:
        """Assets skipped because another process sharing the store was running them (not a failure)."""
        return [r["asset"] for r in self.rows if r.get("busy")]

    def summary(self) -> dict[str, Any]:
        return {"started": self.started, "seconds": round(self.seconds, 2), "source": self.source, "every": self.every,
                "assets": len(self.rows), "ran": sum(r.get("ran", 0) > 0 for r in self.rows),
                "events": sum(r.get("events", 0) for r in self.rows), "failed": self.failed, "stale": self.stale,
                "busy": self.busy}

    def to_dict(self) -> dict[str, Any]:
        return {**self.summary(), "rows": self.rows}


class Runner:
    """Run every active asset in a registry against a historian source, on demand or on a schedule.

    Parameters
    ----------
    overlap:       re-read this much before each asset's cursor (late-arriving data).
    first_lookback: how far back the first read of a newly registered asset goes.
    max_window:    largest time range read in one request; longer gaps are read in pieces.
    max_lookback:  never read further back than this (an asset dark for a month skips the gap).
    stale_after:   report an asset as stale when its source has returned nothing for this long.
    retries, backoff: read retries per window, with ``backoff * 2**attempt`` seconds between them.
    workers:       assets read and run in parallel (threads: the work is mostly waiting on the source).
    include_review: also run assets waiting for review.
    keep_runs:     run-log entries kept.
    events:        an :class:`~sigint.events.EventLog` to keep every event in (``from_url`` uses the state store's).
    every:         the cadence, recorded in the run log so the Health tab can tell when a run is overdue.
    lease_ttl:     seconds an asset stays claimed while it runs. Each asset is claimed on the monitor store
                   before it is read, so two runners sharing a store (the console's scheduler and
                   ``sigint serve``, or two hosts on one Redis) never run the same asset at once and overwrite
                   each other's monitor state. An asset claimed elsewhere is skipped with ``busy`` set on its
                   row, which is not a failure. A crashed runner's claim lapses after ``lease_ttl``.
    auto_shadow:   when a monitor's drift report says ``drift``, refit a candidate on the last
                   ``shadow_history`` of data and run it in shadow beside the live model (see
                   :meth:`~sigint.state.Monitor.start_shadow`). Nothing is promoted automatically: the row's
                   ``shadow`` entry and the monitor's shadow report say when a candidate looks better.
    """

    def __init__(self, registry: AssetRegistry, monitor_store: StateStore, source: Source, overlap: str = "1h",
                 first_lookback: str = "1D", max_window: str = "1D", max_lookback: str = "7D",
                 stale_after: str = "6h", retries: int = 2, backoff: float = 2.0, workers: int = 4,
                 include_review: bool = False, keep_runs: int = 500, run_log: StateStore | None = None,
                 sleep: Any = time.sleep, events: Any = None, every: str | None = None, lease_ttl: float = 900.0,
                 auto_shadow: bool = False, shadow_history: str = "7D"):
        self.registry, self.store, self.source = registry, monitor_store, source
        self.overlap, self.first_lookback = pd.Timedelta(overlap), pd.Timedelta(first_lookback)
        self.max_window, self.max_lookback = pd.Timedelta(max_window), pd.Timedelta(max_lookback)
        self.stale_after = pd.Timedelta(stale_after)
        self.retries, self.backoff, self.workers = retries, backoff, max(1, int(workers))
        self.include_review, self.keep_runs = include_review, keep_runs
        self.runs = run_log if run_log is not None else MemoryStore()
        self._sleep = sleep
        self.events, self.every = events, every
        self.lease_ttl = float(lease_ttl)
        self.auto_shadow, self.shadow_history = auto_shadow, pd.Timedelta(shadow_history)

    @classmethod
    def from_url(cls, state_url: str | None, source: str | Source, sinks: list | None = None, **kw) -> Runner:
        from .events import EventLog

        src = source_from_url(source) if isinstance(source, str) else source
        kw.setdefault("events", EventLog.from_url(state_url, sinks=sinks))
        return cls(AssetRegistry.from_url(state_url), make_store(state_url), src,
                   run_log=make_store(state_url, namespace="runs"), **kw)

    # ------------------------------------------------------------------ one asset
    def _windows(self, a: Asset, now: pd.Timestamp) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
        floor = now - self.max_lookback
        start = (pd.Timestamp(a.cursor) - self.overlap) if a.cursor else now - self.first_lookback
        start = max(_aware(start), floor)
        out = []
        while start < now:
            end = min(start + self.max_window, now)
            out.append((start, end))
            start = end
        return out

    def _read(self, tags: list[str], start, end) -> pd.DataFrame:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return self.source.read(tags, start, end)
            except Exception as e:  # any source error: retry, then give up on this asset for this run
                last = e
                if attempt < self.retries:
                    self._sleep(self.backoff * 2 ** attempt)
        raise last  # type: ignore[misc]

    def run_asset(self, asset_id: str, now: pd.Timestamp) -> dict[str, Any]:
        with self.store.lease(f"asset/{asset_id}", ttl=self.lease_ttl) as ok:
            if not ok:
                holder = self.store.holder(f"asset/{asset_id}")
                return {"asset": asset_id, "status": "busy", "busy": True, "ran": 0, "events": 0, "alerts": 0,
                        "errors": 0, "rows_read": 0, "note": f"running elsewhere ({holder})" if holder
                        else "running elsewhere"}
            return self._run_asset(asset_id, now)

    def _run_asset(self, asset_id: str, now: pd.Timestamp) -> dict[str, Any]:
        a = self.registry.get(asset_id)
        if a is None:
            return {"asset": asset_id, "status": "removed", "ran": 0, "events": 0, "alerts": 0, "errors": 0,
                    "note": "removed during the run"}
        tags = list(a.tags.values())
        row = {"asset": a.id, "status": a.status, "ran": 0, "events": 0, "alerts": 0, "errors": 0, "rows_read": 0,
               "note": ""}
        for start, end in self._windows(a, now):
            try:
                data = self._read(tags, start, end)
            except Exception as e:
                row["read_error"] = f"{type(e).__name__}: {e}"[:300]
                row["note"] = "read failed; will retry next run"
                break
            if data is None or data.empty or not data.notna().any().any():
                continue
            data = _utc(data).dropna(how="all")
            r = run_asset(a, data, self.store, events=self.events)
            row["ran"] = max(row["ran"], r["ran"])  # monitors run, not monitor-windows
            for k in ("events", "alerts", "errors"):
                row[k] += r[k]
            row["rows_read"] += len(data)
            newest = data.index.max()
            a.cursor = str(max(newest, _aware(a.cursor)) if a.cursor else newest)
            a.last_data = a.cursor
        if self.auto_shadow and row["rows_read"] and not row.get("read_error"):
            try:
                started = self._start_shadows(a, now)
                if started:
                    row["shadow_started"] = started
            except Exception as e:  # shadows are advisory: never fail the asset for them
                row["shadow_error"] = f"{type(e).__name__}: {e}"[:300]
        if not row["rows_read"] and not row.get("read_error"):
            row["note"] = "no new data"
        last = _aware(a.last_data) if a.last_data else None
        row["stale"] = bool((last is None and a.cursor is None and a.created < (now - self.stale_after).timestamp())
                            or (last is not None and now - last > self.stale_after))
        row["cursor"] = a.cursor
        latest = self.registry.get(a.id)  # keep a status change made while this asset was running
        if latest is not None:
            a.status = latest.status
            self.registry.put(a)
        return row

    def _start_shadows(self, a: Asset, now: pd.Timestamp) -> list[str]:
        """Start a refitted shadow for each of the asset's monitors whose drift report says ``drift``."""
        from .assets import align_tz
        from .state import Monitor
        from .templates import AssetMonitor

        todo = []
        for m in a.monitors:
            if m.status != "fitted" or self.store.get(m.monitor_id) is None:
                continue
            mon = Monitor(m.monitor_id, store=self.store)
            if mon.state.get("shadow") is None and mon.drift_report().get("status") == "drift":
                todo.append((m, mon))
        if not todo:
            return []
        hist = self._read(list(a.tags.values()), now - self.shadow_history, now)
        if hist is None or hist.empty:
            return []
        raw = align_tz(_utc(hist).dropna(how="all"), a.tz)
        frame = None
        if a.template and any(m.source != "discovered" for m, _ in todo):
            frame = AssetMonitor(a.id, a.template, a.tag_map, setpoints=a.setpoints, params=a.params,
                                 store=self.store).frame(raw)
        out = []
        for m, mon in todo:
            X = raw if (frame is None or m.source == "discovered") else frame
            mon.start_shadow(X, note=f"auto: drift on {now.isoformat(timespec='minutes')}")
            out.append(m.name)
        return out

    # ------------------------------------------------------------------ runs
    def run_once(self, now: Any = None, ids: list[str] | None = None) -> RunReport:
        """Read and run every runnable asset once. Never raises for a single asset's failure."""
        t0 = time.perf_counter()
        now = _aware(now) if now is not None else pd.Timestamp.now(tz="UTC")
        todo = [a.id for a in self.registry.all()
                if (ids is None or a.id in ids) and runnable(a, self.include_review)]
        if self.workers > 1 and len(todo) > 1:
            with ThreadPoolExecutor(min(self.workers, len(todo))) as ex:
                rows = list(ex.map(lambda i: self.run_asset(i, now), todo))
        else:
            rows = [self.run_asset(i, now) for i in todo]
        rep = RunReport(started=now.isoformat(timespec="seconds"), seconds=time.perf_counter() - t0,
                        source=getattr(self.source, "name", type(self.source).__name__), rows=rows,
                        every=self.every)
        self._log(rep)
        return rep

    def _log(self, rep: RunReport) -> None:
        key = f"{rep.started}|{time.time_ns()}"
        self.runs.put(key, json.dumps(rep.to_dict(), default=str).encode())
        keys = sorted(self.runs.keys())
        for k in keys[: max(0, len(keys) - self.keep_runs)]:
            self.runs.delete(k)

    def history(self, n: int = 20) -> list[dict[str, Any]]:
        """The last ``n`` runs, newest first."""
        keys = sorted(self.runs.keys())[-n:][::-1]
        return [json.loads(raw) for k in keys if (raw := self.runs.get(k)) is not None]

    def loop(self, every: str = "15min", max_runs: int | None = None, stop: threading.Event | None = None,
             on_run: Any = None, clock: Any = None, wait: Any = None) -> int:
        """Run on a fixed cadence aligned to the clock (every 15 minutes = :00, :15, :30, :45).

        Stops after ``max_runs`` or when ``stop`` is set. A run that overruns its slot is followed straight
        away by the next one, not by a burst of missed ones. Returns the number of runs made.
        """
        step = pd.Timedelta(every)
        self.every = every
        stop = stop or threading.Event()
        clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))
        wait = wait or stop.wait
        n = 0
        while not stop.is_set() and (max_runs is None or n < max_runs):
            rep = self.run_once(now=clock())
            n += 1
            if on_run is not None:
                on_run(rep)
            if max_runs is not None and n >= max_runs:
                break
            now = clock()
            nxt = now.floor(step) + step
            wait(max(0.0, (nxt - now).total_seconds()))
        return n


def read_history(source: Source, tags: list[str], since: str = "30D", until: Any = None,
                 window: str = "1D") -> pd.DataFrame:
    """Read ``since`` of history for ``tags`` in windows of ``window`` (for onboarding from a historian)."""
    end = _aware(until) if until is not None else pd.Timestamp.now(tz="UTC")
    start = end - pd.Timedelta(since)
    parts = []
    while start < end:
        stop = min(start + pd.Timedelta(window), end)
        d = source.read(list(tags), start, stop)
        if d is not None and not d.empty:
            parts.append(_utc(d))
        start = stop
    if not parts:
        return pd.DataFrame(columns=list(tags))
    d = pd.concat(parts).sort_index()
    return d[~d.index.duplicated(keep="last")]


def onboarding_history(source: str, hierarchy: str | pd.DataFrame | None = None, since: str = "30D",
                       root: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame | None, dict[str, Any]]:
    """History to onboard from: ``(data, hierarchy, source_ref)``.

    The tags come from ``hierarchy`` (an AF-style CSV path or frame), else the source's own AF (PI Web API, ADX)
    under ``root``. A hierarchy given as an AF path (``\\\\server\\database[\\element...]``) is taken as ``root``.
    A file or folder source without either gives every column it has, and assets are found from the tag names."""
    if isinstance(hierarchy, str) and hierarchy.startswith("\\\\"):
        hierarchy, root = None, hierarchy
    hier = pd.read_csv(hierarchy) if isinstance(hierarchy, (str, Path)) and str(hierarchy) else hierarchy
    src = source_from_url(source)
    if hier is None and hasattr(src, "hierarchy"):
        hier = src.hierarchy(root)
    if hier is not None:
        df = read_history(src, list(hier["tag"].astype(str).unique()), since=since)
    elif isinstance(src, FileSource):
        d = _utc(src._load())
        df = d.loc[d.index >= (d.index.max() - pd.Timedelta(since))] if len(d) else d
    else:
        raise ValueError("this source has no AF table: give an AF hierarchy CSV with the tags to onboard")
    return df, hier, {"kind": "historian", "ref": src.name}


def last_runs(state_url: str | None, n: int = 20) -> list[dict[str, Any]]:
    store = make_store(state_url, namespace="runs")
    keys = sorted(store.keys())[-n:][::-1]
    return [json.loads(raw) for k in keys if (raw := store.get(k)) is not None]


# ---------------------------------------------------------------------------- helpers
def _aware(t: Any) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _utc(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty or not isinstance(df.index, pd.DatetimeIndex):
        return df if df is not None else pd.DataFrame()
    idx = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
    return df.set_axis(idx).sort_index()
