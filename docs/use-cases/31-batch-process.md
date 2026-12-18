# Batch processes

Compare every batch with a golden batch on the same recipe clock, and catch the slow drift that no single batch
shows, on a jacketed batch reactor making two grades.

!!! abstract "At a glance"
    - **Asset:** jacketed, stirred batch reactor; charge, heat, react, cool, discharge; 60 batches over 23 days; 30-second data
    - **Catches:** an off-spec raw material, a controller overshoot, a stuck level transmitter, agitator wear, jacket fouling over 29 batches
    - **Result:** every fault batch found except the first fouled one (1.5% heat-transfer loss); one false batch flag; the grade change was not alarmed
    - **Also:** batch-level PCA, and the link from phase length to end-of-batch quality

## The situation

Continuous monitoring doesn't work on batches. Every batch starts cold, heats, holds and empties, so 180 °F is
normal in one phase and alarming in another. Batches also differ in length. Comparing them needs a common clock and
a reference.

This reactor runs grade A, then grade B from batch 25 (held 5 °F hotter). Batch 18 gets off-spec raw material.
From batch 32 the jacket fouls, losing 1.5% of its heat transfer each batch. Batch 41 has a badly tuned temperature
controller, batch 50 a frozen level transmitter, and batch 55 a worn agitator gearbox.

## What it watches

| Signal | From | Why |
|---|---|---|
| Batch id and phase | batch system (PI batch tags, or derived) | where each batch and phase starts and ends |
| Reactor temperature, pressure, level | transmitters | the recipe trajectory |
| Jacket temperature and valve | TIC output | how hard the jacket works to follow the recipe |
| Agitator power | VFD | viscosity as the reaction proceeds; mechanical wear |
| End-of-batch quality | lab | what the process features predict |

## How it works

```mermaid
flowchart LR
  ID[batch id + phase tags] --> SEG[batches and phases]
  SEG --> AL[align: each phase<br/>stretched to N points]
  AL --> ENV[golden envelope<br/>from reference batches]
  ENV --> SC[score each batch:<br/>worst tag, phase, |z|]
  SEG --> FE[per-batch features:<br/>durations, means, maxima]
  FE --> DR[drift: CUSUM<br/>across batches]
  FE --> MS[batch PCA: T² and SPE]
  FE --> Q[relate to lab quality]
```

## What it found

![Golden batch envelope with two batches](../assets/examples/31-batch-process/envelope.png){ loading=lazy }

**Envelope.** Each grade has its own reference: batches 1 to 15 for grade A, 25 to 30 for grade B. A new grade needs
new reference batches, so the grade change isn't alarmed. Batch 41 leaves the band at the start of the react phase,
where the temperature overshoots 12 °F and the jacket valve swings to make up for it. Batch 50's level reads zero
through charge and heat. Batch 55's agitator power runs high and noisy.

![Heat-up time per batch](../assets/examples/31-batch-process/drift.png){ loading=lazy }

**Drift.** On the recipe clock, a fouled batch has the same shape as a clean one; only its phases take longer.
Phase length is kept as `elapsed_h`, and per-batch features track it. The drift CUSUM flags cool-phase duration
from batch 33 and heat-up duration from batch 34, when heat transfer is down 3 to 4.5%. Single batches don't leave
the envelope until batch 34.

**Batch 18** stands out everywhere. Its reaction takes 5.8 hours instead of 3, it is the only batch out of
viscosity spec (811 cP), and its batch-level T² is eight times the limit. Batch 19, the batch after it, is a
marginal false flag on SPE.

## The code

```python
from sigint_domains.batch import (align, batch_features, batches_from_tag, feature_drift, golden_envelope,
                           score_batches)

b = batches_from_tag(d["B.batch_id"], phase=d["B.phase"])     # one row per batch and phase
al = align(d[tags], b, n_points=50)                            # recipe clock
env = golden_envelope(al, good=reference_batches, k=4)
scores = score_batches(al, env)                                # worst tag and phase per batch
drift = feature_drift(batch_features(d[tags], b), reference_batches)
```

Over REST: `POST /batches/compare` with the batch id tag (and phase tag). The MCP tool is `batch_compare`.

## On your data

- No batch tags? Derive batches from the process (`batches_from_condition(level > 5)`) and phases from set point
  changes or valve states.
- Choose reference batches with good quality and no events. Ten or more makes the batch-level PCA trustworthy.
- Keep phase length in the comparison. Most slow problems (fouling, catalyst ageing, raw material drift) show up
  as time before they show up as shape.
- The same tools fit other cyclic work: mol sieve and dryer regeneration, pigging runs, filter backwashes, and
  well unloading cycles.

## Scorecard and full output

??? example "Output of `python examples/31_batch_process.py`"

    ```text
    --8<-- "docs/assets/examples/31-batch-process/output.txt"
    ```

## Run it

```bash
python examples/31_batch_process.py
```
