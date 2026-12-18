# Operations

Running Sigint for real: how it's deployed, where its state lives, who may call it and how far it scales. The
details are in [Deployment](../how-it-works/deployment.md); this page is the checklist. For the day-to-day views
(what fired, runner health, tuning, sink checks and the keyboard console), see
[Alerts, health and the console](../getting-started/operate.md).

## Deployment

Sigint runs in one of three ways, all from the same code:

| How | Start it with | Best for |
|---|---|---|
| Scheduled job | `sigint assets schedule --source ...`, or `sigint assets run` from cron | Monitoring a historian on a cadence. The simplest and most robust option |
| REST service | `docker compose up --build` (`:8000`, Redis state) or `sigint serve` | Apps that call Sigint |
| MCP server | `sigint mcp`, or `--transport streamable-http` for remote agents | Agents |

See [Deployment](../how-it-works/deployment.md) for each one.

## State

Monitors keep their state between runs, so a run reads only new rows plus a short lookback. Point
`SIGINT_STATE_URL` at the store:

| Store | URL |
|---|---|
| SQLite | `sqlite:///path.db` |
| Redis (shared by several processes) | `redis://host:6379/0` |
| Files | `file:///dir` |
| Memory (tests) | `memory://` |

Back up the state store like any database. Losing it costs a refit from history, not data: Sigint writes back only
its own outputs, never measurements. See [What is saved](../how-it-works/live-runs.md#what-is-saved).

## Access and keys

- `SIGINT_API_KEY`: when set, every REST request needs an `X-API-Key` header.
- `ANTHROPIC_API_KEY`: optional; enables `narrate()` root-cause summaries.
- Historian credentials (PI Web API, ADX) are set per source; see [Data sources](../how-it-works/data-sources.md).

## How many instances

One shared instance per site or network, holding every asset and use case over one Redis store. Split only for
separate owners or data access, very different cadence, or to limit the blast radius. See
[One instance or many?](../how-it-works/assets.md#one-instance-or-many).

## Performance

- Monitors are locked per series id, so requests for different assets run in parallel. Scale out horizontally with
  Redis as the shared store.
- Incremental runs cost new rows plus lookback, not history.
- `discover()` is the expensive step: about 11 seconds for 200 tags and 28 seconds for 1,000 tags at 10,800 rows
  each on a 4-core machine. Run it when onboarding an asset, not every cycle.
- `Fleet` with four workers fits 2,000 monitors in about 15 seconds and processes a new batch for them in about 5.

The numbers come from
[`benchmarks/SCALE.md`](https://github.com/areed145/sigint/blob/HEAD/benchmarks/SCALE.md); detection quality is in
[Benchmarks](../reference/benchmarks.md).
