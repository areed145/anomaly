# Use cases

Each page walks through one monitoring problem on a simulated asset with known faults. The pages follow the same
shape so they are easy to compare:

1. **The situation**: the asset, the data and what goes wrong.
2. **What it watches**: the tags and the derived signals.
3. **How it works**: a flow chart of the checks, in plain terms.
4. **What it found**: charts of the signals and the detections.
5. **Scorecard**: injected events vs detections, with detection delay.
6. **On your data**: what to configure, and what to expect.

## Pick by problem

| I want to… | Start here |
|---|---|
| Catch compressor valve leaks, misfires and bearing wear early | [Three-stage compressor](10-three-stage-compressor.md) |
| Stop alarming on a declining well | [Well decline](11-well-decline.md) |
| Separate one upset from dozens of well alarms | [Gas-lift field](12-gas-lift-field.md) |
| Watch pump wear and cavitation through speed changes | [Pump train](13-pump-train.md) |
| Monitor a pad of ESPs from AF | [ESP wells](14-esp-wells.md) |
| Go from an empty console to live monitoring over PI Web API and AF | [Live from PI, set up in the console](32-live-pi-console.md) |
| Check allocation and estimate rates without a test | [Allocation](15-allocation.md) |
| Find a sticky valve without alarming on planned moves | [Column and control loops](16-column-unit.md) |
| See which facility, or which shared constraint, is costing gas | [Multi-facility](17-multi-facility.md) |
| Tell a pipeline leak from a meter drift | [Pipeline line pack](18-pipeline-linepack.md) · [Leak detection](22-leak-detection.md) |
| Fix AF mappings before trusting monitors | [Metadata QC](19-metadata-qc.md) |
| Know when to wash, change a filter or overhaul | [Equipment health](20-equipment-health.md) |
| Catch hydrates, slugging and liquid loading | [Flow assurance](21-flow-assurance.md) |
| Find what started an alarm flood | [Alarm floods](23-alarm-floods.md) |
| Get a continuous estimate of a lab-only quality | [Soft sensors](24-soft-sensor.md) |
| Put a number on wasted energy | [Energy](25-energy.md) |
| Track non-routine flaring and methane | [Emissions](26-emissions.md) |
| Account for deferred production automatically | [Deferment](27-deferment.md) |
| Rank equipment, wells and facilities by health, with reasons | [Health scores](28-health-scores.md) |
| Find air leaks, lost compressor capacity and dryer failures; know when the spare is gone | [Instrument air](29-instrument-air.md) |
| Use checks made for reciprocating, screw or centrifugal compressors | [Compressors by type](30-compressor-types.md) |
| Compare batches with a golden batch and catch slow batch-to-batch drift | [Batch processes](31-batch-process.md) |

## Where the data comes from

Each example simulates its asset, then by default hands the frame straight to the monitors. Add `--source pi` or
`--source adx` (or set `SIGINT_DEMO_SOURCE`) and the same data is first loaded into a simulated PI Web API (an AF
database and a PI data archive) or a simulated ADX (time-series and AF tables), then read back through Sigint's own
connectors, as it would be on site:

```bash
python examples/10_three_stage_compressor.py --source pi
python examples/14_esp_wells.py --source adx
```

The first line of output says where the data came from and how long the read took. The scorecards don't change:
every example gives the same results from the frame, from PI and from ADX. Only the batch reactor's text batch id is
kept from the frame, as a historian would store it as a digital state. [Live from PI, set up in the
console](32-live-pi-console.md) runs both simulators as servers for the console and the scheduler.

## Reading the scorecards

- **Recall** counts injected faults and data problems that at least one detection overlapped.
- **Delay** is from the start of the injected event to the first overlapping detection. A negative delay means the
  detection started inside the tolerance window before the event.
- **False events** are detections that overlap nothing injected. Some are real behaviour the simulator didn't label;
  each page says which.
- **Planned changes alarmed** should be "none": set-point moves, workovers and shutdowns are expected.

!!! warning "Simulations, not field results"
    The scenarios were written alongside the code. They show that the methods work and how to wire them, not how
    they will perform on your data.
