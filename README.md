<p align="center"><img src="docs/assets/logo/logo.svg" width="96" alt="Sigint logo"></p>

# Sigint

**Docs: [areed145.github.io/sigint](https://areed145.github.io/sigint/)**, with a walkthrough of every example.

Time series anomaly detection, process discovery and monitoring for industrial historian data (OSIsoft/AVEVA PI,
ADX / Fabric Eventhouse): wells, compressors, pumps, ESPs, gas lift, facilities, pipelines and process units.

It is a Python library first, with the same functions exposed as a REST service, an MCP server for agents and a CLI.

* **Any sampling.** Sub-second to monthly data, irregular and exception-based PI data, PI state strings ("I/O Timeout"),
  and tags polled at different rates.
* **Univariate and multivariate.** Robust z, EWMA, CUSUM, seasonal, flatline/stuck, rate of change, Kalman,
  matrix profile, PCA T²/SPE, Mahalanobis, isolation forest, correlation break, proxy (soft-sensor) models,
  sensor fusion and ensembles.
* **Batch, incremental and streaming**, with per-series state persisted across runs (memory, file, SQLite or Redis).
  A 6-hourly job only reads the new data plus a short lookback.
* **Beyond thresholds.** Regime detection, change points (PELT, BOCPD), drift monitoring, spectral change for
  infrequently polled cyclic signals (Lomb-Scargle), and forecasting time to alarm setpoints.
* **Operations tooling.** Alarm hygiene (ISA-18.2 KPIs, deadband/delay studies), control-loop performance
  (oscillation, stiction, saturation, Harris index), asset templates, root-cause hints (optionally narrated by Claude),
  and alerts to webhooks, Kafka, MQTT, JSONL or back to PI.
* **One console, or headless.** `sigint` opens a keyboard console that does everything by hand: onboard, schedule,
  read and label alerts, chart tags, tune, map the process, test sinks. `sigint serve` runs headless: the REST API,
  the scheduler with `--source`, and a read-only diagnostics UI with `--ui`.
* **From an empty console to live monitoring.** The console onboards from a historian and AF (read the tree, review
  what discovery and the templates propose, fit) and runs the scheduler, all from the keyboard. A PI Web API simulator
  (AF and data archive) and a live ESP pad with injected faults let you try it end to end:
  [Live from PI, set up in the console](https://areed145.github.io/sigint/use-cases/32-live-pi-console/).
* **Little configuration.** `discover()` works out tag kinds, control loops, lead/lag structure, process units, key
  variables, first-order-plus-dead-time (FOPDT) models and when the equipment is running, then suggests monitors.
  `qc_mapping()` checks an AF/tag mapping against the data before you trust it.
* **Production.** Virtual well tests rank wells from facility totals and surface pressures when well tests are stale
  or taken at non-standard conditions, and plan the step tests needed to find lift-gas marginals. Automated
  deferment accounting attributes lost volume to causes read from tags.
* **Operations problems beyond anomalies**, in the separate `sigint_domains` package (installed with `sigint`;
  experimental, checked only on Sigint's own simulators, and estimates rather than figures of record):
  - **Equipment health:** efficiency, fouling, filter and flowline restriction, and remaining life.
  - **Flow assurance:** chokes, hydrates, slugging and liquid loading.
  - **Leak detection:** from whatever mix of flows and pressures exists.
  - **Alarm floods:** root finding.
  - **Soft sensors:** trained on lab samples.
  - **Energy:** baselines and load sharing.
  - **Emissions:** flaring, unlit flares, tank venting, methane and CO2e.
* **Alert budgets, not magic numbers.** A fitted pipeline sets its threshold so normal history would give about one
  alert a week per monitor (configurable), never below the detector's default.
* **Fleet scale.** `Fleet` runs thousands of monitors across worker processes against one shared store.
* **Safe, versioned state.** Monitor state is compressed JSON plus numpy arrays, not pickle, so a shared store can't
  be used to run code and upgrades don't silently break saved models.
* **Tested.** Public benchmarks, not our own simulators, decide defaults: Tennessee Eastman, SKAB and NAB today, with
  loaders for TSB-AD and the UCR archive, all scored with VUS-PR. A fixed subset gates every pull request. Thirteen simulated oil and gas scenarios with ground truth are smoke
  tests only, and unit tests cover the rest. Every module is marked
  [stable, beta or experimental](docs/reference/stability.md).

## The boundary

**Sigint owns behavior over time (what's normal, what changed, why, and what comes next), and nothing about what
things are or what anyone does about it.** It reads measurements and context
and writes findings. See [The boundary](docs/how-it-works/boundary.md) for how to decide where a new capability goes.

## Install

```bash
pip install -e .                    # core library: numpy, pandas, scipy, scikit-learn
pip install -e ".[service,mcp]"     # REST service + MCP server
pip install -e ".[pi,kusto]"        # PI Web API and ADX / Fabric Eventhouse connectors
pip install -e ".[llm]"             # Claude-narrated root-cause hints
pip install -e ".[all,dev]"         # everything, plus test tools
```

Python 3.11 or later.

## Quick start

```python
import sigint as sg

# 1. What is in this data? No configuration needed.
pm = sg.discover(df)                 # df: wide frame, DatetimeIndex, one column per tag
print(pm.summary())                  # tag kinds, loops, units, key variables, running rule
configs = pm.suggest_monitors()      # ready-to-use pipeline configs

# 2. One detector on one tag
res = sg.RollingRobustZ(window="2h").detect(df["discharge_t"])
res.events(merge_gap="10min", min_duration="5min")

# 3. A pipeline: resampling, an operating filter, a detector and a threshold
p = sg.Pipeline({"name": "pca", "params": {}}, resample={"freq": "1min", "method": "time_weighted"},
                operating="engine_speed > 300", threshold=8.0, detrend="7D")
p.fit(df.loc[:"2026-03-05"]).detect(df.loc["2026-03-05":]).events()

# 4. A stateful monitor, fed every run with only the new data
store = sg.SQLiteStore("state.db")
mon = sg.Monitor("COMP-101:stage2", p, store=store, alerts={"clear_after": "30min"})
mon.process(new_batch)               # state (models, lookback, open alerts) is saved after every call
```

See [`examples/01_quickstart.py`](examples/01_quickstart.py) for a runnable version.

Or point it at a whole site and let it work out the rest:

```bash
sigint                       # the console: n onboards (find assets, check, discover, fit), p schedules,
                             # 2 alerts and why they fired, 3 runner health, 4 assets, x explore and tune
sigint serve --source "adx://cluster.region.kusto.windows.net/db" --every 15min --ui   # headless, or from PI
sigint --connect https://sigint.example.com:8000          # the console, on that server
sigint serve --source /data/drop --once                    # one pass for cron or CI, JSON report
sigint ops events --open --severity high                   # any console action, as JSON, for scripts
```

There are two ways to run it: the console for people, and `sigint serve` for everything else. Scripts use
`sigint ops <action>` (locally or with `--connect`) or the `/ops` API, both thin wrappers over the console's own calls,
so they always agree.

| Console (`sigint`) | Headless (`sigint serve --ui`) |
|---|---|
| ![The console: alerts](docs/assets/cli/console-alerts.svg) | ![Diagnostics UI: one event](docs/assets/screens/ui-event.png) |

## How much configuration does it need?

| Level | You provide | You get |
|---|---|---|
| Zero config | A frame of tags | `discover()`: running condition, loops, units, key variables, models, suggested monitors. Generic detectors such as PCA, stuck sensors and robust z. |
| Light context | Which tags belong to which asset, plus a few alarm setpoints | Per-asset monitors, time-to-alarm forecasts, and fewer false alarms during shutdowns. |
| Asset templates | A tag map onto a template (`compressor`, `esp`, `well_daily`, `pipeline`, `separator`, `heat_exchanger`, `centrifugal_pump`) | Physics-aware derived signals, proxy models and diagnosis signatures ("gas interference", "tubing leak"). |

Metadata is rarely clean, so check the mapping first with `qc_mapping` (see [Metadata QC](#metadata-qc)).

## Main pieces

| Module | What it does |
|---|---|
| `detectors` | Univariate, sub-sequence (Sub-PCA, Sub-IForest), multivariate, Kalman, proxy / soft sensor, sensor fusion and streaming detectors. The console's Detectors tab lists the catalogue. |
| `pipeline.Pipeline` | Resampling (time-weighted for PI), cleaning, operating filter, detrend, detector, threshold and event grouping. Can be built from a config dict. |
| `state.Monitor` | Resumable, persisted monitoring per series id. Also handles maintenance windows, labels, threshold tuning and drift reports. |
| `assets` | Asset registry and onboarding: `onboard` finds assets in an extract or AF hierarchy, checks the mapping, discovers each one, picks template or discovered monitors and fits them; `run_assets` feeds new data. Console: `n` onboards, the Assets tab manages them. |
| `runner.Runner` | Scheduled runs of registered assets against PI Web API, ADX or a drop folder: per-asset cursor, overlap for late data, retries, catch-up, stale detection and a run log. Headless: `sigint serve --source`; console: `p`, the Runs tab. |
| `events.EventLog`, `incidents`, `panels` | Every event the scheduled monitors find, with labels (real, false alarm, expected); explain an event, replay thresholds on history, runner health; terminal panels for each, shown in the console (`sigint`) and, as HTML, in the diagnostics UI (`sigint serve --ui`). |
| `fleet.Fleet` | Fits and runs many monitors across worker processes against one shared store; one failing monitor doesn't stop the run. |
| `thresholds` | Static, quantile, robust, peaks-over-threshold and `AlertRateThreshold` (the alert budget a fitted pipeline uses by default). |
| `serialization` | The versioned, pickle-free format for saved detectors and monitor state; `migrate_store` converts older pickled state. |
| `stability` | Which modules are stable, beta or experimental. |
| `templates.AssetMonitor` | Template plus tag map gives a set of monitors for one asset, with forecasts and diagnosis. |
| `discovery` | `discover`, `classify_tags`, `find_loops`, `lead_lag`, `granger`, `cluster_tags`, `rank_key_variables`, `fit_fopdt`, `identify_loop` and `infer_running`. |
| `production` | `infer_on_status`, `step_tests`, `virtual_well_tests`, `reallocate_lift_gas`, `facility_step_noise` and `plan_step_tests`. |
| `metadata_qc` | `qc_mapping` and `apply_fixes`. |
| `equipment` | `compressor_performance` (polytropic efficiency, head, power), `pump_performance`, `heat_exchanger` (UA, fouling, effectiveness), `resistance` (dP/q²), `curve_deviation`, and `remaining_life` (robust trend to a limit with a bootstrap band). |
| `flow_assurance` | `choke_coefficient` (erosion vs plugging, bean changes explained), `hydrate_margin` and `hydrate_signature`, `slugging` (rolling spectrum), `turner_critical_rate` and `liquid_loading`. |
| `leaks` | `network_balance` (balance with line pack, CUSUM and a meter-tolerance floor), `pressure_residuals`, `classify_imbalance` (leak or meter), `locate_leak` (friction profile) and `pressure_wave_location`. |
| `alarm_floods` | `find_floods` (chatter-aware), `flood_roots` (specific first alarms plus process tags that moved or froze beforehand), `similar_floods` and `consequential_alarms`. |
| `soft_sensors.SoftSensor` | Lab-sample alignment and lag search, time-ordered cross-validation, bias update with bad-sample rejection, and an extrapolation flag. |
| `energy` | `energy_baseline` (excess kWh and cost vs drivers), `specific_energy`, `recycle_energy`, `UnitCurves`, `optimal_load_split` and `load_sharing_savings`. |
| `emissions` | `flare_events` (routine vs non-routine with likely trigger), `unlit_flare`, `tank_venting`, `methane_estimate` and `emission_intensity`. |
| `deferment` | `potential_rate`, `deferment_events` (cause attribution, planned vs unplanned), `deferment_summary` (Pareto, unexplained share), `cause_signals` and `well_deferment`. |
| `regime`, `changepoint` | Operating-regime models and regime-aware detection; PELT and Bayesian online change points. |
| `drift` | Population stability and distribution drift of inputs and scores. Answers "is the model still valid?". |
| `spectral` | Spectral change on irregular, infrequent polls, e.g. gas lift casing-pressure heading. |
| `forecast.SetpointForecaster` | Probability and ETA of crossing high, high-high, low and low-low within a horizon. |
| `alarms` | Alarm state machine, deadband and delay studies, ISA-18.2 KPIs. |
| `loops` | Control-loop performance assessment. |
| `diagnose` | Tag deviation ranking, likely causes on a lead/lag graph (`CauseModel`: what a tag's drivers don't explain, with the path to the alarmed tag), signature matching, and `narrate()` with Claude (`claude-opus-5-5`). |
| `alerts` | Open, escalate and close alerts, sent to log, JSONL, webhook, Kafka, MQTT or PI. |
| `connectors` | PI Web API (recorded, interpolated, poll), ADX / Fabric Eventhouse (`KustoSource`, `KustoSchema`, AF hierarchy), and files. |
| `scenarios` | Simulated oil and gas assets with ground truth, plus `corrupt_metadata`. |

## Service and agents

```bash
sigint serve --port 8000                    # REST API, OpenAPI docs at /docs
sigint serve --source "pi+https://…" --ui   # ...plus the scheduler and the diagnostics UI at /ui
sigint mcp                                  # MCP server (stdio) for agents
claude mcp add sigint -- sigint mcp        # register it with Claude Code
```

REST endpoints include:

- **Analysis:** `/detect`, `/profile`, `/forecast`, `/discover`, `/running`, `/metadata/qc`,
  `/production/virtual-well-tests`, `/production/deferment`, `/equipment/remaining-life`, `/loops/assess`,
  `/alarms/kpis`, `/alarms/floods` and `/templates`.
- **Persistent monitors:** `/monitors/{id}/fit|process|drift|labels|tune|maintenance`.
- **Streaming:** a websocket at `/monitors/{id}/ws`.
- **Operations (`/ops`):** assets (approve, pause, remove), events (filter, label, explain), health, runs, tuning,
  sink tests and onboarding as a background job: everything the console does, as JSON.

Set `SIGINT_API_KEY` to require an `x-api-key` header, and `SIGINT_STATE_URL` (for example `sqlite:///state.db` or
`redis://...`) for persistence. The MCP server exposes the same functions as tools, each with a description an
agent can act on. Data can be sent as per-tag series, PI-style long records or a wide table. See
`sigint.service.core` for the formats.

## Production: virtual well tests

When well tests are rare, stale or taken at odd conditions, `virtual_well_tests` estimates each well's current rate
from the facility total. It uses each well's on/off status (inferred from tubing pressure if needed), drivers such as
lift-gas injection, and the tests as a prior weighted by age and test conditions. Isolated shut-ins and restarts
in the facility total act as free step tests.

Each well comes back with a rate, an uncertainty, an `informed` flag (whether the data, not the prior, set the number),
a rank and a flag against its test.

> **Limits.** These results are for triage, not allocation. Wells that never cycle are not identifiable from totals
> alone; their estimates stay at the prior and `informed` is false. Lift-gas marginals usually need deliberate step
> tests. `plan_step_tests` sizes and schedules them from the measured facility noise.

## Metadata QC

`qc_mapping(data, mapping, required)` checks an AF-style mapping `(element, attribute, tag, template)` against the
data. It finds:

- swapped tags, such as intake above discharge;
- wrong units, by comparing with peers (kPa/psi, °C/°F, m³/bbl);
- tags on the wrong element;
- duplicate mappings;
- dead tags (setpoints excluded);
- time-zone offsets, voted across sibling tags;
- missing template roles.

Swaps and unit errors can be fixed automatically with `apply_fixes`; the rest are suggestions for a person.

## Examples and how well they work

Each example simulates an asset with ground truth, runs the monitoring a site would run, and prints a scorecard.
Recall counts injected faults and data problems that were detected. "False events" are detections that overlap
nothing. Planned changes (setpoint moves, workovers, shutdowns) should not alarm.

| Example | Scenario | Recall | False events | Notes |
|---|---|---|---|---|
| `01_quickstart` | 3-stage compressor | n/a | n/a | discovery, one detector, stateful monitor |
| `10_three_stage_compressor` | 49 tags, 30 s | 100% (5/5) | 1 | discovery-suggested monitors + compressor template; planned changes not alarmed |
| `11_well_decline` | 4 years daily, Arps decline | 100% | 1 | the workover is flagged (it is a real change) |
| [`12_gas_lift_field`](examples/12_gas_lift_field.ipynb) 📓 | 24 wells, ~15 min polls, compression upset | 100% | 0 | spectral heading detection; virtual well tests ±12% vs ±14% for stale tests (7 of 24 wells informed) |
| `13_pump_train` | vibration bands, impeller wear, cavitation | 100% | 0 | the coupling job is flagged as a change |
| `14_esp_wells` | 8 ESPs, 15 min, daily runs | 100% | 12 | the template is still noisy on healthy wells; the ESP-03 shut-in is alarmed |
| `15_allocation` | 12-well battery, daily proration | 100% | 0 | virtual tests were worse than the tests here (21% vs 7%) |
| `16_column_unit` | distillation column, 6 PID loops | 100% | 6 | coordinated setpoint moves not alarmed; the stiction oscillation is found but called "tuning" |
| [`17_multi_facility`](examples/17_multi_facility.ipynb) 📓 | 3 CPFs, sales header, APC | 100% | 1 | header constraint recognised as one common cause |
| `18_pipeline_linepack` | receipts, deliveries, line pack | 100% | 1 | the leak is separated from meter drift by the pressure profile; the meter drift is found 2 days late |
| `19_metadata_qc` | ESP and gas-lift mappings with 6 injected problems each | 12/12 | 2 | both extra flags are the duplicate partner of a wrong-element tag |
| `20_equipment_health` | 3-unit compressor station | 100% (5/5) | 2 | U2 efficiency loss flagged as it develops; 5 days ahead, filter remaining life predicted the 15 psi limit to within about a day |
| `21_flow_assurance` | 10-well gas gathering network | 100% (6/6) | 4 | choke erosion vs a bean change, hydrate forming, slugging, Turner loading, flowline restriction |
| `22_leak_detection` | same network, 1.2 MMscfd trunk leak | 100% | 0 | called a leak (not a meter) from the pressures; located at 4.6 mi vs the true 5.0 mi |
| `23_alarm_floods` | month of alarm journal, 7 floods from 3 causes | 7/7 floods | n/a | root equipment ranked first in 6 of 7, in the top 3 in all; the stuck level valve (no alarm of its own) is found from process data |
| `24_soft_sensor` | column RVP from lab every 4 h | n/a | n/a | cross-validated R² 0.33 (honest: small lab variance); the bad lab result and the unmeasured feed change both rejected/flagged |
| `25_energy` | compressor station | 100% (2/2) | 0 | recycle valve passing (72 MWh) and efficiency loss as excess energy; load re-sharing worth only 0.3% here |
| `26_emissions` | station + 3 CPFs | 100% (3/3) | 0 | blowdown, unlit flare, tank venting; PSV passing at one CPF; CH4 and CO2e estimates |
| [`27_deferment`](examples/27_deferment.ipynb) 📓 | gathering network | 4/4 causes | n/a | 98% of lost volume attributed (plant down, choked back, loading, planned, hydrate) |
| `28_health_scores` | 3-unit compressor station | 5/6 faults below good | n/a | 0-100 scores with reasons and a station roll-up; a single trip only costs 9 points |
| `29_instrument_air` | 2 load/unload screws, dryer, header, 10 s | 100% (5/5) | 0 | leak from the demand floor, lost capacity from loaded amps, dryer stall before the dew point moves; N+1 lost 3-5 days before the trip |
| `30_compressor_types` | recip, oil-flooded screw, centrifugal | 100% (6/6) | 0 | type templates with the right root-cause hint for each fault; surge margin, rod load and separator dP projected to limits |
| `31_batch_process` | batch reactor, 60 batches, 2 grades | 97% | 1 | golden-batch envelope per grade; jacket fouling found from batch 33 by drift in phase length |

Run any of them with `python examples/<name>.py`. Most run in under a minute.

📓 also has a notebook with charts that renders on GitHub (`pip install -e .[notebooks]` to re-run it).

These are simulations, written alongside the code. They show that the methods work and how to wire them, not how
they will perform on your data, and they are never used to choose defaults. Expect to tune event grouping per
site.

Thresholds now come from the alert budget, which cut detections that overlap nothing across the examples from 93
to 31 with no change in recall. The cost is that some slow faults are flagged later: the gas-lift choke freeze and
valve failure about 45 minutes later, and the reciprocating compressor's rod-load rise 3.9 days in instead of 2.2.

## Benchmarks

Public benchmarks decide defaults. Our own simulators are smoke tests and are reported separately.

```bash
python -m sigint.benchmarks --datasets tep,skab,nab            # downloads on first use
python benchmarks/tune_tsbad.py --jobs 4             # choose settings on TSB-AD's tuning split...
python -m sigint.benchmarks --datasets tsbad_u,tsbad_m,ucr --tuned --jobs 4   # ...and report on its evaluation split and UCR
```

Scores are VUS-PR first (the range-based measure the TSB-AD benchmark recommends), then AUC-PR and AUC-ROC. Event
recall, event precision and false alerts per day use a threshold calibrated on each case's training part to the
default alert budget. A `random` row shows what each dataset gives for free. Point-adjusted F1 is no longer
summarised, because it scores even random noise near 1. Full tables are in
[`benchmarks/RESULTS.md`](benchmarks/RESULTS.md), and the method is described in the
[benchmarks reference](docs/reference/benchmarks.md).

| Dataset | Best detector | VUS-PR | Random | Notes |
|---|---|---|---|---|
| Tennessee Eastman (21 faults) | mahalanobis | 0.981 | 0.856 | detection rate 0.77, false-alarm rate 0.001 at the calibrated threshold |
| SKAB (34 cases) | mahalanobis | 0.864 | 0.580 | runs are about 20 minutes long, so per-day alert rates are not meaningful |
| NAB (52 univariate) | sub_iforest | 0.302 | 0.128 | new sub-sequence detectors; the best point detector reaches 0.22 |

On TSB-AD and the UCR archive, with settings chosen on TSB-AD's tuning split only
([`benchmarks/PUBLIC_RESULTS.md`](benchmarks/PUBLIC_RESULTS.md)):

| Dataset | Best detector | Score | Published comparison |
|---|---|---|---|
| TSB-AD-U (350 univariate) | sub_pca, tuned | VUS-PR 0.440 | 1st of 32 published methods (TSB-AD's Sub-PCA 0.423) |
| TSB-AD-M (180 multivariate) | mahalanobis | VUS-PR 0.307 | 4th of 23 (CNN 0.313, OmniAnomaly 0.312, PCA 0.310) |
| UCR archive (250 univariate) | matrix_profile, period window | 60% located (±100 samples) | random 5%; Sigint's trained detectors 32% |

Thresholds calibrated on short training prefixes overshoot the one-a-week alert budget, and several sources
(OPPORTUNITY, Yahoo, ECG) remain weak; see the results page. Every pull request runs a fixed subset of Tennessee Eastman, SKAB and NAB and
fails if VUS-PR or AUC-PR drops by more than 0.02, or false alerts per day rise by more than 25%, against
[`benchmarks/ci_baseline.json`](benchmarks/ci_baseline.json).

## Performance

The core is vectorised numpy and pandas. With hundreds of tags, multivariate detectors fit in seconds on a laptop.
Incremental runs only process new rows plus each detector's lookback. Streaming detectors update per sample in O(1).

On a 4-core container ([`benchmarks/SCALE.md`](benchmarks/SCALE.md)), `discover()` on 1,000 tags of a week of
1-minute data takes 28 seconds; the previous release took several minutes. `Fleet` processes a run of 2,000 monitors in about 5
seconds on 4 workers.

## Stability

The console's Detectors tab lists every module as **stable** (core detection path, benchmark-checked), **beta** (tested,
simulator-validated or API still moving) or **experimental** (oil and gas calculations checked only against our own
simulator: `production`, `deferment`, `leaks`, `energy`, `emissions`, `flow_assurance`, `air`, `batch`). See
[module stability](docs/reference/stability.md).

## Layout

```
src/sigint/          library (service/ holds the REST app, MCP server and shared core)
examples/             runnable scenarios with scorecards
benchmarks/           benchmark results, CI baseline and the scale test
docs/                 MkDocs site: use-case walkthroughs, how it works, screens, reference
tools/                scripts that generate the docs figures, CLI screenshots and reference pages
tests/                pytest suite
```

## Development

```bash
pip install -e ".[all,dev]"
pytest
ruff check src tests examples
```
