# The boundary

!!! abstract "Guiding principle"
    **Sigint owns behavior over time (what's normal, what changed, why, and what comes next), and nothing
    about what things are or what anyone does about it.**

Sigint reads measurements and context, and writes findings. Everything it builds should respect that line.

## Where Sigint sits

```mermaid
flowchart LR
  H[(Historian<br/>PI, ADX)] -- measurements --> S
  L[(Identity and relationships<br/>asset model, AF, Lattice)] -- context --> S
  S[Sigint<br/>behavior over time] -- findings --> A[Action<br/>people, work orders,<br/>control, reporting]
  S -. evidence and suggested fixes .-> L
```

| Neighbor | Owns | Sigint's relationship |
|---|---|---|
| **Historian** | What was measured, when | Reads it. Never edits or backfills it. |
| **Identity and relationships** | What things exist, which records are the same thing, how they connect | Reads it as context. May suggest corrections, never decides them. |
| **Sigint** | What is normal, when it stopped being normal, why, what happens next | Owns it: models, thresholds, monitor state, scores, events, alerts, diagnoses, forecasts. |
| **Action** | Who responds, work orders, setpoints, official reports | Hands findings to it. Never acts on the plant or decides who is accountable. |

## Deciding where something goes

Ask these in order. The first "yes" decides.

1. **Is it a recorded fact about the world** (a measurement, a lab result, a setpoint)? It belongs to the historian.
   Sigint reads it.
2. **Is it about what a thing is or how things connect** (asset identity, tag-to-asset mapping, hierarchy,
   which tags feed which unit)? It belongs to the identity layer. Sigint may *infer evidence* for it from behavior
   and hand that over as a suggestion.
3. **Is it a judgment about behavior over time** (a baseline, a score, an event, a cause, a forecast, a health
   index, an estimate derived from history)? **It belongs in Sigint.**
4. **Is it a decision or an action** (who gets paged, a ticket, a control move, an official volume)? It belongs
   downstream. Sigint supplies the evidence.

A shorter test: *if the answer would be the same with no history, it isn't Sigint's.*

## Applied to what exists today

| Piece | Verdict |
|---|---|
| Detectors, pipelines, thresholds, monitors, state | Core Sigint. |
| `discover()`: loops, lead/lag, clusters, key variables | Sigint, as evidence. Relationships inferred from behavior are suggestions to the identity layer, not records. |
| `qc_mapping` / `apply_fixes` | Sigint finds the behavioral evidence that a mapping is wrong. Fixes apply to a working copy; the source mapping is corrected by its owner. |
| Asset registry | Holds *which monitors watch an asset and how*, keyed by the asset's id. It is not the master list of assets. When an identity service exists, the ids come from it. |
| Templates | Behavioral expectations for a kind of equipment (derived signals, proxies, fault signatures). Which asset is which kind comes from the identity layer. |
| Alerts and sinks | Sigint opens, escalates and closes alerts as a state of the signal. Routing to people, acknowledgement and work orders belong downstream. |
| Event log and labels | Sigint keeps its own events and people's verdicts on them (real, false alarm, expected) as feedback for its thresholds. There is no acknowledge, assign or close-ticket state. |
| The console and the diagnostics UI | Views of Sigint's own state. Saving a tuned threshold changes a monitor's threshold, which is Sigint's output; nothing writes to the plant. The diagnostics UI writes nothing. |
| PI / ADX write-back | Writes Sigint's own outputs (scores, flags, estimates) to their own tags or tables. Never writes over measurements or setpoints. |
| Virtual well tests, deferment, soft sensors, emissions estimates | Sigint, as derived estimates with their evidence. The official figure of record is someone else's. |
