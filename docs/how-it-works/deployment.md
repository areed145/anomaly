# Deployment

## Library in a scheduled job

Run `sigint assets schedule --source ...` as a long-running process, or `sigint assets run --source ...` from cron
every 15 minutes to 6 hours. Each run reads every asset's tags since its own cursor from PI Web API or ADX and feeds
them to its monitors ([Scheduled runs](assets.md#scheduled-runs-against-a-historian)). From Python, use
`sigint.runner.Runner`, or `Monitor.process` / `AssetMonitor.process` directly. State goes in Redis or SQLite. This is the simplest and most
robust option.

## REST service

```bash
docker compose up --build        # service on :8000 with Redis state
```

| Variable | Meaning |
|---|---|
| `SIGINT_STATE_URL` | `sqlite:///path.db`, `redis://host:6379/0`, `file:///dir` or `memory://` |
| `SIGINT_API_KEY` | if set, every request needs an `X-API-Key` header |
| `ANTHROPIC_API_KEY` | optional, enables `narrate()` root-cause summaries |

Monitors are locked per series id, so concurrent requests for different assets run in parallel. Scale out
horizontally with Redis as the shared store.

## How many instances

One shared instance per site or network: the service and MCP server over one Redis store, holding every asset and
use case. Split only for separate owners or data access, very different cadence, or to limit the blast radius. See
[Assets and onboarding](assets.md#one-instance-or-many).

## MCP server for agents

```bash
sigint mcp                                          # stdio
sigint mcp --transport streamable-http --port 8001  # remote agents
claude mcp add sigint -- sigint mcp
```

## Sizing

* **Hundreds of tags.** Multivariate fits take seconds on one core.
* **Incremental runs.** Work is proportional to new rows plus lookback.
* **Discovery.** `discover()` on 50–130 tags and about 20k rows takes tens of seconds. Run it when onboarding an
  asset, not on every cycle.
