# REST API

`sigint serve` starts a FastAPI service. It documents itself: open `/docs` on a running service for the page
below, in the Sigint colours, where every endpoint can be tried from the browser. Endpoints are grouped by
area, and each one says which `sigint` function it wraps.

![Swagger UI for the Sigint service](../assets/screens/api-overview.png?v=3)

## Run it

=== "Local"

    ```bash
    pip install -e ".[service]"
    sigint serve --port 8000
    # open http://localhost:8000/docs
    ```

=== "Docker"

    ```bash
    docker compose up -d      # service on :8000 with Redis for monitor state
    ```

=== "Behind another app"

    ```bash
    uvicorn sigint.service.app:app --host 0.0.0.0 --port 8000 --workers 4
    ```

| Setting | Default | Meaning |
|---|---|---|
| `SIGINT_STATE_URL` | `sqlite:///sigint_state.db` | Where monitor state lives: `sqlite:///`, `file:///`, `redis://`, `memory://` |
| `SIGINT_API_KEY` | not set | When set, every request must send it in the `X-API-Key` header |

## Try an endpoint

The health endpoint takes what is known about each entity (open alerts, condition indices, forecasts, data quality,
trips) and returns a 0 to 100 score with its reasons. Roll-ups score a pad, station or field from its members.

```bash
curl -s localhost:8000/entities/health -H 'Content-Type: application/json' -d '{
  "entities": [
    {"entity": "GL-01", "indices": {"casing drop": {"value": 80, "good": 10, "bad": 90}}},
    {"entity": "GL-02", "availability": {"trips": 0, "uptime": 1.0}}
  ],
  "rollups": {"PAD-1": ["GL-01", "GL-02"]}
}'
```

The response to that request in `/docs`:

![Response body of POST /entities/health](../assets/screens/api-entity-health.png?v=3)

Each entity comes back with `score`, `grade`, `confidence` and a `factors` list, worst first, so a caller can show
the top reason without parsing anything. See [Health scores](../use-cases/28-health-scores.md).

## Endpoints

The [REST reference](../reference/rest.md) lists every endpoint. The ones most apps start with:

| Endpoint | Use it to |
|---|---|
| `POST /monitors` then `POST /monitors/{id}/process` | Keep a fitted monitor and score each new batch of data |
| `POST /detect` | Score data once, without keeping state |
| `POST /forecast` | Get time to an alarm set point with a band |
| `POST /entities/health` | Score and rank equipment, wells or facilities |
| `POST /metadata/qc` | Check an AF mapping before building monitors |
| `WS /monitors/{id}/ws` | Push points one at a time and get events back |
