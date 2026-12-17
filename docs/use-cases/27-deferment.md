# Deferment

Work out how much gas the field could have produced, how much it did, and why the difference was lost, from tags, without anyone filling in a spreadsheet.

!!! abstract "At a glance"
    - **Asset:** 10-well gathering network, 24 days
    - **Attributes:** plant down, planned maintenance, hydrate, choked back, liquid loading
    - **Result:** 24.4 MMscf deferred, 98% attributed to a cause
    - **Key idea:** unexplained share becomes a KPI

## The situation

Potential is each well's own trailing 3-day 90th-percentile rate while producing, so it follows decline. Wherever a well is at least 10% short for 2 hours, the shortfall is an event, and the first cause signal active at that time owns it.

## What it watches

| Signal | From | Why |
|---|---|---|
| Plant running status | PI | plant down |
| Maintenance plan | CMMS | planned |
| Hydrate margin | flowline P and T | hydrate |
| Choke below its 3-day maximum | choke position | choked back |
| Rate ÷ Turner critical rate | rate, tubing P | liquid loading |

## How it works

```mermaid
flowchart LR
  R[well rates] --> POT[potential:<br/>trailing p90]
  R --> GAP[actual < potential]
  POT --> GAP
  GAP --> EV[deferment events]
  C1[plant down] --> AT
  C2[planned] --> AT
  C3[hydrate] --> AT
  C4[choked back] --> AT
  C5[liquid loading] --> AT
  EV --> AT[attribute: first cause<br/>in priority order]
  AT --> PA[Pareto, planned vs<br/>unplanned, unexplained %]
```

## What it found

![Gathering network (schematic)](../assets/examples/27-deferment/map.png){ loading=lazy }

The wells whose deferment is counted, on two manifolds into the plant.

![Field gas: actual vs potential](../assets/examples/27-deferment/field.png){ loading=lazy }

The gray gap is deferred gas; the strip along the bottom colours each event by cause.

![Deferred gas by cause](../assets/examples/27-deferment/pareto.png){ loading=lazy }

The plant trip and G09 loading up dominate; only 2% is unexplained.

![Deferred gas by well](../assets/examples/27-deferment/by-well.png){ loading=lazy }

Where the loss sits.

![Deferment events by well](../assets/examples/27-deferment/timeline.png){ loading=lazy }

One bar per event, coloured by cause.

![G09 rate vs Turner critical rate](../assets/examples/27-deferment/g09.png){ loading=lazy }

Once the rate falls below the critical rate the well starts heading, and every event after that is charged to liquid loading.

24.4 MMscf was deferred: 2.7 planned and 21.7 unplanned, with 2% unexplained. Every injected cause is attributed correctly.

!!! tip "Also as a notebook"
    The same walkthrough runs as [`examples/27_deferment.ipynb`](https://github.com/areed145/anomaly/blob/main/examples/27_deferment.ipynb).

## On your data

- Pass well-test or decline-curve potential in place of the trailing percentile where you have it.
- Order causes deliberately: the first that covers an event wins.
- Report the unexplained share weekly; driving it down is the point.

## Scorecard and full output

??? example "Output of `python examples/27_deferment.py`"

    ```text
    --8<-- "docs/assets/examples/27-deferment/output.txt"
    ```

## Run it

```bash
python examples/27_deferment.py
```
