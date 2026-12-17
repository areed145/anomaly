# Alarm floods

A month of alarm journal: find the floods, find what started each one, and spot the ones that keep coming back, including a stuck valve that has no alarm of its own.

!!! abstract "At a glance"
    - **Asset:** production facility alarm journal, ~4,800 activations, plus 1-minute process data
    - **Catches:** 7 floods from 3 causes: compressor trip, power dip, stuck level valve
    - **Result:** 7 of 7 floods; root ranked first in 6 of 7 and top 3 in all
    - **Key idea:** process data finds causes that never alarmed

## The situation

A handful of chattering bad actors fill the journal. Seven floods come from three causes. The stuck separator level valve has no alarm; its first alarm is a consequence (high level), so alarm data alone points at the wrong thing.

## What it watches

| Signal | From | Why |
|---|---|---|
| Alarm journal | alarm system | floods per ISA-18.2: more than 10 alarms in 10 minutes |
| Chatter and duplicates | journal | removed first |
| First, specific alarms | journal | root candidates |
| Process tags that moved or stopped moving | 1-minute PI | causes without alarms |

## How it works

```mermaid
flowchart TD
  J[alarm journal] --> DD[dedupe, remove chatter]
  DD --> FF[find floods]
  FF --> FA[first specific alarms]
  P[process data] --> PR[tags that deviated or<br/>stopped moving first]
  FA & PR --> RK[ranked root candidates]
  FF --> SIM[similar floods:<br/>recurring families]
```

## What it found

![Alarms per 10 minutes over the month, floods in pink](../assets/examples/23-alarm-floods/chart.png){ loading=lazy }

Seven spikes clear the ISA-18.2 line; the background is chatter.

![Top root candidate for each flood](../assets/examples/23-alarm-floods/roots.png){ loading=lazy }

The compressor trip and power dip are named from their first specific alarms; the stuck valve is found from process data (its output stopped moving before the level alarmed).

All seven floods are found. The true root is ranked first in six and in the top three in all seven, and the floods group into three recurring families.

## On your data

- Load the journal with start and end times, priority and tag.
- Add process data for the equipment in the flood: it is what finds causes that don't alarm.

## Scorecard and full output

??? example "Output of `python examples/23_alarm_floods.py`"

    ```text
    --8<-- "docs/assets/examples/23-alarm-floods/output.txt"
    ```

## Run it

```bash
python examples/23_alarm_floods.py
```
