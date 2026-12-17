# REST endpoints

The service is `anomaly serve` (or the Docker image). Interactive documentation is at `/docs` on a running service; see [the API screen](../screens/api.md). If `ANOMALY_API_KEY` is set, send it as `X-API-Key`. Generated from the OpenAPI spec by `tools/docs_reference.py`.

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | Service status (liveness). |
| `GET` | `/detectors` | List detectors with their parameters. |
| `POST` | `/profile` | Profile tags: sampling, gaps, ranges, stuck fractions. |
| `POST` | `/detect` | Run a pipeline over data in the request; returns scores and events. |
| `POST` | `/forecast` | Probability and time for a tag to cross its set points. |
| `POST` | `/loops/assess` | Control-loop performance: oscillation, stiction, saturation, tuning hints. |
| `POST` | `/discover` | Process discovery: running rule, units, key tags, loops, FOPDT models, suggested monitors. |
| `POST` | `/running` | Infer when an asset is running from its tags. |
| `POST` | `/metadata/qc` | Check an AF-style tag mapping against the data. |
| `POST` | `/production/virtual-well-tests` | Per-well rates from a facility meter, on/off status and drivers. |
| `POST` | `/equipment/remaining-life` | Time until a health index reaches its limit, with a band. |
| `POST` | `/alarms/floods` | Alarm floods, their root candidates and recurring families. |
| `POST` | `/production/deferment` | Deferment events, causes, Pareto and unexplained share. |
| `POST` | `/air/system` | Air System |
| `POST` | `/batches/compare` | Batch Compare |
| `POST` | `/entities/health` | 0-100 health scores with reasons, and roll-ups. |
| `POST` | `/alarms/kpis` | Alarm-system KPIs (ISA-18.2 / EEMUA 191). |
| `GET` | `/templates` | List asset templates. |
| `GET` | `/monitors` | List monitors (GET) or create one (POST). |
| `POST` | `/monitors` | List monitors (GET) or create one (POST). |
| `GET` | `/monitors/{series_id}/info` | A monitor's configuration and state summary. |
| `POST` | `/monitors/{series_id}/fit` | Fit a monitor on training data. |
| `POST` | `/monitors/{series_id}/process` | Score new rows incrementally and update state and alerts. |
| `GET` | `/monitors/{series_id}/drift` | Drift of recent data from the training data. |
| `POST` | `/monitors/{series_id}/labels` | Label an event as confirmed or rejected. |
| `POST` | `/monitors/{series_id}/tune` | Re-tune the threshold from labels. |
| `POST` | `/monitors/{series_id}/maintenance` | Add a maintenance window (no alerts, no learning). |
| `DELETE` | `/monitors/{series_id}` | Delete a monitor. |

The websocket `/monitors/{series_id}/ws` streams samples in and scores out for streaming detectors.

