# Column and control loops

A distillation column with six PID loops: find a sticky valve, an unannounced feed change and a drifting meter, without alarming on the operator's coordinated set-point moves.

!!! abstract "At a glance"
    - **Asset:** column with 6 PID loops
    - **Catches:** valve stiction, feed composition change, reflux meter drift
    - **Result:** all found; 6 extra detections; planned moves not alarmed
    - **Honest note:** the stiction is found but called "tuning"

## The situation

Operators raise rate by 15% with coordinated temperature and reflux moves, and later change product spec. A tray controller goes to manual for a check. None of that should alarm. Then a level valve starts to stick, the feed gets lighter for 12 hours without warning, and the reflux meter drifts high.

## What it watches

| Signal | From | Why |
|---|---|---|
| PV, SP, OP, mode per loop | DCS via PI | loop discovery and performance |
| Process model with set points as inputs | learned | a planned move is expected |
| Oscillation and stiction indices | loop analytics | valve health |

## How it works

```mermaid
flowchart TD
  L[tags] --> D[discover loops<br/>PV / SP / OP / mode]
  D --> F[FOPDT models]
  D --> LP[loop performance:<br/>oscillation, stiction, saturation]
  F --> M[relationship model<br/>with set points as inputs]
  M --> R[unexplained residual]
  R --> E[events]
  LP --> E
```

## What it found

![Signals around each injected fault](../assets/examples/16-column-unit/signals.png){ loading=lazy }

The bottoms level oscillates once the valve sticks; tray temperature moves with the lighter feed although no set point changed; the reflux PV stays on set point while the real reflux falls.

![Injected events vs detections](../assets/examples/16-column-unit/timeline.png){ loading=lazy }

The planned rate increase, spec change and manual period produce nothing.

All three faults are found and none of the planned moves alarm. The stiction oscillation is detected but the loop assessment classifies it as tuning rather than stiction, a known weakness of the index on short records.

## On your data

- Make sure mode tags are mapped: manual periods should not score.
- Put set points in the model's inputs, so planned moves are explained rather than suppressed.

## Scorecard and full output

??? example "Output of `python examples/16_column_unit.py`"

    ```text
    --8<-- "docs/assets/examples/16-column-unit/output.txt"
    ```

## Run it

```bash
python examples/16_column_unit.py
```
