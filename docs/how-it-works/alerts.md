# Alerts and hand-off

Detectors score every sample. People and systems want **alerts**: one notification when something starts, an update
if it gets worse, and one when it clears. The AlertManager does that per source, with a quiet period so a flickering
condition doesn't spam.

```mermaid
stateDiagram-v2
  [*] --> Quiet
  Quiet --> Open: score above threshold
  Open --> Escalated: severity rises (low → medium → high)
  Escalated --> Escalated: worse again
  Open --> Closing: below threshold
  Escalated --> Closing: below threshold
  Closing --> Open: flags again within the quiet period
  Closing --> Quiet: quiet for clear_after (default 15 min)
```

Severity comes from the peak score relative to the threshold: under 2× is low, 2–4× medium, 4× or more high.

## What an alert carries

| Field | Meaning |
|---|---|
| `source` | Series or asset id, for example `PAD-3/ESP-07` |
| `kind` | `anomaly`, `forecast`, `drift`, `data_quality` or `limit` |
| `transition` | `open`, `escalate` or `close` |
| `severity` | `low`, `medium`, `high` |
| `start`, `end` | When it started and, on close, when it ended |
| `peak_score`, `threshold` | How far past normal it went |
| `message` | One line for a person |
| `details` | Top contributing tags, matched signature, forecast time to limit |

## Where alerts go

| Sink | Use it for |
|---|---|
| `LogSink`, `JSONLSink` | Logs and files any platform can ingest |
| `WebhookSink` | Generic JSON, Microsoft Teams or Slack |
| `KafkaSink`, `MQTTSink` | Message buses |
| `PIWriteSink` | Scores and alert state written back to PI tags, so PI Vision shows them |
| `CallbackSink` | Any Python function, for example to start an agent |

Outside Python, sinks are URLs (`teams+https://…`, `jsonl:alerts.jsonl`, `mqtt://host/topic`…): pass them to
`sigint serve --sink` (or the console's `--sink`) to forward every event the scheduled monitors open, escalate or
close, and check them with `T` on the console's Sinks tab. See
[The console](../getting-started/operate.md#sinks-check-that-alerts-arrive).

## The event log and labels

Scheduled runs keep every event in an event log beside the registry. The console's Alerts tab lists it and explains
the highlighted event, and `t` / `f` / `k` record whether it was real, a false alarm or expected. The label also goes
to the monitor, where threshold tuning uses it. Sigint keeps no acknowledgement, assignee or ticket state: those
belong to the system the sinks hand alerts to.

!!! tip "Write results next to the data"
    With ADX or Fabric, write scores and events back to an Eventhouse table. Dashboards, Activator rules and agents
    can then query them beside the raw tags.
