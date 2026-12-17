# Screens

`sigint` is a library and a service first. It has two screens today, and four more are proposed here so the
outputs can be designed against before anyone builds a front end.

| Screen | Status | Who it's for |
|---|---|---|
| [Command line](../getting-started/cli.md) | Exists | Engineers trying it on an export, scheduled jobs |
| [REST API docs](api.md) at `/docs` | Exists | App developers, integrators |
| [Asset health board](proposed.md#asset-health-board) | Proposed | Operations, reliability engineers |
| [Alert detail](proposed.md#alert-detail) | Proposed | Whoever answers the alert |
| [Data-quality onboarding](proposed.md#data-quality-onboarding) | Proposed | Whoever sets up a new asset |
| [Asset registry](proposed.md#asset-registry) | Proposed | Whoever looks after what is monitored |

The proposed screens are a diagnostics console served by the service itself; results are forwarded to other
services, where people act on them. See [Building the screens](ui-plan.md) for the stack, the components and what is
still missing for production.

```mermaid
flowchart LR
  CLI[Command line] --> LIB[(sigint library)]
  API[REST API] --> LIB
  MCP[MCP server] --> LIB
  UI[Proposed screens] -->|calls| API
  AG[Agents] --> MCP
  LIB --> ST[(Monitor state)]
```

Every proposed screen reads only from endpoints that exist, so it can be built in any front end (Grafana, Power BI,
a web app or an AF display) without changes to the library.
