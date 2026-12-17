"""Command line interface: ``sigint <command>``."""

from __future__ import annotations

import argparse
import json
import sys


def _load_config(path: str | None, detector: str | None) -> dict:
    if path:
        import yaml

        with open(path) as f:
            return yaml.safe_load(f)
    return {"detector": detector or "robust_z"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sigint", description="Time series anomaly detection")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", help="run a pipeline over a CSV/Parquet file")
    d.add_argument("file")
    d.add_argument("--config", help="pipeline YAML/JSON")
    d.add_argument("--detector", help="detector name when no config is given")
    d.add_argument("--train-fraction", type=float, default=None)
    d.add_argument("--out", help="write scores/flags CSV here")
    d.add_argument("--state", help="state store URL; with --series-id runs incrementally (resumable)")
    d.add_argument("--series-id")

    p = sub.add_parser("profile", help="profile tags in a file")
    p.add_argument("file")

    sub.add_parser("list", help="list detectors")
    sub.add_parser("stability", help="list modules as stable, beta or experimental")

    s = sub.add_parser("serve", help="run the REST service")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--state", default=None, help="state store URL (env SIGINT_STATE_URL)")

    m = sub.add_parser("mcp", help="run the MCP server for agents")
    m.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8001)

    b = sub.add_parser("benchmark", help="run public benchmarks (downloads data on first use)")
    b.add_argument("--datasets", default="nab,skab",
                   help="comma list: tsbad_u, tsbad_m, tsbad_u_tuning, tsbad_m_tuning, ucr, tep, skab, nab, synthetic")
    b.add_argument("--detectors", default=None, help="comma list of suite names (default: all)")
    b.add_argument("--cache", default=None, help="data cache dir (default ~/.cache/sigint)")
    b.add_argument("--out", default="benchmark_results")
    b.add_argument("--limit", type=int, default=None, help="max series per dataset (quick runs)")
    b.add_argument("--check", default=None, help="baseline JSON; exit 1 if any score drops more than --tolerance")
    b.add_argument("--tolerance", type=float, default=0.02, help="allowed drop in a gated metric (default 0.02)")
    b.add_argument("--write-baseline", default=None, help="write the gated metrics of this run to a JSON file")

    a = ap.parse_args(argv)

    if a.cmd == "list":
        from .registry import describe_detectors

        for det in describe_detectors():
            print(f"{det['name']:24s} {det['kind']:9s} {'multi' if det['multivariate'] else 'uni  '}  {det['summary']}")
        return 0

    if a.cmd == "stability":
        from .stability import stability_table

        for r in stability_table().itertuples(index=False):
            print(f"{r.tier:13s} {r.module:34s} {r.why}")
        return 0

    if a.cmd == "profile":
        from .connectors.files import read_timeseries
        from .service.core import profile

        print(json.dumps(profile(read_timeseries(a.file)), indent=2, default=str))
        return 0

    if a.cmd == "detect":
        from .connectors.files import read_timeseries
        from .pipeline import Pipeline
        from .state import Monitor, make_store

        df = read_timeseries(a.file)
        cfg = _load_config(a.config, a.detector)
        if a.state and a.series_id:
            mon = Monitor(a.series_id, Pipeline.from_config(cfg), store=make_store(a.state))
            res = mon.process(df)
        else:
            pipe = Pipeline.from_config(cfg)
            if a.train_fraction:
                pipe.fit(df.iloc[: int(len(df) * a.train_fraction)])
            elif pipe.detector.requires_fit:
                pipe.fit(df)
            res = pipe.detect(df)
        ev = res.details.get("events", res.events())
        print(f"{int(res.any_flag.sum())} anomalous points, {len(ev)} events (threshold {res.threshold})")
        if len(ev):
            print(ev.to_string())
        if a.out:
            res.to_frame().to_csv(a.out)
        return 0

    if a.cmd == "serve":
        import os

        import uvicorn

        if a.state:
            os.environ["SIGINT_STATE_URL"] = a.state
        uvicorn.run("sigint.service.app:app", host=a.host, port=a.port)
        return 0

    if a.cmd == "mcp":
        from .service.mcp_server import main as mcp_main

        mcp_main(a.transport, a.host, a.port)
        return 0

    if a.cmd == "benchmark":
        from .benchmarks.run import run_cli

        return run_cli(a)
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
