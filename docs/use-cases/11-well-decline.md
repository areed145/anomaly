# Well decline

A rate threshold on a declining well alarms forever. This monitor expects the decline, re-baselines after a workover, and still catches water breakthrough, liquid loading and allocation errors.

!!! abstract "At a glance"
    - **Asset:** one oil well, 4 years of daily data on hyperbolic decline
    - **Catches:** water breakthrough, liquid loading, allocation errors, keying spikes
    - **Result:** all faults and data errors found; 1 extra detection
    - **Note:** the workover is flagged, on purpose: it is a real change

## The situation

Daily allocated oil, gas and water with tubing and casing pressure. The well declines; a workover steps the rate up; later, water breaks through, the well starts loading up, and an allocation error inflates oil by 20% for a month. Three one-day keying spikes are mixed in.

## What it watches

| Signal | From | Why |
|---|---|---|
| log(oil rate) | allocation | decline is a straight-ish line in log space |
| Residual vs rolling decline | derived | spikes and allocation errors |
| Water cut, GOR | derived | reservoir events |
| Casing and tubing pressure | SCADA | liquid loading shows as casing building |

## How it works

```mermaid
flowchart TD
  A[daily rates] --> B[log rate]
  B --> C[rolling decline trend]
  C --> D[residual]
  D --> E[robust z: spikes,<br/>allocation errors]
  D --> F[change points]
  A --> G[water cut, GOR,<br/>casing pressure]
  G --> F
  F --> H{workover in the log?}
  H -->|yes| I[re-baseline the trend]
  H -->|no| J[event]
```

## What it found

![Daily oil rate on a log scale with the rolling decline the monitor expects](../assets/examples/11-well-decline/chart.png){ loading=lazy }

The monitor watches the distance from the black line, not the rate itself, so normal decline never alarms.

![Signals around each injected problem](../assets/examples/11-well-decline/signals.png){ loading=lazy }

Water cut climbs during breakthrough; casing pressure builds while the well loads up; the allocation error is a step in the residual with no matching change in pressure or gas.

![Injected problems vs detections](../assets/examples/11-well-decline/timeline.png){ loading=lazy }

The workover shows as a detection, and the scorecard lists it as a planned change that alarmed. That is deliberate: a 45% rate step is worth telling someone about, and it re-baselines the model.

Every injected fault and data error is found, including all three one-day spikes. One detection matches nothing.

## On your data

- Feed the workover and test dates from your well-events system so the trend re-baselines instead of alarming.
- For gas wells, add the Turner critical rate (see [flow assurance](21-flow-assurance.md)) as a loading check.

## Scorecard and full output

??? example "Output of `python examples/11_well_decline.py`"

    ```text
    --8<-- "docs/assets/examples/11-well-decline/output.txt"
    ```

## Run it

```bash
python examples/11_well_decline.py
```
