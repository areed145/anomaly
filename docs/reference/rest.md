# REST endpoints

The service is `sigint serve` (or the Docker image). Interactive documentation is at `/docs` on a running service; see [the API screen](../screens/api.md). If `SIGINT_API_KEY` is set, send it as `X-API-Key`. Each endpoint wraps a function of the `sigint` package, named below. Generated from the OpenAPI spec by `tools/docs_reference.py`.

## Data in requests

Every `data` field takes one of three shapes (the same as the Python `sigint.io` readers):

* **series**: `{"series": {"<tag>": {"timestamps": [...], "values": [...]}, ...}}`. Each tag keeps its own
  timestamps, so irregular historian data goes in as it is.
* **records**: `{"records": [{"timestamp": ..., "tag": ..., "value": ...}, ...]}`. Long format, as a PI or SQL
  export gives it.
* **columns**: `{"timestamps": [...], "columns": {"<tag>": [...], ...}}`. Wide format, one shared index.

Timestamps are ISO 8601. PI digital states and bad-value strings (`"Shutdown"`, `"I/O Timeout"`, ...) become
missing values. Durations such as `window`, `horizon` and `freq` are pandas strings (`"2h"`, `"7D"`).

## Service

Liveness and what the service knows: detectors and asset templates.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `GET` | `/health` | Service status |  |
| `GET` | `/detectors` | List detectors | `sigint.registry.describe_detectors` |
| `GET` | `/templates` | List asset templates | `sigint.templates.list_templates` |

### `GET /health`

Liveness check. Returns `{"status": "ok", "version": ...}`. Never needs an API key, so a load balancer can call it.

### `GET /detectors`

Wraps `sigint.registry.describe_detectors`.

Every detector that can be named in a pipeline config, with its kind, whether it is multivariate, a one-line
summary and its parameters with their defaults. Use a `name` and `params` from here in `pipeline.detector`.

### `GET /templates`

Wraps `sigint.templates.list_templates`.

Asset templates (compressor, ESP, gas-lift well, ...): the roles their tags play, derived signals, the monitors
and forecasts each one runs, and fault signatures used for root-cause hints.

## Detection

One-shot anomaly detection and data profiling on data sent with the request.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/profile` | Profile tags | `sigint.service.core.profile` |
| `POST` | `/detect` | Run a detection pipeline | `sigint.Pipeline` |

### `POST /profile`

Wraps `sigint.service.core.profile`.

Describes each tag before you pick detectors: sample count, missing fraction, start and end, median and p95
sampling interval, whether sampling is regular and a suggested resample frequency, long gaps, min / max / mean /
std and the fraction of unchanged samples (stuck sensors). With several tags it also lists the most correlated
pairs and returns `suggestions` for a first pipeline. Uses `sigint.preprocess.infer_sampling` and `find_gaps`.

### `POST /detect`

Wraps `sigint.Pipeline`.

Builds a pipeline with `Pipeline.from_config(pipeline)`, fits it and runs `Pipeline.detect` on `data`.

* **Fitting:** on `fit_data` if given, else on the first `train_fraction` of `data`, else on `data` itself when
  the detector needs fitting.
* **pipeline:** `{"detector": "robust_z"}` or `{"detector": {"name": ..., "params": {...}}, "resample": {...},
  "columns": [...], "operating": ..., "threshold": ..., "events": {...}, "suppress": [...], "detrend": ...}`
  (the `sigint.Pipeline` arguments). See `GET /detectors` for detector names and parameters.
* **Returns:** `threshold`, `n_points`, `n_flagged`, `max_score`, `events` (start, end, peak score, ...),
  `event_explanations` (the tags or members that contributed most to each event, when the detector can tell)
  and, with `include_scores`, the score and anomaly flag per timestamp (the last `max_points` only, if set).

## Process

Learn how the process works from its tags: running rule, loops, lead/lag, control-loop health and tag-mapping QC.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/loops/assess` | Assess a control loop | `sigint.loops.assess_loop` |
| `POST` | `/discover` | Discover the process | `sigint.discovery.discover` |
| `POST` | `/running` | Infer the running condition | `sigint.discovery.infer_running` |
| `POST` | `/metadata/qc` | Check a tag mapping | `sigint.metadata_qc.qc_mapping` |

