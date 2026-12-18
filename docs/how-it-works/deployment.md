# Deployment

Sigint runs one of two ways: the [console](../getting-started/operate.md) (`sigint`) for people, or headless
(`sigint serve`) as a service. A deployment is headless; engineers open the console on it with
`sigint --connect https://host:8000` (or against the same state store) to onboard, label and tune, and scripts use
[`sigint ops <action>`](../getting-started/cli.md#scripts-and-ci) or its `/ops` JSON API.

## Headless service

```bash
sigint serve --source "pi+https://pi.example.com/piwebapi?auth=kerberos" --every 15min --sink "teams+https://…" --ui
docker compose up --build        # the same in a container, on :8000 with Redis state
```

One process serves the REST API and, with `--source`, runs the scheduler: every 15 minutes to 6 hours it reads every
active asset's tags since its own cursor from PI Web API, ADX or a drop folder, feeds them to its monitors and
forwards events to the sinks ([Scheduled runs](assets.md#scheduled-runs-against-a-historian)). `--ui` adds the
read-only [diagnostics UI](../getting-started/operate.md#headless-the-diagnostics-ui) at `/ui`, and
`/health/scheduler` reports whether the scheduler is running. Leave `--source` off for an API-only instance. For cron
instead of a long-running process, `sigint serve --source … --once` makes one pass, prints a JSON report and exits
non-zero if an asset failed.

From Python, use `sigint.runner.Runner` (`run_once()` from cron, `loop()` as a process), or `Monitor.process` /
`AssetMonitor.process` directly. State goes in Redis or SQLite.

| Variable | Meaning |
|---|---|
| `SIGINT_STATE_URL` | `sqlite:///path.db`, `redis://host:6379/0`, `file:///dir` or `memory://` |
| `SIGINT_API_KEY` | if set, every request needs an `X-API-Key` header |
| `ANTHROPIC_API_KEY` | optional, enables `narrate()` root-cause summaries |
| `SIGINT_SINKS` | comma-separated sink URLs, used when `--sink` is not given |
| `SIGINT_CONNECT` | for the console: the server to drive, as `--connect` |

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
