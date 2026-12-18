# Getting started

`sigint` runs in three ways from the same code: as a Python library, as a command-line tool, and as a REST
service or MCP server that other apps and agents call. Start with the library or the CLI on a CSV export, then move
to the service when the monitors need to run on a schedule.

```mermaid
flowchart LR
  subgraph Data
    A[PI Web API] --> P
    B[ADX / Eventhouse] --> P
    C[CSV or Parquet] --> P
  end
  P[Pipeline<br/>clean, detect, score] --> M[Monitor<br/>keeps state between runs]
  M --> E[Events and alerts]
  E --> H[People]
  E --> S[Automation]
  E --> G[Agents over MCP]
```

## Install

Python 3.11 or newer. The core install has no heavy dependencies; the extras add what each deployment needs.

```bash
pip install "sigint-ops @ git+https://github.com/areed145/sigint"
# or, from a clone
pip install -e ".[service,mcp]"
```

| Extra | Adds | When you need it |
|---|---|---|
| `service` | FastAPI, uvicorn | Running `sigint serve` |
| `mcp` | MCP SDK | Letting an agent call the library |
| `pi` | PI Web API client with Kerberos/NTLM | Reading from PI directly |
| `kusto` | Azure Data Explorer client | ADX, Fabric Eventhouse, Fusion Data Hub |
| `redis` | Redis state store | Several workers sharing monitor state |
| `fast` | numba, stumpy | Matrix profile on long, fast series |
| `llm` | Anthropic SDK | Optional written root-cause notes |
| `streams` | Kafka, MQTT | Streaming input |
| `notebooks` | matplotlib, Jupyter | Running the example notebooks |
| `all` | all of the above except streams and notebooks | |

## First run in five minutes

1. Install with `pip install -e ".[service,tui]"`.
2. Run one of the examples: `cd examples && python 10_three_stage_compressor.py`. It simulates a compressor with
   injected faults, builds monitors from the asset template, and prints a scorecard.
3. Read the walkthrough for that example: [Three-stage compressor](../use-cases/10-three-stage-compressor.md).
4. Try it on your own export in the [console](operate.md): `sigint --file mydata.csv`, then `x` to explore it. The
   tabs chart the trends with anomalies marked, profile the tags, map the process and back-test a detector's
   threshold.
5. When it looks useful, follow [Your first monitor](../use-cases/01-quickstart.md) to keep state between runs, and
   [Deployment](../how-it-works/deployment.md) to run it headless with `sigint serve`.

Or see the whole loop at once: [Live from PI, set up in the console](../use-cases/32-live-pi-console.md) starts
the console (`sigint`) on an empty state, reads a (simulated) PI Web API server's AF hierarchy, onboards and schedules a pad of
wells from the console, and shows the injected faults arriving.

## How much do you need to configure?

Very little to start. A monitor needs a table of timestamps and tags. Everything else improves the result:

| Context | Without it | With it |
|---|---|---|
| Tag list only | Generic multivariate scoring, regimes and change points | |
| Asset template (compressor, ESP, gas-lift well…) | | Named physics checks and plain-language reasons |
| Running state or set points | Inferred from the data | Fewer alerts on starts, stops and planned moves |
| Limits and alarm set points | | Forecast time to limit, health scores |
| Labels from operators | | Thresholds tuned to your tolerance for false alerts |

Metadata is rarely perfect. Run the [metadata QC](../use-cases/19-metadata-qc.md) checks before trusting a monitor.
