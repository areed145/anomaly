# Allocation and virtual well tests

Check a year of daily well-test proration for a battery: meter drift, bad and stale tests, wells allocated while shut in, meter outages, and an estimate of each well's rate without a test.

!!! abstract "At a glance"
    - **Asset:** 12-well battery, a year of daily allocation
    - **Catches:** meter drift, bad test, stale test, missed downtime, meter outage
    - **Result:** all found; no extra detections
    - **Honest note:** here the virtual tests were worse than the real tests (21% vs 7%)

## The situation

The battery meter is allocated to wells by their last test. When a test is bad or stale, or a well is shut in but still has hours entered, the wrong wells get the oil. The proration factor (meter ÷ sum of test rates) is the first place it shows.

## What it watches

| Signal | From | Why |
|---|---|---|
| Proration factor | meter ÷ Σ test rates | drifts with meter error or stale tests |
| Hours on vs tubing pressure | allocation vs SCADA | allocated while shut in |
| Facility meters | PI | outages read zero |
| Virtual well tests | facility meter + hours on + tubing pressure | a rate without a test |

## How it works

```mermaid
flowchart LR
  T[well tests] --> A[allocation]
  M[battery meter] --> A
  A --> PF[proration factor monitor]
  A --> SI[allocated while<br/>tubing P says shut in]
  M --> MO[meter outage / flatline]
  M --> V[virtual well tests]
  V --> CMP[compare with tests]
```

## What it found

![Signals around each injected problem](../assets/examples/15-allocation/signals.png){ loading=lazy }

The proration factor walks away from 1 as the meter drifts and as W05's stale test over-allocates it.

![Injected problems vs detections](../assets/examples/15-allocation/timeline.png){ loading=lazy }

Every injected problem is found and nothing else is flagged.

All six data problems are found with no false events. The virtual tests were less accurate than the real tests in this battery, and the example says so: they are most useful where tests are stale or taken at the wrong conditions, as in the [gas-lift field](12-gas-lift-field.md).

## On your data

- Watch the proration factor first; it is cheap and catches most allocation problems.
- Cross-check hours-on with tubing pressure every day.

## Scorecard and full output

??? example "Output of `python examples/15_allocation.py`"

    ```text
    --8<-- "docs/assets/examples/15-allocation/output.txt"
    ```

## Run it

```bash
python examples/15_allocation.py
```
