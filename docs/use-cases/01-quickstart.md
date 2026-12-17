# Your first monitor

Point the library at a compressor's tags, let it work out what normal looks like, and get a monitor that runs every few hours without re-reading history.

!!! abstract "At a glance"
    - **Asset:** three-stage reciprocating compressor, 49 tags at 30 s
    - **Effort:** no configuration: discovery suggests the monitor
    - **Shows:** discovery, a stateful monitor saved in SQLite, alerts
    - **Time:** about 3 seconds

## The situation

You have ten days of compressor data and no model. The quick start lets `discover()` find the running condition, units, key tags and loops, fits one multivariate monitor on the stage-2 tags over the first five days, then feeds the rest in 6-hour batches, the way a scheduled job would.

## What it watches

| Signal | From | Why |
|---|---|---|
| All 49 tags | PI or a CSV | discovery picks the ones that matter |
| Running state | inferred from speed and load | no alarms while the unit is down |

## How it works

```mermaid
flowchart LR
  A[10 days of tags] --> B[discover: running rule,<br/>units, key tags]
  B --> C[fit monitor<br/>on days 1-5]
  C --> D[(SQLite state)]
  D --> E[process 6-hour batch]
  E --> D
  E --> F[alert: open / escalate / close]
```

## What it found

![Stage-2 discharge temperature with the monitor's alert](../assets/examples/01-quickstart/chart.png){ loading=lazy }

The alert opens on the stage-2 valve leak a day after training ends. Each 6-hour batch only scored its own rows plus the detector's lookback.

The point of the quick start is the shape of the code, not the score: four calls take you from raw tags to a running monitor with saved state.

## The code

```python
import anomaly as ad

pm = ad.discover(train)                       # running rule, units, key variables, loops
print(pm.summary(5))

store = ad.SQLiteStore("state.db")
mon = ad.Monitor("COMP-1:stage2",
                 {"detector": {"name": "pca", "params": {}}, "threshold": 8.0,
                  "operating": pm.running.get("rule")},   # don't alarm while the unit is down
                 store=store, alerts={"clear_after": "30min"})
mon.fit(train[cols])

# every 6 hours, in a scheduled job: state is reloaded, only new rows are scored
res = ad.Monitor("COMP-1:stage2", store=store).process(batch)
res.events(merge_gap="15min", min_duration="10min")
```

## On your data

- Use a week of data with some normal movement (load changes, a restart) for discovery; a perfectly flat week teaches it little.
- Keep the state store somewhere durable (SQLite on a volume, or Redis) so restarts don't lose the model.
- Next: add an asset template so the monitor knows the physics; see the [three-stage compressor](10-three-stage-compressor.md).

## Scorecard and full output

??? example "Output of `python examples/01_quickstart.py`"

    ```text
    --8<-- "docs/assets/examples/01-quickstart/output.txt"
    ```

## Run it

```bash
python examples/01_quickstart.py
```