### `POST /loops/assess`

Wraps `sigint.loops.assess_loop`.

Performance report for one control loop from its process variable `pv`, set point `sp` (a tag or a constant),
and optionally controller output `op` and `mode` tags. Reports the percent of time in auto, error bias and
spread, IAE per hour, percent within tolerance, output saturation, valve travel and reversals, oscillation,
likely stiction, the Harris index, and a `diagnosis` with a `severity`.

### `POST /discover`

Wraps `sigint.discovery.discover`.

Identifies the process from its data with no configuration: what kind of signal each tag is,
control loops (PV / SP / OP triples), a lead/lag graph up to `max_lag`, units, key variables, first-order plus
dead time (FOPDT) models and the running condition. Also returns a text `summary` and `suggested_monitors`
(at most `max_proxies` proxy models) ready to post to `/monitors`. Use a window with some movement in it:
a dead-steady week identifies little. `freq` defaults to the median sampling interval.

### `POST /running`

Wraps `sigint.discovery.infer_running`.

Finds when the equipment is actually operating. Looks for an "off near zero" versus "operating band" split in
every tag, groups tags whose off periods coincide and returns the suggested `rule` (e.g. `"speed > 310"`), the
candidate tags and groups, the `down_periods` and the `down_fraction`.

### `POST /metadata/qc`

Wraps `sigint.metadata_qc.qc_mapping`.

Checks an AF-style mapping `[{element, attribute, tag, template?}]` against the data: tags that are missing,
non-numeric, dead or stale, duplicated, in the wrong order, in the wrong units, out of family with their peers,
mapped to the wrong element or offset in time, and (with `required`, as `{template: [attributes]}`) roles that
have no tag. Returns `issues` (each with severity, detail, suggestion and
confidence) and per-element `elements` with a quality score.

## Forecasting

When a tag or health index will reach a limit.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/forecast` | Time to set point | `sigint.forecast.SetpointForecaster` |
| `POST` | `/equipment/remaining-life` | Remaining useful life | `sigint.equipment.remaining_life` |

### `POST /forecast`

Wraps `sigint.forecast.SetpointForecaster`.

Fits a Kalman level-and-trend model to one tag (`tag`, default the first) and forecasts when it will cross its
alarm set points (`setpoints`: any of `high`, `high_high`, `low`, `low_low`) within `horizon`. Returns, per set
point, the probability of reaching it within the horizon and the expected time to it, plus the current level and
slope, and `path`: the forecast mean and band at 12 steps across the horizon.

### `POST /equipment/remaining-life`

Wraps `sigint.equipment.remaining_life`.

Time until a health-index tag reaches `limit`. Fits a robust Theil-Sen trend to the last `window` of the tag,
`model` `"linear"` or `"exp"` (for accelerating wear such as bearing vibration), and extrapolates. The band is a
block bootstrap of the residuals. `direction` is `"up"` or `"down"` (default: the side of the limit the tag is
on). Returns `status` (`exceeded`, `degrading`, `stable` or `insufficient_data`), `eta` with `eta_low` and
`eta_high`, the same as `rul_days`, `rate_per_day`, `level` and the trend fit's `r2`. Use it on derived indices
(efficiency, fouling, filter K, vibration) rather than raw tags.

## Production

Upstream production: virtual well tests and deferment.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/production/virtual-well-tests` | Virtual well tests | `sigint_domains.production.virtual_well_tests` |
| `POST` | `/production/deferment` | Deferment events and Pareto | `sigint_domains.deferment.deferment_events` |

### `POST /production/virtual-well-tests`

Wraps `sigint_domains.production.virtual_well_tests`.

Estimates per-well rates from a facility meter. `status` maps a well to its on/off tag; wells without one get
on/off inferred from `pressure` (well to tubing-pressure tag) with `sigint_domains.production.infer_on_status`.
`drivers` is `{driver_name: {well: tag}}` for signals that move a well's rate (lift-gas injection, ...), and
`tests` is `[{well, date, rate, condition?}]`, used as the prior. Returns `wells` (each well's estimated rate,
highest first, beside its test rate), driver `sensitivities`, and `fit` (r2, residual spread, facility mean and
the sum of the tests).

