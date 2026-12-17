import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from anomaly.service.app import create_app  # noqa: E402
from anomaly.service.core import MonitorService, frame_to_json  # noqa: E402


@pytest.fixture
def client():
    return TestClient(create_app(MonitorService("memory://")))


def test_health_and_catalogue(client):
    assert client.get("/health").json()["status"] == "ok"
    assert any(d["name"] == "pca" for d in client.get("/detectors").json())


def test_detect_and_profile(client, compressor):
    d, _, _ = compressor
    r = client.post("/detect", json={"data": frame_to_json(d[["vibration"]]),
                                     "pipeline": {"detector": {"name": "robust_z", "params": {"window": "1h"}}},
                                     "include_scores": False})
    assert r.status_code == 200 and r.json()["n_flagged"] > 0
    p = client.post("/profile", json={"data": frame_to_json(d.iloc[:500])}).json()
    assert "speed" in p["tags"]


def test_records_payload(client):
    recs = [{"timestamp": f"2026-01-01T00:{i:02d}:00Z", "tag": "PT1", "value": (100 if i == 30 else 1.0)}
            for i in range(60)] + [{"timestamp": "2026-01-01T00:10:30Z", "tag": "PT1", "value": "I/O Timeout"}]
    r = client.post("/detect", json={"data": {"records": recs},
                                     "pipeline": {"detector": {"name": "range", "params": {"high": 50}}}})
    assert r.json()["n_flagged"] == 1


def test_monitor_lifecycle(client, compressor):
    d, _, _ = compressor
    cols = ["discharge_p_a", "discharge_p_b"]
    r = client.post("/monitors", json={"series_id": "C1/pt", "pipeline": {"detector": {
        "name": "sensor_fusion", "params": {"columns": cols}}}, "fit_data": frame_to_json(d.iloc[:3000][cols])})
    assert r.status_code == 201
    assert client.post("/monitors", json={"series_id": "C1/pt", "pipeline": {"detector": "kalman"}}).status_code == 409
    j = client.post("/monitors/C1/pt/process", json={"data": frame_to_json(d.iloc[2900:4000][cols])}).json()
    assert j["n_points"] == 1000
    with client.websocket_connect("/monitors/C1/pt/ws") as ws:
        ws.send_json({"data": frame_to_json(d.iloc[4000:4010][cols])})
        assert ws.receive_json()["n_points"] == 10
    assert client.post("/monitors/missing/process", json={"data": frame_to_json(d.iloc[:5][cols])}).status_code == 404
    assert client.delete("/monitors/C1/pt").status_code == 204


def test_mcp_server_builds():
    pytest.importorskip("mcp")
    from anomaly.service.mcp_server import build_server

    assert build_server(MonitorService("memory://")) is not None


def test_forecast_loops_templates_feedback(client, compressor):
    import numpy as np
    import pandas as pd

    idx = pd.date_range("2026-01-01", periods=300, freq="h")
    x = pd.DataFrame({"tt": 100 + np.linspace(0, 30, 300)}, index=idx)
    f = client.post("/forecast", json={"data": frame_to_json(x), "setpoints": {"high": 133}, "horizon": "48h"}).json()
    assert f["status"] in ("developing", "watch") and f["slope_per_hour"] > 0
    assert client.get("/templates").status_code == 200
    d, _, _ = compressor
    r = client.post("/monitors", json={"series_id": "v", "pipeline": {"detector": "robust_z", "columns": ["vibration"]},
                                       "fit_data": frame_to_json(d.iloc[:3000])})
    assert r.status_code == 201
    client.post("/monitors/v/process", json={"data": frame_to_json(d.iloc[3000:6000])})
    assert client.get("/monitors/v/drift").json()["status"] in ("ok", "warn", "drift")
    assert client.post("/monitors/v/labels", json={"start": str(d.index[3000]), "end": str(d.index[3100]),
                                                   "label": "false"}).json()["labels"] == 1
    assert client.post("/monitors/v/maintenance", json={"start": str(d.index[7000]),
                                                        "end": str(d.index[7100])}).status_code == 200


def test_discovery_and_qc_endpoints(client):
    from anomaly.scenarios import corrupt_metadata, esp_wells, three_stage_compressor

    d = three_stage_compressor(days_=4, freq="5min").data
    r = client.post("/running", json={"data": frame_to_json(d)})
    assert r.status_code == 200 and r.json()["rule"]
    scn = esp_wells()
    data, mapping, _ = corrupt_metadata(scn, seed=1)
    r = client.post("/metadata/qc", json={"data": frame_to_json(data.resample("1h").mean()),
                                          "mapping": mapping[["element", "attribute", "tag", "template"]]
                                          .to_dict("records")})
    assert r.status_code == 200 and len(r.json()["issues"]) >= 3


def test_operations_endpoints(client):
    import numpy as np
    import pandas as pd

    t = pd.date_range("2026-01-01", periods=30 * 24, freq="1h")
    h = pd.DataFrame({"eta": 0.8 - 0.002 * np.arange(len(t)) / 24, "rate": 100.0, "comp": 1.0}, index=t)
    h.iloc[200:220, 1] = 0.0
    h.iloc[200:220, 2] = 0.0
    r = client.post("/equipment/remaining-life", json={"data": frame_to_json(h[["eta"]]), "tag": "eta",
                                                        "limit": 0.7, "window": "10D"}).json()
    assert r["status"] == "degrading" and 15 < r["rul_days"] < 25
    r = client.post("/production/deferment", json={"data": frame_to_json(h), "rate": "rate",
                                                    "causes": {"compressor down": "comp < 0.5"}}).json()
    assert r["events"][0]["cause"] == "compressor down"
    from anomaly.scenarios import alarm_journal

    log = alarm_journal().meta["log"].head(3000)
    recs = log.assign(timestamp=log["timestamp"].astype(str), end=log["end"].astype(str)).to_dict("records")
    r = client.post("/alarms/floods", json={"records": recs}).json()
    assert len(r["floods"]) >= 3 and len(r["roots"]) > 0


def test_entity_health_endpoint():
    from anomaly.service import core

    out = core.entity_health(
        [{"entity": "GL-01", "indices": {"casing drop": {"value": 80, "good": 10, "bad": 90}}},
         {"entity": "GL-02", "availability": {"trips": 0, "uptime": 1.0}}],
        rollups={"PAD-1": ["GL-01", "GL-02"]})
    assert set(out["entities"]) == {"GL-01", "GL-02", "PAD-1"}
    assert out["entities"]["GL-01"]["score"] < out["entities"]["GL-02"]["score"]
    assert out["table"][0]["entity"] == "GL-01"


def test_air_and_batch_endpoints():
    from anomaly.scenarios import batch_reactor, instrument_air
    from anomaly.service import core

    s = instrument_air(days_=3)
    d = s.data.resample("1min").last()
    data = {"timestamps": [t.isoformat() for t in d.index], "columns": {c: d[c].tolist() for c in d.columns}}
    out = core.air_system(data, {"C1": "C1.load", "C2": "C2.load"}, {"C1": 400, "C2": 400}, flow="HDR.flow",
                          dew_point="DRY.dew_point")
    assert {"cycles", "demand_floor", "n_plus_1", "dryer"} <= set(out)
    b = batch_reactor(n_batches=8).data.iloc[::4]
    data = {"timestamps": [t.isoformat() for t in b.index], "columns": {c: b[c].tolist() for c in b.columns}}
    out = core.batch_compare(data, "B.batch_id", phase_tag="B.phase", n_points=20)
    assert len(out["scores"]) == 8 and out["reference"][0] == "B0001"
