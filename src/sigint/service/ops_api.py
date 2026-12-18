"""The operations API, ``/ops`` on ``sigint serve``: the console's calls over HTTP, and JSON for scripts and CI.

Every route is one method of :class:`sigint.ops.Ops`, the layer the console and the diagnostics UI use too, so the
three read the same state the same way. ``sigint --connect URL`` drives the console through these routes
(:class:`sigint.ops.RemoteOps`). Onboarding runs as a background job: ``POST /ops/onboard`` (or ``/ops/onboard/plan``
then ``/ops/onboard/{plan_id}/fit``) returns a job id to poll at ``GET /ops/jobs/{id}``.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..ops import Ops, ansi, jsonable


class StatusBody(BaseModel):
    status: str = Field(examples=["active"], description="active, paused or review")


class ThresholdBody(BaseModel):
    value: float = Field(examples=[3.2])


class LabelBody(BaseModel):
    label: str | None = Field(None, examples=["false"], description="true, false, known, or null to clear")
    note: str = Field("", examples=["compressor wash"])


class PlanBody(BaseModel):
    source: str = Field(examples=["pi+https://pi.example/piwebapi"])
    hierarchy: str | None = Field(None, examples=["\\\\AFSRV\\Permian"])
    since: str = "30D"


class OnboardBody(PlanBody):
    only: list[str] | None = None
    templates: dict[str, str] | None = None
    dry_run: bool = False


class ReplanBody(BaseModel):
    asset: str
    template: str | None = None


class FitBody(BaseModel):
    only: list[str] | None = None
    templates: dict[str, str] | None = None


def ops_router(ops: Ops, auth: Any = None) -> APIRouter:
    """The ``/ops`` API over ``ops``: JSON for scripts and CI, and the console's calls for ``sigint --connect``."""
    r = APIRouter(prefix="/ops", tags=["Operations"], dependencies=[Depends(auth)] if auth else [])

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except KeyError as e:
            raise HTTPException(404, str(e.args[0] if e.args else e)) from e
        except LookupError as e:
            raise HTTPException(409, str(e.args[0] if e.args else e)) from e
        except ValueError as e:
            raise HTTPException(422, str(e.args[0] if e.args else e)) from e

    @r.get("/info", summary="State URL, version and scheduler status")
    def info():
        return jsonable(ops.info())

    @r.get("/assets", summary="Every registered asset: tags, monitors, methods, discovery, QC, last run")
    def assets():
        return [a.to_dict() for a in ops.assets()]

    @r.get("/assets/{asset_id}", summary="One asset")
    def asset(asset_id: str):
        a = ops.asset(asset_id)
        if a is None:
            raise HTTPException(404, f"no asset {asset_id!r}")
        return a.to_dict()

    @r.post("/assets/{asset_id}/status", summary="Approve (active), pause or send an asset back to review")
    def status(asset_id: str, body: StatusBody):
        if asset_id not in ops.registry:
            raise HTTPException(404, f"no asset {asset_id!r}")
        return guard(ops.set_status, asset_id, body.status).to_dict()

    @r.delete("/assets/{asset_id}", summary="Remove an asset and its monitors' state (its events stay)")
    def remove(asset_id: str):
        guard(ops.remove, asset_id)
        return {"removed": asset_id}

    @r.post("/assets/{asset_id}/monitors/{monitor}/threshold", summary="Save a monitor's threshold")
    def threshold(asset_id: str, monitor: str, body: ThresholdBody):
        return guard(ops.apply_threshold, asset_id, monitor, body.value)

    @r.get("/events", summary="Events, newest first, filtered")
    def events(open: bool = False, severity: str | None = None, asset: Annotated[list[str] | None, Query()] = None,
               label: str | None = None, since: str | None = None, monitor: str | None = None,
               limit: Annotated[int | None, Query(ge=1)] = None):
        recs = guard(ops.events, open_only=open, severity=severity, asset=asset, label=label, since=since,
                     monitor=monitor, limit=limit)
        return [e.to_dict() for e in recs]

    @r.get("/events/{event_id}", summary="One event (the first 4+ characters of its id are enough)")
    def event(event_id: str):
        rec = ops.event(event_id)
        if rec is None:
            raise HTTPException(404, f"no event {event_id!r}")
        return rec.to_dict()

    @r.post("/events/{event_id}/label", summary="Mark an event real (true), a false alarm (false), expected (known) "
                                                "or clear the label")
    def label(event_id: str, body: LabelBody):
        if ops.event(event_id) is None:
            raise HTTPException(404, f"no event {event_id!r}")
        return guard(ops.label, event_id, body.label, body.note).to_dict()

    @r.get("/events/{event_id}/explain", summary="Why an event fired: what moved, score breakdown, similar events")
    def explain(event_id: str):
        from ..incidents import explain_event

        rec = ops.event(event_id)
        if rec is None:
            raise HTTPException(404, f"no event {event_id!r}")
        ex = guard(explain_event, rec, ops.registry, ops.store, ops.event_log, file=ops.file, source=ops.source)
        return jsonable(ex.to_dict())

    @r.get("/runs", summary="The run log, newest first")
    def runs(n: Annotated[int, Query(ge=1, le=1000)] = 50):
        return jsonable(ops.runs(n))

    @r.get("/health", summary="Runner health: scheduler, and per asset the last pull, lag, state and events")
    def health(stale_after: str = "6h"):
        h = guard(ops.health, stale_after)
        return jsonable(h)

    @r.get("/scheduler", summary="The scheduler in this process (sigint serve --source)")
    def scheduler():
        return jsonable(ops.scheduler())

    @r.get("/sinks", summary="Where events are forwarded")
    def sinks():
        return guard(ops.sinks)

    @r.post("/sinks/test", summary="Send a test alert through each sink and report delivery")
    def sinks_test():
        return jsonable(guard(ops.test_sinks))

    @r.get("/explore", summary="Load the data behind asset:ID or file:PATH")
    def explore(target: str):
        return guard(ops.explore, target)

    @r.get("/explore/tune", summary="Back-test the i-th monitor of an asset (or detector on a file) over a "
                                    "threshold grid")
    def tune(target: str, i: int = 0):
        bt = guard(ops.tune, target, i)
        return jsonable({**bt.to_dict(), "monitor": getattr(bt, "monitor", None)})

    @r.get("/explore/tune/count", include_in_schema=False)
    def tune_count(target: str):
        return {"count": guard(ops.tune_count, target)}

    @r.post("/onboard", summary="Onboard from a source in one go (plan, then fit), as a background job")
    def onboard(body: OnboardBody):
        jid = ops.start_job("onboard", lambda progress: jsonable(ops.onboard(
            body.source, hierarchy=body.hierarchy, since=body.since or "30D", only=body.only, templates=body.templates,
            dry_run=body.dry_run, progress=progress)))
        return {"job": jid}

    @r.post("/onboard/plan", summary="Find the assets and plan their monitors, without fitting (a job)")
    def onboard_plan(body: PlanBody):
        def run(progress):
            pid, plan = ops.onboard_plan(body.source, body.hierarchy, body.since or "30D", progress)
            return {"plan_id": pid, "plan": [{"asset": a.to_dict(), "registered": reg} for a, reg in plan]}

        return {"job": ops.start_job("plan", run)}

    @r.post("/onboard/{plan_id}/replan", summary="Plan one asset of a plan again with another template")
    def onboard_replan(plan_id: str, body: ReplanBody):
        return guard(ops.onboard_replan, plan_id, body.asset, body.template).to_dict()

    @r.post("/onboard/{plan_id}/fit", summary="Fit and register the assets of a plan (a job)")
    def onboard_fit(plan_id: str, body: FitBody | None = None):
        body = body or FitBody()
        guard(ops._plan, plan_id)
        jid = ops.start_job("fit", lambda progress: jsonable(ops.onboard_fit(plan_id, body.only, body.templates,
                                                                             progress)))
        return {"job": jid}

    @r.get("/jobs/{job_id}", summary="A background job: state, progress and result")
    def job(job_id: str):
        j = ops.jobs.get(job_id)
        if j is None:
            raise HTTPException(404, f"no job {job_id!r}")
        return jsonable(j)

    @r.get("/view/{name}", response_class=PlainTextResponse,
           summary="A console panel drawn as ANSI text at ?width= (for `sigint --connect`)")
    def view(name: str, width: Annotated[int, Query(ge=40, le=400)] = 120, id: str | None = None, target: str | None = None,
             tab: str | None = None, mode: str | None = None, scores: bool | None = None,
             detector: int | None = None, window: int | None = None, tune: int | None = None,
             height: int | None = None, keys: bool | None = None):
        p = {k: v for k, v in {"id": id, "target": target, "tab": tab, "mode": mode, "scores": scores,
                               "detector": detector, "window": window, "tune": tune, "height": height,
                               "keys": keys}.items() if v is not None}
        return ansi(guard(ops.view, name, width, **p), width)

    return r