### `POST /production/deferment`

Wraps `sigint_domains.deferment.deferment_events`.

Finds lost production on one `rate` tag. The potential rate is the `potential` tag if given, else the rolling
90th percentile of the rate over `window` (`sigint_domains.deferment.potential_rate`).
Events lose at least `min_loss` of potential
for at least `min_duration`. `causes` maps a cause name to a pandas `eval` rule that is true while it is active
(e.g. `{"compressor down": "`GLC.speed` < 300"}`). Returns the `events` and a Pareto of lost volume by cause,
with the unexplained share (`sigint_domains.deferment.deferment_summary`).

## Utilities and batches

Compressed air systems and batch-to-batch comparison.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/air/system` | Compressed air system | `sigint_domains.air` |
| `POST` | `/batches/compare` | Compare batches | `sigint_domains.batch` |

### `POST /air/system`

Wraps `sigint_domains.air`.

Instrument or utility air. `loads` maps a compressor to its load-state tag and `capacity` to its rated capacity.
Returns load `cycles` per compressor (`load_cycles`), the `demand_floor` (`baseline_demand`, from `flow` if
metered, else air made), the N+1 margin (`spare_capacity`) and, with `dew_point` (and optionally the dryer
`tower` tag), a dryer check against `dew_limit` and the expected `switch_every` interval (`dryer_check`).

### `POST /batches/compare`

Wraps `sigint_domains.batch`.

Splits the data into batches and phases from a batch-id tag (`batch_tag`) and optional phase tag
(`batches_from_tag`), aligns them to `n_points` per phase (`align`), builds a golden envelope of mean plus or
minus `k` sigma from the `reference` batches (default: the first third, `golden_envelope`), scores each batch
against it (`score_batches`) and reports drift in per-phase features across batches (`feature_drift`).

## Alarms

Alarm-system performance and alarm floods.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/alarms/floods` | Alarm floods and root causes | `sigint.alarm_floods` |
| `POST` | `/alarms/kpis` | Alarm KPIs | `sigint.alarms.alarm_kpis` |

### `POST /alarms/floods`

Wraps `sigint.alarm_floods`.

Finds floods (more than `threshold` alarms in any 10-minute window, after dropping re-activations of a tag
within `chatter`) with `find_floods`, groups recurring flood families (`similar_floods`), ranks root-cause
candidates for each flood (`flood_roots`, using `process` data if sent) and lists consequential alarm pairs
(`consequential_alarms`, top 50).

### `POST /alarms/kpis`

Wraps `sigint.alarms.alarm_kpis`.

Alarm-system KPIs from a journal, one record per activation (`timestamp`, `tag`, optional `end`, `priority`):
average and peak rates per operator per 10 minutes, time in flood, top bad actors, chattering and stale alarms,
and priority distribution, compared with ISA-18.2 / EEMUA 191 targets. `operators` divides the rates.

## Health

0-100 asset health scores with reasons, and roll-ups.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `POST` | `/entities/health` | Score asset health | `sigint.health.health_score` |

### `POST /entities/health`

Wraps `sigint.health.health_score`.

Scores each entity 0 to 100 with its reasons. An entity is `{"entity", "alerts", "indices", "forecasts",
"data_quality", "availability", "as_of"}`, all but `entity` optional: open alerts, condition indices
(`{"value", "good", "bad"}`), remaining-life forecasts inside `horizon_days`, data quality and trips. Confidence
drops when inputs are missing or stale. `rollups` maps a parent to its children, in order, so parents can roll up
other parents; a parent is capped at its worst member plus 25 (`sigint.health.rollup_health`). Returns a ranked
`table` and the full result per entity.

## Monitors

Persistent, stateful monitors for streaming use: create, fit, process new data, give feedback, tune. State lives in `SIGINT_STATE_URL`.

