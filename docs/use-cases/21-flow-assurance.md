# Flow assurance

On a ten-well gas gathering network: tell choke erosion from a bean change, catch a hydrate forming, slugging, liquid loading and a flowline restriction, each with physics-normalised indices.

!!! abstract "At a glance"
    - **Asset:** 10-well gathering network, 2 manifolds, trunk lines, plant
    - **Catches:** hydrate, slugging, liquid loading, flowline restriction, choke erosion
    - **Result:** 6 of 6 found; 8 extra detections
    - **Key idea:** normalise by physics first, then detect

## The situation

Wellhead pressure and temperature, choke size and rate at every well; pressure at both manifolds, the junction and the plant. A cold night forms a hydrate in one flowline; the M2 wells slug at turndown; G09 falls below its critical rate and loads up; G05's flowline slowly restricts.

## What it watches

| Signal | From | Why |
|---|---|---|
| Choke coefficient | rate, ΔP, choke size | erosion vs a known bean change |
| Hydrate margin | flowline P and T vs hydrate curve | hydrate forming |
| Rolling spectral power | manifold pressure, slug catcher | slugging cycles |
| Rate ÷ Turner critical rate | rate, tubing P | liquid loading |
| Flow-normalised flowline dP | dP, rate | wax or scale |

## How it works

```mermaid
flowchart TD
  W[well tags] --> CC[choke coefficient]
  W --> HM[hydrate margin]
  W --> TR[Turner ratio]
  W --> FD[flow-normalised dP]
  M[manifold P, slug catcher] --> SP[spectral slug detection]
  CC & HM & TR & FD & SP --> DET[generic detectors]
  DET --> E[events with a named mechanism]
```

## What it found

![Gathering network (schematic)](../assets/examples/21-flow-assurance/map.png){ loading=lazy }

Ten wells on two manifolds; the M1 trunk to the junction is 8 miles.

![Signals around each injected fault](../assets/examples/21-flow-assurance/signals.png){ loading=lazy }

Each mechanism shows in its own index long before a raw pressure limit would trip.

![Injected faults vs detections](../assets/examples/21-flow-assurance/timeline.png){ loading=lazy }

All six are found; most extra detections are short index excursions during the plant trip.

All six flow-assurance faults are found, each labelled with its mechanism.

## On your data

- Give it tubing ID and a water-gas ratio for the Turner rate; a hydrate curve for your gas, or use the built-in one.
- Enter bean changes so the choke coefficient re-baselines.

## Scorecard and full output

??? example "Output of `python examples/21_flow_assurance.py`"

    ```text
    --8<-- "docs/assets/examples/21-flow-assurance/output.txt"
    ```

## Run it

```bash
python examples/21_flow_assurance.py
```
