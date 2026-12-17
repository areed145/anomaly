# Compressors by type

Reciprocating, screw and centrifugal compressors fail in different ways and carry different instruments. Each type
has its own template, with its own checks and plain-language fault signatures. Here one of each runs at one site.

!!! abstract "At a glance"
    - **Assets:** a reciprocating gas compressor, an oil-flooded screw booster, a centrifugal compressor with anti-surge; 1-minute data, 21 days
    - **Catches:** discharge valve leak, rod load approaching rating, separator plugging, thermal valve failure, running back to surge, dry gas seal degradation
    - **Result:** 6 of 6 faults found, each with the right root-cause hint; no detections outside a fault; the planned speed change was not alarmed, and the valve job falls inside the valve-leak alert it ends
    - **Also:** time to the rod-load rating, to the surge control line and to the separator change-out

## The situation

The generic `compressor` template works on any machine, but the useful checks depend on the type:

| Type | What usually goes wrong | Instruments that see it |
|---|---|---|
| Reciprocating | valves, rings, packing, rod load, crosshead | valve cap temperatures, rod load, packing vent, crosshead vibration |
| Oil-flooded screw | oil separator, oil cooler and thermal valve, inlet valve, air-end bearings | separator dP, oil and discharge temperatures, loaded amps |
| Oil-free screw | element wear and coating loss, intercooler fouling | stage temperatures, interstage pressure |
| Centrifugal | surge, anti-surge valve passing, fouling, seals, thrust bearing | flow, ratio, recycle position, seal vent, axial position |

The templates are `reciprocating_compressor`, `screw_compressor`, `oil_free_screw` and `centrifugal_compressor`.
Instrument-air packages have `air_compressor`; see [Instrument air](29-instrument-air.md). Each template lists the
roles it understands, and a monitor only runs when the roles it needs are mapped.

## How it works

```mermaid
flowchart LR
  T[PI tags] -->|tag map| R[roles]
  R --> D[derived: ratio, valve spread,<br/>oil rise, surge margin]
  D --> M[type monitors]
  R --> M
  M --> E[events]
  E --> S[fault signatures:<br/>which tags moved which way]
  S --> H[root-cause hint + checks]
  R --> F[forecasts to limits]
```

Surge margin is a derived role. Give the template your surge line as two numbers (`surge_flow_at_ratio1` and
`surge_slope`, fitted from the vendor map), and it works out `flow / surge flow at this ratio − 1` every sample.

## What it found

![Centrifugal compressor map coloured by day](../assets/examples/30-compressor-types/surge-map.png){ loading=lazy }

**C-301 (centrifugal).** Upstream supply falls and suction pressure drops from 420 to 305 psig. The pressure ratio
rises, and the machine walks up the map until the anti-surge controller holds it on the 10% control line. The
recycle valve then opens to 88%, recirculating gas the station pays to compress. Projected on Apr 14, the margin
reached the control line in 1.9 days, which was right. Later, the primary seal vent rise was caught 13 hours after
it began.

![Rod load and separator dP against their limits](../assets/examples/30-compressor-types/limits.png){ loading=lazy }

**R-101 (reciprocating).** The cylinder 2 discharge valve cap runs hot while the ratio is steady. The valve-cap and
discharge-temperature monitors both name a leaking discharge valve. Later, line pack pushes discharge pressure up
and rod load climbs. The 90% watch level fires 2 days into the rise. On Apr 22 the projection said 6.6 days to
100%; it took about 4, because the rise accelerated.

**S-201 (oil-flooded screw).** Separator dP rises with plugging, and the hint names the separator element. When
the thermal valve sticks, oil temperature leaves its ambient-and-load model at once, and the hint names the oil
cooler or thermal valve. Projected on Apr 22, the separator change-out was 6.9 days away.

![Timeline of injected events and detections](../assets/examples/30-compressor-types/timeline.png){ loading=lazy }

## The code

```python
from anomaly.templates import AssetMonitor

c301 = AssetMonitor("C-301", "centrifugal_compressor", {
    "speed": "C.speed", "flow": "C.flow", "suction_p": "C.suction_p", "discharge_p": "C.discharge_p",
    "suction_t": "C.suction_t", "discharge_t": "C.discharge_t", "recycle": "C.recycle",
    "seal_vent": "C.seal_vent"},
    params={"surge_flow_at_ratio1": 20, "surge_slope": 22}, resample={"freq": "15min"})
c301.fit(history)
report = c301.process(new_data)      # events, findings with signature matches, forecasts
```

## On your data

- Map only the roles you have; the template drops checks it can't run and says which.
- Reciprocating: map one cylinder's valve caps per asset, or average them; comparing cylinders is often the best check.
- Centrifugal: take the surge line from the vendor map at your gas composition, and check it against the anti-surge controller's.
- Fit on a period that covers the normal range of speed and load. A machine that runs outside its training range
  will alarm until it's refitted.

## Scorecard and full output

??? example "Output of `python examples/30_compressor_types.py`"

    ```text
    --8<-- "docs/assets/examples/30-compressor-types/output.txt"
    ```

## Run it

```bash
python examples/30_compressor_types.py
```
