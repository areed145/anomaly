# Assets and onboarding

Point Sigint at historian data and it works out which assets are in it, what each one is, and which monitors and
analyses suit it. The result goes into an **asset registry** that says, for every asset, what is watching it and
what else can be run on it.

!!! note "Experimental"
    The registry and onboarding are new. The record format and the template-matching rules may change.

## One asset, many monitors

An asset is watched several ways at once. Each way is its own **monitor**, with its own model, threshold, lookback
and alert state, saved under `ASSET:monitor`:

| Monitor on `ESP-04` | Detector | Looks for |
|---|---|---|
| `ESP-04:amps_model` | proxy | current that doesn't match frequency and intake pressure |
| `ESP-04:process_pca` | PCA | the tags moving out of step with each other |
| `ESP-04:motor_temp` | Kalman | motor temperature running away |
| `ESP-04:amps_changepoint` | BOCPD | a step change in current |
| `ESP-04:stuck_sensors` | flatline | a frozen transmitter |

The monitors don't share state, so one can be refitted, tuned or put in maintenance without touching the others.
Each one alerts on its own today. Rolling them up into one incident per asset is on the
[list of gaps](../screens/ui-plan.md#gaps-before-production).

## Onboarding

```mermaid
flowchart LR
  D[(History extract<br>or AF hierarchy)] --> F[Find assets]
  F --> Q[Check the mapping<br>qc_mapping]
  Q --> X[Discover each asset<br>discover]
  X --> T{Template fits?}
  T -- yes --> TM[Template monitors<br>+ stuck check on spare tags]
  T -- no --> GM[Monitors discovery suggests<br>PCA per unit, proxies, fusion, stuck]
  TM --> FIT[Fit and save state]
  GM --> FIT
  FIT --> R[(Asset registry)]
  R --> RUN[Scheduled runs<br>console or sigint serve]
```

1. **Find assets.** With an AF-style hierarchy (`element, attribute, tag[, template]`) the elements are the assets.
   Without one, tag names are split on the separator most of them share: `ESP-01.intake_p` becomes asset `ESP-01`,
   attribute `intake_p`. Groups with one tag go into a `shared` asset.
2. **Check the mapping** with [metadata QC](../use-cases/19-metadata-qc.md), across every asset at once so peers can
   be compared: dead tags, unit errors, swapped tags, tags on the wrong element.
3. **Discover** each asset's process: tag kinds, process units, control loops, key variables and when it is running.
4. **Choose monitors.** If an asset template fits (all its required roles are present and it uses at least three
   tags and half of the asset's tags), its monitors are used, plus a stuck-sensor check on tags the template doesn't
   use. Otherwise the monitors that discovery suggests are used. With nothing to model, every tag gets a robust z.
5. **Fit and register.** Each monitor is fitted on the history. The asset is saved as `active`, or as `review` when
   there is a high-severity mapping issue, a template guessed from names that fits under 80 % of the tags, or no
   monitor could be fitted.

The record also lists the **analysis methods** the asset's tags support beyond the scheduled monitors, such as pump
performance for an ESP with intake, discharge and rate, or loop assessment when discovery found control loops.
Each method says whether it is ready or which roles it is missing.

### Where the hierarchy comes from

Onboarding takes one table, `element, attribute, tag[, template]`, from whichever provider has it:

| Provider | How |
|---|---|
| AF over PI Web API | source `pi+https://.../piwebapi`, AF `\\AFSRV\Database` in the onboarding screen, or `af=` in the URL; see [Data sources](data-sources.md#the-af-hierarchy) |
| AF table in ADX | source `adx://...`; read from the AF table, optionally under an AF element given in the onboarding screen |
| A CSV export | the path of `af.csv` in the onboarding screen's AF field |
| Tag names | none: `ESP-01.intake_p` is asset `ESP-01`, attribute `intake_p` |

Sigint reads the hierarchy and never writes it back (see [The boundary](boundary.md)). The longer-term home for it is
[Lattice](https://github.com/areed145/lattice), the identity and relationship service, which will hold the structure,
element templates and role mapping, while PI Web API or ADX serve the data.

### Review before fitting

`plan_onboarding()` returns what `onboard()` would do, asset by asset, without fitting or saving: each asset's QC,
discovery summary, template and planned monitors. `onboard()` then takes `only=` (the assets to onboard) and
`templates=` (a template per asset, or `""` for none, so the monitors discovery suggests) to apply the decisions.
The console's onboarding screen is built on these; see
[Live from PI, set up in the console](../use-cases/32-live-pi-console.md).

## In the console

Press `n` in the console (`sigint`) to onboard: give a source (a PI Web API or ADX URL, a file or a folder) and the
AF database or hierarchy CSV, review every asset found with its template and QC notes, then fit the ones you tick.
Run it again on newer data to pick up new assets: registered ones are skipped. The
[console page](../getting-started/operate.md#starting-from-nothing) walks through the three steps.

![Onboarding in the console: review the plan](../assets/cli/live-onboard-review-af.svg)

The **Assets** tab is the registry: status, template, tags, fitted monitors, last run. The highlighted asset's detail
has a sparkline per tag, its monitors with detectors and thresholds, the methods that apply to it, and its discovery
and mapping-QC notes. `a` approves an asset waiting for review, `z` pauses it, `delete` removes it, and `x` explores
it (charts, profile, discovery, tuning).

![The console: assets](../assets/cli/console-assets.svg)

`--state` (or `SIGINT_STATE_URL`) points the console at the same store `sigint serve` uses. The registry is kept beside the monitor
state but apart from it (its own SQLite table, `_assets` directory or `sigint-assets:` Redis prefix), so `Fleet` and
`GET /monitors` only ever see monitors.

In Python:

```python
import sigint as sg
from sigint.assets import AssetRegistry, onboard, run_assets

url = "sqlite:///state.db"
reg, store = AssetRegistry.from_url(url), sg.make_store(url)
onboard(history, reg, store, hierarchy=af)          # once, then on every new extract
run_assets(latest, reg, store)                      # every cycle
reg.get("ESP-04").monitors                          # the inventory
```

## Scheduled runs against a historian

Headless, `sigint serve --source URL` reads every active asset's tags straight from the historian on a fixed cadence
and runs its monitors, beside the REST API (and the diagnostics UI with `--ui`). In the console, `p` runs the same
scheduler until you quit.

```bash
# from ADX / Fabric Eventhouse: onboard in the console (n, source adx://..., AF from the AF table), then
sigint serve --source "adx://mycluster.westus.kusto.windows.net/ops?auth=managed_identity" --every 15min --ui

# from PI Web API (user and password from SIGINT_PI_USER / _PASSWORD): onboard in the console with
# source pi+https://pi.example.com/piwebapi?auth=kerberos and AF \\AFSRV\Permian (or an AF export CSV), then
sigint serve --source "pi+https://pi.example.com/piwebapi?auth=kerberos" --sink "teams+https://…" --ui
```

The console's **Runs** tab is the run log (duration, events, failed and stale assets), **Health** is the live status
(scheduler, lag, stale and failing assets) and **Alerts** is what the runs found. The diagnostics UI shows the same
three pages in a browser. For a one-off run from cron or a Kubernetes CronJob, call `Runner.run_once()` from Python.

| Behaviour | Default | Option |
|---|---|---|
| Each asset keeps its own **cursor**, the newest timestamp it has read | – | – |
| Each read starts before the cursor so **late data** (PI buffering, slow ingestion) is still seen; monitors score each timestamp once | 1 h | `--overlap` |
| A new asset's first read goes back | 1 day | `--first-lookback` |
| After an outage the gap is **caught up** in pieces, oldest first | 1 day per read | `--max-window` |
| …but never further back than | 7 days | `--max-lookback` |
| A failed read is **retried** with backoff; if it still fails the cursor stays put and the next run tries again | 2 retries | – |
| An asset with no data for this long is reported **stale**, so a dead interface isn't mistaken for a quiet plant | 6 h | `--stale-after` |
| Assets read in parallel | 4 | `--workers` |

Runs are aligned to the clock (every 15 minutes means :00, :15, :30, :45), and a slow run is followed by the next
one straight away rather than a burst of missed ones. Every run is logged beside the registry; the Runs tab shows
the log, so a missed or failing schedule is visible.

In Python, `Runner.from_url(state_url, source).run_once()` or `.loop(every="15min")`. A source is anything with
`read(tags, start, end)` that returns a wide frame, so other historians plug in the same way.

## One instance or many?

Run **one shared instance per site or network**: the service and the MCP server over one Redis store, with every
asset and use case in it. Monitor ids already carry the asset, so a compressor's process, vibration and fouling
monitors sit beside an ESP pad's without clashing.

Split into separate instances only for a real reason:

- **Different owners or data access.** One team must not see another's assets.
- **Very different cadence.** Sub-second streaming beside 6-hourly batch runs.
- **Blast radius.** A failure in one area must not stop another.

Several instances can share one Redis by giving each its own key prefix.
