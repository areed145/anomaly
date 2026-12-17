"""Root-cause hints for detected events.

Deterministic evidence first, LLM narrative optional:

* :func:`tag_deviations` - for every tag, how far it moved during the event
  versus a pre-event baseline (robust z), its direction, and *when it first
  deviated*. The earliest movers are often the cause; later movers effects.
* :func:`diagnose` - per event: first movers, largest deviations, detector
  contributions (PCA SPE contributions, broken correlation pairs, proxy
  residual, failing sensor in a fusion group), the operating regime, and any
  matching fault signatures from an asset template.
* :func:`narrate` - optional: hand the evidence to Claude for a ranked list of
  hypotheses and the field checks that would confirm each. Needs the
  ``anthropic`` package and credentials (``ant auth login`` or
  ``ANTHROPIC_API_KEY``). The evidence, not raw data, is sent.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from .utils import robust_location_scale


def tag_deviations(df: pd.DataFrame, start: Any, end: Any, baseline: Any = None, z_first: float = 3.0,
                   lookback: Any = None) -> pd.DataFrame:
    """Deviation of each column during [start, end] vs. a baseline window before ``start``.

    ``baseline`` defaults to 3x the event length (at least 1 h on time data);
    ``lookback`` (default = event length) is how far before ``start`` to search
    for the first deviation, since causes often lead the alarm.
    """
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    dur = max(end - start, pd.Timedelta("10min"))
    base_len = pd.Timedelta(baseline) if baseline is not None else max(3 * dur, pd.Timedelta("1h"))
    look = pd.Timedelta(lookback) if lookback is not None else dur
    base = df[(df.index >= start - look - base_len) & (df.index < start - look)]
    win = df[(df.index >= start - look) & (df.index <= end)]
    ev = df[(df.index >= start) & (df.index <= end)]
    rows = []
    for c in df.columns:
        b = base[c].dropna()
        if len(b) < 5 or ev[c].dropna().empty:
            continue
        loc, sc = robust_location_scale(b.to_numpy())
        z_ev = (ev[c] - loc) / sc
        peak_i = z_ev.abs().idxmax()
        zw = ((win[c] - loc) / sc).abs()
        first = zw[zw > z_first].index.min() if (zw > z_first).any() else pd.NaT
        rows.append({"tag": c, "baseline": loc, "baseline_sd": sc, "event_mean": float(ev[c].mean()),
                     "z_mean": float(z_ev.mean()), "z_peak": float(z_ev.loc[peak_i]),
                     "direction": "up" if z_ev.mean() > 0 else "down", "first_deviation": first})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["abs_z"] = out["z_mean"].abs()
    return out.sort_values(["first_deviation", "abs_z"], ascending=[True, False], na_position="last") \
        .reset_index(drop=True)


def _contrib(explain: Any, start: Any, end: Any, top: int = 5) -> dict[str, float] | None:
    if not isinstance(explain, pd.DataFrame):
        return None
    seg = explain.loc[start:end].select_dtypes("number")
    if seg.empty:
        return None
    if {"actual", "expected", "residual"} <= set(seg.columns):
        return {"proxy_residual_mean": float(seg["residual"].mean()),
                "proxy_expected_mean": float(seg["expected"].mean()),
                "proxy_actual_mean": float(seg["actual"].mean())}
    seg = seg.drop(columns=[c for c in ("fused", "regime", "novelty") if c in seg], errors="ignore")
    m = seg.abs().mean().sort_values(ascending=False).head(top)
    return {str(k): float(v) for k, v in m.items() if np.isfinite(v)}


def diagnose(df: pd.DataFrame, events: pd.DataFrame, explain: Any = None, regimes: pd.Series | None = None,
             signatures: list[dict] | None = None, monitor: str | None = None, max_events: int = 20) -> list[dict]:
    """Evidence bundle for each event (most severe first)."""
    out = []
    if events is None or events.empty:
        return out
    evs = events.sort_values("peak_score", ascending=False).head(max_events)
    for _, e in evs.iterrows():
        dev = tag_deviations(df, e["start"], e["end"])
        finding: dict[str, Any] = {
            "monitor": monitor,
            "start": str(e["start"]), "end": str(e["end"]), "peak_score": float(e["peak_score"]),
            "first_movers": [], "largest_deviations": [],
        }
        if not dev.empty:
            fm = dev.dropna(subset=["first_deviation"]).head(3)
            finding["first_movers"] = [{"tag": r.tag, "first_deviation": str(r.first_deviation),
                                        "direction": r.direction, "z": round(r.z_mean, 2)} for r in fm.itertuples()]
            big = dev.sort_values("abs_z", ascending=False).head(5)
            finding["largest_deviations"] = [{"tag": r.tag, "direction": r.direction, "z": round(r.z_mean, 2),
                                              "baseline": round(r.baseline, 4), "event_mean": round(r.event_mean, 4)}
                                             for r in big.itertuples()]
        c = _contrib(explain, e["start"], e["end"])
        if c:
            finding["detector_contributions"] = c
        if regimes is not None:
            seg = regimes.loc[e["start"] : e["end"]]
            if len(seg):
                finding["regime"] = int(seg.mode().iloc[0])
                before = regimes.loc[: e["start"]].iloc[-50:-1]
                if len(before) and int(before.mode().iloc[0]) != finding["regime"]:
                    finding["regime_change_near_event"] = True
        if signatures:
            finding["signature_matches"] = match_signatures(finding, signatures)
        out.append(finding)
    return out


def match_signatures(finding: dict, signatures: list[dict], min_score: float = 0.5) -> list[dict]:
    """Score template fault signatures against an event's evidence.

    A signature is ``{"name", "monitors": [...], "up": [...], "down": [...], "steady": [...], "checks": [...]}``;
    each listed condition that holds adds to its score (fraction matched).
    """
    dev = {d["tag"]: d for d in finding.get("largest_deviations", [])}
    allz = {d["tag"]: d["z"] for d in finding.get("largest_deviations", [])}
    allz.update({d["tag"]: d["z"] for d in finding.get("first_movers", [])})
    res = []
    for sig in signatures:
        conds, hits = 0, 0
        if sig.get("monitors"):  # any of the listed monitors counts as one condition
            conds += 1
            hits += int(finding.get("monitor") in sig["monitors"])
        for t in sig.get("up", []):
            conds += 1
            hits += int(t in dev and dev[t]["direction"] == "up" and abs(dev[t]["z"]) >= 2)
        for t in sig.get("down", []):
            conds += 1
            hits += int(t in dev and dev[t]["direction"] == "down" and abs(dev[t]["z"]) >= 2)
        for t in sig.get("steady", []):
            conds += 1
            hits += int(abs(allz.get(t, 0.0)) < 2)
        score = hits / conds if conds else 0.0
        if score >= min_score:
            res.append({"name": sig["name"], "score": round(score, 2), "checks": sig.get("checks", [])})
    return sorted(res, key=lambda r: -r["score"])


NARRATIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "hypotheses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "cause": {"type": "string"},
                    "likelihood": {"type": "string", "enum": ["high", "medium", "low"]},
                    "evidence": {"type": "string"},
                    "checks": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["cause", "likelihood", "evidence", "checks"],
                "additionalProperties": False,
            },
        },
        "urgency": {"type": "string", "enum": ["immediate", "soon", "monitor", "none"]},
        "data_quality_concern": {"type": "boolean"},
    },
    "required": ["summary", "hypotheses", "urgency", "data_quality_concern"],
    "additionalProperties": False,
}

_SYSTEM = (
    "You are a senior reliability and process engineer for oil & gas and industrial operations. You receive "
    "statistical evidence about an anomaly on an asset (which tags moved first, by how much, which learned "
    "relationships broke, operating regime, matching fault signatures). Rank plausible root causes, separating "
    "instrumentation/data problems from real process or equipment problems. Be specific to the asset type, cite "
    "the evidence for each hypothesis, and give concrete field or data checks that would confirm or rule it out. "
    "Do not invent measurements that are not in the evidence. If the evidence is weak, say so."
)


def narrate(findings: list[dict] | dict, context: dict | None = None, model: str = "claude-opus-5-5",
            client: Any = None, effort: str = "medium") -> dict:
    """Ask Claude to turn evidence into ranked root-cause hypotheses (structured JSON).

    ``context`` can carry asset type, tag descriptions, units, recent work orders -
    anything an engineer would want. Returns the parsed JSON (see ``NARRATIVE_SCHEMA``).
    """
    import anthropic

    client = client or anthropic.Anthropic()
    payload = {"context": context or {}, "findings": findings}
    response = client.messages.create(
        model=model,
        max_tokens=16000,
        system=_SYSTEM,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": NARRATIVE_SCHEMA}},
        messages=[{"role": "user", "content": "Evidence:\n" + json.dumps(payload, default=str, indent=1)}],
    )
    if response.stop_reason == "refusal":
        return {"summary": "Model declined to answer.", "hypotheses": [], "urgency": "none",
                "data_quality_concern": False}
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
