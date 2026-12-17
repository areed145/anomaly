# Three-stage compressor

Catch a leaking valve, a failing bearing, a misfire, a cooler fan trip and a frozen level transmitter on a reciprocating compressor, without alarming on the planned shutdown or the operator's speed change.

!!! abstract "At a glance"
    - **Asset:** gas-engine-driven three-stage reciprocating compressor, 49 tags, 30 s
    - **Catches:** valve leak, bearing wear, misfire, cooler fan trip, frozen transmitter
    - **Result:** 5 of 5 faults found; 4 extra detections; planned changes not alarmed
    - **Also:** root-cause hints and time to the vibration trip

## The situation

A compressor feeding a gathering system: engine, three stages with scrubbers, coolers and valves, monitored at 30 seconds. Operators raise speed for more volume and take a planned 6-hour shutdown for valve maintenance. Then, over the following week, five things go wrong, some gradual and some sudden.

## What it watches

| Signal | From | Why |
|---|---|---|
| Stage suction and discharge P/T | PI | a leaking valve heats its cylinder |
| Valve cover temperatures | PI | the most direct valve-health signal |
| Frame and cooler fan vibration | PI | bearing wear, fan trips |
| Exhaust temperatures by bank | PI | misfire shows as one bank cooling |
| Scrubber level and dump valve | PI | a level that stops moving while its valve cycles is frozen |
| Physics proxies | compressor template | expected discharge temperature from suction T, ratio and load |

## How it works

```mermaid
flowchart TD
  A[49 tags, 30 s] --> B[discover: running rule<br/>speed > 300 rpm]
  B --> C[monitors suggested<br/>by discovery]
  A --> T[compressor template<br/>proxies + signatures]
  C --> D[6-hourly incremental runs]
  T --> D
  D --> E{event}
  E --> F[diagnose: first movers,<br/>matching signature]
  E --> G[forecast: time to<br/>0.6 ips trip]
```

## What it found

![The faulted signal around each injected fault, with detections as bars on the axis](../assets/examples/10-three-stage-compressor/signals.png){ loading=lazy }

Gray shading is when each fault was active. The blue bar on the axis shows when monitors flagged it: the valve leak and the bearing wear are caught as they develop, the fan trip and the misfire within minutes.

![Injected faults vs detections, by monitor](../assets/examples/10-three-stage-compressor/timeline.png){ loading=lazy }

Above the line: what the simulator injected. Below: each monitor's detections. Blue overlaps an injected event; pink overlaps nothing. The planned shutdown and load change sit before the window shown and raised nothing.

All five injected problems are found. The 4 unmatched detections are short blips shortly after training ends. The template's root-cause hints name the right family (valve, cooler, mechanical) for the developing faults, and the vibration forecast warns of the 0.6 ips trip about a day after the bearing starts to wear.

## On your data

- Start with `discover()` on a week of normal running, then add the `compressor` template with your tag map.
- Confirm the running rule it proposes: alarms while the unit is down are the commonest source of noise.
- Expect to tune event grouping (minimum duration, merge gap) per unit for the first few weeks.

## Scorecard and full output

??? example "Output of `python examples/10_three_stage_compressor.py`"

    ```text
    --8<-- "docs/assets/examples/10-three-stage-compressor/output.txt"
    ```

## Run it

```bash
python examples/10_three_stage_compressor.py
```
