# Live runs and state

A monitor never re-reads months of history. Each run loads its saved state, takes the new rows plus a short
lookback for context, scores only the new rows, and saves state again. A job every 30 minutes and a job every 6
hours cost the same per hour of data.

```mermaid
sequenceDiagram
  autonumber
  participant J as Scheduled job / stream
  participant M as Monitor (series id)
  participant S as State store
  participant A as AlertManager
  participant K as Sinks
  J->>M: process(new rows since last run)
  M->>S: load model, lookback buffer, open alerts
  M->>M: prepend lookback, score new rows only
  M->>A: update(result)
  A->>K: open / escalate / close transitions
  M->>S: save model, buffer, alert state
  M-->>J: scores, events, open alerts
```

## Batch, incremental and streaming

=== "Batch"

    Fit once, score a block. Used for studies and back-testing.

    ```python
    p = Pipeline({"name": "pca", "params": {}}, threshold=8.0, resample={"freq": "15min", "method": "mean"})
    p.fit(train)
    result = p.detect(data)
    result.events(merge_gap="1h", min_duration="1h")
    ```

=== "Incremental"

    Run on a schedule. State lives in SQLite, Redis or files.

    ```python
    import anomaly as ad

    store = ad.SQLiteStore("state.db")
    mon = ad.Monitor("COMP-101/stage2", pipeline, store=store, alerts={"clear_after": "30min"})
    mon.fit(history)                                        # once

    # every run (a new process each time is fine: state is reloaded from the store)
    res = ad.Monitor("COMP-101/stage2", store=store).process(new_rows)
    res.events(merge_gap="15min", min_duration="10min")     # alert transitions go to the sinks
    ```

=== "Streaming"

    `streaming_*` detectors update per sample in constant time; their state is a few numbers and can be saved after
    every message. The REST service exposes this as a websocket at `/monitors/{id}/ws`.

## How much history is kept

The lookback is derived from the pipeline: the detector's window plus any detrend window. A 1-day robust z-score
keeps one day; a PCA on 15-minute means keeps one resample period. Everything else is the fitted model.

## When the process changes

| Situation | What to do |
|---|---|
| Planned maintenance or shutdown | Add a maintenance window: no alerts, no learning from it. |
| Operator confirms or rejects an alert | Label the event; thresholds can be re-tuned from labels. |
| The asset genuinely changed (workover, new impeller) | Re-baseline: the monitor refits on the new normal. |
| Slow drift in what "normal" means | Drift monitoring reports it, so a person decides whether to refit. |
