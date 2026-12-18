# Alerts, health and the console

Once assets are onboarded and on a schedule, these commands answer the day-to-day questions: what fired, why, is the
runner keeping up, would a different threshold be quieter, and do the alerts reach anyone. `sigint tui` puts the same
views in one keyboard-driven screen.

| Command | Question it answers |
|---|---|
| [`sigint alerts`](#what-fired) | What fired, where, and when? |
| [`sigint alerts show ID`](#why-it-fired) | What did the tags do around this event, and which moved first? |
| [`sigint alerts label ID false`](#tell-sigint-what-was-real) | This one was a false alarm: remember that |
| [`sigint health`](#is-the-runner-keeping-up) | Is the scheduler on time? Which assets are stale, lagging or failing? |
| [`sigint tune`](#try-a-threshold-before-you-save-it) | How many alerts would this threshold or detector have raised on history? |
| [`sigint discover`](#see-how-the-process-hangs-together) | Which tags move together, which lead, and how do the loops respond? |
| [`sigint sinks test`](#check-that-alerts-arrive) | Does a test alert reach Teams, Slack, the file share or the bus? |
| [`sigint tui`](#the-keyboard-console) | All of the above in one screen |

The screenshots are real runs on the simulated ESP pad, scheduled every 6 hours for three weeks. One well's feed
went quiet the day before and one well's reads failed in the last run, so the health view has something to show.

## Where events come from

Every scheduled run (`sigint assets run`, `sigint assets schedule`) now keeps each monitor's events in an **event log**
beside the registry, at the same state URL. An event still flagged at the end of a run stays **open**, and the next
run extends it, so a fault that spans two runs is one event. Each record has the asset, the monitor, start and end,
peak score, threshold, severity and the asset's tags.

The event log holds Sigint's findings only. Who was paged, who acknowledged and what ticket was raised belong to
the systems downstream (see [The boundary](../how-it-works/boundary.md)). Sinks hand each opened, escalated and closed
event to them.

## What fired

![sigint alerts](../assets/cli/alerts.svg)

The strip at the top has one row per asset across the whole range. Each event is a block coloured by severity: red
for high, amber for medium, green for low. Open events are solid. The busiest and most severe assets come first.
The table below lists events newest first, with their short id, how long each lasted, and its peak against the
threshold.

| Option | What it does |
|---|---|
| `--asset ID` (repeatable), `--monitor NAME` | Only these assets or this monitor |
| `--since 7D` or `--since 2026-03-01` | Only events since a time, or a duration back from now |
| `--severity medium` | At least this severity |
| `--open` | Only events still open |
| `--label none` | Only unlabelled events (or `true`, `false`, `known`) |
| `--follow 30` | Redraw every 30 seconds until Ctrl-C |
| `--json`, `--save alerts.svg` | For scripts, or for a report |

## Why it fired

![sigint alerts show](../assets/cli/alerts-show.svg)

`sigint alerts show ID` (or `explain`) reads the asset's data around the event and re-scores it with the monitor's
saved model. It doesn't change the model. The first four or more characters of the id are enough.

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

Data comes from the file the asset was onboarded from, or from `--file` or `--source URL` (PI Web API, ADX or a
drop folder). `--json` prints the whole explanation, ready for an agent or a ticket.

## Tell Sigint what was real

```bash
sigint alerts label 3f2a91c true  --note "confirmed on the well test"
sigint alerts label 8937ee9 false --note "choke change"
sigint alerts label 5403523 known --note "planned workover"
sigint alerts label 5403523 clear
```

A label is feedback on Sigint's judgment, not an acknowledgement. It goes on the event and on the monitor that
raised it, where `sigint tune` and `Monitor.tune_threshold()` use it to keep real events above the threshold and
false alarms below it.

## Is the runner keeping up

![sigint health](../assets/cli/health.svg)

`sigint health` reads the run log, the registry and the event log:

- **The scheduler line** says whether runs are on time. The cadence comes from `sigint assets schedule --every`.
  When it is late, the line says how many runs it has missed. Below it are the time each recent run took and the
  events each one found.
- **Each asset** gets a state: `ok`, `stale` (no data for `--stale-after`, default 6 h), `read failing` (the last
  read raised, with the error), `monitor errors`, `waiting for data` or `paused`. The lag bar is the time since the
  source last returned data, and turns red past the stale limit. `rows` is what the last run read. `open` and `24h`
  count events.

Problem assets sort to the top. Run it with `--follow 30` beside the scheduler for a live status screen, or
`--json` for a monitoring check.

## Try a threshold before you save it

![sigint tune on a monitor](../assets/cli/tune.svg)

`sigint tune --asset ID --monitor NAME` re-scores the asset's history with the monitor's fitted model and replays a
range of thresholds. For each one it shows how many alerts it would have raised in total and per day, and the share
of time in alarm. When events are labelled, it also counts how many real ones it catches and how many labelled
false alarms it raises. It suggests the lowest threshold that catches every real event, raises no false alarms
and stays under `--target-rate` alerts a day (default 1). Without labels, it suggests the lowest threshold under
the target rate. The chart shows the score over the history, with the suggested and current thresholds dotted.

`--threshold 2,3,4,5` picks the thresholds to try. `--apply suggested` or `--apply 3.1` saves one on the monitor.
A threshold is Sigint's own setting; nothing on the plant changes.

On a plain file, `sigint tune FILE --detector a,b,c` fits each detector on the first 30% (`--train-fraction`),
sweeps its threshold on the rest, and compares them side by side at their suggested thresholds:

![sigint tune comparing detectors](../assets/cli/tune-detectors.svg)

## See how the process hangs together

![sigint discover](../assets/cli/discover.svg)

`sigint discover` runs [process discovery](../use-cases/16-column-unit.md) and draws what it finds. It takes a file,
`--asset ID` or `--source URL -t TAGS`.

- **Units** is the correlation matrix, ordered by the groups of tags that move together: green moves the same way,
  blue the opposite way.
- **Lead / lag** lists the strongest links, with those where one tag moves first at the top. The bar shows how far
  ahead it moves.
- **Control loops** lists each loop's PV, SP and OP with a first-order-plus-dead-time model of the OP → PV response.
  Amber fits are only indicative (closed loop, little excitation). The first loops are charted with PV against SP
  and the output below.
- **Key variables** ranks the tags that best explain the rest.

`--clusters`, `--leadlag`, `--loops` and `--key` show only those sections. These relationships are inferred from
behaviour. They are evidence for whoever owns the asset model, not changes to it.

## Check that alerts arrive

![sigint sinks test](../assets/cli/sinks.svg)

`sigint sinks test` sends one test alert (`kind: test`, `severity: low`, so receivers can filter it) through each
sink and reports delivery, the time it took and the error. Webhook paths carry their secret, so they are cut from
the output. Exit code 2 means at least one sink failed, so it works as a deployment check.

Sinks are given as URLs, the same way for the test and for scheduled runs:

| URL | Sink |
|---|---|
| `log` | The `sigint.alerts` logger |
| `jsonl:alerts.jsonl` | One JSON line per alert, appended to a file |
| `https://…` | Webhook, the alert as JSON |
| `teams+https://…`, `slack+https://…` | Webhook in Microsoft Teams or Slack format |
| `mqtt://host:1883/topic`, `kafka://host:9092/topic` | Message buses (`pip install 'sigint-ops[streams]'`) |

```bash
sigint sinks test --sink "teams+https://…" --sink jsonl:/share/sigint/alerts.jsonl
sigint assets schedule --source "pi+https://…" --sink "teams+https://…"   # forward every open, escalate, close
```

`--sinks sinks.yaml` reads a list (`sinks: [{name: ops-teams, url: "teams+https://…"}]`), and `SIGINT_SINKS` (comma
separated) is used when neither is given.

## The keyboard console

`sigint tui` shows these views in one full-screen console in the terminal. It works over SSH and needs no server or
browser. Install it with `pip install 'sigint-ops[tui]'` (built on [Textual](https://textual.textualize.io)).

It opens on the `sigint` banner for a moment (any key skips it; `--no-splash` turns it off), then on **Home**: the
banner again, the site at a glance (assets, runner, health, events, what needs attention) and the latest events.

![sigint tui: home](../assets/cli/tui-home.svg)

![sigint tui: alerts](../assets/cli/tui-alerts.svg)

The **Alerts** tab lists events on top. Moving the cursor charts and explains the highlighted event below; the
data is read in the background, so the list stays responsive.

![sigint tui: health](../assets/cli/tui-health.svg)

**Health** is the `sigint health` view, refreshed every 30 seconds (`--refresh`). **Assets** lists the registry with
the highlighted asset's monitors and a sparkline per tag. **Runs** is the run log.

![sigint tui: assets](../assets/cli/tui-assets.svg)

| Key | Does |
|---|---|
| `1` `2` `3` `4` `5` | Home, Alerts, Health, Assets, Runs |
| `↑` `↓` `PgUp` `PgDn` | Move in the list |
| `enter` | Jump to the detail pane (`esc` or `tab` to come back) |
| `t` `f` `k` `u` | Label the highlighted event real, false alarm or expected, or clear the label |
| `o` | Only open events |
| `s` | Minimum severity: any, medium, high |
| `r` | Refresh now |
| `n` | Onboard assets: source, review, fit |
| `p` | Start or stop the scheduler inside the console |
| `?` | The keys |
| `q` | Quit |

![sigint tui: keys](../assets/cli/tui-help.svg)

```bash
sigint tui                                             # state from SIGINT_STATE_URL, data from each asset's file
sigint tui --state sqlite:///site.db --source "pi+https://pi.example.com/piwebapi?auth=kerberos"
```

### Starting from nothing

The console can take an empty state all the way to live monitoring. Press `n` to onboard:

1. **Source.** A PI Web API or ADX URL, a file or a folder; the AF database to read the hierarchy from
   (`\\server\database`, PI Web API) or a hierarchy CSV (element, attribute, tag[, template]; optional for an ADX
   AF table or tags named `ASSET.attribute`); and how much history to learn from.
2. **Review.** Every asset found, with the template it matched or "discovered" when none fits, its mapping-QC
   issues and what discovery made of it (tag kinds, loops, running condition). `space` leaves an asset out; `t`
   cycles its template through the other templates that fit and "discovered". Nothing is fitted or saved yet.
3. **Fit.** The ticked assets are fitted and registered, then `p` asks for a source and cadence and starts the
   scheduler.

The scheduler runs inside the console and stops when you quit; the status line shows it. For production, run
`sigint assets schedule` as a service and use the console to watch it.

`examples/32_live_feed.py` makes a live ESP pad to try this on, behind a simulated PI Web API with an AF database,
and injects faults a few minutes in. [Live from PI, set up in the console](../use-cases/32-live-pi-console.md) walks
through it with screenshots of each step.

```bash
python examples/32_live_feed.py setup live/
python examples/32_live_feed.py serve live/      # PI Web API at http://127.0.0.1:8440/piwebapi
sigint tui --state sqlite:///live/state.db      # n: source pi+http://127.0.0.1:8440/piwebapi, AF \\SIGINT-AF\Demo
```

![Onboarding in the console: review the plan](../assets/cli/live-onboard-review-roles.svg)

As with the commands, the console reads data and writes only Sigint's own state: labels, and the assets and
monitors it onboards. From Python, every view is a function in `sigint.panels` that returns a rich renderable, so it prints in a
notebook with `console.print(...)`.
