"""Instrument and utility air: load/unload compressor analytics, leak load, spare capacity and dryer checks.

Most instrument-air packages are rotary screw (or reciprocating) compressors running **load/unload**: the motor
runs, and the compressor loads when receiver pressure falls to its cut-in and unloads at its cut-out. The load
state is the richest signal on the skid: the loaded fraction (duty) times rated capacity is the air the system
used, even where there is no flow meter, and the shape of the cycles says a lot about the compressor and the
system.

Typical use::

    cyc = load_cycles(d["C1.load"])                        # duty, starts per hour, load and unload times
    demand = delivered_air({"C1": d["C1.load"], "C2": d["C2.load"]}, {"C1": 300, "C2": 300})
    base = baseline_demand(demand)                          # leaks + continuous users
    spare = spare_capacity(demand, {"C1": 300, "C2": 300})  # < 0: losing one unit starves the header
    dry = dryer_check(d["DRY.dew_point"], tower=d["DRY.tower"], switch_every="5min")

Capacities are free air delivery (scfm or Nm3/h; any unit, used consistently).
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from sigint.utils import to_events


def _state(x: pd.Series, threshold: float = 0.5) -> pd.Series:
    return (x.astype(float) > threshold).astype(float).where(x.notna())


def load_cycles(load: pd.Series, freq: str = "1h", threshold: float = 0.5) -> pd.DataFrame:
    """Load/unload statistics per window from a load state (0/1, or a loaded-amps signal with ``threshold``).

    Returns ``duty`` (fraction of time loaded), ``starts_per_h`` (load events per hour), ``mean_load_s`` and
    ``mean_unload_s`` (average length of the load and unload periods that started in the window).

    Rising duty at the same production is more air used (leaks, a new user, a purge that won't close) or less
    air made (worn air-end, inlet valve not opening fully). Short, frequent cycles point to a small receiver,
    a narrow pressure band or a leaking check valve.
    """
    s = _state(load, threshold).dropna()
    if s.empty:
        return pd.DataFrame(columns=["duty", "starts_per_h", "mean_load_s", "mean_unload_s"])
    dt = s.index.to_series().diff().dt.total_seconds().shift(-1)
    dt = dt.fillna(dt.median())
    duty = (s * dt).resample(freq).sum() / dt.resample(freq).sum()
    change = s.diff().fillna(0)
    starts = change.eq(1)
    run_id = change.ne(0).cumsum()
    runs = pd.DataFrame({"state": s, "dt": dt, "run": run_id}).groupby("run").agg(
        start=("state", lambda v: v.index[0]), state=("state", "first"), seconds=("dt", "sum"))
    runs = runs.iloc[1:-1] if len(runs) > 2 else runs.iloc[0:0]  # drop the partial first and last runs
    runs = runs.set_index("start")
    hours = pd.Timedelta(freq).total_seconds() / 3600
    out = pd.DataFrame({"duty": duty, "starts_per_h": starts.astype(float).resample(freq).sum() / hours})
    out["mean_load_s"] = runs.loc[runs["state"] == 1, "seconds"].resample(freq).mean()
    out["mean_unload_s"] = runs.loc[runs["state"] == 0, "seconds"].resample(freq).mean()
    return out


def delivered_air(loads: dict[str, pd.Series], capacity: dict[str, float], threshold: float = 0.5) -> pd.Series:
    """Air made, from each unit's load state times its rated capacity, summed.

    This is the system demand when there is no flow meter. It overstates delivery when a unit has lost capacity,
    so compare it with a meter where one exists, or watch loaded amps (:func:`loaded_amps`)."""
    total = None
    for name, x in loads.items():
        q = _state(x, threshold) * capacity[name]
        total = q if total is None else total.add(q, fill_value=0)
    return total.rename("delivered")


def loaded_amps(load: pd.Series, amps: pd.Series, freq: str = "1h", threshold: float = 0.5) -> pd.Series:
    """Median motor current while loaded, per window. A screw compressor's loaded amps track its mass flow, so a
    fall at the same discharge pressure is lost capacity (inlet valve, air-end wear, plugged inlet filter); a rise
    is more work per unit of air (oil separator plugging, high discharge pressure)."""
    st = _state(load, threshold).reindex(amps.index, method="ffill")
    return amps.where(st == 1).resample(freq).median().rename("loaded_amps")


def baseline_demand(demand: pd.Series, window: str = "1D", q: float = 0.05, freq: str = "1h") -> pd.Series:
    """Low-quantile demand per rolling window: leaks plus continuous users, the air used when nothing else is.

    In most plants this floor is mostly leaks. A floor that climbs while production doesn't is a leak growing;
    a step is a new continuous user or a purge or drain left open. During a shutdown the whole demand is the
    floor, which gives a direct leak test."""
    hourly = demand.resample(freq).mean()
    return hourly.rolling(window, min_periods=max(2, int(pd.Timedelta(window) / pd.Timedelta(freq) / 2))).quantile(q)


def spare_capacity(demand: pd.Series, capacity: dict[str, float], available: dict[str, pd.Series] | None = None,
                   freq: str = "1h", q: float = 0.95) -> pd.DataFrame:
    """N+1 check: can the system still meet peak demand if its largest available unit trips?

    Per window: ``peak`` demand (quantile ``q``), ``total`` available capacity, ``n_minus_1`` capacity without
    the largest unit, and ``margin = n_minus_1 - peak``. A negative margin means a single trip will drop header
    pressure toward the low-air shutdown. ``available`` (unit -> 0/1 series) removes units in maintenance."""
    peak = demand.resample(freq).quantile(q)
    caps = pd.DataFrame({k: pd.Series(float(v), index=peak.index) for k, v in capacity.items()})
    if available:
        for k, a in available.items():
            caps[k] = caps[k] * (a.astype(float).resample(freq).min().reindex(peak.index).fillna(1) > 0.5)
    total = caps.sum(axis=1)
    n1 = total - caps.max(axis=1)
    return pd.DataFrame({"peak": peak, "total": total, "n_minus_1": n1, "margin": n1 - peak})


def dryer_check(dew_point: pd.Series, tower: pd.Series | None = None, limit: float = -40.0,
                switch_every: str | None = None, stall_factor: float = 3.0, min_duration: str = "15min",
                merge_gap: str = "30min") -> dict[str, Any]:
    """Desiccant dryer health: pressure dew point excursions and a tower that has stopped switching.

    ``limit`` is the dew point spec (−40 °F/°C is the usual instrument-air spec). With the ``tower`` state and
    the design switching period, a tower that hasn't switched for ``stall_factor`` periods is flagged: it is the
    usual cause of a dew point excursion (switching valve or timer failure) and is visible before the dew point
    moves. Returns ``{"excursions", "stalls", "summary"}``."""
    exc = to_events(dew_point > limit, dew_point, merge_gap=merge_gap, min_duration=min_duration)
    stalls = pd.DataFrame(columns=["start", "end"])
    if tower is not None and switch_every:
        st = tower.dropna().round()
        last_switch = st.index.to_series().where(st.diff().ne(0)).ffill()
        since = (st.index.to_series() - last_switch).dt.total_seconds()
        stalled = since > stall_factor * pd.Timedelta(switch_every).total_seconds()
        stalls = to_events(stalled, since, merge_gap=merge_gap, min_duration="1min")
    summary = {"max_dew_point": float(dew_point.max()), "time_above_limit_h": float(
        (exc["end"] - exc["start"]).dt.total_seconds().sum() / 3600) if len(exc) else 0.0,
               "n_excursions": int(len(exc)), "n_stalls": int(len(stalls))}
    return {"excursions": exc, "stalls": stalls, "summary": summary}


def leak_cost(leak_scfm: float, specific_power_kw_per_100cfm: float = 20.0, price_per_kwh: float = 0.08,
              hours: float = 8760) -> dict[str, float]:
    """Energy and money a leak costs per year. 18-22 kW per 100 scfm is typical for a screw at ~110 psig."""
    kw = leak_scfm / 100 * specific_power_kw_per_100cfm
    return {"kw": kw, "mwh_per_year": kw * hours / 1000, "cost_per_year": kw * hours * price_per_kwh}


def header_sag(header_p: pd.Series, freq: str = "1h") -> pd.DataFrame:
    """Daily-shape statistics of header pressure per window: ``min``, ``p05``, ``median``. The minimum is what
    trips the plant; trend it with :func:`sigint.equipment.remaining_life` against the low-air limit."""
    r = header_p.resample(freq)
    return pd.DataFrame({"min": r.min(), "p05": r.quantile(0.05), "median": r.median()})


__all__ = ["baseline_demand", "delivered_air", "dryer_check", "header_sag", "leak_cost", "load_cycles",
           "loaded_amps", "spare_capacity"]
