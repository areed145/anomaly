# Command line: the console or headless

There are two ways to run Sigint, and the `sigint` command starts either:

| You want | Run | What you get |
|---|---|---|
| To work with it by hand | `sigint` | The [keyboard console](operate.md): onboard assets, run the scheduler, read and label alerts, chart tags, tune thresholds, map the process, test sinks |
| To leave it running | `sigint serve` | Headless: the REST API, plus the scheduler with `--source`, plus the [diagnostics UI](operate.md#headless-the-diagnostics-ui) with `--ui` |
| To work on a server from your laptop | `sigint --connect https://host:8000` | The same console, driving a running `sigint serve` |
| To script it, or run it from cron or CI | `sigint ops <action>`, `sigint serve --source … --once`, or the `/ops` API | Any console action as one command that prints JSON; one scheduled pass with a JSON report; the same actions over HTTP |
| To give it to an agent | `sigint mcp` | Headless: the same functions as MCP tools |

People work in the console: every action is a tab or a key there. For scripts, `sigint ops` runs the same actions
one at a time and prints JSON, and `/ops` serves them over HTTP. See [Scripts and CI](#scripts-and-ci).

One operations layer (`sigint.ops`) reads the state, acts on it and draws every panel. The console calls it directly,
or over HTTP with `--connect`. `sigint ops` and `/ops` expose it as JSON, and the diagnostics UI draws its pages with
it. So all of them always agree, and a new capability is added once.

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
| `--connect URL`, `--api-key KEY` | Drive a running `sigint serve` instead of a local state store (else `SIGINT_CONNECT`, `SIGINT_API_KEY`); see [Remote](#remote-the-console-on-a-server) |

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
| `--once` | Make one pass, print the run report as JSON and exit: 0, or 2 if an asset failed. Needs `--source` |

`SIGINT_API_KEY`, when set, protects the API (send `X-API-Key`) and the UI (open `/ui?key=…` once). The Docker image
runs `sigint serve`; see [Deployment](../how-it-works/deployment.md).

A typical site runs one `sigint serve --source … --ui` as a service, and engineers open the console on it with
`sigint --connect` (or against the same state URL, Redis or a shared SQLite file) to onboard, label and tune. The
console can also run its own scheduler (`p`), which stops when it quits; use that to try a source before you deploy.

## Scripts and CI

`sigint ops <action>` runs one console action and prints JSON. It needs no server: it works on a local state store
(`--state`), or on a running `sigint serve` with `--connect URL`. It is a thin wrapper over the same calls the console
makes, not a second interface.

```bash
sigint ops events --open --severity high | jq '.[] | {id, asset, monitor, peak_score}'
sigint ops label 3f9c2a1 false --note "compressor wash"
sigint ops status ESP-04 active
sigint ops tune ESP-04 | jq '{monitor, current, recommended, why}'
sigint ops threshold ESP-04 process_pca 3.2
sigint ops health --check || page-the-on-call          # exit 1 if an asset is stale, failing reads or erroring
sigint ops --sink "teams+https://…" sinks test          # exit 1 if a test alert wasn't delivered
sigint ops onboard "pi+https://pi.example.com/piwebapi?auth=kerberos" --hierarchy '\\AFSRV\Permian' --dry-run
sigint --connect https://sigint.example.com:8000 ops assets
sigint ops view health --width 120                      # any console panel, as text
```

| Action | What it does |
|---|---|
| `info` | State, version and scheduler |
| `assets [ID]`, `status ID active\|paused\|review`, `remove ID --yes` | List or show assets, approve, pause or send back to review, remove |
| `events [--open] [--severity] [--asset] [--label] [--since] [--limit]`, `event ID`, `explain ID` | Events, one event, and why it fired |
| `label ID true\|false\|known\|clear [--note]` | Tell Sigint what was real |
| `health [--check]`, `runs [-n]` | Runner health and the run log |
| `sinks [test]` | List the sinks, or send a test alert through each |
| `tune TARGET [-i N]`, `threshold ID MONITOR VALUE` | Back-test a monitor (or a detector on `file:PATH`), save a threshold |
| `onboard SOURCE [--hierarchy] [--since] [--only] [--dry-run]` | Find, plan and fit assets |
| `view NAME [-p KEY=VALUE]` | A console panel as text: `home`, `health`, `runs`, `asset`, `event`, `sinks`, `detectors`, `explore` |

Options such as `--state`, `--connect`, `--sink` and `--file` go before the action. The exit code says what happened:
0 done, 1 the check failed (`health --check`, `sinks test`), 2 bad usage, 3 not found, 4 nothing to act on (no data,
no fitted monitor), 5 bad value, 6 can't reach the server. Errors print `{"error": "…"}` on stderr.

For cron or a CI job, `--once` makes one scheduled pass over every active asset and exits with a JSON report:

```bash
sigint serve --state sqlite:///site.db --source /data/drop --once > run.json || echo "an asset failed"
```

```json
{"started": "2026-12-18T06:00:00+00:00", "seconds": 4.1, "source": "/data/drop", "assets": 6, "ran": 6,
 "events": 1, "failed": [], "stale": [], "rows": [{"asset": "ESP-01", "rows": 96, "events": 0, ...}, ...]}
```

The same actions are endpoints under `/ops` on a running `sigint serve`, for anything that speaks HTTP rather than a
shell:

```bash
H="X-API-Key: $SIGINT_API_KEY"; S=http://sigint:8000/ops
curl -s -H "$H" "$S/events?open=true&severity=high" | jq '.[] | {id, asset, monitor, peak_score}'
curl -s -H "$H" "$S/health" | jq '.assets[] | select(.state != "ok")'
curl -s -H "$H" -X POST "$S/events/3f9c2a1/label" -H 'Content-Type: application/json' \
     -d '{"label": "false", "note": "compressor wash"}'
curl -s -H "$H" -X POST "$S/assets/ESP-04/status" -H 'Content-Type: application/json' -d '{"status": "active"}'
curl -s -H "$H" "$S/explore/tune?target=asset:ESP-04&i=0" | jq '{monitor, current, recommended, why}'
curl -s -H "$H" -X POST "$S/sinks/test" | jq '.[] | {sink, delivered}'
curl -s -H "$H" -X POST "$S/onboard" -H 'Content-Type: application/json' \
     -d '{"source": "pi+https://pi.example.com/piwebapi?auth=kerberos", "hierarchy": "\\\\AFSRV\\Permian"}'
#   -> {"job": "8d1e…"}; poll GET $S/jobs/8d1e… until "state" is "done"
curl -s -H "$H" "$S/view/health?width=120"     # any console panel, as ANSI text
```

[REST endpoints](../reference/rest.md#operations-ops) lists every route, and `/docs` on the server documents them.

## Remote: the console on a server

```bash
sigint --connect https://sigint.example.com:8000          # with SIGINT_API_KEY set if the server needs one
```

`--connect` opens the same console, with the same tabs and keys, on a running `sigint serve`. The server reads the
state and the historian, runs the detections, back-tests and discovery, and draws each panel at your terminal's
width; the console needs only to reach the server over HTTP. Labels, approvals, thresholds, sink tests and
onboarding go to the server, so the source and AF paths you give when onboarding are the server's. The status line
shows the server's scheduler; `p` does nothing, because the server schedules.

![The console connected to a server](../assets/cli/console-connect.svg)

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
