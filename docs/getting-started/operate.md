# The console

`sigint` opens the keyboard console, Sigint's only interactive interface. It answers the day-to-day questions in one
screen: what fired and why, is the runner keeping up, would a different threshold be quieter, how does the process
hang together, and do the alerts reach anyone. It also takes an empty state all the way to live monitoring.

It runs in the terminal and over SSH, with no server or browser, or from your laptop against a running server with
`sigint --connect URL` ([Remote](cli.md#remote-the-console-on-a-server)). Install it with
`pip install 'sigint-ops[tui]'` (built on [Textual](https://textual.textualize.io)). The other way to run Sigint is
[headless](cli.md#headless), with an optional [diagnostics UI](#headless-the-diagnostics-ui) in the browser.

| Where | Question it answers |
|---|---|
| [`1` Home](#home) | How is the site doing, and what needs attention? |
| [`2` Alerts](#alerts-what-fired-and-why) | What fired, where and when? What did the tags do, and which moved first? |
| [`t` `f` `k` on an alert](#tell-sigint-what-was-real) | This one was real, a false alarm, or expected: remember that |
| [`3` Health](#health-is-the-runner-keeping-up) | Is the scheduler on time? Which assets are stale, lagging or failing? |
| [`4` Assets](#assets) | What is monitored, how, and is each asset approved? |
| [`5` Runs](#runs) | What did each scheduled run read, find and fail on? |
| [`6` Sinks](#sinks-check-that-alerts-arrive) | Does a test alert reach Teams, Slack, the file share or the bus? |
| [`7` Detectors](#detectors) | What detectors are there, and how stable is each module? |
| [`x` Explore](#explore-charts-profile-discovery-and-tuning) | What do the tags look like? How does the process hang together? Which threshold? |
| [`n` and `p`](#starting-from-nothing) | Onboard assets, then start the scheduler |

The screenshots are real runs on the simulated ESP pad, scheduled every 6 hours for three weeks. One well's feed
went quiet the day before and one well's reads failed in the last run, so the health view has something to show.

## Home

It opens on the `sigint` banner for a moment (any key skips it; `--no-splash` turns it off), then on **Home**: the
site at a glance (assets, runner, health, events, what needs attention) and the latest events.

![The console: home](../assets/cli/console-home.svg)

## Where events come from

Every scheduled run, from the console's scheduler or from `sigint serve --source`, keeps each monitor's events in an
**event log** beside the registry, at the same state URL. An event still flagged at the end of a run stays **open**,
and the next run extends it, so a fault that spans two runs is one event. Each record has the asset, the monitor,
start and end, peak score, threshold, severity and the asset's tags.

The event log holds Sigint's findings only. Who was paged, who acknowledged and what ticket was raised belong to
the systems downstream (see [The boundary](../how-it-works/boundary.md)). Sinks hand each opened, escalated and closed
event to them.

## Alerts: what fired and why

![The console: alerts](../assets/cli/console-alerts.svg)

The **Alerts** tab lists events on top, newest first, with their short id, severity, how long each lasted, and its
peak against the threshold. `o` shows only open events and `s` cycles the minimum severity (any, medium, high).

Moving the cursor charts and explains the highlighted event below. The console reads the asset's data around the
event (from the file it was onboarded from, `--file` or `--source`) and re-scores it with the monitor's saved model,
in the background, so the list stays responsive. It doesn't change the model. `e` or `enter` jumps into the
explanation.

- **The charts** show the tags that moved most, with the event window shaded, and the monitor's score below with its
  threshold.
- **What moved** lists each input's peak and mean deviation from its own pre-event baseline, in robust standard
  deviations (σ), largest first. `first past 3σ` says when the tag first went past 3σ, relative to the start of the
  event. A tag that moved before the event started (in red) is often the cause; later movers are often effects.
- **Score breakdown** is the detector's own split of the score across its inputs, for detectors that report one
  (PCA, Mahalanobis, proxy models).
- **Matching fault signatures** come from the asset template, with the field checks that would confirm each.
- **Similar past events** compares this event's deviation pattern with earlier events on the same asset (and the
  same monitor elsewhere), so a repeat of something already diagnosed stands out. Their labels show how those ended.

### Tell Sigint what was real

`t` marks the highlighted event real, `f` a false alarm, `k` expected (a planned workover, a known wash), and `u`
clears the label. A label is feedback on Sigint's judgment, not an acknowledgement. It goes on the event and on the
monitor that raised it, where [Explore's Tune tab](#tune) and `Monitor.tune_threshold()` use it to keep real events
above the threshold and false alarms below it.

## Health: is the runner keeping up

![The console: health](../assets/cli/console-health.svg)

**Health** reads the run log, the registry and the event log, and refreshes every 30 seconds (`--refresh`):

- **The scheduler line** says whether runs are on time against their cadence. When it is late, the line says how many
  runs it has missed. Below it are the time each recent run took and the events each one found.
- **Each asset** gets a state: `ok`, `stale` (no data for 6 h), `read failing` (the last read raised, with the
  error), `monitor errors`, `waiting for data` or `paused`. The lag bar is the time since the source last returned
  data, and turns red past the stale limit. `rows` is what the last run read. `open` and `24h` count events.

Problem assets sort to the top. It shows the same whether the scheduler runs in this console or in a headless
`sigint serve` writing to the same state.

## Assets

![The console: assets](../assets/cli/console-assets.svg)

**Assets** lists the registry: status, template, tags, fitted monitors, the last run and its events. The highlighted
asset's detail below has a sparkline per tag over its recent data, its monitors with their detectors and thresholds,
the methods that apply to it, and its discovery and mapping-QC notes.

| Key | Does |
|---|---|
| `a` | Approve the asset: it becomes active and the scheduler runs it |
| `z` | Pause it: the scheduler skips it |
| `delete` | Remove it and its monitors' state, after a `y` to confirm (its events stay in the log) |
| `x` | [Explore](#explore-charts-profile-discovery-and-tuning) it |

## Runs

![The console: runs](../assets/cli/console-runs.svg)

**Runs** is the run log: when each scheduled run started, how long it took, how many assets it ran, the rows it read,
the events it found, and which assets were stale or failed.

## Sinks: check that alerts arrive

![The console: sinks](../assets/cli/console-sinks.svg)

**Sinks** lists where events are forwarded, from `--sink` (repeatable), `--sinks FILE` or `SIGINT_SINKS`. `T` sends
one test alert (`kind: test`, `severity: low`, so receivers can filter it) through each sink and reports delivery, the
time it took and the error. Webhook paths carry their secret, so they are cut from the screen.

| URL | Sink |
|---|---|
| `log` | The `sigint.alerts` logger |
| `jsonl:alerts.jsonl` | One JSON line per alert, appended to a file |
| `https://…` | Webhook, the alert as JSON |
| `teams+https://…`, `slack+https://…` | Webhook in Microsoft Teams or Slack format |
| `mqtt://host:1883/topic`, `kafka://host:9092/topic` | Message buses (`pip install 'sigint-ops[streams]'`) |

`--sinks sinks.yaml` reads a list (`sinks: [{name: ops-teams, url: "teams+https://…"}]`). The same URLs go to
`sigint serve --sink` for a headless deployment.

## Detectors

![The console: detectors](../assets/cli/console-detectors.svg)

**Detectors** lists every detector: how it works, whether it scores one tag (`uni`) or all of them together (`multi`)
and so catches broken relationships, and whether it learns from known-good history first. Below it, every module is
marked stable, beta or experimental (see [Module stability](../reference/stability.md)). The
[detector reference](../reference/detectors.md) has the parameters.

## Explore: charts, profile, discovery and tuning

`x` opens **Explore** for the highlighted asset (on the Assets or Alerts tab) or, with nothing highlighted, for the
`--file` the console was started with. It reads the data once and has four tabs; `esc` goes back.

### Chart

![Explore: chart](../assets/cli/explore-chart.svg)

Every tag is charted in braille dots, eight per character, with what a detector flagged drawn on top: flagged points
in red, event windows shaded with a red strip under the plot. Long histories are reduced to the chart's width with a
min/max envelope, so a one-sample spike in months of 1-minute data still shows; gaps show as gaps.

| Key | Does |
|---|---|
| `m` | Layout: one chart per tag, overview, overlay, heatmap, histogram |
| `c` | The anomaly score under each chart, with its threshold dotted in amber |
| `d` | The detector that marks anomalies: `robust_z`, `ewma`, `pca`, `mahalanobis`, `isolation_forest`, `matrix_profile` (each fitted on the first 30%) |
| `w` | Time window: everything, the last 7 days, 3 days, 1 day, 6 hours |

![Explore: chart with scores](../assets/cli/explore-scores.svg)

The **overview** is one row per tag with a sparkline over the shared range, flagged buckets in red, and the flagged
share and event count of each tag.

![Explore: overview](../assets/cli/explore-overview.svg)

The **overlay** puts the tags on one chart, each z-scored so tags in different units share an axis. Use it to see
which tags moved together.

![Explore: overlay](../assets/cli/explore-overlay.svg)

The **heatmap** shows the shape of a normal day. Each row is a day and each column a slice of the day, with two days
per text row. Cells that hold a flagged point use the red scale, so a repeating daily pattern and the days it broke
stand out together.

![Explore: heatmap](../assets/cli/explore-heatmap.svg)

The **histogram** shows the value distribution, with the flagged part of each bin in red at the end of its bar and
the median marked with ▸.

![Explore: histogram](../assets/cli/explore-hist.svg)

From Python, the same renderer is `sigint.view.render(df, result)`, and the chart pieces (`line_chart`, `sparkline`,
`heatmap`, `histogram`) are in `sigint.termplot`.

### Profile

![Explore: profile](../assets/cli/explore-profile.svg)

The profile finds the problems that would otherwise show up as false alerts: tags sampled at different rates, long
gaps, frozen values and unit outliers. Amber cells flag irregular sampling, gaps, and tags that are more than 20%
missing or flat. The strongest correlations and a suggested detector follow the table.

### Discover

![Explore: discover](../assets/cli/explore-discover.svg)

**Discover** runs [process discovery](../use-cases/16-column-unit.md) on the data and draws what it finds (here on the
simulated distillation column):

- **Units** is the correlation matrix, ordered by the groups of tags that move together: green moves the same way,
  blue the opposite way.
- **Lead / lag** lists the strongest links, with those where one tag moves first at the top. The bar shows how far
  ahead it moves.
- **Control loops** lists each loop's PV, SP and OP with a first-order-plus-dead-time model of the OP → PV response.
  Amber fits are only indicative (closed loop, little excitation). The first loops are charted with PV against SP
  and the output below.
- **Key variables** ranks the tags that best explain the rest.

These relationships are inferred from behaviour. They are evidence for whoever owns the asset model, not changes to
it.

### Tune

![Explore: tune](../assets/cli/explore-tune.svg)

For an asset, **Tune** re-scores its history with a registered monitor's fitted model and replays a range of
thresholds. For each one it shows how many alerts it would have raised in total and per day, and the share of time in
alarm. When events are labelled, it also counts how many real ones it catches and how many labelled false alarms it
raises. It suggests the lowest threshold that catches every real event, raises no false alarms and stays under one
alert a day. Without labels, it suggests the lowest threshold under that rate. The chart shows the score over the
history, with the suggested and current thresholds dotted.

`n` moves to the asset's next monitor and `a` saves the suggested threshold on it. A threshold is Sigint's own
setting; nothing on the plant changes. On a plain `--file`, Tune back-tests the detector instead (fitted on the first
30%, swept on the rest), and `n` moves to the next detector.

## All the keys

![The console: keys](../assets/cli/console-help.svg)

| Key | Does |
|---|---|
| `1` … `7` | Home, Alerts, Health, Assets, Runs, Sinks, Detectors |
| `↑` `↓` `PgUp` `PgDn` | Move in the list |
| `enter` | Jump to the detail pane (`esc` or `tab` to come back) |
| `t` `f` `k` `u` | Label the highlighted event real, false alarm or expected, or clear the label |
| `o`, `s`, `e` | Only open events; minimum severity; jump to the explanation |
| `a`, `z`, `delete` | Approve, pause or remove the highlighted asset |
| `T` | Send a test alert through every sink |
| `x` | Explore the highlighted asset or the `--file` |
| `n` | Onboard assets: source, review, fit |
| `p` | Start or stop the scheduler inside the console |
| `r` | Refresh now |
| `?` | The keys |
| `q` | Quit |

## Starting from nothing

The console can take an empty state all the way to live monitoring. Press `n` to onboard:

![Onboarding in the console: source](../assets/cli/live-onboard-source.svg)

1. **Source.** A PI Web API or ADX URL, a file or a folder; the AF database to read the hierarchy from
   (`\\server\database`, PI Web API) or a hierarchy CSV (element, attribute, tag[, template]; optional for an ADX
   AF table or tags named `ASSET.attribute`); and how much history to learn from.
2. **Review.** Every asset found, with the template it matched or "discovered" when none fits, its mapping-QC
   issues and what discovery made of it (tag kinds, loops, running condition). `space` leaves an asset out; `t`
   cycles its template through the other templates that fit and "discovered". Nothing is fitted or saved yet.
3. **Fit.** The ticked assets are fitted and registered, then `p` asks for a source and cadence and starts the
   scheduler.

![Onboarding in the console: review the plan](../assets/cli/live-onboard-review-roles.svg)

![Onboarding in the console: fitted](../assets/cli/live-onboard-fit.svg)

![Starting the scheduler](../assets/cli/live-schedule.svg)

The scheduler runs inside the console and stops when you quit; the status line shows it. For production, run
`sigint serve --source …` as a service and open the console on it with `sigint --connect URL` to watch, label and
tune. Onboarding with `--connect` runs on the server, so the source and AF paths are the server's.

`examples/32_live_feed.py` makes a live ESP pad to try this on, behind a simulated PI Web API with an AF database,
and injects faults a few minutes in. [Live from PI, set up in the console](../use-cases/32-live-pi-console.md) walks
through it.

```bash
python examples/32_live_feed.py setup live/
python examples/32_live_feed.py serve live/      # PI Web API at http://127.0.0.1:8440/piwebapi
sigint --state sqlite:///live/state.db          # n: source pi+http://127.0.0.1:8440/piwebapi, AF \\SIGINT-AF\Demo
```

## Headless: the diagnostics UI

`sigint serve --ui` serves a small, read-only window onto a headless Sigint at `/ui`, for checking on it from a
browser. It shows the same panels as the console, drawn on the server, so it needs no JavaScript, no build step and
nothing beyond the service extra. Pages refresh themselves every minute (health every 30 seconds), and the header
says whether the scheduler in that process is running.

![Diagnostics UI: home](../assets/screens/ui-home.png)

**Alerts** lists events with the same strip and table as the console (`?open=true`, `?severity=medium`,
`?asset=ID` filter it), and each event opens on its chart and explanation:

![Diagnostics UI: alerts](../assets/screens/ui-alerts.png)

![Diagnostics UI: one event](../assets/screens/ui-event.png)

**Health**, **Assets** (each asset opens on its detail) and **Runs** follow the console's tabs.

![Diagnostics UI: health](../assets/screens/ui-health.png)

![Diagnostics UI: assets](../assets/screens/ui-assets.png)

Nothing in the UI writes. Labelling, onboarding and tuning happen in the console; acting on alerts happens
downstream, where the sinks forward them. With `SIGINT_API_KEY` set, open `/ui?key=…` once and the key is kept in a
cookie.

The console reads data and writes only Sigint's own state: labels, asset status, thresholds, and the assets and
monitors it onboards. The console, the UI and the [`/ops` API](cli.md#scripts-and-ci) all go through one operations
layer, `sigint.ops.Ops`, so they show the same thing. From Python, `Ops(url).view("health")` returns any panel as a
rich renderable, and every view is also a function in `sigint.panels`, so it prints in a notebook with
`console.print(...)`.
