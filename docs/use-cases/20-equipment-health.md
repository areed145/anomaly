# Equipment health and remaining life

Watch derived health indices instead of raw tags (polytropic efficiency, filter resistance, cooler effectiveness) and project each to its limit: time to wash, change out or overhaul, with an uncertainty band.

!!! abstract "At a glance"
    - **Asset:** three-unit centrifugal compressor station, 30 days at 5 min
    - **Catches:** efficiency loss, filter plugging (twice), aftercooler fouling, a trip
    - **Result:** 5 of 5 found; 2 extra detections
    - **Forecast:** 5 days ahead, the filter forecast hit the 15 psi change-out to within about a day

## The situation

Raw tags move with rate and weather. Health indices don't: polytropic efficiency from pressures and temperatures, filter resistance K = dP / q², and aftercooler effectiveness against ambient. Each is compared with a load-aware baseline from the first week, then projected forward.

## What it watches

| Signal | From | Why |
|---|---|---|
| Polytropic efficiency per unit | P and T | impeller fouling, labyrinth wear |
| Filter K = dP / q² | dP and flow | plugging, independent of rate |
| Aftercooler effectiveness and approach | T in, T out, ambient | fouling, independent of weather |
| Running status | PI | trips |

## How it works

```mermaid
flowchart LR
  T[P, T, flow, power] --> HI[health indices]
  HI --> BL[load-aware baseline<br/>first week]
  BL --> DEV[deviation]
  DEV --> CU[one-sided CUSUM]
  HI --> RL[remaining_life:<br/>Theil-Sen trend + bootstrap band]
  RL --> ETA[days to limit<br/>with 80% band]
```

## What it found

![Signals around each injected fault](../assets/examples/20-equipment-health/signals.png){ loading=lazy }

The filter and aftercooler problems are slow ramps; U2's efficiency loss is gradual; the trip is a step.

![Injected faults vs detections](../assets/examples/20-equipment-health/timeline.png){ loading=lazy }

All five are found; the filter change is a planned event and isn't alarmed.

All five faults are found. Remaining-life forecasts refresh every run; five days before the filter reached its 15 psi change-out, the forecast was within about a day.

## On your data

- Pick indices that are flat when the equipment is healthy, whatever the rate or weather.
- Treat remaining life as a projection of the recent trend, not a failure model; refresh it every run.
- Feed the result into the [health score](28-health-scores.md).

## Scorecard and full output

??? example "Output of `python examples/20_equipment_health.py`"

    ```text
    --8<-- "docs/assets/examples/20-equipment-health/output.txt"
    ```

## Run it

```bash
python examples/20_equipment_health.py
```
