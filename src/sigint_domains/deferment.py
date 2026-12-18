"""Automated deferment (lost / deferred production) accounting.

Deferment = potential - actual, for every well, facility or field, attributed to a cause. Done by hand, it is
a daily spreadsheet that undercounts short events and has a large "other" bucket. Here:

* :func:`potential_rate` - the rate the asset could have made: a rolling high quantile of its own rate while
  unconstrained (tracks decline), or supplied (decline curve, well test, virtual well test).
* :func:`deferment_events` - periods where actual falls short of potential by more than ``min_loss`` for at least
  ``min_duration``, each with lost volume and an attributed **cause**: the cause signal (a boolean Series such as
  "compressor down", "well shut in", "header pressure high", "ESP tripped") that best overlaps the event, by
  priority. Planned causes (maintenance windows) are marked so planned and unplanned deferment are split.
* :func:`deferment_summary` - Pareto of lost volume by cause, planned vs unplanned, and the unexplained share
  (the number to drive down: losses nobody has a reason for).
* :func:`cause_signals` - common cause flags built from tags: equipment not running (from :func:`~sigint.
  discovery.infer_running` rules or status tags), pressure above a constraint, shut-in from tubing pressure.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from sigint.utils import to_events


def potential_rate(rate: pd.Series, window: str = "7D", q: float = 0.9, on: pd.Series | None = None,
                   freq: str = "1h", min_periods: int = 12, center: bool = False) -> pd.Series:
    """Rolling ``q`` quantile of the rate over ``window`` (only while ``on``), resampled to ``freq``.

    A trailing window (``center=False``) is what a live system can compute; ``center=True`` is better for
    after-the-fact accounting. Gaps (asset off for longer than the window) are forward-filled.
    """
    r = rate.resample(freq).mean()
    if on is not None:
        o = on.astype(float).resample(freq).mean().reindex(r.index) > 0.9
        r = r.where(o)
    pot = r.rolling(window, min_periods=min_periods, center=center).quantile(q) if not center else \
        r.rolling(int(pd.Timedelta(window) / pd.Timedelta(freq)), min_periods=min_periods, center=True).quantile(q)
    return pot.ffill()


def deferment_events(actual: pd.Series, potential: pd.Series, causes: dict[str, pd.Series] | None = None,
                     planned: list[str] | None = None, freq: str = "1h", min_loss: float = 0.05,
                     min_duration: str = "2h", merge_gap: str = "2h", rate_per: str = "1D",
                     min_overlap: float = 0.25, lead: str = "1h") -> pd.DataFrame:
    """Deferment events with lost volume and attributed cause.

    ``min_loss`` is a fraction of potential (0.05 = 5 % short). ``causes`` maps a name to a boolean Series (in
    priority order: the first cause overlapping at least ``min_overlap`` of the event - including ``lead``
    before its start, since causes precede effects - wins; otherwise the best overlap; otherwise
    ``"unexplained"``). ``rate_per`` is the rate unit's period (bbl/d -> ``"1D"``) so ``lost_volume`` is in barrels.
    """
    a = actual.resample(freq).mean()
    p = potential.reindex(a.index).ffill()
    short = (p - a).clip(lower=0)
    frac = short / p.where(p > 0)
    ev = to_events(frac > min_loss, frac, merge_gap=merge_gap, min_duration=min_duration)
    if ev.empty:
        return pd.DataFrame(columns=["start", "end", "duration", "lost_volume", "mean_loss_pct", "cause", "planned",
                                     "cause_overlap"])
    per_step = pd.Timedelta(freq) / pd.Timedelta(rate_per)
    cs = {k: v.astype(float).resample(freq).max().reindex(a.index).fillna(0) > 0.5 for k, v in (causes or {}).items()}
    rows = []
    for _, e in ev.iterrows():
        sl = slice(e["start"], e["end"])
        lost = float(short.loc[sl].sum() * per_step)
        best, best_ov, chosen = None, 0.0, None
        for name, c in cs.items():
            ov = float(c.loc[e["start"] - pd.Timedelta(lead): e["end"]].mean())
            if chosen is None and ov >= min_overlap:
                chosen = (name, ov)
            if ov > best_ov:
                best, best_ov = name, ov
        name, ov = chosen if chosen else ((best, best_ov) if best_ov > 0.05 else ("unexplained", 0.0))
        rows.append({"start": e["start"], "end": e["end"], "duration": e["end"] - e["start"], "lost_volume": lost,
                     "mean_loss_pct": float(100 * frac.loc[sl].mean()), "cause": name,
                     "planned": bool(planned and name in planned), "cause_overlap": round(ov, 2)})
    return pd.DataFrame(rows)


def deferment_summary(events: pd.DataFrame, potential_volume: float | None = None) -> dict[str, Any]:
    """Pareto by cause, planned / unplanned split and unexplained share."""
    if events.empty:
        return {"total_lost": 0.0, "by_cause": pd.DataFrame()}
    by = (events.groupby("cause").agg(lost_volume=("lost_volume", "sum"), events=("lost_volume", "size"),
                                      hours=("duration", lambda d: d.sum() / pd.Timedelta("1h")))
          .sort_values("lost_volume", ascending=False))
    tot = float(by["lost_volume"].sum())
    by["share_pct"] = 100 * by["lost_volume"] / tot
    by["cum_pct"] = by["share_pct"].cumsum()
    out = {"total_lost": tot, "by_cause": by,
           "planned_lost": float(events.loc[events["planned"], "lost_volume"].sum()),
           "unplanned_lost": float(events.loc[~events["planned"], "lost_volume"].sum()),
           "unexplained_pct": float(by.loc["unexplained", "share_pct"]) if "unexplained" in by.index else 0.0}
    if potential_volume:
        out["deferment_pct_of_potential"] = 100 * tot / potential_volume
    return out


def cause_signals(df: pd.DataFrame, running: dict[str, str] | None = None, above: dict[str, tuple[str, float]]
                  | None = None, below: dict[str, tuple[str, float]] | None = None,
                  status: dict[str, str] | None = None) -> dict[str, pd.Series]:
    """Build cause flags from tags.

    ``running={"compressor down": "GLC.speed > 300"}`` (rule from :func:`~sigint.discovery.infer_running`;
    the cause is *not* running), ``above={"header constraint": ("SALES.header_p", 1150)}``,
    ``below={"low lift gas": ("GLC.discharge_p", 900)}``, ``status={"ESP-03 tripped": "ESP-03.run"}``
    (status 0 = cause active).
    """
    out: dict[str, pd.Series] = {}
    for name, rule in (running or {}).items():
        try:
            out[name] = ~df.eval(rule).astype(bool)
        except Exception:  # noqa: BLE001 - odd tag names
            tag, op, val = rule.rsplit(" ", 2)
            s = df[tag.strip("`")]
            out[name] = ~(s > float(val) if op == ">" else s < float(val))
    for name, (tag, lim) in (above or {}).items():
        out[name] = df[tag] > lim
    for name, (tag, lim) in (below or {}).items():
        out[name] = df[tag] < lim
    for name, tag in (status or {}).items():
        out[name] = df[tag] < 0.5
    return {k: v.fillna(False) for k, v in out.items()}


def well_deferment(rates: pd.DataFrame, on: pd.DataFrame, potential: pd.DataFrame | None = None,
                   field_causes: dict[str, pd.Series] | None = None, freq: str = "1h", **kw: Any) -> pd.DataFrame:
    """Per-well deferment: each well's own shut-in is a cause (``"<well> shut in"``) after the field-level causes
    (so a well shut in *because* the compressor tripped is charged to the compressor)."""
    rows = []
    for w in rates.columns:
        pot = potential[w] if potential is not None else potential_rate(rates[w], on=on[w] if w in on else None,
                                                                        freq=freq)
        causes = dict(field_causes or {})
        if w in on:
            causes[f"{w} shut in"] = on[w] < 0.5
        ev = deferment_events(rates[w], pot, causes, freq=freq, **kw)
        if len(ev):
            rows.append(ev.assign(well=w))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()

