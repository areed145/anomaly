"""Emissions and flaring: event detection, volume and methane estimates, intensity, and integrity checks.

* :func:`flare_events` - separate routine (baseline / purge) from non-routine flaring and quantify each event:
  volume, duration, peak, and what was happening (a trip, a blowdown, a passing valve...).
* :func:`methane_estimate` - CH4 and CO2e from flared (with combustion efficiency, and 0 % when the flare is
  unlit) and vented volumes. Engineering estimate with stated assumptions - not a regulatory calculation.
* :func:`unlit_flare` - flow to the flare while the pilot / flame detector says it is out (venting, not flaring).
* :func:`tank_venting` - tank pressure sitting at the thief-hatch / PVRV set pressure: vapour is being vented.
* :func:`emission_intensity` - emissions per unit of production over a period.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sigint.utils import to_events

# kg per Mscf of methane at standard conditions (60 F, 14.696 psia): 16.04 g/mol / 379.5 scf/lbmol
CH4_KG_PER_MSCF = 16.04 * 0.45359237 / 379.5 * 1000


def _baseline(x: pd.Series, train: Any, q: float) -> float:
    ref = x.loc[slice(*train)] if isinstance(train, tuple) else (x.loc[train] if train is not None else x)
    return float(ref.quantile(q))


def flare_events(flow: pd.Series, baseline: float | None = None, train: Any = None, q: float = 0.9,
                 factor: float = 2.0, min_excess: float | None = None, merge_gap: str = "30min",
                 min_duration: str = "10min", context: pd.DataFrame | None = None, rate_unit_per: str = "1D"
                 ) -> dict[str, Any]:
    """Non-routine flaring events.

    Routine level = ``baseline`` or the ``q`` quantile of ``flow`` over ``train`` (purge, routine low-rate
    flaring). Non-routine = flow above ``factor`` x routine (and at least ``min_excess`` above it). ``flow`` is a
    rate per ``rate_unit_per`` (e.g. Mscf/d -> ``"1D"``), so event ``volume`` is in the matching volume unit
    (Mscf). With ``context`` (wide frame of status / process tags) each event lists the tags that changed most at
    its start - the likely trigger (compressor trip, PSV, blowdown, high separator pressure).

    Returns ``{"routine": level, "events": DataFrame, "routine_volume", "nonroutine_volume", "total_volume"}``.
    """
    base = baseline if baseline is not None else _baseline(flow, train, q)
    thr = max(factor * base, base + (min_excess or 0.0))
    dt = flow.index.to_series().diff().dt.total_seconds().fillna(0).to_numpy() / pd.Timedelta(
        rate_unit_per).total_seconds()
    vol = flow.fillna(0).to_numpy() * dt
    ev = to_events(flow > thr, flow, merge_gap=merge_gap, min_duration=min_duration)
    if len(ev):
        cumv = pd.Series(np.cumsum(vol), index=flow.index)
        cumx = pd.Series(np.cumsum(np.clip(flow.fillna(0).to_numpy() - base, 0, None) * dt), index=flow.index)
        ev["volume"] = [float(cumv.loc[:b].iloc[-1] - cumv.loc[:a].iloc[-1]) for a, b in zip(ev.start, ev.end,
                                                                                            strict=True)]
        ev["excess_volume"] = [float(cumx.loc[:b].iloc[-1] - cumx.loc[:a].iloc[-1]) for a, b in
                               zip(ev.start, ev.end, strict=True)]
        ev["peak_rate"] = [float(flow.loc[a:b].max()) for a, b in zip(ev.start, ev.end, strict=True)]
        if context is not None:
            trig = []
            for a in ev["start"]:
                pre = context.loc[a - pd.Timedelta("2h"): a - pd.Timedelta("10min")]
                at = context.loc[a - pd.Timedelta("10min"): a + pd.Timedelta("20min")]
                if len(pre) < 3 or len(at) == 0:
                    trig.append("")
                    continue
                sc = (pre.std() + 1e-9 + 0.01 * pre.median().abs())
                z = ((at - pre.median()).abs().max() / sc).sort_values(ascending=False)
                trig.append(", ".join(f"{k} ({z[k]:.0f}σ)" for k in z.index[:3] if z[k] > 4))
            ev["likely_trigger"] = trig
    total = float(vol.sum())
    nonroutine = float(ev["excess_volume"].sum()) if len(ev) else 0.0
    return {"routine": base, "threshold": thr, "events": ev, "total_volume": total,
            "nonroutine_volume": nonroutine, "routine_volume": total - nonroutine}


def unlit_flare(flow: pd.Series, pilot: pd.Series, pilot_ok: float | None = None, min_flow: float | None = None,
                min_duration: str = "5min") -> pd.DataFrame:
    """Periods with gas going to the flare while the pilot / flame signal is below ``pilot_ok``.

    ``pilot`` is a thermocouple (F/C) or a flame-detector 0/1. ``pilot_ok`` defaults to half the signal's
    median (a lit pilot thermocouple reads several hundred degrees; an unlit one near ambient);
    ``min_flow`` to 5 % of the flow's 95th percentile.
    """
    p = pilot.reindex(flow.index, method="ffill")
    lim = pilot_ok if pilot_ok is not None else 0.5 * float(p.median())
    mf = min_flow if min_flow is not None else 0.05 * float(flow.quantile(0.95))
    return to_events((p < lim) & (flow > mf), flow, merge_gap="5min", min_duration=min_duration)


def tank_venting(pressure: pd.Series, set_pressure: float, tolerance: float = 0.05, min_duration: str = "15min"
                 ) -> pd.DataFrame:
    """Periods where tank pressure sits within ``tolerance`` (fraction) of the hatch / PVRV ``set_pressure``."""
    return to_events(pressure >= set_pressure * (1 - tolerance), pressure, merge_gap="10min",
                     min_duration=min_duration)


def methane_estimate(flared: pd.Series | None = None, vented: pd.Series | None = None, methane_frac: float = 0.8,
                     combustion_efficiency: float = 0.98, unlit: pd.Series | None = None, gwp: float = 28.0,
                     rate_unit_per: str = "1D", freq: str = "1D") -> pd.DataFrame:
    """CH4 (kg) and CO2e (t) per ``freq`` from flared and vented gas rates in Mscf per ``rate_unit_per``.

    Flared CH4 slip = ``(1 - combustion_efficiency)``; while ``unlit`` (boolean Series) is true flared gas counts
    as vented. Flared CO2 from combustion of the methane fraction is included in CO2e (1 mol CO2 per mol CH4);
    heavier hydrocarbons are ignored (conservative for lean gas, low for rich gas). GWP-100 default 28 (AR5).
    """
    frames = []
    for name, s in (("flared", flared), ("vented", vented)):
        if s is None:
            continue
        dt = s.index.to_series().diff().dt.total_seconds().bfill().to_numpy() / pd.Timedelta(rate_unit_per
                                                                                             ).total_seconds()
        frames.append(pd.Series(s.fillna(0).to_numpy() * dt, index=s.index, name=name))
    v = pd.concat(frames, axis=1).fillna(0)
    if "flared" not in v:
        v["flared"] = 0.0
    if "vented" not in v:
        v["vented"] = 0.0
    if unlit is not None:
        u = unlit.reindex(v.index, method="ffill").fillna(False).astype(bool)
        v["vented"] = v["vented"] + v["flared"].where(u, 0.0)
        v["flared"] = v["flared"].where(~u, 0.0)
    ch4_mscf = (v["flared"] * (1 - combustion_efficiency) + v["vented"]) * methane_frac
    co2_from_comb_t = v["flared"] * combustion_efficiency * methane_frac * CH4_KG_PER_MSCF * 44.01 / 16.04 / 1000
    out = pd.DataFrame({"flared_mscf": v["flared"], "vented_mscf": v["vented"],
                        "ch4_kg": ch4_mscf * CH4_KG_PER_MSCF, "co2_combustion_t": co2_from_comb_t})
    out = out.resample(freq).sum()
    out["co2e_t"] = out["ch4_kg"] / 1000 * gwp + out["co2_combustion_t"]
    return out


def emission_intensity(emissions: pd.Series, production: pd.Series, freq: str = "1MS") -> pd.Series:
    """Emissions per unit production (sum / sum over each ``freq`` period), e.g. kg CH4 per boe."""
    e = emissions.resample(freq).sum()
    p = production.resample(freq).sum()
    return (e / p).where(p > 0)
