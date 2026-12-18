"""Shared helpers for the examples: where the data comes from, printing, and scoring against scenario truth.

Every example takes its time series from a simulated historian when asked to:

    python examples/14_esp_wells.py --source pi     # a simulated PI Web API: AF database + PI data archive
    python examples/14_esp_wells.py --source adx    # a simulated ADX / Fabric Eventhouse: time-series + AF tables
    SIGINT_DEMO_SOURCE=adx python examples/14_esp_wells.py

Without it the scenario's frame is used directly. See :func:`connect`.
"""

from __future__ import annotations

import dataclasses
import os
import sys
import time
import warnings

import pandas as pd

warnings.filterwarnings("ignore")
pd.set_option("display.width", 200)
pd.set_option("display.max_colwidth", 80)


SOURCES = ("frame", "pi", "adx")


def demo_source() -> str:
    """``--source pi|adx|frame`` on the command line, else ``SIGINT_DEMO_SOURCE``, else ``frame``."""
    args = sys.argv[1:]
    val = None
    for i, a in enumerate(args):
        if a == "--source" and i + 1 < len(args):
            val = args[i + 1]
        elif a.startswith("--source="):
            val = a.split("=", 1)[1]
    val = (val or os.environ.get("SIGINT_DEMO_SOURCE") or "frame").lower()
    if val not in SOURCES:
        raise SystemExit(f"--source must be one of {', '.join(SOURCES)}, not {val!r}")
    return val


def _flat_hierarchy(scn, columns: list[str]) -> pd.DataFrame:
    """The scenario's AF hierarchy, or one made from the tag names (``ASSET.attribute``) when it has none."""
    h = scn.hierarchy()
    if len(h):
        h = h[h["tag"].astype(str).isin(columns)]
        cols = [c for c in ("element", "template", "attribute", "tag") if c in h]
        h = h[cols].assign(**({} if "template" in h else {"template": ""}))
    rows = []
    for c in columns:  # tags AF doesn't cover (facility totals, ...) become elements named from the tag
        if len(h) and str(c) in set(h["tag"].astype(str)):
            continue
        el, _, attr = str(c).partition(".")
        rows.append({"element": el if attr else scn.name, "template": "", "attribute": attr or el, "tag": str(c)})
    return pd.concat([h, pd.DataFrame(rows)], ignore_index=True) if len(h) and rows else (h if len(h) else
                                                                                         pd.DataFrame(rows))


def connect(scn, source: str | None = None):
    """The scenario with its time series (and AF hierarchy, if it has one) read back through a connector.

    ``pi``: the data is loaded into a PI Web API simulator (an AF database named after the scenario, with one
    element per asset and one PI point per tag) and read with :class:`~sigint.runner.PISource`, so it comes back as
    PI recorded values: UTC, gaps where nothing was archived. ``adx``: the same through the ADX simulator and
    :class:`~sigint.connectors.kusto.KustoSource`. Non-numeric columns (batch ids) are kept from the frame.
    Both simulators run in this process; nothing listens on a port.
    """
    mode = source or demo_source()
    if mode == "frame":
        return scn
    t_start = time.time()
    d = scn.data
    num = [c for c in d.columns if d[c].dtype.kind in "fiub"]
    other = [c for c in d.columns if c not in num]
    hier = _flat_hierarchy(scn, num)
    idx = pd.DatetimeIndex(d.index)
    naive = idx.tz is None
    utc = idx.tz_localize("UTC") if naive else idx.tz_convert("UTC")
    frame = d[num].set_axis(utc)
    end = utc.max()

    def clock():  # the simulators' "now": the end of the scenario, so all of it is archived
        return end

    if mode == "pi":
        from fastapi.testclient import TestClient

        from sigint.connectors.pi_sim import PISimulator
        from sigint.connectors.pi_webapi import PIWebAPIClient
        from sigint.runner import PISource

        sim = PISimulator(frame, hier, af_server="SIGINT-AF", database=scn.name, data_server="SIGINT-DA",
                          clock=clock)
        src = PISource(client=PIWebAPIClient("http://sim/piwebapi", session=TestClient(sim.app())))
        h2 = src.hierarchy(f"\\\\SIGINT-AF\\{scn.name}")
        back = {t: t.split("\\", 3)[-1] for t in h2["tag"]}  # \\SIGINT-DA\TAG -> TAG
        what = "PI Web API (AF + data archive)"
    else:
        from sigint.connectors.kusto import KustoSource
        from sigint.connectors.kusto_sim import KustoSimulator
        from sigint.runner import KustoTimeSeries

        ks = KustoSource("https://sim.kusto.windows.net", scn.name,
                         client=KustoSimulator(frame, hier, database=scn.name, clock=clock))
        src = KustoTimeSeries(source=ks)
        h2 = ks.hierarchy()
        back = {t: t for t in h2["tag"]}
        what = "ADX (time-series + AF tables)"
    got = src.read(list(h2["tag"]), utc.min(), utc.max()).rename(columns=back)
    got = got[[c for c in num if c in got.columns]]
    for c in got.columns:  # an integer point (a phase or step number) reads back whole: keep it an integer
        if d[c].dtype.kind in "iu" and got[c].notna().all() and (got[c] % 1 == 0).all():
            got[c] = got[c].astype(d[c].dtype)
    if naive:
        got.index = got.index.tz_convert(None)
    got.index = got.index.astype(idx.dtype)
    got.index.name = d.index.name
    if other:
        got = got.join(d[other], how="left")
    meta = dict(scn.meta)
    if len(scn.hierarchy()):  # the AF hierarchy as read back, limited to what the scenario's AF had
        h3 = h2.assign(tag=h2["tag"].map(back))[["element", "template", "attribute", "tag"]]
        meta["hierarchy"] = h3[h3["tag"].isin(set(scn.hierarchy()["tag"].astype(str)))].reset_index(drop=True)
    print(f"[data] {scn.name}: {got.shape[1]} tags × {len(got):,} rows read from a simulated {what} "
          f"in {time.time() - t_start:.1f}s" + (f"; {', '.join(other)} kept from the frame" if other else ""))
    return dataclasses.replace(scn, data=got, meta=meta)


def header(title: str) -> None:
    print("\n" + "=" * len(title) + f"\n{title}\n" + "=" * len(title))


def merge_events(frames: dict[str, pd.DataFrame], tag_of=None) -> pd.DataFrame:
    """Concatenate per-monitor event tables with a ``monitor`` column (and ``tag`` = ``tag_of(monitor)``)."""
    out = [f.assign(monitor=k, **({"tag": tag_of(k)} if tag_of else {})) for k, f in frames.items()
           if f is not None and len(f)]
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["start", "end", "monitor"])


def score(scn, events: pd.DataFrame, after=None, tolerance: str = "1h", only: list[str] | None = None) -> dict:
    """Print an event-level scorecard against the scenario truth and return it.

    ``only`` restricts the truth to these event ids (when an example covers part of a scenario)."""
    if only is not None:
        import dataclasses

        scn = dataclasses.replace(scn, truth=scn.truth[scn.truth["id"].isin(only)].reset_index(drop=True))
    ev = scn.evaluate(events, after=after, tolerance=tolerance)
    t = ev["table"].copy()
    t["delay"] = pd.to_timedelta(t["delay"]).dt.round("1s").astype(str).str.replace("0 days ", "", regex=False)
    print(t.to_string(index=False))
    print(f"-> fault/data recall {ev['recall']:.0%}; detections overlapping nothing: {ev['false_events']}; "
          f"planned changes alarmed: {ev['operational_alarmed'] or 'none'}")
    return ev
