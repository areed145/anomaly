"""Shared helpers for the examples (printing and scoring against scenario truth)."""

from __future__ import annotations

import warnings

import pandas as pd

warnings.filterwarnings("ignore")
pd.set_option("display.width", 200)
pd.set_option("display.max_colwidth", 80)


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
