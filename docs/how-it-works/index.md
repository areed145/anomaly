# How it works

Anomaly is one library with three front doors. The REST service, the MCP server and the command line are thin
wrappers over the same core, so an app, an agent and a scheduled job get the same answers.

```mermaid
flowchart TB
  subgraph Sources[Data sources]
    PI[PI Web API]
    ADX[ADX / Fabric Eventhouse]
    FS[Files and streams]
  end
  Sources --> C[Connectors<br/>pull, poll, binned KQL]
  C --> P[Preprocessing<br/>PI states to gaps, time-weighted resample]
  P --> PL
  subgraph PL[Pipeline]
    direction LR
    OF[Operating filter] --> DT[Detrend or<br/>physics proxy] --> DE[Detector] --> TH[Threshold] --> EV[Events]
  end
  PL --> MON[Monitor<br/>one per series]
  PL --> AM[AssetMonitor<br/>template + tag map]
  MON <--> ST[(State store<br/>memory, file, SQLite, Redis)]
  AM <--> ST
  MON --> AL[AlertManager]
  AM --> AL
  AL --> SK[Sinks<br/>log, JSONL, webhook, Teams, Slack,<br/>Kafka, MQTT, PI write-back]
  subgraph Doors[Front doors]
    LIB[Python library]
    REST[REST service]
    MCP[MCP server]
    CLI[Command line]
  end
  Doors -.-> PL
```

## The pieces

| Piece | What it does |
|---|---|
| **Connectors** | Read PI (recorded, interpolated, polling), ADX/Eventhouse (binned in KQL, AF hierarchy), CSV/Parquet. |
| **Preprocessing** | Turn PI system states ("I/O Timeout", "Shutdown") into gaps; resample irregular data time-weighted; cap gap filling. |
| **Discovery** | Find running state, tag kinds and units, key variables, control loops and their first-order-plus-dead-time models; suggest monitors. |
| **Pipeline** | Operating filter → detrend or physics proxy → detector → threshold → events. One config, many detectors. |
| **Templates** | Asset types (compressor, ESP, pump, pipeline, separator, heat exchanger, daily well) with derived signals, proxies and fault signatures. |
| **Monitor** | A pipeline plus saved state for one series id: model, lookback buffer, open alerts. |
| **AssetMonitor** | Several monitors for one asset from a template and a tag map, plus forecasts and diagnosis. |
| **Diagnosis** | Which tags moved first and most, which template signature matches, optional plain-language narration. |
| **AlertManager** | Turns scores into open / escalate / close alerts with a quiet period, and fans them out to sinks. |

## Choosing a detector

```mermaid
flowchart TD
  A{What are you watching?} -->|One tag| B{Does it trend?}
  A -->|Several related tags| M{Known physics?}
  A -->|A cycle or oscillation| SP[Spectral change<br/>Lomb-Scargle on irregular polls]
  B -->|Yes, decline or drift| DTR[Detrend first, then<br/>robust z or CUSUM]
  B -->|No| U[Robust z, CUSUM,<br/>flatline, range]
  M -->|Yes| PX[Physics proxy<br/>pump curve, polytropic efficiency,<br/>choke coefficient, balances]
  M -->|No| MV[PCA T² / SPE,<br/>Mahalanobis, ensemble]
  PX --> R[Residual → univariate detector]
  MV --> E[Score + per-tag contributions]
```

Physics first: a residual from a known relationship (head vs flow and speed, inlet minus outlet minus fuel minus
flare) beats a statistical model, because it ignores normal operating changes by construction. Statistical models
cover what physics doesn't.

## Configuration

Three sources, from least to most effort:

1. **`discover(df)`** proposes monitors from a week of data with some movement in it.
2. **[Metadata QC](../use-cases/19-metadata-qc.md)** checks the AF mapping before templates are trusted.
3. **Templates** add physics: derived signals, proxies, signatures and set-point forecasts.

A pipeline config is small and readable:

```yaml
resample: {freq: 1min, method: time_weighted, max_gap: 15min}
columns: [suction_p, discharge_p, speed]
operating: "speed > 300"            # don't alarm while the unit is down
detector: {name: pca, params: {n_components: 0.9}}
threshold: {type: static, value: 1.0}
events: {merge_gap: 10min, min_duration: 2min}
suppress:
  - {start: "2026-03-01T06:00", end: "2026-03-01T18:00", note: PM}
```

`Pipeline.from_config(config)` builds it; the same dictionary travels over the REST API and MCP.
