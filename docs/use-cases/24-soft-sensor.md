# Soft sensors

A continuous estimate of bottoms vapour pressure (RVP) from tray temperatures, trained on lab samples every 4 hours, that rejects a bad lab result and flags when it is extrapolating.

!!! abstract "At a glance"
    - **Asset:** column with lab RVP every 4 hours
    - **Shows:** lag search, honest cross-validation, bias updates, bad-sample rejection, extrapolation flag
    - **Result:** cross-validated R² 0.33 (small lab variance here); bad sample rejected; feed change flagged
    - **Key idea:** say how good it really is

## The situation

Lab samples are sparse and noisy. The soft sensor searches lags for each input, fits on time-ordered folds (no peeking at the future), then updates its bias as each new lab result arrives, unless the result is implausible.

## What it watches

| Signal | From | Why |
|---|---|---|
| Tray temperatures, steam, pressure, feed | PI | inputs, each at its best lag |
| Lab RVP | LIMS | target and bias updates |
| Distance from the training domain | derived | extrapolation flag |
| Lab residual z-score | derived | bad samples and unmeasured changes |

## How it works

```mermaid
flowchart LR
  P[process tags] --> LAG[lag search]
  LAB[lab samples] --> FIT[time-ordered CV fit]
  LAG --> FIT
  FIT --> PRED[continuous prediction]
  PRED --> EX[extrapolation flag]
  LAB2[new lab result] --> CHK{residual plausible?}
  CHK -->|yes| BIAS[update bias]
  CHK -->|no| REJ[reject, flag]
```

## What it found

![Soft sensor between lab samples](../assets/examples/24-soft-sensor/chart.png){ loading=lazy }

Blue is the continuous estimate, black dots the lab. The orange stretch is outside the training range. Red rings are lab results that were rejected (the 10.0 psi sample) or flagged (the unmeasured feed change, which the soft sensor can't see but the lab can).

The cross-validated R² of 0.33 is honest: the lab varies little here, so there is little to explain. The bad lab result is rejected and the unannounced feed change shows up as a run of large lab residuals.

## On your data

- Report cross-validated skill, not training fit.
- Use the extrapolation flag in the UI: a soft sensor outside its training domain should look different.

## Scorecard and full output

??? example "Output of `python examples/24_soft_sensor.py`"

    ```text
    --8<-- "docs/assets/examples/24-soft-sensor/output.txt"
    ```

## Run it

```bash
python examples/24_soft_sensor.py
```
