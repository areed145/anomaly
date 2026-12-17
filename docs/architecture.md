# Architecture

```
            PI Web API / ADX / Fabric Eventhouse / files / streams
                                  |
                           connectors (pull, poll)
                                  |
          preprocessing: PI states -> NaN, time-weighted resample, gaps
                                  |
   +--------------------------- Pipeline ----------------------------+
   | operating filter -> detrend -> detector -> threshold -> events  |
   +-----------------------------------------------------------------+
                 |                                 |
         Monitor (state per series id)      AssetMonitor (template + tag map)
         lookback, model, open alerts       several Monitors + forecasts + diagnosis
                 |                                 |
            StateStore: memory | file | SQLite | Redis
                 |
     AlertManager -> sinks (log, JSONL, webhook, Kafka, MQTT, PI write-back)
```

The **service** layer (`anomaly.service.core`) is transport independent. The REST app, the MCP server and the
CLI are thin wrappers over it, so an agent, an app and a scheduled job all get the same results.

## Batch, incremental and streaming

* **Batch.** Call `Pipeline.fit(train)` and then `.detect(data)`.
* **Incremental.** `Monitor.process(new_rows)` loads state, adds `pipeline.lookback` of stored raw history as
  context, scores only the new rows, saves state and returns the result. A job that runs every 30 minutes or every 6
  hours never re-reads months of data. Lookback is derived from the detector's window plus any detrend window.
* **Streaming.** `streaming_*` detectors update in O(1) per sample. Their state is a handful of numbers, so it can be
  saved after every message. The websocket endpoint `/monitors/{id}/ws` wraps this.

## Where configuration comes from

1. `discover(df)` gives tag kinds, loops, units, key variables, FOPDT models, the running rule and suggested
   pipeline configs.
2. `qc_mapping` checks an AF mapping before templates are trusted.
3. Templates (`templates.py`) add physics: derived signals, proxies, signatures and setpoint forecasts.

## Detection and diagnosis

Events carry a score, a peak time and, for multivariate detectors, per-tag contributions. `diagnose` ranks which tags
moved first and how far, and matches template signatures. `narrate` can ask Claude to write a short
operator-facing explanation from those structured findings. The narration only explains the findings; it never
decides whether to alarm.
