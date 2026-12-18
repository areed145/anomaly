# Instrument air

Find a growing leak, a compressor that has lost capacity and a dryer that has stopped regenerating from the tags
every air package already has, and see three days ahead that the plant has lost its spare compressor.

!!! abstract "At a glance"
    - **Asset:** two 400 scfm load/unload screw compressors (lead and lag), receiver, heatless desiccant dryer, plant header; 10-second data, 14 days
    - **Catches:** leak growth, lead compressor capacity loss, dryer switching failure, a frozen header transmitter, the trip that follows
    - **Result:** all 4 faults and the data problem found; neither the plant shutdown nor the lag compressor's service alarmed
    - **Also:** the N+1 check said the spare compressor was gone 3 to 5 days before the trip

## The situation

Instrument air is the utility everything else depends on: when the header falls to about 80 psig, valves fail to
their safe position and the plant trips. Most packages report little more than a load state, motor amps, a few
temperatures and pressures, and alarms only fire on low header pressure, which comes too late.

Here a leak grows from 25 to 115 scfm over a week (a failed tubing fitting and drains left cracked open). Then the
lead compressor's inlet valve stops opening fully, and its delivery falls from 400 to 270 scfm. The dryer's
switching valve sticks for 19 hours. On the last day the lag compressor trips on high temperature, and the lead
compressor can't hold the header alone.

## What it watches

| Signal | From | Why |
|---|---|---|
| Load state per compressor | PLC or package panel | duty and starts per hour; duty × rating = air made |
| Motor amps while loaded | MCC | a screw's loaded amps follow the air it moves |
| Header flow | thermal mass meter (optional) | demand, and the check against air made |
| Receiver and header pressure | transmitters | low-air limits; dryer and filter dP |
| Dryer tower and dew point | dryer controller, analyser | switching stalls and dew point spec |

## How it works

```mermaid
flowchart LR
  L[load state] --> CY[duty, starts/h]
  L --> MADE[air made = duty × rating]
  A[loaded amps] --> CAP[capacity per unit]
  F[header flow] --> FL[demand floor<br/>while running]
  MADE --> GAP{made vs metered}
  F --> GAP
  GAP --> CAP
  CAP --> N1[N+1 margin:<br/>peak demand vs<br/>capacity less largest unit]
  F --> N1
  N1 --> RL[days until margin < 0]
  T[tower state] --> DRY[switching stall]
  DP[dew point] --> DRY
  FL --> LEAK[leak growth + cost]
```

## What it found

![Header pressure, demand floor and N+1 margin](../assets/examples/29-instrument-air/air-system.png){ loading=lazy }

**The leak.** The demand floor is the 5th percentile of hourly demand over the last day, computed only while the
plant runs. It rises from 222 to about 296 scfm while production is unchanged. During the 12-hour plant shutdown,
the header still drew 104 scfm, which is a direct leak test. At 20 kW per 100 scfm the growth costs about 15 kW,
or roughly $10,000 a year at $0.08/kWh. The floor is flagged 2 days after the leak starts, once it has grown by
25 scfm.

**The lost capacity.** C1's loaded amps fall from 96 to 75 A. At the same time, the air it should be making
(duty × rating) runs 130 scfm ahead of the meter. Either signal alone could be an instrument problem; together they
point at the compressor.

**N+1.** The margin is how much air would be left at peak demand if the largest available unit tripped. The leak
alone took it below zero on Mar 9. Projected from Mar 6, 7 and 8, it said 17, 5 and 1.6 days. With C1's lost
capacity it fell to about −180 scfm. When C2 tripped on Mar 15, the header went through the 90 psig alarm and
reached the 80 psig shutdown in 10 minutes.

![Dryer switching stall before the dew point leaves spec](../assets/examples/29-instrument-air/dryer.png){ loading=lazy }

**The dryer.** The tower stopped switching at 12:00. With a 5-minute cycle that is flagged after 15 minutes,
1.4 hours before the dew point leaves its −40 °F spec. It reached +28 °F before the valve was freed.

**The frozen transmitter** is a flat line for 5 hours, caught by the flatline check.

![Timeline of injected events and detections](../assets/examples/29-instrument-air/timeline.png){ loading=lazy }

## The code

```python
from sigint_domains.air import baseline_demand, delivered_air, dryer_check, load_cycles, loaded_amps, spare_capacity

cyc = load_cycles(d["C1.load"], freq="1D")                      # duty, starts/h, load and unload times
made = delivered_air({"C1": d["C1.load"], "C2": d["C2.load"]}, {"C1": 400, "C2": 400})
floor = baseline_demand(d["HDR.flow"].where(plant_running))    # leaks + continuous users
amps = loaded_amps(d["C1.load"], d["C1.amps"])                 # falls when capacity is lost
n1 = spare_capacity(d["HDR.flow"], {"C1": 400, "C2": 400})     # margin < 0: one trip starves the header
dry = dryer_check(d["DRY.dew_point"], tower=d["DRY.tower"], switch_every="5min")
```

Over REST: `POST /air/system` with the load tags and capacities. The MCP tool is `instrument_air`. For the package
itself there is an `air_compressor` [template](../reference/templates.md).

## On your data

- No header flow meter? Use `delivered_air` as the demand, and watch loaded amps for lost capacity.
- Use the free air delivery from the data sheet as the capacity, then check it against a meter or a drawdown test.
- Compute the demand floor only while the plant runs. A shutdown gives a free leak test: record the header flow.
- Variable-speed compressors have no load state. Use speed or power as the capacity signal instead.

## Scorecard and full output

??? example "Output of `python examples/29_instrument_air.py`"

    ```text
    --8<-- "docs/assets/examples/29-instrument-air/output.txt"
    ```

## Run it

```bash
python examples/29_instrument_air.py
```
