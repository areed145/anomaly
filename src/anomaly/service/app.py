"""REST + WebSocket service.

Run:  ``anomaly serve --port 8000``  or  ``uvicorn anomaly.service.app:app``

Environment:
  ANOMALY_STATE_URL  where monitor state lives (``sqlite:///anomaly_state.db`` default,
                     ``file:///dir``, ``redis://host:6379/0``, ``memory://``)
  ANOMALY_API_KEY    if set, every request must send ``X-API-Key``

OpenAPI docs are served at ``/docs``.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from .. import __version__
from . import core


def _auth(x_api_key: str | None = Header(default=None)) -> None:
    key = os.environ.get("ANOMALY_API_KEY")
    if key and x_api_key != key:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


class DetectRequest(BaseModel):
    data: dict[str, Any] = Field(..., description="series / records / columns payload (see docs)")
    pipeline: dict[str, Any] = Field(..., description="Pipeline config, e.g. {'detector': 'robust_z'}")
    fit_data: dict[str, Any] | None = Field(None, description="known-good history to fit on")
    train_fraction: float | None = Field(None, description="fit on the first fraction of data instead")
    include_scores: bool = True
    max_points: int | None = None


class ProfileRequest(BaseModel):
    data: dict[str, Any]


class ForecastRequest(BaseModel):
    data: dict[str, Any]
    tag: str | None = None
    setpoints: dict[str, float] = Field(default_factory=dict, description="high / high_high / low / low_low")
    horizon: str = "24h"


class LoopRequest(BaseModel):
    data: dict[str, Any]
    pv: str
    sp: str | float
    op: str | None = None
    mode: str | None = None


class AlarmLogRequest(BaseModel):
    records: list[dict[str, Any]]
    operators: int = 1


class DiscoverRequest(BaseModel):
    data: dict[str, Any]
    freq: str | None = None
    max_lag: str = "2h"
    max_proxies: int = 10


class DataRequest(BaseModel):
    data: dict[str, Any]


class MetadataQCRequest(BaseModel):
    data: dict[str, Any]
    mapping: list[dict[str, Any]] = Field(description="[{element, attribute, tag, template?}]")
    required: dict[str, list[str]] | None = None
    freq: str = "1h"


class VirtualWellTestRequest(BaseModel):
    data: dict[str, Any]
    facility: str
    wells: list[str]
    status: dict[str, str] | None = None
    pressure: dict[str, str] | None = None
    drivers: dict[str, dict[str, str]] | None = None
    tests: list[dict[str, Any]] | None = None
    freq: str = "1h"
    window: str | None = None


class RULRequest(BaseModel):
    data: dict[str, Any]
    tag: str
    limit: float
    window: str = "14D"
    model: str = "linear"
    direction: str | None = None


class FloodRequest(BaseModel):
    records: list[dict[str, Any]]
    process: dict[str, Any] | None = None
    chatter: str | None = "2min"
    threshold: int = 10


class DefermentRequest(BaseModel):
    data: dict[str, Any]
    rate: str
    causes: dict[str, str] | None = None
    potential: str | None = None
    window: str = "7D"
    min_loss: float = 0.05
    min_duration: str = "2h"


class AirRequest(BaseModel):
    data: dict[str, Any]
    loads: dict[str, str] = Field(..., description="unit -> load state tag (0/1)")
    capacity: dict[str, float] = Field(..., description="unit -> rated capacity (scfm, Nm3/h, ...)")
    flow: str | None = None
    dew_point: str | None = None
    tower: str | None = None
    switch_every: str | None = None
    dew_limit: float = -40.0


class BatchRequest(BaseModel):
    data: dict[str, Any]
    batch_tag: str
    phase_tag: str | None = None
    tags: list[str] | None = None
    reference: list[str] | None = None
    n_points: int = 50
    k: float = 4.0


class HealthRequest(BaseModel):
    entities: list[dict[str, Any]]
    rollups: dict[str, list[str]] | None = None
    weights: dict[str, float] | None = None
    horizon_days: float = 30.0


class LabelRequest(BaseModel):
    start: str
    end: str
    label: str = Field(..., description="true | false | known")
    note: str = ""


class WindowRequest(BaseModel):
    start: str
    end: str
    note: str = ""


class MonitorCreate(BaseModel):
    series_id: str
    pipeline: dict[str, Any]
    fit_data: dict[str, Any] | None = None
    lookback: Any = None
    replace: bool = False


class ProcessRequest(BaseModel):
    data: dict[str, Any]
    include_scores: bool = True


def create_app(service: core.MonitorService | None = None) -> FastAPI:
    app = FastAPI(title="anomaly", version=__version__,
                  description="Time series anomaly detection for industrial historian data.")
    svc = service or core.MonitorService()
    app.state.monitors = svc
    deps = [Depends(_auth)]

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except FileExistsError as e:
            raise HTTPException(409, str(e)) from e
        except KeyError as e:
            raise HTTPException(404 if "no saved state" in str(e) else 400, str(e)) from e
        except ValueError as e:
            code = 404 if "no saved state" in str(e) else 400
            raise HTTPException(code, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/detectors", dependencies=deps)
    def detectors():
        return core.catalogue()

    @app.post("/profile", dependencies=deps)
    def profile(req: ProfileRequest):
        return guard(lambda: core.profile(core.parse_data(req.data)))

    @app.post("/detect", dependencies=deps)
    def detect(req: DetectRequest):
        return guard(core.detect, req.data, req.pipeline, req.fit_data, req.train_fraction,
                     req.include_scores, req.max_points)

    @app.post("/forecast", dependencies=deps)
    def forecast(req: ForecastRequest):
        return guard(core.forecast, req.data, req.tag, req.setpoints, req.horizon)

    @app.post("/loops/assess", dependencies=deps)
    def loops_assess(req: LoopRequest):
        return guard(core.assess_loop, req.data, req.pv, req.sp, req.op, req.mode)

    @app.post("/discover", dependencies=deps)
    def discover(req: DiscoverRequest):
        return guard(core.discover_process, req.data, req.freq, req.max_lag, req.max_proxies)

    @app.post("/running", dependencies=deps)
    def running(req: DataRequest):
        return guard(core.running_condition, req.data)

    @app.post("/metadata/qc", dependencies=deps)
    def metadata_qc(req: MetadataQCRequest):
        return guard(core.metadata_qc, req.data, req.mapping, req.required, req.freq)

    @app.post("/production/virtual-well-tests", dependencies=deps)
    def virtual_well_tests(req: VirtualWellTestRequest):
        return guard(core.virtual_well_tests, req.data, req.facility, req.wells, req.status, req.pressure,
                     req.drivers, req.tests, req.freq, req.window)

    @app.post("/equipment/remaining-life", dependencies=deps)
    def remaining_life(req: RULRequest):
        return guard(core.remaining_life, req.data, req.tag, req.limit, req.window, req.model, req.direction)

    @app.post("/alarms/floods", dependencies=deps)
    def alarm_floods(req: FloodRequest):
        return guard(core.alarm_floods, req.records, req.process, req.chatter, req.threshold)

    @app.post("/production/deferment", dependencies=deps)
    def deferment(req: DefermentRequest):
        return guard(core.deferment, req.data, req.rate, req.causes, req.potential, req.window, req.min_loss,
                     req.min_duration)

    @app.post("/air/system", dependencies=deps)
    def air_system(req: AirRequest):
        return guard(core.air_system, req.data, req.loads, req.capacity, req.flow, req.dew_point, req.tower,
                     req.switch_every, req.dew_limit)

    @app.post("/batches/compare", dependencies=deps)
    def batch_compare(req: BatchRequest):
        return guard(core.batch_compare, req.data, req.batch_tag, req.phase_tag, req.tags, req.reference,
                     req.n_points, req.k)

    @app.post("/entities/health", dependencies=deps)
    def entity_health(req: HealthRequest):
        return guard(core.entity_health, req.entities, req.rollups, req.weights, req.horizon_days)

    @app.post("/alarms/kpis", dependencies=deps)
    def alarms_kpis(req: AlarmLogRequest):
        return guard(core.alarm_kpis, req.records, operators=req.operators)

    @app.get("/templates", dependencies=deps)
    def templates():
        return core.templates()

    @app.get("/monitors", dependencies=deps)
    def list_monitors():
        return svc.list()

    @app.post("/monitors", dependencies=deps, status_code=201)
    def create_monitor(req: MonitorCreate):
        return guard(svc.create, req.series_id, req.pipeline, req.fit_data, req.lookback, req.replace)

    @app.get("/monitors/{series_id:path}/info", dependencies=deps)
    def monitor_info(series_id: str):
        return guard(svc.info, series_id)

    @app.post("/monitors/{series_id:path}/fit", dependencies=deps)
    def monitor_fit(series_id: str, req: ProcessRequest):
        return guard(svc.fit, series_id, req.data)

    @app.post("/monitors/{series_id:path}/process", dependencies=deps)
    def monitor_process(series_id: str, req: ProcessRequest):
        return guard(svc.process, series_id, req.data, req.include_scores)

    @app.get("/monitors/{series_id:path}/drift", dependencies=deps)
    def monitor_drift(series_id: str):
        return guard(svc.drift, series_id)

    @app.post("/monitors/{series_id:path}/labels", dependencies=deps)
    def monitor_label(series_id: str, req: LabelRequest):
        return guard(svc.label, series_id, req.start, req.end, req.label, req.note)

    @app.post("/monitors/{series_id:path}/tune", dependencies=deps)
    def monitor_tune(series_id: str, apply: bool = True):
        return guard(svc.tune, series_id, apply)

    @app.post("/monitors/{series_id:path}/maintenance", dependencies=deps)
    def monitor_maintenance(series_id: str, req: WindowRequest):
        return guard(svc.maintenance, series_id, req.start, req.end, req.note)

    @app.delete("/monitors/{series_id:path}", dependencies=deps, status_code=204)
    def monitor_delete(series_id: str):
        svc.delete(series_id)

    @app.websocket("/monitors/{series_id:path}/ws")
    async def monitor_ws(ws: WebSocket, series_id: str):
        """Send ``{"data": {...}}`` messages; receive the processed result for each."""
        key = os.environ.get("ANOMALY_API_KEY")
        if key and ws.headers.get("x-api-key") != key and ws.query_params.get("api_key") != key:
            await ws.close(code=4401)
            return
        await ws.accept()
        try:
            while True:
                msg = await ws.receive_json()
                try:
                    out = svc.process(series_id, msg.get("data", msg), msg.get("include_scores", True))
                except Exception as e:  # report and keep the socket open
                    out = {"error": str(e)}
                await ws.send_json(out)
        except WebSocketDisconnect:
            return

    return app


app = create_app() if os.environ.get("ANOMALY_NO_APP") is None else None
