# Deployment

## Library in a scheduled job

Run a job every 30 minutes or every 6 hours. Each run pulls the new window, then calls
`Monitor.process` / `AssetMonitor.process` per asset. State goes in Redis or SQLite. This is the simplest and most
robust option.

## REST service

```bash
docker compose up --build        # service on :8000 with Redis state
```

| Variable | Meaning |
|---|---|
| `ANOMALY_STATE_URL` | `sqlite:///path.db`, `redis://host:6379/0`, `file:///dir` or `memory://` |
| `ANOMALY_API_KEY` | if set, every request needs an `X-API-Key` header |
| `ANTHROPIC_API_KEY` | optional, enables `narrate()` root-cause summaries |

Monitors are locked per series id, so concurrent requests for different assets run in parallel. Scale out
horizontally with Redis as the shared store.

## MCP server for agents

```bash
anomaly mcp                                          # stdio
anomaly mcp --transport streamable-http --port 8001  # remote agents
claude mcp add anomaly -- anomaly mcp
```

## Sizing

* **Hundreds of tags.** Multivariate fits take seconds on one core.
* **Incremental runs.** Work is proportional to new rows plus lookback.
* **Discovery.** `discover()` on 50–130 tags and about 20k rows takes tens of seconds. Run it when onboarding an
  asset, not on every cycle.
