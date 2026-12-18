# Command line: the console or headless

There are two ways to run Sigint, and the `sigint` command starts either:

| You want | Run | What you get |
|---|---|---|
| To work with it by hand | `sigint` | The [keyboard console](operate.md): onboard assets, run the scheduler, read and label alerts, chart tags, tune thresholds, map the process, test sinks |
| To leave it running | `sigint serve` | Headless: the REST API, plus the scheduler with `--source`, plus the [diagnostics UI](operate.md#headless-the-diagnostics-ui) with `--ui` |
| To give it to an agent | `sigint mcp` | Headless: the same functions as MCP tools |

There are no other subcommands. Everything that used to be a one-shot command (`alerts`, `health`, `tune`,
`discover`, `view`, `onboard`, `assets`, `sinks test` and the rest) is a tab or a key in the console, and everything a
script needs is in the [REST API](../screens/api.md) or the Python library.

![sigint --help](../assets/cli/help.svg)

## The console

```bash
sigint                                                   # state from SIGINT_STATE_URL, else ./sigint_state.db
sigint --state sqlite:///site.db --source "pi+https://pi.example.com/piwebapi?auth=kerberos"
sigint --file compressor.csv                             # explore a file with nothing registered yet
sigint --sink "teams+https://…" --sink jsonl:/share/sigint/alerts.jsonl
```

| Option | What it does |
|---|---|
| `--state URL` | Where the registry, monitors, event log and run log live: `sqlite:///file.db`, `file:///dir`, `redis://host:6379/0`, `memory://` |
| `--source URL` | PI Web API, ADX or a file or folder: read for charts, and the default for onboarding and the scheduler |
| `--file PATH` | A CSV or Parquet file to chart and explore (default: the file each asset was onboarded from) |
| `--sink URL`, `--sinks FILE` | Where the console's scheduler forwards events, and what the Sinks tab tests (else `SIGINT_SINKS`) |
| `--refresh 30` | Seconds between automatic refreshes |
| `--no-splash` | Skip the banner at launch |

It needs `pip install 'sigint-ops[tui]'` ([Textual](https://textual.textualize.io)). It runs in any terminal and over
SSH, with no server or browser. [The console](operate.md) page walks through every tab and key.

![The console: home](../assets/cli/console-home.svg)

## Headless

![sigint serve](../assets/cli/serve.svg)

`sigint serve` always serves the REST API (with its docs at `/docs` and a liveness check at `/health`). Two options add
the rest of a deployment to the same process:

- **`--source URL`** runs the scheduler: every `--every` (default 15 minutes, aligned to the clock) it reads each
  active asset from PI Web API, ADX or a drop folder since its own cursor, scores it, keeps the events and forwards
  each opened, escalated and closed one to the `--sink`s. `/health/scheduler` reports whether it is running, how many
  runs it has made and the last error.
- **`--ui`** serves the read-only [diagnostics UI](operate.md#headless-the-diagnostics-ui) at `/ui`: the same panels
  as the console, rendered in the browser.

```bash
sigint serve                                                        # just the API
sigint serve --ui                                                   # API and diagnostics UI
sigint serve --source "pi+https://pi.example.com/piwebapi?auth=kerberos" --every 15min \
             --sink "teams+https://…" --ui                          # a whole site, headless
```

| Option | What it does |
|---|---|
| `--host`, `--port` | Where to listen (default `0.0.0.0:8000`) |
| `--state URL` | The state store, as for the console (or `SIGINT_STATE_URL`) |
| `--ui` | Also serve the diagnostics UI at `/ui` |
| `--source URL`, `--every 15min` | Run the scheduler against this historian on this cadence |
| `--sink URL` | Forward events (repeatable; else `SIGINT_SINKS`) |
| `--overlap 1h` | Re-read this much before each cursor, for data that arrives late |
| `--first-lookback 1D`, `--max-lookback 7D`, `--max-window 1D` | How far back a new asset's first read goes, the furthest any read goes, and the largest single request |
| `--stale-after 6h` | Report an asset stale after this long without data |
| `--workers 4` | Assets read in parallel |
| `--include-review` | Also run assets still waiting for review |

`SIGINT_API_KEY`, when set, protects the API (send `X-API-Key`) and the UI (open `/ui?key=…` once). The Docker image
runs `sigint serve`; see [Deployment](../how-it-works/deployment.md).

A typical site runs one `sigint serve --source … --ui` as a service, and engineers open the console against the same
state URL (Redis or a shared SQLite file) to onboard, label and tune. The console can also run its own scheduler
(`p`), which stops when it quits; use that to try a source before you deploy.

## Agents

![sigint mcp](../assets/cli/mcp.svg)

`sigint mcp` speaks MCP over stdio by default, so any MCP client can start it. Use `--transport streamable-http` to
run it as a shared server. See [Agents](../how-it-works/agents.md).

## Examples and benchmarks

![python examples/10_three_stage_compressor.py](../assets/cli/example.svg)

Each script in `examples/` prints the injected faults, what was detected and how late, then a scorecard. The public
benchmark runner is a developer tool, so it is a module rather than a subcommand:

```bash
python -m sigint.benchmarks --datasets tep,skab,nab
python -m sigint.benchmarks --datasets skab,tep,nab --limit 8 --check benchmarks/ci_baseline.json
```

See [Benchmarks](../reference/benchmarks.md).
