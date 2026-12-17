# Multi-facility balance of plant

Three processing facilities share one sales header, and one runs advanced process control. Find what is actually wrong and where: a shared downstream constraint, a passing relief valve, an unmetered loss, an APC limit, a pump trip and a frozen meter.

!!! abstract "At a glance"
    - **Asset:** 3 central processing facilities (CPFs), sales header, APC on CPF-B, 56 tags at 5 min
    - **Catches:** offtake constraint, PSV passing, unmetered loss, APC constraint-limited, pump trip, frozen meter
    - **Result:** 6 of 6 found; 1 extra detection; the APC-off day not alarmed
    - **Key idea:** one common cause, one alert

## The situation

Each facility measures inlet, export, fuel and flare gas. A downstream offtake restriction raises the sales-header pressure and all three facilities back out together. Separately, CPF-A's relief valve passes to flare for two days, CPF-B loses 3% of its gas somewhere unmetered, and CPF-B's APC hits a temperature limit on a hot afternoon.

## What it watches

| Signal | From | Why |
|---|---|---|
| Export per facility + header pressure | PI | two or more backing out with the header up = one downstream cause |
| Gas balance (inlet − export − fuel − flare) ÷ inlet | derived | meter error or unmetered loss |
| Flare vs its own baseline | PI | passing relief valve |
| APC on, MV vs limit, CV vs limit, export vs target | APC tags | constraint-limited |
| Pump status, meter flatline | PI | trips and frozen meters |

## How it works

```mermaid
flowchart TD
  X[export per CPF<br/>+ sales header] --> CC{2+ CPFs down<br/>and header up?}
  CC -->|yes| ONE[one alert at the header]
  CC -.suppress per-facility checks.-> B
  B[gas balance per CPF] --> E[events]
  FL[flare baseline] --> E
  APC[APC on + limit binding<br/>+ target missed] --> E
  ST[status tags, flatline] --> E
  PCA[PCA per facility] -.backstop.-> E
```

## What it found

![Three facilities into one sales header (schematic)](../assets/examples/17-multi-facility/map.png){ loading=lazy }

Each facility meters inlet, fuel, flare and export; the header carries all three to the offtake.

![Export per facility, and the shared sales header](../assets/examples/17-multi-facility/common-cause.png){ loading=lazy }

On Jul 11 the header jumps 85 psi and all three export rates drop. Three facility alarms would be wrong; it is one constraint downstream.

![Gas-balance residual and flare per facility](../assets/examples/17-multi-facility/balance-flare.png){ loading=lazy }

CPF-B's balance walks away on Jul 12 (3% of gas unaccounted for); CPF-A's flare steps up for two days. The flare spike during the header constraint is suppressed as a consequence.

![APC on CPF-B: export, discharge temperature and speed vs their limits](../assets/examples/17-multi-facility/apc.png){ loading=lazy }

On the hot afternoon of Jul 7 discharge temperature reaches its limit, APC holds speed back, and export misses target. The fix is cooling, not the controller.

![Injected events vs detections](../assets/examples/17-multi-facility/timeline.png){ loading=lazy }

Every fault and the frozen meter are found; the one unmatched detection is a short APC-limited flag on Jul 9.

All six problems are found with one false event, and the shared constraint produces one alert instead of a dozen.

!!! tip "Also as a notebook"
    The same walkthrough runs as [`examples/17_multi_facility.ipynb`](https://github.com/areed145/anomaly/blob/main/examples/17_multi_facility.ipynb).

## On your data

- Run the common-cause check first and suppress per-facility checks while it is active.
- Balances catch what thresholds can't: CPF-B's 3% loss never takes any single tag out of range.
- Track hours constraint-limited per APC limit: the limit with the most hours is where debottlenecking pays.

## Scorecard and full output

??? example "Output of `python examples/17_multi_facility.py`"

    ```text
    --8<-- "docs/assets/examples/17-multi-facility/output.txt"
    ```

## Run it

```bash
python examples/17_multi_facility.py
```
