# Health scores

One number from 0 to 100 for every unit, well or facility, built from whatever is known about it, with the reasons listed, and rolled up so a station or field score still shows its worst member.

!!! abstract "At a glance"
    - **Asset:** three-unit compressor station: units, inlet filter, aftercooler, station
    - **Inputs:** alerts, health indices, remaining-life forecasts, data quality, trips and uptime
    - **Result:** 5 of 6 faults pull their entity below good; one trip costs 9 points
    - **Grades:** good ≥ 80, watch ≥ 60, poor ≥ 40, critical below

## The situation

Operators and managers need a ranked list, not a pile of alerts. Each input becomes a penalty from 0 to 100; penalties combine like independent risks, so one serious problem dominates and several small ones add up. Missing inputs lower the confidence rather than being guessed.

## What it watches

| Signal | From | Why |
|---|---|---|
| Open alerts | AlertManager | low 10, medium 25, high 45 points |
| Health indices | value between good and bad | up to 40 points |
| Remaining-life forecasts | days to limit within 30 days | up to 50 points |
| Data quality | share of tags stale or failing QC | up to 30 points, lowers confidence |
| Trips and uptime | running status | 8 points per trip, up to 30 |

## How it works

```mermaid
flowchart LR
  AL[open alerts] --> P[penalties 0-100]
  HI[health indices] --> P
  RL[remaining life] --> P
  DQ[data quality] --> P
  AV[trips, uptime] --> P
  P --> C["combine: 100 × (1 − Π(1 − p/100))"]
  C --> S[score + grade + reasons]
  S --> RU[roll up: weighted mean,<br/>capped at worst child + 25]
  RU --> ST[station / pad / field]
```

## What it found

![Daily health per entity, scored with data up to each day](../assets/examples/28-health-scores/trend.png){ loading=lazy }

The filter falls as it plugs and resets at the change-out; U3 drops while its recycle valve passes; U2 falls steadily from Jun 20 as efficiency is lost; the aftercooler slides from Jun 22. The station roll-up (dashed) never sits far above its worst member.

Five of the six faults pull their entity below good while active. The U1 trip costs 9 points: one trip in a week is a watch item, not a crisis. The filter's score starts falling a few days before its labelled start because the simulated plugging builds gradually before then.

## The code

```python
from anomaly.health import health_score, rollup_health

u2 = health_score("U2", as_of=now,
    indices={"efficiency loss": {"value": 0.066, "good": 0.01, "bad": 0.06}},
    forecasts={"efficiency 6 points down": remaining_life(eta, limit=-0.06, window="10D")},
    availability={"trips": 0, "uptime": 1.0, "window": "7D"},
    data_quality={"bad": 0, "total": 6})
station = rollup_health({"U1": u1, "U2": u2, "U3": u3}, "Station")
station.to_dict()   # score, grade, confidence, top_reason, factors
```

Over REST: `POST /entities/health` with a list of entities and optional `rollups` (`{"PAD-1": ["GL-01", "GL-02"], "FIELD": ["PAD-1"]}`). The MCP tool is `entity_health`.

## On your data

- Start with the defaults and tune `weights` per site once people have used the ranking for a few weeks.
- Feed health indices and forecasts from [equipment health](20-equipment-health.md); feed alerts from your monitors.
- Show the top reason next to every score: a number without a reason won't be trusted.

## Scorecard and full output

??? example "Output of `python examples/28_health_scores.py`"

    ```text
    --8<-- "docs/assets/examples/28-health-scores/output.txt"
    ```

## Run it

```bash
python examples/28_health_scores.py
```
