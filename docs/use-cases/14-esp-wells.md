# ESP wells

Monitor a pad of electric submersible pumps from the AF hierarchy: one template mapping per element template, applied to every well, run daily with saved state.

!!! abstract "At a glance"
    - **Asset:** 8 ESP wells, 15-minute SCADA, daily runs
    - **Catches:** gas interference, stage wear, tubing leak, motor cooling loss, frozen gauge
    - **Result:** all found; 54 extra detections (the template is noisy on healthy wells)
    - **Note:** the ESP-03 planned shut-in is alarmed

## The situation

Each well has intake and discharge pressure, motor temperature, amps, frequency and rate. The `esp` template knows the fault signatures (for example, a tubing leak lowers discharge pressure and surface rate while amps barely move).

## What it watches

| Signal | From | Why |
|---|---|---|
| Intake, discharge pressure | downhole gauge | head across the pump |
| Amps, frequency | VSD | load |
| Motor temperature | downhole gauge | cooling |
| Signature match | esp template | names the likely fault |

## How it works

```mermaid
flowchart TD
  AF[AF hierarchy:<br/>pad / well / attributes] --> TM[esp template + tag map]
  TM --> AM[AssetMonitor per well]
  AM --> ST[(SQLite state)]
  D[daily batch] --> AM
  AM --> H[root-cause hint<br/>from signatures]
  AM --> FC[motor temperature<br/>time to trip]
```

## What it found

![Signals around each injected fault](../assets/examples/14-esp-wells/signals.png){ loading=lazy }

Gas interference shows as erratic low amps; stage wear as intake pressure rising while rate falls; the motor-cooling loss as a steady climb in motor temperature.

![Injected faults vs detections by well](../assets/examples/14-esp-wells/timeline.png){ loading=lazy }

Every fault is found, but healthy wells (ESP-01, ESP-05) also produce short detections. This is the noisiest example and the honest one to show: the generic template needs per-site tuning.

All five faults are found and the hints name the right family. The 54 extra detections are the cost of running an untuned template on every well; raising thresholds or minimum durations per well cuts them sharply.

## On your data

- Map once per element template, not per well: the hierarchy does the rest.
- Run [metadata QC](19-metadata-qc.md) first: swapped intake/discharge tags are common.
- Feed shut-ins from the production system to avoid alarming on planned work.

## Scorecard and full output

??? example "Output of `python examples/14_esp_wells.py`"

    ```text
    --8<-- "docs/assets/examples/14-esp-wells/output.txt"
    ```

## Run it

```bash
python examples/14_esp_wells.py
```