| Method | Path | What it does | Wraps |
|---|---|---|---|
| `GET` | `/monitors` | List monitors | `sigint.state.StateStore.keys` |
| `POST` | `/monitors` | Create a monitor | `sigint.state.Monitor` |
| `GET` | `/monitors/{series_id}/info` | Monitor info | `sigint.state.Monitor.info` |
| `POST` | `/monitors/{series_id}/fit` | Fit a monitor | `sigint.state.Monitor.fit` |
| `POST` | `/monitors/{series_id}/process` | Process new data | `sigint.state.Monitor.process` |
| `GET` | `/monitors/{series_id}/drift` | Drift report | `sigint.state.Monitor.drift_report` |
| `POST` | `/monitors/{series_id}/labels` | Label an event | `sigint.state.Monitor.label` |
| `POST` | `/monitors/{series_id}/tune` | Tune the threshold | `sigint.state.Monitor.tune_threshold` |
| `POST` | `/monitors/{series_id}/maintenance` | Add a maintenance window | `sigint.state.Monitor.add_maintenance` |
| `POST` | `/monitors/{series_id}/shadow/promote` | Promote the shadow model | `sigint.state.Monitor.promote_shadow` |
| `POST` | `/monitors/{series_id}/shadow` | Start a shadow model | `sigint.state.Monitor.start_shadow` |
| `GET` | `/monitors/{series_id}/shadow` | Compare the shadow with the live model | `sigint.state.Monitor.shadow_report` |
| `DELETE` | `/monitors/{series_id}/shadow` | Drop the shadow model | `sigint.state.Monitor.drop_shadow` |
| `DELETE` | `/monitors/{series_id}` | Delete a monitor | `sigint.state.StateStore.delete` |

### `GET /monitors`

Wraps `sigint.state.StateStore.keys`.

The ids of every saved monitor in the state store.

### `POST /monitors`

Wraps `sigint.state.Monitor`.

Creates a persistent monitor for `series_id` from a pipeline config (as in `/detect`) and saves it. With
`fit_data` it is fitted at once (`Monitor.fit`). `lookback` is the raw history kept as context for batch
detectors (a count or a duration).
Fails with 409 if the id exists, unless `replace` is true. Returns the monitor's info.

### `GET /monitors/{series_id}/info`

Wraps `sigint.state.Monitor.info`.

The monitor's detector, whether it is fitted, its high-water mark (`watermark`), how many points it has
processed, when it was created and updated, and the online state of a streaming detector.

### `POST /monitors/{series_id}/fit`

Wraps `sigint.state.Monitor.fit`.

Fits the monitor on known-good history in `data`, primes its context and sets the high-water mark to the end of
that data, so only newer points are scored afterwards.

### `POST /monitors/{series_id}/process`

Wraps `sigint.state.Monitor.process`.

Scores only the points newer than anything the monitor has seen, updates its alerts and saves its state. Send
overlapping windows freely: old points are skipped. Returns the same shape as `/detect` plus the new `watermark`.
The websocket `/monitors/{series_id}/ws` does the same per message.

### `GET /monitors/{series_id}/drift`

Wraps `sigint.state.Monitor.drift_report`.

How far recent data has moved from the data the monitor was fitted on: a two-sample KS test per input
(`sigint.drift`), an overall `status` and its `reasons`. Status `no_reference` means the monitor was never
fitted; `insufficient_data` means it has not processed enough new data yet.

### `POST /monitors/{series_id}/labels`

Wraps `sigint.state.Monitor.label`.

Records feedback on an event between `start` and `end`: `true` (a real event), `false` (a false alarm) or
`known` (expected). Labels feed `/tune`.

### `POST /monitors/{series_id}/tune`

Wraps `sigint.state.Monitor.tune_threshold`.

Moves the threshold just above the peaks of events labelled false while staying below those labelled true.
With `apply=false` it only reports the threshold it would set.

### `POST /monitors/{series_id}/maintenance`

Wraps `sigint.state.Monitor.add_maintenance`.

Suppresses scoring between `start` and `end` (planned work, known outages): no alerts and no learning from that
data. Returns the monitor's suppress windows.

### `POST /monitors/{series_id}/shadow/promote`

Wraps `sigint.state.Monitor.promote_shadow`.

