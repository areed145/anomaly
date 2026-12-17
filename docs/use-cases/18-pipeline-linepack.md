# Pipeline line pack

A gas transmission line with two receipts, three deliveries and a compressor station. Tell a leak from a meter drift, track offtake constraints, and forecast when delivery pressure will hit its contract minimum.

!!! abstract "At a glance"
    - **Asset:** transmission line, line pack, four pressures
    - **Catches:** station trip, offtake constraint, cold-snap drawdown, leak, meter drift
    - **Result:** all found; 1 extra detection
    - **Honest note:** the meter drift is found 2 days late

## The situation

Receipts minus deliveries should equal the change in line pack. A leak and a drifting meter both break that balance; the pressure profile tells them apart, because a leak bends the profile between the valves and a meter drift doesn't.

## What it watches

| Signal | From | Why |
|---|---|---|
| Receipts − deliveries − Δ line pack | derived | volume balance |
| Pressure profile along the line | 4 pressures | leak vs meter |
| Deliveries vs nominations | scheduling | offtake constraints |
| Delivery pressure forecast | set-point forecast | time to contract minimum |

## How it works

```mermaid
flowchart TD
  R[receipts] --> BAL[balance:<br/>in − out − Δpack]
  D[deliveries] --> BAL
  LP[line pack] --> BAL
  BAL --> Q{balance off?}
  Q -->|yes| PP{pressure profile<br/>breaks between valves?}
  PP -->|yes| LK[LEAK, located<br/>between MLV1 and MLV2]
  PP -->|no| MD[meter drift]
  N[nominations] --> OC[offtake constraint]
  DP[delivery pressure] --> FC[forecast to<br/>contract minimum]
```

## What it found

![Signals around each injected event](../assets/examples/18-pipeline-linepack/signals.png){ loading=lazy }

The station trip and the cold-snap drawdown move line pack; the leak shifts the balance and the pressure between valves.

![Injected events vs detections](../assets/examples/18-pipeline-linepack/timeline.png){ loading=lazy }

The leak is called a leak (not a meter) and placed between MLV1 and MLV2; the R2 meter drift is found two days after it starts.

All five events are found. The meter drift is late because it hides inside the leak's balance loss until the pressure profile rules the leak out for that part of the imbalance.

## On your data

- You need pressures between valves to tell a leak from a meter; with only end pressures, the balance alone can't.
- Feed nominations so a planned delivery change isn't called a constraint.

## Scorecard and full output

??? example "Output of `python examples/18_pipeline_linepack.py`"

    ```text
    --8<-- "docs/assets/examples/18-pipeline-linepack/output.txt"
    ```

## Run it

```bash
python examples/18_pipeline_linepack.py
```
