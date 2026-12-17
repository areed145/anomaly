# Screens

`anomaly` is a library and a service first. It has two screens today, and three more are proposed here so the
outputs can be designed against before anyone builds a front end.

| Screen | Status | Who it's for |
|---|---|---|
| [Command line](../getting-started/cli.md) | Exists | Engineers trying it on an export, scheduled jobs |
| [REST API docs](api.md) at `/docs` | Exists | App developers, integrators |
| [Asset health board](proposed.md#asset-health-board) | Proposed | Operations, reliability engineers |
| [Alert detail](proposed.md#alert-detail) | Proposed | Whoever answers the alert |
| [Data-quality onboarding](proposed.md#data-quality-onboarding) | Proposed | Whoever sets up a new asset |

```mermaid
flowchart LR
  CLI[Command line] --> LIB[(anomaly library)]
  API[REST API] --> LIB
  MCP[MCP server] --> LIB
  UI[Proposed screens] -->|calls| API
  AG[Agents] --> MCP
  LIB --> ST[(Monitor state)]
```

Every proposed screen reads only from endpoints that exist, so it can be built in any front end (Grafana, Power BI,
a web app or an AF display) without changes to the library.
