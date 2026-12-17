# Pump train

A centrifugal pump on a variable-speed drive: catch impeller wear, misalignment after maintenance, a bearing defect and cavitation, while ignoring normal speed changes.

!!! abstract "At a glance"
    - **Asset:** VSD centrifugal pump, 60 days at 1 minute
    - **Catches:** impeller wear, misalignment, NDE bearing defect, three cavitation episodes
    - **Result:** all found; 3 extra detections
    - **Note:** the coupling job is flagged as a change (it is one)

## The situation

The pump's speed moves with demand every day, so head, power and vibration move too. A pump-curve proxy predicts head and power from speed and flow, so only departures from the curve score.

## What it watches

| Signal | From | Why |
|---|---|---|
| Head and power vs pump curve | physics proxy from speed and flow | wear lowers head at the same duty |
| 1x, 2x vibration and HF envelope | vibration bands | unbalance, misalignment, bearing defects |
| Suction pressure vs vapour pressure | derived NPSH margin | cavitation |
| Bearing temperature | PI | late confirmation of a bearing defect |

## How it works

```mermaid
flowchart LR
  S[speed, flow] --> PC[pump-curve proxy]
  PC --> R1[head residual]
  PC --> R2[power residual]
  V[vibration bands] --> B[band monitors]
  NP[suction P vs vapour P] --> CV[cavitation check]
  R1 & R2 & B & CV --> E[events]
  E --> F[forecast: time to<br/>vibration alarm]
  M[maintenance window] -.suppress.-> E
```

## What it found

![Signals around each injected fault](../assets/examples/13-pump-train/signals.png){ loading=lazy }

The head residual drifts as the impeller wears; 2x vibration steps up after the coupling job (misalignment); the bearing defect appears in the high-frequency envelope well before temperature.

![Injected faults vs detections](../assets/examples/13-pump-train/timeline.png){ loading=lazy }

The coupling job is detected as a change and listed as a planned change that alarmed; a maintenance window would suppress it.

All six faults are found, including each short cavitation episode.

## On your data

- Give the template the pump curve (or let it learn one from a healthy week).
- Enter maintenance windows from the CMMS so a planned job doesn't alarm.

## Scorecard and full output

??? example "Output of `python examples/13_pump_train.py`"

    ```text
    --8<-- "docs/assets/examples/13-pump-train/output.txt"
    ```

## Run it

```bash
python examples/13_pump_train.py
```
