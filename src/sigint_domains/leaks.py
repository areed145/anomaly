"""Leak detection in flow networks and pipelines from whatever mix of flows and pressures exists.

Three complementary methods, usable alone or together:

1. **Volume balance** (:func:`network_balance`) - for every node / segment with metered inflows and outflows:
   ``in - out - d(inventory)/dt``. Inventory is line pack (gas) or a tank level, if measured. Each balance is
   compared with its own normal scatter and with the meters' stated uncertainty, and accumulated with CUSUM so
   small, persistent losses surface (a 1 % leak is invisible point-by-point, obvious after a day).
2. **Pressure-model residuals** (:func:`pressure_residuals`) - each interior pressure is modelled from the
   boundary pressures and flows in normal operation; a leak pulls the nearby pressures below the model, a meter
   error does not change the hydraulics. Works with *no* interior flow meters.
3. **Hydraulic location** (:func:`locate_leak`) - with flow measured at both ends of a segment, the steady-state
   friction profile gives the leak position from the inlet; :func:`pressure_wave_location` uses the arrival times
   of a sudden pressure drop at two transmitters (needs fast data, ~1 s).

:func:`classify_imbalance` combines 1 and 2: a balance loss *with* a pressure signature is a leak (or theft /
unmetered offtake), *without* is a meter problem.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sigint.utils import to_events


def _zscore(s: pd.Series, train: Any) -> pd.Series:
    base = s.loc[slice(*train)] if isinstance(train, tuple) else (s.loc[train] if train is not None else s)
    base = base.dropna()
    mad = float((base - base.median()).abs().median() * 1.4826) or float(base.std()) or 1.0
    return (s - float(base.median())) / mad


def network_balance(df: pd.DataFrame, nodes: dict[str, dict[str, Any]], freq: str = "1h", smooth: str = "6h",
                    train: Any = None, meter_uncertainty: float = 0.01, k: float = 0.5, h: float = 8.0
                    ) -> dict[str, Any]:
    """Volume balance per node / segment.

    ``nodes = {"segment_A": {"in": [tags], "out": [tags], "inventory": tag | None, "inventory_scale": 24.0}}``.
    ``inventory`` is a stored volume (line pack MMscf, tank bbl) whose rate of change (per hour, times
    ``inventory_scale`` to match the flow units - 24 for "per day" flows) is subtracted.

    Returns ``{"balance": DataFrame (imbalance in flow units, smoothed), "relative": imbalance / inflow,
    "z": robust z vs ``train``, "cusum": one-sided CUSUM of z (losses), "events": DataFrame, "summary"}``. An
    event needs both a statistically unusual imbalance (CUSUM > ``h``) *and* a loss larger than the combined
    meter uncertainty (``meter_uncertainty`` x inflow), so meter tolerance is never reported as a leak.
    """
    from sigint.preprocessing import resample

    cols = sorted({t for n in nodes.values() for k_ in ("in", "out") for t in n.get(k_, [])} |
                  {n["inventory"] for n in nodes.values() if n.get("inventory")})
    x = resample(df[cols], freq, method="mean")
    bal, rel, zz, cs, evs, summ = {}, {}, {}, {}, [], []
    for name, n in nodes.items():
        qin = x[n.get("in", [])].sum(axis=1, min_count=1)
        qout = x[n.get("out", [])].sum(axis=1, min_count=1)
        imb = qin - qout
        if n.get("inventory"):
            imb = imb - x[n["inventory"]].diff() / (pd.Timedelta(freq) / pd.Timedelta("1h")) * n.get(
                "inventory_scale", 24.0)
        imb = imb.rolling(smooth, min_periods=1).mean()
        bal[name] = imb
        rel[name] = imb / qin.rolling(smooth, min_periods=1).mean()
        z = _zscore(imb, train)
        zz[name] = z
        c = np.zeros(len(z))
        zv = z.fillna(0).to_numpy()
        for i in range(1, len(zv)):
            c[i] = max(0.0, c[i - 1] + zv[i] - k)
        cs[name] = pd.Series(c, index=z.index)
        tol = meter_uncertainty * qin.abs() * np.sqrt(max(len(n.get("in", [])) + len(n.get("out", [])), 1))
        base_med = float(imb.loc[slice(*train)].median()) if isinstance(train, tuple) else (
            float(imb.loc[train].median()) if train is not None else float(imb.median()))
        flag = (cs[name] > h) & ((imb - base_med) > tol)
        e = to_events(flag, z, merge_gap=smooth, min_duration=smooth)
        if len(e):
            e["node"] = name
            e["loss"] = [float((imb.loc[a:b] - base_med).mean()) for a, b in zip(e["start"], e["end"], strict=True)]
            e["loss_pct"] = [float(((imb.loc[a:b] - base_med) / qin.loc[a:b]).mean() * 100)
                             for a, b in zip(e["start"], e["end"], strict=True)]
            evs.append(e)
        summ.append({"node": name, "normal_scatter": float((imb.loc[slice(*train)] if isinstance(train, tuple) else
                                                             imb).std()),
                     "current_imbalance": float(imb.iloc[-1] - base_med) if len(imb) else np.nan,
                     "current_z": float(z.iloc[-1]) if len(z) else np.nan})
    return {"balance": pd.DataFrame(bal), "relative": pd.DataFrame(rel), "z": pd.DataFrame(zz),
            "cusum": pd.DataFrame(cs), "events": pd.concat(evs, ignore_index=True) if evs else
            pd.DataFrame(columns=["start", "end", "node", "loss", "loss_pct"]), "summary": pd.DataFrame(summ)}


def pressure_residuals(df: pd.DataFrame, interior: list[str], boundary: list[str], train: Any,
                       freq: str = "1h", alpha: float = 1.0, squared: bool = True) -> pd.DataFrame:
    """Residuals of each interior pressure vs a ridge model of the boundary pressures / flows (normal operation).

    With ``squared`` (gas) the model works in P^2 (friction is linear in P^2 for gas at fixed flow). Returns a
    frame of residuals in robust-z units (negative = lower than the hydraulics predict, as near a leak).
    """
    from sklearn.linear_model import Ridge

    from sigint.preprocessing import resample

    x = resample(df[interior + boundary], freq, method="mean").interpolate(limit=3)
    f = x[boundary].copy()
    for b in boundary:
        f[b + "^2"] = x[b] ** 2
    tr = x.loc[slice(*train)] if isinstance(train, tuple) else x.loc[train]
    out = {}
    for p in interior:
        y = x[p] ** 2 if squared else x[p]
        ok = f.loc[tr.index].notna().all(axis=1) & y.loc[tr.index].notna()
        mu, sd = f.loc[tr.index][ok].mean(), f.loc[tr.index][ok].std().replace(0, 1)
        m = Ridge(alpha=alpha).fit(((f.loc[tr.index][ok] - mu) / sd).to_numpy(), y.loc[tr.index][ok].to_numpy())
        okall = f.notna().all(axis=1)
        pred = pd.Series(np.nan, index=x.index)
        pred[okall] = m.predict(((f[okall] - mu) / sd).to_numpy())
        r = y - pred
        out[p] = _zscore(r, (tr.index[0], tr.index[-1]))
    return pd.DataFrame(out)


def classify_imbalance(balance_events: pd.DataFrame, residuals: pd.DataFrame, z: float = -4.0,
                       min_overlap: float = 0.3) -> pd.DataFrame:
    """Label each balance event ``leak`` (interior pressures drop below the hydraulic model during it) or
    ``measurement`` (balance moves, hydraulics don't). Adds ``evidence`` = the most-depressed pressure."""
    rows = []
    for _, e in balance_events.iterrows():
        w = residuals.loc[e["start"]: e["end"]]
        share = (w < z).mean() if len(w) else pd.Series(0.0, index=residuals.columns)
        best = share.idxmax() if len(share) else None
        is_leak = bool(len(share) and share.max() >= min_overlap)
        rows.append({**e.to_dict(), "verdict": "leak" if is_leak else "measurement",
                     "evidence": f"{best}: below model {share.max():.0%} of the time" if best else ""})
    return pd.DataFrame(rows)


def locate_leak(p_in: Any, p_out: Any, q_in: Any, q_out: Any, length: float, k: float | None = None,
                fluid: str = "gas", calibration: dict[str, Any] | None = None) -> dict[str, Any]:
    """Steady-state leak location on a segment of ``length`` from inlet / outlet pressure and flow.

    Friction: gas ``P_a^2 - P_b^2 = k q^2 L``; liquid ``P_a - P_b = k q^2 L`` (elevation folded into the
    calibration). Before the leak ``q_in = q_out``, so ``k`` is calibrated from normal data
    (``calibration={"p_in":..., "p_out":..., "q":...}`` - medians or Series) unless given. With a leak upstream
    flow ``q_in`` runs from 0 to x and ``q_out`` from x to L::

        dP(total) = k (q_in^2 x + q_out^2 (L - x))   =>   x = (dP / k - q_out^2 L) / (q_in^2 - q_out^2)

    Inputs may be scalars or Series (use averages over a steady window: the method is sensitive to transients).
    Returns ``{"x": distance from inlet, "fraction": x / L, "leak_rate": q_in - q_out, "k": k}``.
    """
    def f(a: Any, b: Any) -> Any:
        return a**2 - b**2 if fluid == "gas" else a - b

    if k is None:
        if calibration is None:
            raise ValueError("give k or calibration={'p_in', 'p_out', 'q'} from leak-free operation")
        c = {kk: float(np.nanmedian(np.asarray(v, float))) for kk, v in calibration.items()}
        k = f(c["p_in"], c["p_out"]) / (c["q"] ** 2 * length)
    pi_, po, qi, qo = (float(np.nanmean(np.asarray(v, float))) for v in (p_in, p_out, q_in, q_out))
    denom = qi**2 - qo**2
    if abs(denom) < 1e-9 * max(qi**2, 1e-12):
        return {"x": None, "fraction": None, "leak_rate": qi - qo, "k": k, "note": "no flow difference"}
    x = (f(pi_, po) / k - qo**2 * length) / denom
    return {"x": float(x), "fraction": float(x / length), "leak_rate": float(qi - qo), "k": float(k),
            "within_segment": bool(0 <= x <= length)}


def pressure_wave_location(p_up: pd.Series, p_down: pd.Series, length: float, wave_speed: float,
                           z: float = 6.0, window: str = "10min") -> pd.DataFrame:
    """Negative-pressure-wave leak location from two fast pressure transmitters ``length`` apart.

    A rupture sends a pressure drop both ways at the wave speed (gas ~350-400 m/s, liquid ~1000-1200 m/s; use
    ``length`` and ``wave_speed`` in matching units). Sudden drops (first difference below ``-z`` robust sigma) at
    the two ends that pair within ``length / wave_speed`` give ``x = (L + a (t_up - t_down)) / 2`` from the
    upstream transmitter.
    """
    def drops(p: pd.Series) -> pd.DatetimeIndex:
        d = p.diff()
        sc = float((d - d.median()).abs().median() * 1.4826) or float(d.std()) or 1.0
        flag = d < -z * sc
        ev = to_events(flag, merge_gap=window)
        return pd.DatetimeIndex(ev["start"]) if len(ev) else pd.DatetimeIndex([])

    tu, td = drops(p_up), drops(p_down)
    max_dt = pd.Timedelta(seconds=length / wave_speed * 1.1)
    rows = []
    for a in tu:
        near = td[(td >= a - max_dt) & (td <= a + max_dt)]
        if len(near):
            b = near[np.argmin(np.abs((near - a).total_seconds()))]
            dt = (a - b).total_seconds()
            x = (length + wave_speed * dt) / 2
            rows.append({"time": min(a, b), "t_up": a, "t_down": b, "x": float(np.clip(x, 0, length)),
                         "fraction": float(np.clip(x / length, 0, 1))})
    return pd.DataFrame(rows, columns=["time", "t_up", "t_down", "x", "fraction"])
