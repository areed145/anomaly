# Assets and onboarding

Point Sigint at historian data and it works out which assets are in it, what each one is, and which monitors and
analyses suit it. The result goes into an **asset registry** that says, for every asset, what is watching it and
what else can be run on it.

!!! note "Experimental"
    The registry and `sigint onboard` are new. The record format and the template-matching rules may change.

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
  R --> RUN[sigint assets run<br>on every new extract]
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

## On the command line

```bash
sigint onboard history.csv --hierarchy af.csv     # find, check, discover, fit, register
sigint assets list                                # the registry
sigint assets show ESP-04                         # monitors, methods, discovery, QC, last run
sigint assets run latest.csv                      # feed new data to every active asset
sigint assets approve STN                         # after review
sigint assets pause TANK                          # stop running it
sigint onboard latest.csv                         # re-scan: new assets are added, the rest are skipped
```

![sigint onboard](../assets/cli/onboard.svg)

![sigint assets run and list](../assets/cli/assets.svg)

![sigint assets show](../assets/cli/asset-show.svg)

`--state` (or `SIGINT_STATE_URL`) points at the same store the service uses. The registry is kept beside the monitor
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

## One instance or many?

Run **one shared instance per site or network**: the service and the MCP server over one Redis store, with every
asset and use case in it. Monitor ids already carry the asset, so a compressor's process, vibration and fouling
monitors sit beside an ESP pad's without clashing.

Split into separate instances only for a real reason:

- **Different owners or data access.** One team must not see another's assets.
- **Very different cadence.** Sub-second streaming beside 6-hourly batch runs.
- **Blast radius.** A failure in one area must not stop another.

Several instances can share one Redis by giving each its own key prefix.
