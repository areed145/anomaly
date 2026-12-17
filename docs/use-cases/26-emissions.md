# Emissions and flaring

Non-routine flaring with likely triggers, an unlit flare, tank venting while the vapour recovery unit is down, and methane and CO₂e estimates with the assumptions stated.

!!! abstract "At a glance"
    - **Asset:** compressor station and the three-facility site
    - **Catches:** blowdown at a trip, unlit flare, tank venting, a passing relief valve
    - **Result:** 3 of 3 at the station, no false events; PSV passing found at CPF-A
    - **Estimate:** month: 1.1 t CH₄, 81 t CO₂e

## The situation

Routine flare is a baseline; non-routine flaring is what matters, along with venting that never reaches the flare. The pilot thermocouple tells when the flare is unlit, and tank pressure at the hatch set point tells when vapours are venting.

## What it watches

| Signal | From | Why |
|---|---|---|
| Flare flow vs baseline | PI | non-routine events and their triggers |
| Pilot temperature | thermocouple | unlit flare |
| Tank pressure vs hatch set, VRU status | PI | venting |
| Gas composition, combustion efficiency, GWP | stated assumptions | CH₄ and CO₂e |

## How it works

```mermaid
flowchart LR
  F[flare flow] --> NR[non-routine events]
  TR[trips, blowdowns] --> NR
  PT[pilot temperature] --> UL[unlit flare]
  TK[tank P + VRU status] --> VT[venting]
  NR & UL & VT --> CH4[methane estimate]
  CH4 --> INT[intensity per MMscf]
```

## What it found

![Signals around each injected event](../assets/examples/26-emissions/signals.png){ loading=lazy }

The pilot temperature falls when the flare goes out; tank pressure sits at the hatch set while the VRU is down.

![Injected events vs detections](../assets/examples/26-emissions/timeline.png){ loading=lazy }

All three are found with no false events.

The 6-hour unlit flare alone emitted about 182 kg of methane, against 12 kg on a normal day. These are engineering estimates (98% combustion efficiency, 80% methane, GWP 28), not a regulatory inventory.

## On your data

- State your assumptions next to every number.
- Treat an unlit flare as venting for the whole period.

## Scorecard and full output

??? example "Output of `python examples/26_emissions.py`"

    ```text
    --8<-- "docs/assets/examples/26-emissions/output.txt"
    ```

## Run it

```bash
python examples/26_emissions.py
```
