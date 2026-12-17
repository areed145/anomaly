# Energy

Put a number on wasted energy at a compressor station: excess power against a driver-based baseline, power spent on recycle, and what better load sharing would save.

!!! abstract "At a glance"
    - **Asset:** three-unit compressor station
    - **Catches:** recycle valve passing, efficiency loss as excess energy
    - **Result:** 2 of 2 found, no false events
    - **Money:** U3's passing recycle valve: 72 MWh, about $5,800 at $0.08/kWh

## The situation

Power depends on flow, pressure ratio and suction temperature, so "more power" is often just more gas or a hot day. A baseline per unit from those drivers leaves only the excess.

## What it watches

| Signal | From | Why |
|---|---|---|
| Expected power per unit | flow, ratio, suction T | baseline |
| Excess = actual − expected | derived | kWh and dollars |
| Recycle flow × specific energy | derived | energy spent recompressing gas |
| Unit power curves | learned | optimal load split |

## How it works

```mermaid
flowchart LR
  D[flow, ratio, suction T] --> BL[power baseline per unit]
  PW[power] --> EX[excess energy]
  BL --> EX
  EX --> EV[events in kWh and $]
  RC[recycle flow] --> RE[recycle energy]
  UC[unit curves] --> LS[optimal load sharing]
```

## What it found

![Signals around each injected fault](../assets/examples/25-energy/signals.png){ loading=lazy }

U3's power rises with its recycle valve passing; U2's rises as efficiency falls.

![Injected faults vs detections](../assets/examples/25-energy/timeline.png){ loading=lazy }

Both are found and nothing else is flagged.

U3's passing recycle valve cost about 72 MWh (+21%) over five days and U2's efficiency loss 43 MWh (+8%). Re-sharing load by each unit's own curve would save only 0.3% at this station, and the example says so.

## On your data

- Set the power price per site.
- Start with the recycle-energy view: it is usually the largest and easiest win.

## Scorecard and full output

??? example "Output of `python examples/25_energy.py`"

    ```text
    --8<-- "docs/assets/examples/25-energy/output.txt"
    ```

## Run it

```bash
python examples/25_energy.py
```
