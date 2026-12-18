# Data sources

## PI Web API

```python
from sigint.connectors import PIWebAPIClient
pi = PIWebAPIClient("https://pi.example.com/piwebapi", auth="kerberos")   # or basic / ntlm
df = pi.recorded_frame([r"\\PISRV\COMP101.SUCT_P", r"\\PISRV\COMP101.DISCH_P"], start="*-7d", end="*")
for batch in pi.poll(paths, every=60):          # simple live loop
    monitor.process(batch)
```

Recorded data is irregular (exception and compression). Pipelines resample it time-weighted, so a value
holds until the next one. PI system states such as "I/O Timeout" and "Shutdown" become NaN.

### The AF hierarchy

The client reads AF too: asset server → database → element tree → attributes, returned as the table onboarding
takes.

```python
h = pi.af_hierarchy(r"\\AFSRV\Permian")                       # a database
h = pi.af_hierarchy(r"\\AFSRV\Permian\North Field\Pad A")     # or an element and everything under it
h.columns   # element, template, attribute, tag, path
```

| Column | From |
|---|---|
| `element` | The element's name; its path below the root when names repeat |
| `template` | The AF element template, a hint for choosing a Sigint template |
| `attribute` | The attribute's name |
| `tag` | The PI point (`\\DATASERVER\TAG`) when the data reference is a resolved PI Point; otherwise the attribute's path (`...\Element|Attribute`), which reads through AF |
| `path` | The element's full AF path |

Attributes without a data reference (static values) are left out. With a source URL, give the database as `af`:
`pi+https://pi.example.com/piwebapi?auth=kerberos&af=\\AFSRV\Permian`, or pass it as `--root` to
`sigint onboard`, or type it in the console's onboarding screen.

### A simulator

`sigint.connectors.pi_sim.PISimulator` is a small PI Web API (AF plus a data archive) built from a frame and a
hierarchy, for demos and tests. See [Live from PI, set up in the console](../use-cases/32-live-pi-console.md#the-simulator).

## ADX / Fabric Eventhouse (for example from Fusion Data Hub)

`KustoSource` reads time series and the AF hierarchy from KQL tables and writes scores and events back.
`KustoSchema` names the tables and columns. The defaults below are placeholders; set them to the Fusion
tables in your deployment.

```python
from sigint.connectors.kusto import KustoSchema, KustoSource
schema = KustoSchema(ts_table="TimeSeries", ts_time="Timestamp", ts_tag="TagName", ts_value="Value",
                     ts_quality="Quality", af_table="AssetHierarchy", af_element="ElementPath",
                     af_attribute="AttributeName", af_tag="TagName", af_template="TemplateName")
src = KustoSource("https://<eventhouse>.kusto.fabric.microsoft.com", "<database>", schema, auth="managed_identity")

h = src.hierarchy(root=r"\\AF\Permian\Facility A")                 # element, attribute, tag, template
df = src.binned(h["tag"].unique(), start="2026-12-01", end="2026-12-08", interval="1m")
monitors = src.asset_monitors({"Compressor": {"template": "compressor",
                                              "roles": {"Suction Pressure": "suction_p", ...}}})
```

Recommended pattern:

* **Push the heavy lifting into KQL.** Bin and summarise in the database (`binned`) rather than pulling raw rows.
* **Run incrementally.** Use a scheduled job (Fabric notebook, Azure Function or container) that runs every N
  minutes. It reads `latest()` or a short window and calls `Monitor.process`. State lives in Redis or SQLite on a
  mounted volume.
* **Write results back.** Store scores and events in an Eventhouse table (`write`), so dashboards, Activator rules
  and agents query them next to the raw data.
* **QC the hierarchy first.** Run `qc_mapping(df, h)` once per asset group, before building monitors from AF.
  Fix what it finds in AF, not in code.

### A simulator

`sigint.connectors.kusto_sim.KustoSimulator` holds a time-series table and an AF table and answers the queries
`KustoSource` sends (raw values, binned aggregates, latest values, the hierarchy under a root or for a template),
releasing values as its clock passes them. It is not a KQL engine: it recognises those query shapes and applies their
parameters. In process it is the client; over HTTP the source URL `adxsim://host:port/database` connects to it.

```python
from sigint.connectors.kusto_sim import KustoSimulator
src = KustoSource("https://sim", "Demo", client=KustoSimulator(data, hierarchy, database="Demo"))
```

## Simulated historians for every example

Every example can take its data from a simulated historian instead of the scenario frame, so it runs on what a
connector returns: UTC timestamps, gaps where nothing was archived, and the AF hierarchy read back from AF or the AF
table.

```bash
python examples/14_esp_wells.py --source pi      # PI Web API: AF database + PI data archive
python examples/14_esp_wells.py --source adx     # ADX: time-series + AF tables
SIGINT_DEMO_SOURCE=adx python examples/27_deferment.py
```

The scenario is loaded into the simulator (one AF element per asset, one PI point or time-series tag per column) and
read back through `PISource` or `KustoSource`, in process. Without `--source` the frame is used directly. Results
are the same either way; see [Use cases](../use-cases/index.md#where-the-data-comes-from).

## Files

`connectors.files.read_timeseries` reads CSV and Parquet, in wide or long (timestamp, tag, value) layout.
