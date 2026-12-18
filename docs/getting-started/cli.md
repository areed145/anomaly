# Command line

The `sigint` command covers the common jobs without writing Python: look at a file, score it, keep state between
runs, serve the API and hand the library to an agent. Every screenshot below is a real run on the simulated
three-stage compressor, exported to CSV at 5-minute resolution.

## Commands

Run `sigint` with no arguments for the banner and the command list. `sigint --version` prints the version and
`sigint about` shows the banner alone.

![sigint](../assets/cli/help.svg)

Output is coloured with [rich](https://github.com/Textualize/rich) and the title is drawn with
[pyfiglet](https://github.com/pwaller/pyfiglet). Colour turns off by itself when output goes to a file or a pipe, or
when `NO_COLOR` is set. For scripts, `list`, `stability` and `profile` take `--json`. `sigint mcp` prints nothing
extra, because stdout is the MCP protocol channel.

| Command | What it does |
|---|---|
| `sigint list` | Lists the detectors and whether each handles one tag or many |
| `sigint profile FILE` | Summarises each tag: sampling, gaps, flat-lines, range |
| `sigint detect FILE` | Runs a detector or a pipeline config and writes scores and flags |
| `sigint view FILE` | Charts tags in the terminal with what a detector flagged: trends, scores, overview, heatmaps, histograms |
| `sigint onboard FILE` | Finds the assets in a file, checks the mapping, picks and fits monitors, registers them |
| `sigint onboard --source URL --root '\\AF\DB'` | The same from a historian, with the hierarchy read from AF (PI Web API) or the AF table (ADX) |
| `sigint assets list / show / run` | The asset registry: what is monitored and how; feeds new data to every active asset |
| `sigint assets schedule --source URL` | Runs every active asset against PI Web API, ADX or a drop folder on a fixed cadence; `sigint assets runs` shows the log |
| `sigint alerts` | What the scheduled monitors found: an asset × time strip and the events; `show ID` charts and explains one, `label ID` marks it real or a false alarm |
| `sigint health` | Runner health: scheduler on time or overdue, last pull, lag and errors per asset |
| `sigint tune` | Replays thresholds or detectors on history: alerts per day, time in alarm, labelled hits; `--apply` saves one |
| `sigint discover FILE` | Draws the process map: units, lead/lag, control loops, key variables |
| `sigint sinks test` | Sends a test alert through each sink and reports delivery |
| `sigint tui` | Keyboard console with the alerts, health, assets and runs views |
| `sigint serve` | Starts the REST service |
| `sigint mcp` | Starts the MCP server for agents |
| `sigint benchmark` | Scores the detectors on public benchmarks (TSB-AD, UCR, Tennessee Eastman, SKAB, NAB); `--check` compares with a baseline |
| `sigint stability` | Lists every module as stable, beta or experimental |
| `sigint about` | Shows the banner and version |

The day-to-day views (alerts, explain, health, tuning, discovery, sinks and the keyboard console) have their own
page: [Alerts, health and the console](operate.md).

## See what detectors exist

![sigint list](../assets/cli/list.svg)

The `kind` column says how the detector works (statistical, model, distance…). A dot under `fit` means the
detector learns from known-good history first. In the `tags` column, `multi` detectors score all tags
together and catch broken relationships between them; `uni` detectors score each tag on its own. The
[detector reference](../reference/detectors.md) has the full list with parameters.

## Profile a file before scoring it

![sigint profile](../assets/cli/profile.svg)

Profiling finds the problems that would otherwise show up as false alerts: tags sampled at different rates, long gaps,
frozen values and unit outliers. Fix or drop those tags first. Amber cells flag irregular sampling, gaps, and tags
that are more than 20% missing or flat. The strongest correlations and a suggested detector follow the table.
`--json` prints the full profile.

## Look at the data in the terminal

`sigint view` charts tags right in the terminal, with no plotting library and over SSH. It runs a detector over the
same range (`robust_z` unless you pass `--detector` or `--config`) and draws what it found on top: flagged points in
red, event windows shaded with a red strip under the plot, and, with `--scores`, the anomaly score under each chart
with its threshold as a dotted amber line.

![sigint view](../assets/cli/view.svg)

Lines are drawn in braille dots, eight per character, so a 100-column chart has 200 points across. Long histories are
reduced to the chart's width with a min/max envelope, so a one-sample spike in months of 1-minute data still shows.
Gaps in the data show as gaps. When a score has a few huge peaks, the score panel clips them so the threshold stays
readable and says `(peaks clipped)`.

Pick tags with `-t`: names, comma lists or globs (`-t 'exh_t_*'`), repeatable. With no `-t`, or more tags than
`--max-charts` (default 8), you get the overview instead: one row per tag with a sparkline over the shared range,
flagged buckets in red, and the flagged share and event count of each tag.

![sigint view --overview](../assets/cli/view-overview.svg)

`--overlay` puts the tags on one chart, and `--normalize` z-scores each one so tags in different units share an axis.
Use it to see which tags moved together.

![sigint view --overlay](../assets/cli/view-overlay.svg)

`--heatmap` shows the shape of a normal day. Each row is a day and each column a slice of the day, with two days per
text row (upper and lower half of the block). Cells that hold a flagged point use the red scale, so a repeating daily
pattern and the days it broke stand out together.

![sigint view --heatmap](../assets/cli/view-heatmap.svg)

`--hist` shows the value distribution, with the flagged part of each bin in red at the end of its bar and the median
marked with ▸.

![sigint view --hist](../assets/cli/view-hist.svg)

| Option | What it does |
|---|---|
| `-t, --tags` | Tag names or globs, comma lists allowed, repeatable |
| `--start`, `--end`, `--last 6h` | Time range: between two timestamps, or the final stretch of the data |
| `--resample 5min` | Average to an interval first |
| `--detector`, `--config`, `--train-fraction` | What marks the anomalies, as for `sigint detect`; `--no-detect` just plots |
| `--overview`, `--overlay`, `--heatmap`, `--hist` | Layout; the default is one chart per tag |
| `--scores` | Anomaly score under each chart, with the threshold |
| `--height`, `--width` | Chart size in lines and characters (default: 10 lines, terminal width) |
| `--max-events` | Rows in the events table, strongest first (default 15); `--no-events` leaves it out |
| `--source URL -t TAGS --since 2D` | Read from PI Web API, ADX or a drop folder instead of a file |
| `--asset ID` | The tags of a registered asset |
| `--follow 60` | Re-read and redraw every 60 seconds until Ctrl-C, a live tail |
| `--save view.svg` | Write the view to `.svg`, `.html` or `.txt` for a report or a ticket |

`view` only reads data and draws Sigint's own findings over it; it writes nothing back. From Python, the same
renderer is `sigint.view.render(df, result)`, and the chart pieces (`line_chart`, `sparkline`, `heatmap`,
`histogram`) are in `sigint.termplot`.

## Score a file

![sigint detect](../assets/cli/detect.svg)

`--train-fraction 0.3` fits on the first 30% of the file and scores all of it. The output has one score column and
one flag column per detector. For more than one detector, or for cleaning steps, pass a pipeline with
`--config pipeline.yaml`.

## Run on a schedule without reprocessing history

![sigint detect with state](../assets/cli/incremental.svg)

With `--state` and `--series-id`, the first run fits the model and saves it; the next run loads it and scores only the
new rows. This is how a cron job every 30 minutes or 6 hours avoids re-reading months of data. See
[Live runs and state](../how-it-works/live-runs.md).

State stores: `sqlite:///file.db`, `file:///dir`, `redis://host:6379/0`, `memory://`.

## Onboard a whole site

![sigint onboard](../assets/cli/onboard.svg)

`sigint onboard` takes a history extract (and an AF hierarchy if there is one), finds the assets, and fits a set of
monitors for each: an asset template where the tags fit one, otherwise the monitors discovery suggests. `sigint assets
run` then feeds each new extract to all of them. Run `onboard` again on a newer extract to pick up new assets. See
[Assets and onboarding](../how-it-works/assets.md).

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
