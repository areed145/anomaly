"""Run thousands of monitors in parallel against one shared state store.

A :class:`~sigint.state.Monitor` handles one series id. A field has thousands
(every well, compressor stage and pipeline segment), and a 6-hourly or
1-minute job has to get through all of them on time. :class:`Fleet` spreads
the monitors over worker processes (or threads), each opening the shared
store from its URL, so models and alert state stay in one place.

* One monitor failing (bad data, a tag renamed in PI) is reported in its row
  and does not stop the run.
* Data can be passed in, or loaded inside the workers by a ``load(series_id)``
  function (so PI/ADX reads run in parallel too). With the process backend
  the function must be importable (defined at module level, not a lambda).
* The store must be reachable from every worker: ``sqlite:///`` (one host),
  ``redis://`` (many hosts) or ``file://``. An in-memory store only works with
  ``backend="thread"``.

Example::

    fleet = sg.Fleet("sqlite:///state.db", n_jobs=8)
    fleet.fit({w: {"detector": "robust_z", "resample": {"freq": "1h"}} for w in wells}, history)
    out = fleet.process(new_data)            # {series_id: DataFrame} or a load(series_id) function
    out.summary()                             # one row per monitor: points, events, alerts, seconds, error
"""

from __future__ import annotations

import copy
import os
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .state import MemoryStore, Monitor, StateStore, make_store

Data = pd.Series | pd.DataFrame
Source = Mapping[str, Data] | Callable[[str], Data]

_THREAD_STORES: dict[int, StateStore] = {}


