"""Entity health scores: one 0-100 number per equipment item, well or facility, with the reasons behind it.

A health score is a summary for people and dashboards, built from whatever is known about an entity:

* **alerts**: open alerts and their severity, plus recent closed ones (a short memory);
* **indices**: derived health indices against a good and a bad level (efficiency, filter K, vibration, approach);
* **forecasts**: time until a limit is reached (``remaining_life``, ``setpoint_forecast``) within a horizon;
* **data quality**: the share of the entity's tags that are stale, flat, missing or failing metadata QC;
* **availability**: trips and downtime over a recent window.

Each input becomes a *penalty* from 0 to 100. Penalties combine like independent risks,
``100 * (1 - prod(1 - p / 100))``, so one serious problem dominates, several small ones add up, and the score never
goes below zero. The result keeps every factor with its penalty and a sentence, so the score can always be
explained. Missing inputs are not guessed: they lower ``confidence`` instead.

``rollup_health`` combines children into a parent (well -> pad -> field, unit -> station): a weighted mean of the
children, but never more than ``worst child + max_gap`` so one critical well still shows at the field level.

This is a ranking and triage aid. The penalties are defaults chosen to be sensible, not calibrated failure
probabilities; tune ``weights`` per site.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

GRADES = [(80.0, "good"), (60.0, "watch"), (40.0, "poor"), (-1.0, "critical")]

DEFAULT_WEIGHTS: dict[str, float] = {
    # alerts
    "alert_low": 10.0, "alert_medium": 25.0, "alert_high": 45.0,
    "recent_alert": 4.0, "recent_alert_cap": 15.0,
    # indices: penalty when an index reaches its bad level
    "index_max": 40.0,
    # forecasts: penalty when the limit is reached now; falls linearly to 0 at the horizon
    "forecast_max": 50.0,
    # data quality: penalty when every tag is bad
    "data_max": 30.0,
    # availability
    "trip": 8.0, "trip_cap": 30.0, "downtime_max": 30.0,
}


@dataclass
class HealthFactor:
    name: str
    kind: str  # alert | index | forecast | data_quality | availability
    penalty: float
    detail: str
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HealthScore:
    entity: str
    score: float
    grade: str
    confidence: float
    factors: list[HealthFactor] = field(default_factory=list)
    as_of: str | None = None

    @property
    def top_reason(self) -> str:
        f = max(self.factors, key=lambda x: x.penalty, default=None)
        return f.detail if f is not None and f.penalty > 0 else "no known issues"

    def to_dict(self) -> dict[str, Any]:
        return {"entity": self.entity, "score": round(self.score, 1), "grade": self.grade,
                "confidence": round(self.confidence, 2), "top_reason": self.top_reason, "as_of": self.as_of,
                "factors": [f.to_dict() for f in sorted(self.factors, key=lambda x: -x.penalty)]}


def grade_of(score: float) -> str:
    for lo, name in GRADES:
        if score >= lo:
            return name
    return "critical"


def combine(penalties: Iterable[float]) -> float:
    """Combine penalties (0-100) like independent risks; the result is a penalty 0-100."""
    keep = np.array([min(max(float(p), 0.0), 100.0) for p in penalties], dtype=float)
    if keep.size == 0:
        return 0.0
    return float(100.0 * (1.0 - np.prod(1.0 - keep / 100.0)))


def _ts(x: Any) -> pd.Timestamp | None:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return None
    try:
        t = pd.Timestamp(x)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(t) else t


def _alert_factors(alerts: Any, as_of: pd.Timestamp | None, recent: pd.Timedelta, w: dict) -> list[HealthFactor]:
    if alerts is None:
        return []
    rows = alerts.to_dict("records") if isinstance(alerts, pd.DataFrame) else [
        a.to_dict() if hasattr(a, "to_dict") else dict(a) for a in alerts]
    out, recent_pen = [], 0.0
    for a in rows:
        sev = str(a.get("severity", "medium"))
        name = str(a.get("message") or a.get("source") or a.get("kind") or "alert")
        end = _ts(a.get("end"))
        is_open = a.get("transition") != "close" and (end is None or (as_of is not None and end >= as_of))
        if is_open:
            out.append(HealthFactor(name=f"alert: {a.get('kind', 'anomaly')}", kind="alert",
                                    penalty=w.get(f"alert_{sev}", w["alert_medium"]),
                                    detail=f"open {sev} alert: {name}", value=sev))
        elif as_of is None or end is None or as_of - end <= recent:
            recent_pen += w["recent_alert"]
    if recent_pen:
        n = int(round(recent_pen / w["recent_alert"]))
        out.append(HealthFactor(name="recent alerts", kind="alert", penalty=min(recent_pen, w["recent_alert_cap"]),
                                detail=f"{n} alert(s) closed in the last {recent.days or recent} days", value=n))
    return out


def _index_factors(indices: Mapping[str, Any] | None, w: dict) -> list[HealthFactor]:
    """``indices``: name -> {"value", "good", "bad"} (or a tuple). Penalty rises linearly from good to bad."""
    out = []
    for name, spec in (indices or {}).items():
        if isinstance(spec, Mapping):
            v, good, bad = spec.get("value"), spec.get("good"), spec.get("bad")
            weight, unit = spec.get("weight", 1.0), spec.get("unit", "")
        else:
            v, good, bad = spec[:3]
            weight, unit = (spec[3] if len(spec) > 3 else 1.0), ""
        if v is None or not np.isfinite(float(v)) or good == bad:
            continue
        frac = float(np.clip((float(v) - good) / (bad - good), 0.0, 1.0))
        pen = frac * w["index_max"] * float(weight)
        out.append(HealthFactor(name=name, kind="index", penalty=pen, value=float(v),
                                detail=(f"{name} {float(v):.3g}{unit} ({frac:.0%} of the way from good {good:g} "
                                        f"to bad {bad:g})")))
    return out


def _forecast_factors(forecasts: Mapping[str, Any] | None, horizon_days: float, w: dict) -> list[HealthFactor]:
    """``forecasts``: name -> a ``remaining_life`` result, or {"days": ..} / {"p_within_horizon": ..}."""
    out = []
    for name, f in (forecasts or {}).items():
        f = dict(f or {})
        status = f.get("status")
        if status == "exceeded":
            out.append(HealthFactor(name=name, kind="forecast", penalty=w["forecast_max"], value=0.0,
                                    detail=f"{name}: limit already exceeded"))
            continue
        if "p_within_horizon" in f and f["p_within_horizon"] is not None:
            p = float(f["p_within_horizon"])
            out.append(HealthFactor(name=name, kind="forecast", penalty=p * w["forecast_max"], value=p,
                                    detail=f"{name}: {p:.0%} chance of reaching the limit within the horizon"))
            continue
        days = f.get("rul_days", f.get("days"))
        if days is None or status in ("stable", "insufficient_data") or not np.isfinite(float(days)):
            continue
        days = float(days)
        frac = float(np.clip(1.0 - days / horizon_days, 0.0, 1.0))
        band = ""
        if f.get("rul_days_low") is not None and f.get("rul_days_high") is not None:
            band = f" (band {float(f['rul_days_low']):.1f}-{float(f['rul_days_high']):.1f})"
        out.append(HealthFactor(name=name, kind="forecast", penalty=frac * w["forecast_max"], value=days,
                                detail=f"{name}: limit in {days:.1f} days{band}"))
    return out


def _data_factors(data_quality: Any, w: dict) -> tuple[list[HealthFactor], float]:
    """``data_quality``: fraction of tags that are bad (0-1), or {"bad": n, "total": m, "issues": [...]}."""
    if data_quality is None:
        return [], 0.75
    if isinstance(data_quality, Mapping):
        total = max(int(data_quality.get("total", 0)), 1)
        bad = float(data_quality.get("bad", 0))
        frac = bad / total
        issues = data_quality.get("issues") or []
        detail = f"{int(bad)} of {total} tags bad" + (f": {', '.join(map(str, issues[:3]))}" if issues else "")
    else:
        frac = float(data_quality)
        detail = f"{frac:.0%} of tags bad"
    frac = float(np.clip(frac, 0.0, 1.0))
    f = [HealthFactor(name="data quality", kind="data_quality", penalty=frac * w["data_max"], value=frac,
                      detail=detail)] if frac > 0 else []
    return f, 1.0 - 0.6 * frac


def _availability_factors(availability: Mapping[str, Any] | None, w: dict) -> list[HealthFactor]:
    """``availability``: {"trips": n, "uptime": 0-1, "window": "30D"}."""
    if not availability:
        return []
    out = []
    win = availability.get("window", "30D")
    trips = int(availability.get("trips", 0) or 0)
    if trips:
        out.append(HealthFactor(name="trips", kind="availability", penalty=min(trips * w["trip"], w["trip_cap"]),
                                value=trips, detail=f"{trips} trip(s) in the last {win}"))
    up = availability.get("uptime")
    if up is not None and float(up) < 0.99:
        pen = float(np.clip((0.99 - float(up)) / 0.29, 0.0, 1.0)) * w["downtime_max"]
        out.append(HealthFactor(name="uptime", kind="availability", penalty=pen, value=float(up),
                                detail=f"uptime {float(up):.0%} over the last {win}"))
    return out


def health_score(entity: str, *, alerts: Any = None, indices: Mapping[str, Any] | None = None,
                 forecasts: Mapping[str, Any] | None = None, data_quality: Any = None,
                 availability: Mapping[str, Any] | None = None, as_of: Any = None, horizon_days: float = 30.0,
                 recent: Any = "7D", weights: Mapping[str, float] | None = None) -> HealthScore:
    """Score one entity from whatever is known about it. Every argument is optional.

    ``alerts`` is a list of :class:`~anomaly.alerts.Alert` (or dicts, or a DataFrame) with ``severity``,
    ``transition``/``end``; ``indices`` maps a name to ``{"value", "good", "bad"}``; ``forecasts`` maps a name to a
    ``remaining_life`` result; ``data_quality`` is the bad-tag fraction or ``{"bad", "total", "issues"}``;
    ``availability`` is ``{"trips", "uptime", "window"}``.

    ``confidence`` (0-1) says how much of that was supplied and how trustworthy the data is: an entity with no
    inputs scores 100 with low confidence, not "healthy".
    """
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    t = _ts(as_of)
    factors = _alert_factors(alerts, t, pd.Timedelta(recent), w)
    factors += _index_factors(indices, w)
    factors += _forecast_factors(forecasts, horizon_days, w)
    dq, dq_conf = _data_factors(data_quality, w)
    factors += dq
    factors += _availability_factors(availability, w)
    supplied = sum(x is not None and (not hasattr(x, "__len__") or len(x) > 0)
                   for x in (alerts, indices, forecasts, availability))
    confidence = float(np.clip(dq_conf * (0.4 + 0.15 * supplied), 0.0, 1.0))
    score = 100.0 - combine(f.penalty for f in factors)
    return HealthScore(entity=entity, score=score, grade=grade_of(score), confidence=confidence, factors=factors,
                       as_of=None if t is None else t.isoformat())


def rollup_health(children: Mapping[str, HealthScore | Mapping[str, Any]], parent: str,
                  weights: Mapping[str, float] | None = None, max_gap: float = 25.0) -> HealthScore:
    """Combine child scores into a parent: weighted mean, capped at ``worst child + max_gap``.

    ``weights`` (for example production rate or criticality) default to equal. The parent's factors are its children,
    so the explanation reads "GL-07 is poor: valve stuck open".
    """
    kids = {k: (v if isinstance(v, HealthScore) else HealthScore(**{
        "entity": v.get("entity", k), "score": float(v["score"]), "grade": v.get("grade", grade_of(float(v["score"]))),
        "confidence": float(v.get("confidence", 0.5)), "factors": [], "as_of": v.get("as_of")}))
        for k, v in children.items()}
    if not kids:
        return HealthScore(entity=parent, score=100.0, grade="good", confidence=0.0)
    wt = np.array([float((weights or {}).get(k, 1.0)) for k in kids], dtype=float)
    sc = np.array([h.score for h in kids.values()], dtype=float)
    conf = np.array([h.confidence for h in kids.values()], dtype=float)
    mean = float(np.average(sc, weights=wt)) if wt.sum() > 0 else float(sc.mean())
    score = min(mean, float(sc.min()) + max_gap)
    factors = [HealthFactor(name=k, kind="child", penalty=100.0 - h.score, value=round(h.score, 1),
                            detail=f"{k} is {h.grade} ({h.score:.0f}): {h.top_reason}")
               for k, h in kids.items() if h.score < 100.0]
    return HealthScore(entity=parent, score=score, grade=grade_of(score),
                       confidence=float(np.average(conf, weights=wt)) if wt.sum() > 0 else float(conf.mean()),
                       factors=factors, as_of=max((h.as_of for h in kids.values() if h.as_of), default=None))


def health_table(scores: Iterable[HealthScore]) -> pd.DataFrame:
    """One row per entity, worst first: score, grade, confidence and the top reason."""
    rows = [{"entity": h.entity, "score": round(h.score, 1), "grade": h.grade, "confidence": round(h.confidence, 2),
             "top_reason": h.top_reason} for h in scores]
    return pd.DataFrame(rows).sort_values("score").reset_index(drop=True) if rows else pd.DataFrame(
        columns=["entity", "score", "grade", "confidence", "top_reason"])
