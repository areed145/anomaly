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
    import sigint as sg

    store = sg.SQLiteStore("state.db")
    mon = sg.Monitor("COMP-101/stage2", pipeline, store=store, alerts={"clear_after": "30min"})
    mon.fit(history)                                        # once

    # every run (a new process each time is fine: state is reloaded from the store)
    res = sg.Monitor("COMP-101/stage2", store=store).process(new_rows)
    res.details["events"]                                   # alert transitions go to the sinks
    ```

    Events form **across runs**. A run of flags still going at the end of one batch is carried into the next, so
    `min_duration` and `merge_gap` mean the same whatever the cadence: a 10-minute minimum is met by ten 1-minute
    runs as well as by one 15-minute run. Each run reports only the part of an event that falls in its batch, and the
    [event log](../getting-started/operate.md) extends the open event rather than starting a new one.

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
| The asset genuinely changed (workover, new impeller) | Refit in shadow, compare, then promote (below). |
| Slow drift in what "normal" means | Drift monitoring reports it; with `auto_shadow` the runner starts a refitted shadow. |

### Shadow models

A refit is a guess about what normal now looks like, so it runs beside the live model before it replaces it. The
shadow scores the same points and raises nothing: no alerts, no sinks, no event log. It only counts.

```python
mon = sg.Monitor("COMP-101/stage2", store=store)
mon.start_shadow(recent_known_good)          # the live pipeline refitted; or pass pipeline={...} to try another
# ... scheduled runs carry on as usual ...
mon.shadow_report()     # events per day and time in alarm, shadow vs live, shared events, recommendation
mon.promote_shadow()    # swap it in; labels, alerts and the watermark are kept, the comparison is saved
mon.drop_shadow()
```

`recommendation` is `promote` once the shadow has run three days, stays within 1.5 times the alert budget (or no
worse than the live model, if that is over budget) and spends no more time in alarm than the live model. `reject`
means it is worse on both counts. Nothing is promoted automatically. `Runner(..., auto_shadow=True)` starts a
shadow, refitted on the last `shadow_history` (default 7 days), for any monitor whose drift report says `drift`.
The same is available at `/monitors/{id}/shadow` in the REST API.

### Labels

A label keeps the event's peak score, so it still counts in `tune_threshold` long after the recent scores have
aged out. One tune moves the threshold at most twofold, so a single extreme false alarm can't make a monitor deaf;
when false and real peaks overlap, real events win and the result says `conflict`. A threshold set by the alert
budget stays a budget threshold. Windows labelled `true` are left out the next time the monitor is fitted.

## How the threshold is set

A fitted pipeline sets its own threshold from an **alert budget** instead of a fixed score: by default about one
alert per week per monitor on the history it was fitted on (`alerts_per_day=1/7`). It groups that history's
excursions into events the way alerts are grouped, then reads the threshold off the event peaks. When the budget
is rarer than the history can show directly, it fits a tail to the peaks and extrapolates. Detectors that learn a
model are calibrated on a held-out part of the history, because they score their own training data too kindly.

```python
p = Pipeline("pca", alerts_per_day=2 / 7)   # about two alerts a week
p.fit(history)
p.current_threshold                          # the calibrated value; p.calibrated_threshold.info_ says how
Pipeline("pca", threshold=1.5)               # an explicit threshold always wins
```

Before calibrating, `fit` screens the history. Excursions far larger than the rest (in height and duration
together, above the detector's default threshold, at most 5% of the history) look like faults, so model-based
detectors are refitted without them and they don't set the threshold; `p.screen_info` lists what was left out, and
`screen=False` turns this off. On the ESP scenario (five wells, 25 days of scheduled runs) the changes in
this release together cut events that overlap no fault from 51 to 15, with both faults still caught.

**Short histories.** A one-a-week budget can't be estimated from a couple of days. With less than
`min_history_days` (default 7) the threshold is *provisional*: the monitor records events but raises no alerts and
sends nothing to sinks, and once it has seen that much live data it recalibrates on its own scores
(`p.provisional`, `details["provisional"]`). `min_history_days=0` alerts straight away.

The detector's hand-set default is a floor, so calibration only ever raises a threshold: a very quiet history cannot
produce a hair trigger, and a monitor never alerts more than it did before. Across the examples this cut
detections that overlap nothing from 93 to 31 with no loss of recall, though some slow faults were flagged later. On
Tennessee Eastman this cut PCA's false-alarm rate from 19% to 4% of normal samples and streaming Mahalanobis's
from 69% to 1%, at the cost of detection rate (PCA 0.80 to 0.69; streaming Mahalanobis 0.85 to 0.08). See
[Benchmarks](../reference/benchmarks.md).

## Late data

PI interfaces buffer during a comms outage and flush later with the original timestamps, and slow
exception-reported tags lag fast ones. Two settings keep that data:

- `PIWebAPIClient.poll(..., late_window="1h")` keeps a high-water mark per tag and re-reads the late window, so
  late values are delivered once instead of skipped.
- A monitor watching several tags waits for a tag that is behind. A tag is behind when its newest value is older
  than the newest value of the others by more than 1.5 times its own usual update interval, so an hourly or daily
  tag never holds anything back, but a 1-minute tag whose interface is buffering does. Rows are scored once every
  tag has caught up, or once they are `max_wait` old (default `"1h"`, the runner's re-read overlap; `None` turns
  it off). `details["waiting_on"]` names the tags being waited for, and the run row shows it per monitor.
- `Monitor(..., settle="15min")` holds back the newest rows until the data behind them has had time to arrive.
  Values older than what was already scored are used as context and counted in `details["late_points"]`.

## Two processes, one store

The console's scheduler and `sigint serve`, or two hosts on one Redis, can share a store safely. The runner claims
each asset on the store before reading it (an atomic lease in SQLite, Redis or a lock file) and skips an asset
another process holds, reporting it as `busy`, which is not a failure. A crashed runner's claim lapses after
`lease_ttl` (15 minutes). Monitor edits (fit, labels, tuning, maintenance, shadows) hold the monitor's own lease and
reload the stored state first, so a label made in the console can't roll back a scheduled run.

## Many monitors at once

`Fleet` runs a monitor per series id across worker processes that share one store:

```python
fleet = sg.Fleet("sqlite:///state.db", n_jobs=8)        # or redis://... across hosts
fleet.fit({"detector": "robust_z", "resample": {"freq": "1h"}}, history)   # one spec, or {series_id: spec}
out = fleet.process(load_new_rows)                       # {series_id: frame} or a module-level load(series_id)
out.summary()                                            # points, events, alerts, seconds, error per monitor
```

One failing monitor is reported in its row and doesn't stop the run. On 4 workers, 2,000 monitors process a run
in about 5 seconds (`benchmarks/scale.py`, results in `benchmarks/SCALE.md`). Scripts that use the process backend
need the usual `if __name__ == "__main__":` guard.

## What is saved

State is saved in a versioned format of compressed JSON with numpy arrays, not pickle. Loading a pickle runs
whatever code it names, so a shared store would be a way to run code on every worker, and pickles often break
across library versions. Only sigint's own classes and scikit-learn estimators can be rebuilt from a saved state.
Each save records the sigint, numpy, pandas and scikit-learn versions, and loading a state from another
scikit-learn version warns so you can refit.

State saved by older versions is refused until you convert it once, on a store you trust:

```python
sg.migrate_store(sg.SQLiteStore("state.db"))   # {series_id: "migrated" | "current" | "failed: ..."}
```
