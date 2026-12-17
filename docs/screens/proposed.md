# Proposed monitoring screens

!!! warning "Proposed, not built"
    These are design mockups. They use the theme of this site and data from the simulated examples, and they read
    only from endpoints that exist today. Numbers marked *illustrative* below were filled in by hand for the mockup.

## Asset health board

One list, worst first, across every monitored entity. Each row says why it scored what it did, so nobody has to open
a chart to decide what to look at next.

=== "Dark"

    ![Asset health board, dark](../assets/screens/proposed-health-dark.png?v=2)

=== "Light"

    ![Asset health board, light](../assets/screens/proposed-health-light.png?v=2)

| Part | Comes from |
|---|---|
| Scores, grades, top reason, confidence | `POST /entities/health`, from the [health score example](../use-cases/28-health-scores.md) |
| Group cards | The same call with `rollups`; a group is capped at its worst member plus 25 |
| Sparklines | Daily scores stored by the caller |
| Next limit | The soonest forecast across all entities (`POST /forecast`) |

The roll-up cap matters: a station of ten healthy units and one failing compressor should not average out to "good".

## Alert detail

What someone answering an alert needs on one page: the signal, why it fired, what moved first, what to check, how
long until it matters, and buttons that feed back into threshold tuning.

=== "Light"

    ![Alert detail, light](../assets/screens/proposed-alert-light.png?v=2)

=== "Dark"

    ![Alert detail, dark](../assets/screens/proposed-alert-dark.png?v=2)

| Part | Comes from |
|---|---|
| Chart and alert band | Monitor scores and the alert record ([Alerts](../how-it-works/alerts.md)) |
| Why this alert, checks | Template root-cause hints for the compressor ([Three-stage compressor](../use-cases/10-three-stage-compressor.md)) |
| Moved first | Contribution and lead-lag ranking; the percentages here are *illustrative* |
| Forecast, health | `POST /forecast` and `POST /entities/health`; the values here are *illustrative* |
| Confirm, Not a problem, Maintenance window | `POST /monitors/{id}/labels` |

## Data-quality onboarding

Before monitors are built for a new asset, check its mapping against the data. Safe fixes (unit scale, swapped tags)
can be applied in one click; the rest go back to whoever owns AF.

=== "Dark"

    ![Data-quality onboarding, dark](../assets/screens/proposed-data-quality-dark.png?v=2)

=== "Light"

    ![Data-quality onboarding, light](../assets/screens/proposed-data-quality-light.png?v=2)

| Part | Comes from |
|---|---|
| Issues, evidence, suggestion, confidence | `POST /metadata/qc`, from the [metadata QC example](../use-cases/19-metadata-qc.md) |
| Apply | Writes the fix into the pipeline config, not into AF |
| Export for AF | The issue table as CSV for the AF owner |

## Asset registry

What `sigint onboard` found, how each asset is watched, and what is waiting for a person. Unlike the other mockups,
every number here comes from a real onboarding run on two simulated sites: the ESP pad with its AF hierarchy, and the
compressor station with tag names only. Only the scan times are illustrative.

=== "Dark"

    ![Asset registry, dark](../assets/screens/proposed-assets-dark.png?v=1)

=== "Light"

    ![Asset registry, light](../assets/screens/proposed-assets-light.png?v=1)

| Part | Comes from |
|---|---|
| Asset table | `AssetRegistry.table()`: template or generic, monitors fitted, methods ready, QC issues, events in the last run |
| Review queue | `Asset.reasons` and the asset's first QC issue. STN's template was guessed from names; TANK has a dead tag |
| Monitor inventory | `Asset.monitors`: source (template or discovered), detector, kind, inputs, fitted threshold |
| Analysis methods | `Asset.methods`: what else the tags support, ready or missing a role |
| Approve, Pause, Refit | `sigint assets approve / pause`, `sigint onboard --refit`; REST routes to come |

Regenerate it with `python tools/mockup_assets.py`. How it will be built is in [Building the screens](ui-plan.md).

## Other screens worth building

- **Deferment board**: the Pareto and timeline from [Deferment](../use-cases/27-deferment.md), with a box to
  accept or recode each cause.
- **Monitor admin**: list monitors, last run, drift status, and refit with one click (`GET /monitors`,
  `GET /monitors/{id}/drift`).
- **Alarm rationalisation**: bad actors, chattering and flood roots from [Alarm floods](../use-cases/23-alarm-floods.md).
