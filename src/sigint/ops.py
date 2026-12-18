"""The operations layer: one place that reads Sigint's state, acts on it and draws its panels.

Everything a person or a script does with a running site goes through an :class:`Ops`:

* the keyboard console (:mod:`sigint.tui`) calls one directly, or, with ``sigint --connect URL``, calls a
  :class:`RemoteOps` that sends the same calls to a running ``sigint serve``;
* ``sigint serve`` exposes one over HTTP as JSON (``/ops/...``, see :mod:`sigint.service.ops_api`), for scripts
  and CI;
* the diagnostics UI (:mod:`sigint.service.ui`) draws its pages with it.

So the console, the UI and the API read the same state the same way and draw the same panels; none of them opens
the stores on its own. The methods return Sigint's records (:class:`~sigint.assets.Asset`,
:class:`~sigint.events.EventRecord`, plain dicts) and, from :meth:`Ops.view`, rich renderables. A remote view
comes back as styled text drawn by the server at the width asked for.

Like the console, an Ops reads data and writes only Sigint's own state: labels, asset status, thresholds, and the
assets and monitors it onboards.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any

DETECTORS = ("robust_z", "ewma", "pca", "mahalanobis", "isolation_forest", "matrix_profile")
WINDOWS = (None, "7D", "3D", "1D", "6h")
VIEWS = ("home", "health", "runs", "asset", "event", "sinks", "detectors", "explore")


def state_url(url: str | None = None) -> str:
    return url or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db")


def jsonable(obj: Any) -> Any:
    """``obj`` with timestamps, timedeltas and numpy scalars turned into JSON types."""
    return json.loads(json.dumps(obj, default=str))


class Ops:
    """Sigint's state at ``url``, with the data to chart it from ``file`` or ``source`` (else each asset's own file).

    ``sinks`` / ``sinks_file`` say where events are forwarded (as for :func:`sigint.alerts.load_sinks`); ``now``
    pins the clock for the health view (tests, screenshots); ``scheduler`` is a callable returning the status of a
    scheduler running in the same process (``sigint serve --source``).
    """

    remote = False

    def __init__(self, url: str | None = None, file: str | None = None, source: str | None = None,
                 sinks: list[str] | None = None, sinks_file: str | None = None, now: Any = None,
                 scheduler: Any = None):
        from .assets import AssetRegistry
        from .events import EventLog
        from .state import make_store

        self.url = state_url(url)
        self.file, self.source, self.now = file, source, now
        self.sink_urls, self.sinks_file = list(sinks or []), sinks_file
        self.registry, self.store = AssetRegistry.from_url(self.url), make_store(self.url)
        self.event_log = EventLog.from_url(self.url)
        self.scheduler_status = scheduler
        self.sink_results: list[dict] | None = None
        self._lock = threading.Lock()
        self._explained: OrderedDict[str, Any] = OrderedDict()
        self._asset_data: OrderedDict[str, Any] = OrderedDict()
        self._explore: OrderedDict[str, dict] = OrderedDict()
        self._plans: OrderedDict[str, dict] = OrderedDict()
        self.jobs: dict[str, dict] = {}

    @property
    def name(self) -> str:
        return self.url

    # ------------------------------------------------------------------ records
    def info(self) -> dict[str, Any]:
        from . import __version__

        return {"state": self.url, "version": __version__, "source": self.source,
                "scheduler": self.scheduler()}

    def assets(self) -> list:
        return self.registry.all()

    def asset(self, asset_id: str):
        return self.registry.get(asset_id)

    def events(self, open_only: bool = False, severity: str | None = None, asset: str | list[str] | None = None,
               label: str | None = None, since: Any = None, monitor: str | None = None,
               limit: int | None = None) -> list:
        return self.event_log.query(asset=asset, since=since, severity=severity, label=label, open_only=open_only,
                                    monitor=monitor, limit=limit)

    def event(self, event_id: str):
        return self.event_log.get(event_id)

    def explain(self, event_id: str) -> dict:
        """Why an event fired: what moved, the score breakdown and similar events, as a dict."""
        from .incidents import explain_event

        rec = self.event_log.get(event_id)
        if rec is None:
            raise KeyError(f"no event {event_id!r}")
        return jsonable(explain_event(rec, self.registry, self.store, self.event_log, file=self.file,
                                      source=self.source).to_dict())

    def label(self, event_id: str, label: str | None, note: str = ""):
        rec = self.event_log.set_label(event_id, None if label in (None, "clear") else label, note,
                                       monitor_store=self.store)
        self._explained.pop(rec.id, None)
        return rec

    def set_status(self, asset_id: str, status: str):
        if status not in ("active", "paused", "review"):
            raise ValueError(f"unknown status {status!r}: active, paused or review")
        return self.registry.set_status(asset_id, status)

    def remove(self, asset_id: str) -> None:
        if asset_id not in self.registry:
            raise KeyError(f"no asset {asset_id!r}")
        self.registry.delete(asset_id, monitor_store=self.store)
        self._asset_data.pop(asset_id, None)
        self._explore.pop(f"asset:{asset_id}", None)

    def runs(self, n: int = 50) -> list[dict]:
        from .runner import last_runs

        return last_runs(self.url, n)

    def health(self, stale_after: str = "6h") -> dict:
        from .incidents import health

        return health(self.registry, self.runs(40), self.event_log, now=self.now, stale_after=stale_after)

    def scheduler(self) -> dict | None:
        return self.scheduler_status() if callable(self.scheduler_status) else None

    # ------------------------------------------------------------------ sinks
    def _sinks(self) -> list:
        from .alerts import load_sinks

        return load_sinks(self.sink_urls or None, self.sinks_file)

    def sinks(self) -> list[dict]:
        from .alerts import redact

        return [{"name": redact(n), "type": type(s).__name__} for n, s in self._sinks()]

    def test_sinks(self) -> list[dict]:
        from .alerts import check_sinks

        self.sink_results = check_sinks(self._sinks())
        return self.sink_results

    # ------------------------------------------------------------------ explore and tuning
    def _target(self, target: str) -> dict:
        """Data for ``asset:ID`` or ``file:PATH`` (``file`` alone: the ``--file``), loaded once and kept."""
        import pandas as pd

        with self._lock:
            hit = self._explore.get(target)
            if hit is not None:
                self._explore.move_to_end(target)
                return hit
        if target.startswith("asset:"):
            from .incidents import load_asset_data

            a = self.registry.get(target[6:])
            if a is None:
                raise LookupError(f"no asset {target[6:]!r}")
            if self.source:
                end = pd.Timestamp.now(tz="UTC")
                df = load_asset_data(a, source=self.source, start=end - pd.Timedelta("30D"), end=end)
            else:
                df = load_asset_data(a, file=self.file)
        else:
            path = target[5:] if target.startswith("file:") else self.file
            if not path:
                raise LookupError("nothing to explore: highlight an asset, or start the console with --file")
            from .connectors.files import read_timeseries

            df = read_timeseries(path)
            df = df.apply(lambda c: c if c.dtype.kind in "fiub" else pd.to_numeric(c, errors="coerce"))
        df = df.dropna(axis=1, how="all")
        if not len(df) or not df.shape[1]:
            raise LookupError("no data in range")
        hit = {"data": df, "res": {}, "profile": None, "pm": None, "tune": {}}
        with self._lock:
            self._explore[target] = hit
            while len(self._explore) > 8:
                self._explore.popitem(last=False)
        return hit

    def explore(self, target: str) -> dict:
        """Load the data behind ``target`` and say what it is: ``{"tags", "rows", "start", "end"}``."""
        df = self._target(target)["data"]
        return {"target": target, "tags": list(df.columns), "rows": len(df), "start": str(df.index[0]),
                "end": str(df.index[-1])}

    def _monitors(self, target: str) -> list:
        a = self.registry.get(target[6:]) if target.startswith("asset:") else None
        return [m for m in a.monitors if m.status == "fitted"] if a else []

    def tune(self, target: str, i: int = 0) -> Any:
        """Back-test number ``i`` for ``target``: the ``i``-th fitted monitor of an asset, or the ``i``-th detector
        of :data:`DETECTORS` on a file. Raises ``LookupError`` when there is nothing to tune."""
        from .incidents import backtest_detector, backtest_monitor

        hit = self._target(target)
        if i in hit["tune"]:
            return hit["tune"][i]
        if target.startswith("asset:"):
            mons = self._monitors(target)
            if not mons:
                raise LookupError(f"{target[6:]} has no fitted monitor to tune")
            entry = mons[i % len(mons)]
            bt = backtest_monitor(self.registry.get(target[6:]), entry, hit["data"], self.store, self.event_log)
            bt.monitor = entry.name
        else:
            bt = backtest_detector(hit["data"], DETECTORS[i % len(DETECTORS)], train_fraction=0.3)
            bt.monitor = None
        hit["tune"][i] = bt
        return bt

    def tune_count(self, target: str) -> int:
        return len(self._monitors(target)) if target.startswith("asset:") else len(DETECTORS)

    def apply_threshold(self, asset_id: str, monitor: str, value: float) -> dict:
        from .incidents import apply_threshold

        apply_threshold(self.registry, self.store, asset_id, monitor, float(value))
        hit = self._explore.get(f"asset:{asset_id}")
        if hit is not None:
            hit["tune"].clear()  # back-test again against the new threshold
        return {"asset": asset_id, "monitor": monitor, "threshold": float(value)}

    # ------------------------------------------------------------------ onboarding
    def onboard_plan(self, source: str, hierarchy: str | None = None, since: str = "30D",
                     progress: Any = None) -> tuple[str, list]:
        """Read ``since`` of history from ``source``, find the assets and plan their monitors without fitting:
        ``(plan_id, [(asset, registered), ...])``. The data is kept for :meth:`onboard_fit` under ``plan_id``."""
        from .assets import plan_onboarding
        from .runner import onboarding_history

        data, h, ref = onboarding_history(source, hierarchy, since=since)
        if data is None or data.empty:
            raise ValueError(f"no data in the last {since} from {source}")
        if progress is not None:
            progress(f"read {len(data):,} rows × {data.shape[1]} tags  ·  checking the mapping and running discovery…")
        plan = plan_onboarding(data, self.registry, self.store, hierarchy=h,
                               progress=(lambda el, i, n: progress(f"discovering {el}  ({i + 1}/{n})…"))
                               if progress is not None else None)
        pid = uuid.uuid4().hex[:12]
        with self._lock:
            self._plans[pid] = {"data": data, "hier": h, "ref": ref, "source": source, "plan": plan}
            while len(self._plans) > 4:
                self._plans.popitem(last=False)
        return pid, plan

    def _plan(self, plan_id: str) -> dict:
        p = self._plans.get(plan_id)
        if p is None:
            raise LookupError(f"no onboarding plan {plan_id!r} (it expires once four newer ones are made)")
        return p

    def onboard_replan(self, plan_id: str, asset_id: str, template: str | None):
        """Plan one asset again with ``template`` (``None``: the matched one, ``""``: discovered monitors)."""
        from .assets import onboard_asset

        p = self._plan(plan_id)
        a = next((x for x, _ in p["plan"] if x.id == asset_id), None)
        if a is None:
            raise LookupError(f"{asset_id!r} is not in this plan")
        new = onboard_asset(a.id, p["data"], a.tags, self.store, template_hint=a.template_hint, template=template,
                            fit=False, qc=a.qc)
        p["plan"] = [(new, reg) if x.id == new.id else (x, reg) for x, reg in p["plan"]]
        return new

    def onboard_fit(self, plan_id: str, only: list[str] | None = None, templates: dict[str, str] | None = None,
                    progress: Any = None) -> list[dict]:
        """Fit and register the assets of a plan (``only``: these; default every one not yet registered)."""
        from .assets import onboard

        p = self._plan(plan_id)
        only = only if only is not None else [a.id for a, reg in p["plan"] if not reg]
        rows = onboard(p["data"], self.registry, self.store, hierarchy=p["hier"], only=only,
                       templates={k: v for k, v in (templates or {}).items() if k in only}, source=p["ref"],
                       progress=(lambda el, i, n: progress(f"fitting {el}  ({i + 1}/{n})")) if progress else None)
        return rows

    def onboard(self, source: str, hierarchy: str | None = None, since: str = "30D", only: list[str] | None = None,
                templates: dict[str, str] | None = None, dry_run: bool = False, progress: Any = None) -> dict:
        """Plan and fit in one go, for scripts: ``{"plan_id", "plan", "rows"}`` (no ``rows`` with ``dry_run``)."""
        pid, plan = self.onboard_plan(source, hierarchy, since, progress)
        out: dict[str, Any] = {"plan_id": pid, "plan": [{"asset": a.to_dict(), "registered": r} for a, r in plan]}
        if not dry_run:
            out["rows"] = self.onboard_fit(pid, only, templates, progress)
        return out

    # ------------------------------------------------------------------ background jobs (for the HTTP API)
    def start_job(self, kind: str, fn: Any) -> str:
        """Run ``fn(progress)`` in a thread; its progress and result are at :attr:`jobs` ``[id]``."""
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "kind": kind, "state": "running", "progress": "", "result": None, "error": None,
               "started": time.time()}
        self.jobs[jid] = job

        def progress(msg: str) -> None:
            job["progress"] = msg

        def body() -> None:
            try:
                job["result"] = fn(progress)
                job["state"] = "done"
            except Exception as e:
                job["error"], job["state"] = f"{e.args[0] if e.args else type(e).__name__}", "failed"

        threading.Thread(target=body, name=f"sigint-{kind}", daemon=True).start()
        old = sorted(self.jobs.values(), key=lambda j: j["started"])[:-50]
        for j in old:
            self.jobs.pop(j["id"], None)
        return jid

    # ------------------------------------------------------------------ views
    def view(self, name: str, width: int = 120, **p: Any) -> Any:
        """A panel as a rich renderable: ``home``, ``health``, ``runs``, ``asset`` (``id=``), ``event`` (``id=``),
        ``sinks``, ``detectors`` or ``explore`` (``target=``, ``tab=``, ...)."""
        fn = getattr(self, f"_view_{name}", None)
        if name not in VIEWS or fn is None:
            raise KeyError(f"no view {name!r}: {', '.join(VIEWS)}")
        return fn(int(width), **p)

    def _view_home(self, w: int, keys: bool = True) -> Any:
        from .panels import home_view

        return home_view(self.health(), self.event_log.all(), self.url, width=w, keys=_bool(keys))

    def _view_health(self, w: int) -> Any:
        from .panels import health_view

        return health_view(self.health(), width=w)

    def _view_runs(self, w: int) -> Any:
        from rich.text import Text

        from .console import runs_table

        runs = self.runs(50)
        return runs_table(runs) if runs else Text("no runs logged yet", "#6b7280")

    def _view_asset(self, w: int, id: str = "", data: bool = True) -> Any:
        from rich.console import Group

        from .console import asset_view

        a = self.registry.get(id)
        if a is None:
            raise KeyError(f"no asset {id!r}")
        parts = [asset_view(a)]
        df = self._asset_recent(a) if _bool(data) else None
        if df is not None and len(df):
            from .termplot import overview_table

            parts.insert(0, overview_table(df.iloc[-2000:], width=max(16, min(60, w - 60)),
                                           title=f"{a.id}  ·  recent data"))
        return Group(*parts)

    def _asset_recent(self, a) -> Any:
        if a.id in self._asset_data:
            return self._asset_data[a.id]
        from .incidents import load_asset_data

        try:
            df = load_asset_data(a, file=self.file)
        except Exception:
            df = None
        with self._lock:
            self._asset_data[a.id] = df
            while len(self._asset_data) > 32:
                self._asset_data.popitem(last=False)
        return df

    def _view_event(self, w: int, id: str = "", height: int = 5) -> Any:
        from rich.console import Group
        from rich.text import Text

        from .panels import event_header, explain_view

        rec = self.event_log.get(id)
        if rec is None:
            raise KeyError(f"no event {id!r}")
        ex = self._explained.get(rec.id)
        if ex is None:
            from .incidents import explain_event

            try:
                ex = explain_event(rec, self.registry, self.store, self.event_log, file=self.file, source=self.source)
            except Exception as e:
                msg = e.args[0] if e.args else type(e).__name__
                return Group(event_header(rec), Text(f"\n  can't chart it: {msg}", "#fbbf24"))
            with self._lock:
                self._explained[rec.id] = ex
                while len(self._explained) > 64:
                    self._explained.popitem(last=False)
        return explain_view(ex, width=w, height=int(height))

    def _view_sinks(self, w: int) -> Any:
        from rich.console import Group
        from rich.table import Table
        from rich.text import Text

        from .panels import sinks_view

        try:
            sinks = self.sinks()
        except (ValueError, KeyError, OSError) as e:
            return Text(f"can't read the sinks: {e}", "#f87171")
        if not sinks:
            return Text("No sinks configured. Events stay in Sigint's event log until one is: give --sink URL "
                        "(repeatable) or --sinks FILE, or set SIGINT_SINKS.", "#6b7280")
        t = Table(title=f"Sinks  ·  {len(sinks)} configured", title_style="sig.title", header_style="sig.key",
                  border_style="#2c3036")
        t.add_column("sink", style="sig.accent")
        t.add_column("type")
        for s in sinks:
            t.add_row(s["name"], s["type"])
        parts: list = [t, Text("\n  T sends a test alert (kind=test, severity=low) through each one.\n", "#6b7280")]
        if self.sink_results is not None:
            parts.append(sinks_view(self.sink_results))
        return Group(*parts)

    def _view_detectors(self, w: int) -> Any:
        from rich.console import Group
        from rich.text import Text

        from .console import detectors_table, stability_table
        from .registry import describe_detectors
        from .stability import stability_table as rows

        return Group(detectors_table(describe_detectors()), Text(""),
                     stability_table(rows().itertuples(index=False)))

    def _view_explore(self, w: int, target: str = "file", tab: str = "chart", mode: str = "charts",
                      scores: bool = False, detector: int = 0, window: int = 0, tune: int = 0) -> Any:
        from rich.console import Group
        from rich.text import Text

        hit = self._target(target)
        df = hit["data"]
        title = target.split(":", 1)[-1] if ":" in target else (self.file or "data")
        if tab == "chart":
            from .view import ViewOptions, detect, render
            from .view import window as cut

            win = WINDOWS[int(window) % len(WINDOWS)]
            det = DETECTORS[int(detector) % len(DETECTORS)]
            d = cut(df, last=win) if win else df
            key = (det, win)
            if key not in hit["res"]:
                try:
                    hit["res"][key] = detect(d, det, train_fraction=0.3)
                except Exception:
                    hit["res"][key] = None
            opts = ViewOptions(mode=mode, width=w, height=8, scores=_bool(scores), normalize=mode == "overlay",
                               max_charts=40)
            return render(d, hit["res"][key], opts, title=title)
        if tab == "profile":
            from .console import profile_view
            from .service.core import profile

            if hit["profile"] is None:
                hit["profile"] = profile(df)
            return profile_view(hit["profile"])
        if tab == "discover":
            import pandas as pd

            from .discovery import discover
            from .panels import discover_view
            from .preprocessing import resample

            if hit["pm"] is None:
                pm = discover(df, max_lag="2h")
                d = resample(df, pm.freq, method="time_weighted", max_gap=pd.Timedelta(pm.freq) * 20) \
                    if pm.freq else df
                hit["pm"] = (pm, d)
            pm, d = hit["pm"]
            return discover_view(pm, d, width=w - 2, top=15)
        if tab == "tune":
            from .panels import tune_view

            try:
                bt = self.tune(target, int(tune))
            except LookupError as e:
                return Text(str(e.args[0]), "#fbbf24")
            hint = Text("  n next monitor  ·  a save the suggested threshold" if target.startswith("asset:") else
                        "  n next detector", "#6b7280")
            return Group(tune_view(bt, width=w - 2), hint)
        raise KeyError(f"no explore tab {tab!r}: chart, profile, discover or tune")


def _bool(v: Any) -> bool:
    return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------- remote
class RemoteError(RuntimeError):
    pass


class RemoteOps:
    """The same calls as :class:`Ops`, sent to a running ``sigint serve`` at ``url`` (its ``/ops`` API).

    The server reads the state and the historian and draws the panels; this side needs only to reach the server.
    ``api_key`` defaults to ``SIGINT_API_KEY``. Views come back as styled text drawn at the width asked for.
    """

    remote = True

    def __init__(self, url: str, api_key: str | None = None, timeout: float = 120.0):
        self.base = url.rstrip("/")
        self.key = api_key if api_key is not None else os.environ.get("SIGINT_API_KEY")
        self.timeout = timeout
        self.sink_results: list[dict] | None = None
        self.file = self.source = None
        self.url = self.base
        self._info: dict | None = None

    @property
    def name(self) -> str:
        info = self._info or {}
        return f"{self.base} ({info.get('state', '?')})"

    def _call(self, method: str, path: str, params: dict | None = None, body: Any = None, raw: bool = False) -> Any:
        import urllib.error
        import urllib.parse
        import urllib.request

        q = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in (params or {}).items() if v is not None}
        url = f"{self.base}/ops{path}" + (f"?{urllib.parse.urlencode(q, doseq=True)}" if q else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "text/plain" if raw else "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.key:
            req.add_header("X-API-Key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                payload = r.read().decode()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                detail = json.loads(detail).get("detail", detail)
            except ValueError:
                pass
            exc = {404: KeyError, 409: LookupError, 422: ValueError, 400: ValueError}.get(e.code, RemoteError)
            raise exc(f"{detail}") from None
        except urllib.error.URLError as e:
            raise RemoteError(f"can't reach {self.base}: {e.reason}") from None
        return payload if raw else (json.loads(payload) if payload else None)

    # ------------------------------------------------------------------ records
    def info(self) -> dict:
        self._info = self._call("GET", "/info")
        return self._info

    def assets(self) -> list:
        from .assets import Asset

        return [Asset.from_dict(d) for d in self._call("GET", "/assets")]

    def asset(self, asset_id: str):
        from .assets import Asset

        try:
            return Asset.from_dict(self._call("GET", f"/assets/{asset_id}"))
        except KeyError:
            return None

    def events(self, open_only: bool = False, severity: str | None = None, asset: str | list[str] | None = None,
               label: str | None = None, since: Any = None, monitor: str | None = None,
               limit: int | None = None) -> list:
        from .events import EventRecord

        rows = self._call("GET", "/events", {"open": open_only, "severity": severity, "asset": asset, "label": label,
                                             "since": since, "monitor": monitor, "limit": limit})
        return [EventRecord.from_dict(d) for d in rows]

    def event(self, event_id: str):
        from .events import EventRecord

        try:
            return EventRecord.from_dict(self._call("GET", f"/events/{event_id}"))
        except KeyError:
            return None

    def explain(self, event_id: str) -> dict:
        return self._call("GET", f"/events/{event_id}/explain")

    def label(self, event_id: str, label: str | None, note: str = ""):
        from .events import EventRecord

        return EventRecord.from_dict(self._call("POST", f"/events/{event_id}/label",
                                                body={"label": label or "clear", "note": note}))

    def set_status(self, asset_id: str, status: str):
        from .assets import Asset

        return Asset.from_dict(self._call("POST", f"/assets/{asset_id}/status", body={"status": status}))

    def remove(self, asset_id: str) -> None:
        self._call("DELETE", f"/assets/{asset_id}")

    def runs(self, n: int = 50) -> list[dict]:
        return self._call("GET", "/runs", {"n": n})

    def health(self, stale_after: str = "6h") -> dict:
        return self._call("GET", "/health", {"stale_after": stale_after})

    def scheduler(self) -> dict | None:
        return self._call("GET", "/scheduler")

    def sinks(self) -> list[dict]:
        return self._call("GET", "/sinks")

    def test_sinks(self) -> list[dict]:
        self.sink_results = self._call("POST", "/sinks/test")
        return self.sink_results

    # ------------------------------------------------------------------ explore and tuning
    def explore(self, target: str) -> dict:
        return self._call("GET", "/explore", {"target": target})

    def tune(self, target: str, i: int = 0) -> Any:
        from types import SimpleNamespace

        d = self._call("GET", "/explore/tune", {"target": target, "i": i})
        return SimpleNamespace(**d)

    def tune_count(self, target: str) -> int:
        return int(self._call("GET", "/explore/tune/count", {"target": target})["count"])

    def apply_threshold(self, asset_id: str, monitor: str, value: float) -> dict:
        return self._call("POST", f"/assets/{asset_id}/monitors/{monitor}/threshold", body={"value": value})

    # ------------------------------------------------------------------ onboarding (as jobs on the server)
    def _wait(self, jid: str, progress: Any = None, poll: float = 0.5) -> Any:
        while True:
            j = self._call("GET", f"/jobs/{jid}")
            if progress is not None and j.get("progress"):
                progress(j["progress"])
            if j["state"] == "done":
                return j["result"]
            if j["state"] == "failed":
                raise ValueError(j.get("error") or "the job failed")
            time.sleep(poll)

    def onboard_plan(self, source: str, hierarchy: str | None = None, since: str = "30D",
                     progress: Any = None) -> tuple[str, list]:
        from .assets import Asset

        jid = self._call("POST", "/onboard/plan", body={"source": source, "hierarchy": hierarchy, "since": since})["job"]
        res = self._wait(jid, progress)
        return res["plan_id"], [(Asset.from_dict(p["asset"]), p["registered"]) for p in res["plan"]]

    def onboard_replan(self, plan_id: str, asset_id: str, template: str | None):
        from .assets import Asset

        return Asset.from_dict(self._call("POST", f"/onboard/{plan_id}/replan",
                                          body={"asset": asset_id, "template": template}))

    def onboard(self, source: str, hierarchy: str | None = None, since: str = "30D", only: list[str] | None = None,
                templates: dict[str, str] | None = None, dry_run: bool = False, progress: Any = None) -> dict:
        jid = self._call("POST", "/onboard", body={"source": source, "hierarchy": hierarchy, "since": since,
                                                   "only": only, "templates": templates, "dry_run": dry_run})["job"]
        return self._wait(jid, progress)

    def onboard_fit(self, plan_id: str, only: list[str] | None = None, templates: dict[str, str] | None = None,
                    progress: Any = None) -> list[dict]:
        jid = self._call("POST", f"/onboard/{plan_id}/fit", body={"only": only, "templates": templates})["job"]
        return self._wait(jid, progress)

    # ------------------------------------------------------------------ views
    def view(self, name: str, width: int = 120, **p: Any) -> Any:
        from rich.text import Text

        return Text.from_ansi(self._call("GET", f"/view/{name}", {"width": width, **p}, raw=True))


def ansi(renderable: Any, width: int) -> str:
    """A renderable as ANSI text in Sigint's theme."""
    import io

    from rich.console import Console

    from .console import THEME

    buf = io.StringIO()
    Console(theme=THEME, file=buf, width=width, force_terminal=True, color_system="truecolor",
            highlight=False).print(renderable)
    return buf.getvalue()
