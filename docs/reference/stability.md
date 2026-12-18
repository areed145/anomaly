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

Sub-sequence detectors (tuned Sub-PCA is first of 32 methods on TSB-AD-U, weak on the ECG, Yahoo and OPPORTUNITY sources), Kalman and proxy detectors, change points,
drift, regimes, forecasts, spectral change, discovery, metadata QC, asset templates, alarm KPIs and floods, control
loops, diagnosis, health scores, soft sensors, equipment performance, the fleet runner, the PI Web API and Kusto
connectors (tested against fakes, not yet against a live server), the REST and MCP services, and the CLI.

## Experimental

The domain calculations below live in a separate package, `sigint_domains`, installed alongside `sigint`
(`from sigint_domains.production import virtual_well_tests`). Their outputs are estimates and leads for the people
and systems that own the official figures, never figures of record. The old `sigint.production` style imports
still work but warn, and will be removed in a later release.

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
