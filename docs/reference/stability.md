# Module stability

Every module has a tier that says how far to trust it. The console's Detectors tab (`7`) shows the same table.

![The console: detectors and module stability](../assets/cli/console-detectors.svg)

| Tier | Meaning |
|---|---|
| **stable** | The core detection path. Unit tested and checked against public benchmarks in CI. The API changes only with a deprecation. |
| **beta** | Tested and used in the examples, but validated only on simulated data, or the API may still change. |
| **experimental** | Domain calculations checked only against the library's own simulator, with lower test coverage, and physics assumptions not yet confirmed on field data. Treat outputs as leads to investigate, not numbers to report. |

A module moves up a tier when it gains public or field validation and the tests to match. The source of truth is
`sigint/stability.py`.

## Stable

Core API (`base`, `pipeline`, `registry`, `ensemble`), `preprocessing`, `state`, `serialization`, `thresholds`,
`metrics`, `alerts`, and the univariate, multivariate and streaming detectors.

## Beta

Sub-sequence detectors (new; strong on NAB, full TSB-AD run pending), Kalman and proxy detectors, change points,
drift, regimes, forecasts, spectral change, discovery, metadata QC, asset templates, alarm KPIs and floods, control
loops, diagnosis, health scores, soft sensors, equipment performance, the fleet runner, the PI Web API and Kusto
connectors (tested against fakes, not yet against a live server), the REST and MCP services, and the CLI.

## Experimental

| Module | Why |
|---|---|
| `production` | Simulator only; 57% test coverage. |
| `deferment` | Simulator only; 59% coverage. |
| `leaks` | Simulator only; 54% coverage. |
| `energy` | Simulator only; 68% coverage. |
| `emissions` | Simulator only; 70% coverage. Not for regulatory reporting. |
| `flow_assurance` | Simulator only; correlations not yet confirmed on field data. |
| `air` | Simulator only. |
| `batch` | Simulator only. |
