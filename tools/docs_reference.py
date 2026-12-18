"""Generate the reference pages (detectors, REST endpoints, asset templates) from the code.

Run from the repository root:  python tools/docs_reference.py
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "docs" / "reference"


def _cell(x) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def detectors():
    from sigint.registry import describe_detectors

    rows = describe_detectors()
    out = ["# Detectors", "", "Every detector can be named in a pipeline config (`{\"name\": ..., \"params\": {...}}`), "
           "over REST and from MCP. Generated from the registry by `tools/docs_reference.py`.", "",
           "| Name | Kind | Tags | What it finds |", "|---|---|---|---|"]
    for d in rows:
        out.append(f"| `{d['name']}` | {d['kind']} | {'multi' if d['multivariate'] else 'one'} | {_cell(d['summary'])} |")
    out += ["", "## Parameters", ""]
    for d in rows:
        ps = ", ".join(f"`{k}={v!r}`" for k, v in d["params"].items()) or "none"
        out += [f"### `{d['name']}`", "", _cell(d["summary"]), "", f"Parameters: {ps}", ""]
    (REF / "detectors.md").write_text("\n".join(out) + "\n")


def rest():
    import os

    os.environ.pop("SIGINT_NO_APP", None)
    from sigint.service.api_docs import DATA_FORMATS, ENDPOINTS, TAGS
    from sigint.service.app import create_app

    spec = create_app().openapi()
    out = ["# REST endpoints", "", "The service is `sigint serve` (or the Docker image). Interactive documentation is at "
           "`/docs` on a running service; see [the API screen](../screens/api.md). If `SIGINT_API_KEY` is set, send it "
           "as `X-API-Key`. Each endpoint wraps a function of the `sigint` package, named below. Generated from the "
           "OpenAPI spec by `tools/docs_reference.py`.", "", "## Data in requests", "", DATA_FORMATS.strip(), ""]
    ops = []
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            key = f"{method.upper()} {path.replace('{series_id:path}', '{series_id}')}"
            ops.append((op["tags"][0], key, op))
    for tag in TAGS:
        rows = [o for o in ops if o[0] == tag["name"]]
        if not rows:
            continue
        out += [f"## {tag['name']}", "", tag["description"], "", "| Method | Path | What it does | Wraps |", "|---|---|---|---|"]
        for _, key, op in rows:
            method, path = key.split(" ", 1)
            wraps = ENDPOINTS[key]["wraps"]
            out.append(f"| `{method}` | `{path}` | {_cell(op['summary'])} | {f'`{wraps}`' if wraps else ''} |")
        out.append("")
        for _, key, op in rows:
            body = op["description"].split("\n\n", 1)[-1] if ENDPOINTS[key]["wraps"] else op["description"]
            out += [f"### `{key}`", ""]
            if ENDPOINTS[key]["wraps"]:
                out += [f"Wraps `{ENDPOINTS[key]['wraps']}`.", ""]
            out += [body.strip(), ""]
    out += ["The websocket `/monitors/{series_id}/ws` streams samples in and scores out for streaming detectors.", ""]
    out += _ops_section()
    (REF / "rest.md").write_text("\n".join(out) + "\n")


def _ops_section() -> list[str]:
    """The ``/ops`` operations API that ``sigint serve`` adds: the console's calls, as JSON."""
    import tempfile

    from sigint.headless import build

    with tempfile.TemporaryDirectory() as tmp:
        spec = build(f"sqlite:///{tmp}/s.db").app.openapi()
    out = ["## Operations (`/ops`)", "",
           "`sigint serve` adds the operations API: the same calls the console makes, as JSON, for scripts and CI, and "
           "for the console itself with `sigint --connect URL`; `sigint ops <action>` runs the same calls from a shell. "
           "Each route is one method of `sigint.ops.Ops`, the "
           "layer the console and the diagnostics UI draw from, so all three read the same state the same way. "
           "Onboarding runs as a background job: `POST /ops/onboard` returns `{\"job\": id}`; poll `GET /ops/jobs/{id}` "
           "until `state` is `done` (the result is in `result`) or `failed` (`error`). Errors are 404 for an unknown "
           "asset, event, job or view, 409 when there is nothing to act on (no data, an expired plan) and 422 for a bad "
           "value. See [scripting](../getting-started/cli.md#scripts-and-ci).", "",
           "| Method | Path | What it does |", "|---|---|---|"]
    for path, methods in spec["paths"].items():
        if not path.startswith("/ops/"):
            continue
        for method, op in methods.items():
            out.append(f"| `{method.upper()}` | `{path}` | {_cell(op.get('summary', ''))} |")
    return out + [""]


def templates():
    from sigint.templates import TEMPLATES

    out = ["# Asset templates", "", "A template knows an asset type: the roles its tags play, signals derived from them, "
           "the monitors and forecasts to run, and the fault signatures used for root-cause hints. Map your tags to "
           "roles once per AF element template. Generated by `tools/docs_reference.py`.", ""]
    for name, t in TEMPLATES.items():
        out += [f"## `{name}`", "", t["description"], "",
                f"- **Roles:** {', '.join(f'`{r}`' for r in t['roles'])} (required: "
                f"{', '.join(f'`{r}`' for r in t['required'])})"]
        if t.get("derived"):
            out.append(f"- **Derived:** {', '.join(f'`{r}`' for r in t['derived'])}")
        if t.get("operating"):
            out.append(f"- **Running when:** `{t['operating']}`")
        out.append(f"- **Monitors:** {', '.join(f'`{m}`' for m in t['monitors'])}")
        if t.get("forecasts"):
            out.append(f"- **Forecasts:** {', '.join(f'`{m}`' for m in t['forecasts'])}")
        out += ["", "| Signature | Looks like | Check |", "|---|---|---|"]
        for s in t.get("signatures", []):
            look = "; ".join(f"{k} {', '.join(s[k])}" for k in ("up", "down", "steady") if s.get(k))
            if s.get("monitors"):
                look = (look + "; " if look else "") + "monitor " + ", ".join(s["monitors"])
            out.append(f"| {_cell(s['name'])} | {_cell(look)} | {_cell('; '.join(s.get('checks', [])))} |")
        out.append("")
    (REF / "templates.md").write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    REF.mkdir(parents=True, exist_ok=True)
    detectors()
    rest()
    templates()
    print("wrote", ", ".join(p.name for p in sorted(REF.glob("*.md"))))
