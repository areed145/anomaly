# Live from PI Web API, set up in the console

Start the console on an empty state, point it at a PI Web API server, read the AF hierarchy, review what discovery
and the templates propose, fit, and start monitoring. Nothing is configured up front. A simulated PI server streams
an ESP pad in real time with faults injected a few minutes in, so you can watch them arrive.

!!! abstract "At a glance"
    - **Source:** PI Web API: an AF asset server (database `Demo`, North Field › Pad A › 8 ESP wells) and a PI data
      server, simulated, with values released as the wall clock reaches them. The same values are served as a
      simulated ADX too.
    - **Set-up:** two things typed: the PI Web API URL and the AF database. Onboarding, discovery, template choice,
      fitting and scheduling all happen in `sigint tui`
    - **Catches:** gas interference, stage wear, motor cooling loss and a tubing leak, each 0–4 minutes after it
      starts, on 1-minute scheduled runs; the frequency change is caught as soon as it happens
    - **Misses:** the frozen intake gauge (the template's flatline check needs 6 hours); the shut-in is filtered out
      as "not running", apart from a short motor-temperature event on restart

## The situation

A pad of eight electric submersible pumps, each with nine tags at 30-second resolution: VSD frequency, motor current,
intake and discharge pressure, motor and intake temperature, vibration, tubing pressure and liquid rate. The tags are
PI points on a data server; the wells are elements in an AF database, with an `ESP Well` element template, under a
field and a pad.

Nobody has told Sigint anything about the pad. It has to find the wells in AF, work out what each tag is, decide how
to watch each well, learn what normal looks like from two days of history, and then keep up with new data.

## How it fits together

```mermaid
flowchart LR
  subgraph PI["PI Web API (simulated)"]
    AF["AF asset server<br/>\\SIGINT-AF\Demo<br/>North Field › Pad A › ESP-01..08"]
    DA["PI data server<br/>\\SIGINT-DA<br/>72 points, 30 s"]
    AF -- "attribute → PI Point" --> DA
  end
  subgraph TUI["sigint tui"]
    N["n  onboard<br/>source · review · fit"]
    P["p  scheduler<br/>every 1 min"]
    V["Home · Alerts · Health"]
  end
  AF -- "element tree, templates,<br/>attributes" --> N
  DA -- "2 days of history" --> N
  N --> REG[("Asset registry<br/>+ fitted monitors")]
  REG --> P
  DA -- "new values since<br/>each asset's cursor" --> P
  P --> LOG[("Event log<br/>run log")]
  LOG --> V
  LAT["Lattice<br/>(later: hierarchy and structure)"] -. "same element, template,<br/>attribute, tag table" .-> N
```

Onboarding takes the hierarchy as one table, `element, template, attribute, tag`, whoever provides it: an AF database
over PI Web API (this page), the AF table in ADX, a CSV export, or later [Lattice](#where-the-hierarchy-will-come-from).

## Run it

=== "PI Web API (simulated)"

    ```bash
    pip install -e ".[tui,service,pi]"

    python examples/32_live_feed.py setup live/     # 2 days of history, 3 hours ahead, the AF tree, the fault timeline
    python examples/32_live_feed.py serve live/     # PI Web API at http://127.0.0.1:8440/piwebapi

    sigint tui --state sqlite:///live/state.db      # in another terminal
    ```

    The faults are timed from `setup`: the first about 4 minutes later, the last about 36 minutes later. `serve`
    prints each one as it starts.

=== "ADX (simulated)"

    `serve` also runs a simulated ADX / Fabric Eventhouse on the same port, with the same values in a `TimeSeries`
    table and the AF elements in an `AssetHierarchy` table:

    ```bash
    python examples/32_live_feed.py serve live/
    sigint tui --state sqlite:///live/state.db      # n: source adxsim://127.0.0.1:8440/Demo, AF left empty
    ```

    The hierarchy comes from the AF table, so the AF field stays empty. The assets, templates and monitors come out the
    same as over PI.

=== "Drop folder"

    The same session written into a folder, for when there is no server:

    ```bash
    python examples/32_live_feed.py setup live/
    python examples/32_live_feed.py feed live/      # streams rows into live/feed/ as the clock reaches them
    sigint tui --state sqlite:///live/state.db      # n: source live/feed, AF live/af.csv
    ```

=== "Command line only"

    ```bash
    sigint onboard --source "pi+http://127.0.0.1:8440/piwebapi" --root '\\SIGINT-AF\Demo' --since 2D \
        --state sqlite:///live/state.db
    sigint assets --state sqlite:///live/state.db schedule --source "pi+http://127.0.0.1:8440/piwebapi" --every 1min
    ```

    Or put the AF database in the URL: `pi+http://127.0.0.1:8440/piwebapi?af=\\SIGINT-AF\Demo`.

### 1. An empty console

![sigint tui on an empty state](../assets/cli/live-blank.svg)

With nothing registered, Home says where to start: `n` to onboard, then `p` to schedule.

### 2. Point it at PI and AF

![Onboarding, step 1: source, AF and history](../assets/cli/live-onboard-source.svg)

Three fields:

| Field | What to give |
|---|---|
| Source | `pi+https://server/piwebapi?auth=kerberos` (or `ntlm`, `basic` with `SIGINT_PI_USER` / `SIGINT_PI_PASSWORD`); here `pi+http://127.0.0.1:8440/piwebapi` |
| AF | The AF database, `\\server\database`, or an element under it, `\\server\database\North Field\Pad A`, to onboard part of the tree. A hierarchy CSV also works. |
| History | How much to learn normal from. Two days here; 30 days is a good start on a real site. |

**Find assets** reads the element tree, keeps every attribute whose data reference is a PI Point, reads the history
for those points, checks the mapping and runs discovery on each element.

### 3. Review the plan

![Onboarding, step 2: the plan, with the esp template matched](../assets/cli/live-onboard-review-roles.svg)

Every element with data is an asset. For each one: the template it matched (or *discovered* when none fits), how many
tags and monitors, what discovery made of the tags, and any mapping-QC issues. The pane below shows the highlighted
asset's monitors, the analysis methods its tags support and the templates that fit.

Nothing is fitted or saved yet. Change the plan here:

| Key | Does |
|---|---|
| `space` | Leave an asset out (or put it back) |
| `t` | Cycle the asset's template: the one matched → other templates that fit → *discovered* (no template) |
| `f` | Fit and register the ticked assets |
| `esc` | Back to the source step |

### 4. Fit, then schedule

![Onboarding, step 3: fitted and registered](../assets/cli/live-onboard-fit.svg)

![Starting the scheduler inside the console](../assets/cli/live-schedule.svg)

`p` asks for the source (filled in from onboarding) and the cadence. The scheduler runs in the console and the status
line shows it: `● scheduling every 1min · 12 runs`. Each run reads every asset from its own cursor, with an hour of
overlap for late data, and records what it finds. `p` again stops it; quitting the console stops it too.

### 5. Watch the faults arrive

![Home after 90 minutes of 1-minute runs](../assets/cli/live-home.svg)

![Alerts: the events, and the highlighted one charted around its window](../assets/cli/live-alerts.svg)

![Health: every asset on schedule, read from PI each minute](../assets/cli/live-health.svg)

## What it found

The injected events against the first detection on the same well, over 90 minutes of 1-minute runs (from
`python tools/docs_cli.py live`, which drives the same console against the simulator):

| Injected | Kind | Minutes after setup | Detected after | By |
|---|---|---|---|---|
| ESP-01 VSD frequency raised 4 Hz | operational | 4 | 0 min | `process_pca` |
| ESP-04 stage wear: rate falls, intake pressure rises | fault | 6 | 4 min | `process_pca` |
| ESP-08 intake gauge frozen | data | 10 | not found | – |
| ESP-02 gas interference: erratic low amps, intake dips | fault | 14 | 0 min | `amps_model`, `motor_temp`, `process_pca` |
| ESP-07 motor cooling loss | fault | 20 | 1 min | `motor_temp`, `process_pca` |
| ESP-06 tubing leak | fault | 26 | 0 min | `amps_model`, `process_pca` |
| ESP-03 shut in, then restarted | operational | 36 | 15 min (on restart) | `motor_temp` |

- **The four faults are found within minutes,** by the monitors you would expect: the amps model and motor temperature
  for gas interference, motor temperature for the cooling loss, the amps model for the tubing leak.
- **The frequency change is caught too.** It is a deliberate change, not a fault: label it *expected* (`k`) in Alerts
  and the monitor learns from it. Sigint can't know an operator raised the setpoint unless something says so.
- **The frozen gauge is missed.** The `esp` template's flatline check waits 6 hours before calling a sensor stuck, so
  that a quiet but healthy tag isn't flagged; this one froze for 30 minutes.
- **The shut-in is mostly ignored,** because the template only scores the well while it runs. The restart produces a
  short motor-temperature event as the motor warms up again.

## When AF names don't match a template

Real AF databases name attributes for people (`Intake Pressure`, `Motor Current`) on PI tags named for instruments
(`ESP01_PIT102.PV`). Sigint's templates name roles (`intake_p`, `motor_amps`), so nothing matches and onboarding falls
back to the monitors discovery suggests:

=== "Attributes named as template roles"

    ```bash
    python examples/32_live_feed.py setup live/
    ```

    ![Every well matches the esp template](../assets/cli/live-onboard-review-roles.svg)

=== "Attributes named as in AF"

    ```bash
    python examples/32_live_feed.py setup live/ --naming af
    ```

    ![No template fits; every well gets discovered monitors](../assets/cli/live-onboard-review-af.svg)

On two days of a steady pad, discovery finds nine continuous tags, no control loops and no shutdowns to learn a
running rule from, so it proposes a stuck-sensor check and a robust z on every tag. That is a safe start, but it
knows nothing about pumps: no amps model, no motor-temperature trend, no fault signatures. Mapping the attribute names
onto template roles is what turns it into the template result, which is the job for the asset layer below.

## Where the hierarchy will come from

!!! note "Long term: Lattice holds the structure"
    Sigint reads a hierarchy; it doesn't own one (see [The boundary](../how-it-works/boundary.md)). Today the table
    comes from AF over PI Web API, from an AF table in ADX, or from a CSV. The plan is for
    [Lattice](https://github.com/areed145/lattice), the identity and relationship service, to hold the hierarchy and
    structure, including which template each element is and which attribute plays which role, with ADX or PI Web API
    still serving the data. Onboarding won't change: it takes the same `element, template, attribute, tag` table from
    whichever provider gives it.

## The simulator

`sigint.connectors.pi_sim.PISimulator` serves the part of the PI Web API that the connector uses, from a frame and a
hierarchy table, and releases values as its clock passes them. Missing values are not archived, as with exception
reporting. It is read-only.

| Area | Endpoints |
|---|---|
| AF | `assetservers`, `assetservers/{id}/assetdatabases`, `assetdatabases?path=`, `assetdatabases/{id}/elements`, `elements?path=`, `elements/{id}/elements`, `elements/{id}/attributes`, `attributes?path=` |
| Data archive | `dataservers`, `dataservers/{id}/points?nameFilter=`, `points?path=`, `streams/{id}/recorded`, `streams/{id}/value`, `streamsets/recorded`, `streamsets/value` |
| Time | ISO 8601 and PI relative times (`*`, `*-1d`, `t+6h`, `y`) |

```python
from sigint.connectors.pi_sim import PISimulator
import uvicorn

sim = PISimulator(data, hierarchy, parents={"ESP-01": "North Field\\Pad A"})
uvicorn.run(sim.app(), port=8440)          # pi+http://127.0.0.1:8440/piwebapi
```

The tests use it in process (`tests/test_pi_sim.py`), so the AF reader and the data reads are checked without a
network.

## On your data

- **Start with part of the tree.** Give an element as the AF root (`\\AF\Permian\North Field\Pad A`) to onboard one
  pad, check the review, then widen it.
- **History:** 30 days, and include a shutdown if you can, so discovery learns when the equipment is running.
- **Cadence:** match it to how fast you need to know. Events form across runs, so a 1-minute schedule finds the same
  events as a 15-minute one, sooner.
- **For production,** run `sigint assets schedule` as a service (see [Deployment](../how-it-works/deployment.md)) and
  use the console to watch it; the in-console scheduler stops when the console does.
