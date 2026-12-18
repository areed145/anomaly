# Screens

`sigint` is a library and a service first. People use it through the keyboard console; a headless deployment adds a
small diagnostics UI and the API docs. Four richer screens are proposed here so the outputs can be designed against
before anyone builds a front end.

| Screen | Status | Who it's for |
|---|---|---|
| [The console](../getting-started/operate.md) (`sigint`) | Exists | Engineers: onboarding, alerts and why they fired, health, tuning, discovery, sink checks |
| [Diagnostics UI](../getting-started/operate.md#headless-the-diagnostics-ui) (`sigint serve --ui`, at `/ui`) | Exists, read-only | Anyone checking on a headless deployment from a browser |
| [REST API docs](api.md) at `/docs` | Exists | App developers, integrators |
| [Asset health board](proposed.md#asset-health-board) | Proposed | Operations, reliability engineers |
| [Alert detail](proposed.md#alert-detail) | Proposed | Whoever answers the alert |
| [Data-quality onboarding](proposed.md#data-quality-onboarding) | Proposed | Whoever sets up a new asset |
| [Asset registry](proposed.md#asset-registry) | Proposed | Whoever looks after what is monitored |

![Diagnostics UI: one event](../assets/screens/ui-event.png)

The proposed screens extend that diagnostics UI, served by the service itself; results are forwarded to other
services, where people act on them. See [Building the screens](ui-plan.md) for the stack, the components and what is
still missing for production.

```mermaid
flowchart LR
  CLI[Console] --> LIB[(sigint library)]
  API[REST API] --> LIB
  DUI[Diagnostics UI] --> LIB
  MCP[MCP server] --> LIB
  UI[Proposed screens] -->|calls| API
  AG[Agents] --> MCP
  LIB --> ST[(Monitor state)]
```

Every proposed screen reads only from endpoints that exist, so it can be built in any front end (Grafana, Power BI,
a web app or an AF display) without changes to the library.
