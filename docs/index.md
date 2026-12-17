<div class="hero" markdown>

![Sigint logo](assets/logo/logo.svg){ .hero-logo }

# Sigint

</div>

Sigint watches process data from PI and ADX (Fusion Data Hub, Fabric Eventhouse) and tells operations what is
going wrong, where, and how long until it matters. It goes beyond alarm set points: it learns what normal looks like
for each asset, finds the cause behind a pile of alarms, and forecasts when a developing problem will hit a limit.

It runs as a **Python library**, a **REST service** that other apps call, and an **MCP server** that agents use.
All three give the same answers.

<div class="grid cards" markdown>

-   :material-engine-outline: **Compressors and rotating equipment**

    ---

    Valve leaks, bearing wear, misfires, fouling, efficiency loss and remaining life, without alarming on normal
    load changes.

    [Three-stage compressor](use-cases/10-three-stage-compressor.md) ·
    [Equipment health](use-cases/20-equipment-health.md)

-   :material-oil: **Wells and production**

    ---

    Decline-aware monitoring, gas lift and ESP problems, allocation QC, virtual well tests and automatic deferment
    accounting.

    [Gas-lift field](use-cases/12-gas-lift-field.md) · [Deferment](use-cases/27-deferment.md)

-   :material-pipe: **Flow assurance and pipelines**

    ---

    Hydrates, slugging, liquid loading, choke erosion, leaks located along the line, and line-pack balances.

    [Flow assurance](use-cases/21-flow-assurance.md) · [Leak detection](use-cases/22-leak-detection.md)

-   :material-factory: **Facilities and control**

    ---

    Balance of plant across facilities, APC limits, control-loop health, coordinated set-point moves and soft
    sensors.

    [Multi-facility](use-cases/17-multi-facility.md) · [Column and loops](use-cases/16-column-unit.md)

-   :material-bell-alert-outline: **Alarms, data quality and emissions**

    ---

    Alarm flood root finding, AF metadata QC, non-routine flaring, unlit flares, venting and methane estimates.

    [Alarm floods](use-cases/23-alarm-floods.md) · [Metadata QC](use-cases/19-metadata-qc.md)

-   :material-console: **Run it**

    ---

    Install, point it at a CSV or a PI/ADX source, and get a first monitor running in a few minutes.

    [Getting started](getting-started/index.md) · [Command line](getting-started/cli.md)

</div>

## From tags to answers

```mermaid
flowchart LR
  subgraph Sources
    PI[PI Web API]
    ADX[ADX / Fabric Eventhouse<br/>Fusion Data Hub]
    F[CSV / Parquet]
  end
  Sources --> Q[Clean and align<br/>PI states, gaps,<br/>irregular polls]
  Q --> D[Discover the process<br/>running state, units,<br/>key tags, loops]
  D --> M[Monitors per asset<br/>templates, physics,<br/>detectors]
  M --> E[Events<br/>score, contributing tags]
  E --> R[Root-cause hints<br/>and forecasts]
  R --> O[Operators, apps,<br/>agents]
  M <--> S[(State<br/>SQLite / Redis)]
```

1. **Clean and align.** PI system states become gaps, irregular polls are resampled time-weighted, and stuck or
   dead tags are found before they fool a model.
2. **Discover.** It works out when the asset is running, what units tags are in, which tags matter most and how the
   control loops respond. Check the AF mapping at the same time with [metadata QC](use-cases/19-metadata-qc.md).
3. **Monitor.** Each asset gets monitors from a template (compressor, ESP, pump, pipeline and others) or from
   discovery. They learn normal, then score only new data on each run.
4. **Explain.** An event comes with the tags that moved first, the template signature it matches, and a forecast of
   time to the next limit.

## How well does it work?

Every use case runs on a simulated asset with known faults, so each page shows a scorecard: what was injected, what
was found, how fast, and what was flagged that shouldn't have been. Across the examples, recall of injected faults
is 100% with a small number of false events, and planned changes (set-point moves, workovers, shutdowns) are not
alarmed. These are simulations; expect to tune thresholds per site.

!!! note "Who this is for"
    Operations and surveillance engineers who want fewer, better alerts; automation and data teams who need a
    service to call; and anyone building agents that monitor assets on their own.
