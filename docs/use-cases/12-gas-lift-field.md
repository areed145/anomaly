# Gas-lift field

When the lift-gas compressor trips, twenty wells look sick at once. This use case raises one alert for the compressor, then still finds the wells with their own problems: a stuck valve, a hydrate, heading, and a frozen transmitter.

!!! abstract "At a glance"
    - **Asset:** 24 gas-lift wells, ~15-minute irregular polls, 3-unit lift-gas compression
    - **Catches:** compression upset, valve stuck open, choke freeze, heading, frozen transmitter
    - **Result:** all 5 found; 10 extra detections (short single-well swings)
    - **Also:** virtual well tests from the facility meter and a step-test plan

## The situation

Remote RTUs poll each well's casing, tubing and flowline pressure and injection rate about every 15 minutes, unevenly and with gaps. Well tests are months old and many were taken at non-standard conditions. The facility oil meter is the only continuous production number.

## What it watches

| Signal | From | Why |
|---|---|---|
| Wells off-normal at once | count of casing z-scores | one cause vs many |
| Injection vs set point, minus the field average | per well | this well's problem, not the field's |
| Casing − 0.82 × header | per well | gas entering the tubing at a different depth |
| Tubing-pressure spectrum | Lomb-Scargle on raw polls | heading is a cycle, not a level |
| Facility oil + shut-ins | meter and inferred on/off | virtual well tests |

## How it works

```mermaid
flowchart TD
  P[irregular polls] --> G[15-min grid<br/>time-weighted]
  G --> N{more than 6 wells<br/>off-normal?}
  N -->|yes| F[one field event:<br/>largest movers = compressor]
  N -->|no| W[per-well checks]
  F -.mask wells for the event + 3 h.-> W
  W --> I[injection ratio vs field]
  W --> C[casing vs header CUSUM]
  P --> S[spectral change on raw polls,<br/>field median removed]
  P --> Z[flatline on raw polls]
  M[facility oil meter] --> V[virtual well tests]
  V --> T[step-test plan]
```

## What it found

![Schematic of the field: four pads of six wells around the compression station](../assets/examples/12-gas-lift-field/map.png){ loading=lazy }

The four wells with injected problems are coloured; everything else is a healthy well that will still be disturbed by the compressor trip.

![Compressor speeds, header pressure and the count of off-normal wells during the trip](../assets/examples/12-gas-lift-field/compression-upset.png){ loading=lazy }

Unit B trips, the header falls 90 psi and 16 wells go off-normal within a poll or two. The count crosses the threshold once: one alert, root cause the compressor.

![Per-well checks on GL-07, GL-02 and GL-19](../assets/examples/12-gas-lift-field/per-well.png){ loading=lazy }

Zero is normal on the top two panels. GL-07's valve fails open on Feb 7 (casing falls, injection rises); GL-02's injection choke freezes on Feb 11. GL-19's transmitter repeats one value for two days.

![Well-specific spectral change, field median removed](../assets/examples/12-gas-lift-field/spectral.png){ loading=lazy }

GL-13 lights up from Feb 8 and stays lit: its tubing pressure started cycling every ~70 minutes. GL-02's lighter band is its choke freeze.

![GL-13 tubing-pressure polls before and during heading](../assets/examples/12-gas-lift-field/heading-polls.png){ loading=lazy }

On 15-minute polls a 70-minute cycle looks like scatter, so a range alarm can't tell it from a noisy transmitter. The spectrum can.

![Per-well oil: stale test vs virtual test vs truth](../assets/examples/12-gas-lift-field/virtual-tests.png){ loading=lazy }

Seven wells shut in during the window, so the facility meter pins their rates. For those, the virtual test is 12% off on average vs 14% for the stale tests, with the biggest gains on wells tested at non-standard conditions.

All five injected problems are found. The 10 extra detections are short casing or injection swings on single wells: real behaviour the simulator didn't label, and on a real field the review queue.

!!! tip "Also as a notebook"
    The same walkthrough runs as [`examples/12_gas_lift_field.ipynb`](https://github.com/areed145/anomaly/blob/main/examples/12_gas_lift_field.ipynb).

## On your data

- Map each well's casing, tubing, flowline, injection rate and set point; the header pressure and unit speeds are the field context.
- Tune the field-event threshold (here 6 wells) to roughly a quarter of the wells on a header.
- Virtual well tests improve every time a well is shut in or step-tested: rerun them weekly. Wells the data can't identify keep their test value and are flagged.

## Scorecard and full output

??? example "Output of `python examples/12_gas_lift_field.py`"

    ```text
    --8<-- "docs/assets/examples/12-gas-lift-field/output.txt"
    ```

## Run it

```bash
python examples/12_gas_lift_field.py
```