@dataclass
class FleetResult:
    """Per-monitor outcomes of one :meth:`Fleet.process` / :meth:`Fleet.fit` run."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0

    def summary(self) -> pd.DataFrame:
        cols = ["series_id", "ok", "points", "events", "alerts", "late_points", "seconds", "error"]
        df = pd.DataFrame(self.rows)
        return df.reindex(columns=[c for c in cols if c in df] + [c for c in df if c not in cols])

    @property
    def errors(self) -> dict[str, str]:
        return {r["series_id"]: r["error"] for r in self.rows if not r.get("ok")}

    def events(self) -> pd.DataFrame:
        """All events from all monitors, with a ``series_id`` column."""
        parts = [pd.DataFrame(r["event_rows"]).assign(series_id=r["series_id"]) for r in self.rows
                 if r.get("event_rows")]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    def alerts(self) -> list[dict[str, Any]]:
        return [dict(a, series_id=r["series_id"]) for r in self.rows for a in r.get("alert_rows", [])]


def _per_id(specs: Any) -> bool:
    """A mapping of series id -> spec, as opposed to one pipeline spec for every id."""
    return isinstance(specs, Mapping) and not any(k in specs for k in ("detector", "name", "type"))


def _store_for(store_url: str | None, shared: StateStore | None) -> StateStore:
    if shared is not None:
        return shared
    return make_store(store_url)


def _run_one(task: tuple) -> dict[str, Any]:
    """Worker body (module level so process pools can pickle it)."""
    mode, series_id, store_url, shared, spec, data, load, monitor_kw = task
    t0 = time.perf_counter()
    row: dict[str, Any] = {"series_id": series_id, "ok": True, "error": None}
    try:
        store = _store_for(store_url, shared)
        X = load(series_id) if data is None and load is not None else data
        if X is None:
            raise ValueError("no data for this series")
        if mode == "fit":
            mon = Monitor(series_id, copy.deepcopy(spec), store=store, reset=True, **monitor_kw)
            mon.fit(X)
            row.update(points=len(X), threshold=mon.pipeline.current_threshold)
        else:
            mon = Monitor(series_id, spec, store=store, **monitor_kw)
            res = mon.process(X)
            ev = res.details.get("events")
            row.update(points=len(res.scores), events=0 if ev is None else len(ev),
                       alerts=len(res.details.get("alerts", [])), late_points=res.details.get("late_points", 0),
                       event_rows=[] if ev is None else ev.to_dict("records"),
                       alert_rows=list(res.details.get("alerts", [])))
    except Exception as e:  # one bad monitor must not stop the fleet
        row.update(ok=False, error=f"{type(e).__name__}: {e}"[:500])
    row["seconds"] = time.perf_counter() - t0
    return row


class Fleet:
    """Fit and run many :class:`~sigint.state.Monitor` objects in parallel.

    Parameters
    ----------
    store:   a store URL (``sqlite:///state.db``, ``redis://...``, ``file:///dir``) or, with
             ``backend="thread"``, a :class:`StateStore` instance (e.g. ``MemoryStore()``).
    n_jobs:  workers; ``-1`` (default) = CPU count. ``1`` runs inline (easy debugging).
    backend: ``"process"`` (default; real parallelism for the numpy/pandas work) or ``"thread"``.
    start_method: process start method; default ``forkserver`` where available (safe with threads),
             else the platform default.
    monitor_kw: options passed to every :class:`Monitor` (``alerts``, ``settle``, ``lookback`` ...).
    """

    def __init__(self, store: str | StateStore | None = None, n_jobs: int = -1, backend: str = "process",
                 start_method: str | None = None, **monitor_kw):
        if isinstance(store, StateStore):
            if backend == "process" and n_jobs != 1:
                raise ValueError("a StateStore instance cannot be shared with worker processes; pass a store URL "
                                 "(sqlite:///..., redis://..., file:///...) or use backend='thread'")
            self.store_url, self.shared = None, store
        elif store is None or str(store).startswith("memory"):
            if backend == "process" and n_jobs != 1:
                raise ValueError("an in-memory store cannot be shared with worker processes; pass a store URL")
            self.store_url, self.shared = None, MemoryStore()
        else:
            self.store_url, self.shared = str(store), None
            make_store(self.store_url)  # create the database / directory once, up front
        self.n_jobs = (os.cpu_count() or 1) if n_jobs in (-1, None) else max(1, int(n_jobs))
        self.backend = backend
        self.start_method = start_method
        self.monitor_kw = monitor_kw

    @property
    def store(self) -> StateStore:
        return self.shared if self.shared is not None else make_store(self.store_url)

    def series_ids(self) -> list[str]:
        return self.store.keys()

    def _executor(self, n_tasks: int) -> Executor | None:
        workers = min(self.n_jobs, max(n_tasks, 1))
        if workers <= 1:
            return None
        if self.backend == "thread":
            return ThreadPoolExecutor(workers)
        import multiprocessing as mp

        method = self.start_method or ("forkserver" if "forkserver" in mp.get_all_start_methods() else None)
        return ProcessPoolExecutor(workers, mp_context=mp.get_context(method) if method else None)

    def _run(self, tasks: list[tuple]) -> FleetResult:
        t0 = time.perf_counter()
        ex = self._executor(len(tasks))
        if ex is None:
            rows = [_run_one(t) for t in tasks]
        else:
            with ex:
                futs = [ex.submit(_run_one, t) for t in tasks]
                rows = [f.result() for f in as_completed(futs)]
        order = {t[1]: i for i, t in enumerate(tasks)}
        rows.sort(key=lambda r: order.get(r["series_id"], 0))
        return FleetResult(rows=rows, seconds=time.perf_counter() - t0)

    def _tasks(self, mode: str, ids: Iterable[str], specs: Mapping[str, Any] | Any, source: Source | None):
        tasks = []
        for sid in ids:
            spec = specs.get(sid) if _per_id(specs) else specs
            data = source.get(sid) if isinstance(source, Mapping) else None
            load = source if callable(source) and not isinstance(source, Mapping) else None
            tasks.append((mode, sid, self.store_url, self.shared, spec, data, load, self.monitor_kw))
        return tasks

    def fit(self, specs: Mapping[str, Any] | Any, history: Source, ids: Iterable[str] | None = None) -> FleetResult:
        """Create (or replace) and fit a monitor per series id on known-good ``history``.

        ``specs`` maps series id to a pipeline spec, or is one spec (a dict with a ``detector`` or
        ``name`` key, a detector name or a :class:`Pipeline`) for all ids.
        """
        if ids is None:
            ids = list(specs) if _per_id(specs) else list(history) if isinstance(history, Mapping) else []
        return self._run(self._tasks("fit", list(ids), specs, history))

    def process(self, data: Source, ids: Iterable[str] | None = None) -> FleetResult:
        """Feed new data to every monitor (only points newer than each one's high-water mark are scored)."""
        if ids is None:
            ids = list(data) if isinstance(data, Mapping) else self.series_ids()
        return self._run(self._tasks("process", list(ids), None, data))
