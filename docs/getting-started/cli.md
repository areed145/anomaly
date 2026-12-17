# Command line

The `sigint` command covers the common jobs without writing Python: look at a file, score it, keep state between
runs, serve the API and hand the library to an agent. Every screenshot below is a real run on the simulated
three-stage compressor, exported to CSV at 5-minute resolution.

## Commands

![sigint --help](../assets/cli/help.svg)

| Command | What it does |
|---|---|
| `sigint list` | Lists the detectors and whether each handles one tag or many |
| `sigint profile FILE` | Summarises each tag: sampling, gaps, flat-lines, range |
| `sigint detect FILE` | Runs a detector or a pipeline config and writes scores and flags |
| `sigint serve` | Starts the REST service |
| `sigint mcp` | Starts the MCP server for agents |
| `sigint benchmark` | Scores the detectors on public benchmarks (TSB-AD, UCR, Tennessee Eastman, SKAB, NAB); `--check` compares with a baseline |
| `sigint stability` | Lists every module as stable, beta or experimental |

## See what detectors exist

![sigint list](../assets/cli/list.svg)

The second column says how the detector works (statistical, model, distance…). `multi` detectors score all tags
together and catch broken relationships between them; `uni` detectors score each tag on its own. The
[detector reference](../reference/detectors.md) has the full list with parameters.

## Profile a file before scoring it

![sigint profile](../assets/cli/profile.svg)

Profiling finds the problems that would otherwise show up as false alerts: tags sampled at different rates, long gaps,
frozen values and unit outliers. Fix or drop those tags first.

## Score a file

![sigint detect](../assets/cli/detect.svg)

`--train-fraction 0.5` fits on the first half of the file and scores all of it. The output has one score column and
one flag column per detector. For more than one detector, or for cleaning steps, pass a pipeline with
`--config pipeline.yaml`.

## Run on a schedule without reprocessing history

![sigint detect with state](../assets/cli/incremental.svg)

With `--state` and `--series-id`, the first run fits the model and saves it; the next run loads it and scores only the
new rows. This is how a cron job every 30 minutes or 6 hours avoids re-reading months of data. See
[Live runs and state](../how-it-works/live-runs.md).

State stores: `sqlite:///file.db`, `file:///dir`, `redis://host:6379/0`, `memory://`.

## Run an example

![python examples/10_three_stage_compressor.py](../assets/cli/example.svg)

Each example prints the injected faults, what was detected and how late, then a scorecard.

## Serve the API

![sigint serve](../assets/cli/serve.svg)

The service documents itself at `/docs`. See [REST API](../screens/api.md).

## Give an agent the tools

![sigint mcp](../assets/cli/mcp.svg)

`sigint mcp` speaks MCP over stdio by default, so any MCP client can start it. Use
`--transport streamable-http` to run it as a shared server. See [Agents](../how-it-works/agents.md).
