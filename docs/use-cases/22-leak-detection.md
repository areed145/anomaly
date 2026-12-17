# Leak detection

With meters at every wellhead and at the plant, and pressures at the manifolds and junction, find a 1.2 MMscfd leak, prove it's a leak and not a meter, and locate it along the trunk.

!!! abstract "At a glance"
    - **Asset:** the same 10-well gathering network
    - **Catches:** trunk-line leak
    - **Result:** found, called a leak (not a meter), no false events
    - **Location:** 4.6 miles vs the true 5.0 miles

## The situation

No meters inside the trunk lines, which is typical. Three steps: is volume going missing; do the interior pressures agree that it's a leak; and where along the trunk is it.

## What it watches

| Signal | From | Why |
|---|---|---|
| Wells in − plant out | meters | volume balance with CUSUM and a meter-tolerance floor |
| Interior pressures vs a network model | manifold, junction, plant | leak vs meter error |
| Inlet and outlet pressure and flow on the trunk | M1 and J | hydraulic location |

## How it works

```mermaid
flowchart TD
  B[field balance:<br/>wells in − plant out] --> C{CUSUM above<br/>meter tolerance?}
  C -->|yes| P{interior pressures<br/>agree with a leak?}
  P -->|yes| L[leak]
  P -->|no| M[meter error]
  L --> LOC[locate on M1 → J trunk<br/>from P and flow at both ends]
```

## What it found

![Where the leak is, and where it was located](../assets/examples/22-leak-detection/map.png){ loading=lazy }

The red cross is the injected leak at 5.0 miles from M1; the orange ring is the hydraulic estimate at 4.6 miles.

![Junction pressure around the leak](../assets/examples/22-leak-detection/signals.png){ loading=lazy }

The leak barely moves any single pressure; it is the balance plus the pressure model that finds it.

![Injected events vs detections](../assets/examples/22-leak-detection/timeline.png){ loading=lazy }

The leak is detected and nothing else is flagged.

The leak is detected, classified as a leak rather than a meter error, and located within half a mile.

## On your data

- Meter tolerances matter: set the balance floor from your meters' stated uncertainty.
- One extra pressure in the middle of a long trunk makes location much better.

## Scorecard and full output

??? example "Output of `python examples/22_leak_detection.py`"

    ```text
    --8<-- "docs/assets/examples/22-leak-detection/output.txt"
    ```

## Run it

```bash
python examples/22_leak_detection.py
```