Makes the shadow candidate the live model. Labels, alerts and the watermark are kept; the comparison is saved in the
monitor's history.

### `POST /monitors/{series_id}/shadow`

Wraps `sigint.state.Monitor.start_shadow`.

Fits a candidate model on `data` (default: the live pipeline refitted, for example on recent known-good data after
a drift report, or pass `pipeline`) and runs it beside the live model from the next `/process`. The shadow raises
no alerts and writes nothing downstream; it only counts what it would have flagged.

### `GET /monitors/{series_id}/shadow`

Wraps `sigint.state.Monitor.shadow_report`.

Events per day and time in alarm for the shadow and the live model over the same points, how many events they
share, and a `recommendation`: `promote`, `watch` or `reject`.

### `DELETE /monitors/{series_id}/shadow`

Wraps `sigint.state.Monitor.drop_shadow`.

Stops and discards the shadow candidate.

### `DELETE /monitors/{series_id}`

Wraps `sigint.state.StateStore.delete`.

Deletes the monitor and its saved state.

The websocket `/monitors/{series_id}/ws` streams samples in and scores out for streaming detectors.

## Operations (`/ops`)

`sigint serve` adds the operations API: the same calls the console makes, as JSON, for scripts and CI, and for the console itself with `sigint --connect URL`; `sigint ops <action>` runs the same calls from a shell. Each route is one method of `sigint.ops.Ops`, the layer the console and the diagnostics UI draw from, so all three read the same state the same way. Onboarding runs as a background job: `POST /ops/onboard` returns `{"job": id}`; poll `GET /ops/jobs/{id}` until `state` is `done` (the result is in `result`) or `failed` (`error`). Errors are 404 for an unknown asset, event, job or view, 409 when there is nothing to act on (no data, an expired plan) and 422 for a bad value. See [scripting](../getting-started/cli.md#scripts-and-ci).

| Method | Path | What it does |
|---|---|---|
| `GET` | `/ops/info` | State URL, version and scheduler status |
| `GET` | `/ops/assets` | Every registered asset: tags, monitors, methods, discovery, QC, last run |
| `GET` | `/ops/assets/{asset_id}` | One asset |
| `DELETE` | `/ops/assets/{asset_id}` | Remove an asset and its monitors' state (its events stay) |
| `POST` | `/ops/assets/{asset_id}/status` | Approve (active), pause or send an asset back to review |
| `POST` | `/ops/assets/{asset_id}/monitors/{monitor}/threshold` | Save a monitor's threshold |
| `GET` | `/ops/events` | Events, newest first, filtered |
| `GET` | `/ops/events/{event_id}` | One event (the first 4+ characters of its id are enough) |
| `POST` | `/ops/events/{event_id}/label` | Mark an event real (true), a false alarm (false), expected (known) or clear the label |
| `GET` | `/ops/events/{event_id}/explain` | Why an event fired: what moved, score breakdown, similar events |
| `GET` | `/ops/runs` | The run log, newest first |
| `GET` | `/ops/health` | Runner health: scheduler, and per asset the last pull, lag, state and events |
| `GET` | `/ops/scheduler` | The scheduler in this process (sigint serve --source) |
| `GET` | `/ops/sinks` | Where events are forwarded |
| `POST` | `/ops/sinks/test` | Send a test alert through each sink and report delivery |
| `GET` | `/ops/explore` | Load the data behind asset:ID or file:PATH |
| `GET` | `/ops/explore/tune` | Back-test the i-th monitor of an asset (or detector on a file) over a threshold grid |
| `POST` | `/ops/onboard` | Onboard from a source in one go (plan, then fit), as a background job |
| `POST` | `/ops/onboard/plan` | Find the assets and plan their monitors, without fitting (a job) |
| `POST` | `/ops/onboard/{plan_id}/replan` | Plan one asset of a plan again with another template |
| `POST` | `/ops/onboard/{plan_id}/fit` | Fit and register the assets of a plan (a job) |
| `GET` | `/ops/jobs/{job_id}` | A background job: state, progress and result |
| `GET` | `/ops/view/{name}` | A console panel drawn as ANSI text at ?width= (for `sigint --connect`) |

