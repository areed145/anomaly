"""Energy monitoring and optimisation.

* :func:`energy_baseline` - model power / fuel from its drivers (throughput, ambient, pressures) in a reference
  period; the gap between actual and expected is *excess energy*, reported as events with kWh (or fuel) and cost.
  This separates "using more because we are producing more / it is hot" from "using more for no reason".
* :func:`specific_energy` - energy per unit of product (kWh/bbl, MMBtu/MMscf), the KPI most sites already track.
* :func:`recycle_energy` - power spent recirculating (anti-surge / minimum-flow recycle) rather than moving product.
* :class:`UnitCurves` / :func:`optimal_load_split` - fit each parallel unit's power-vs-load curve from history
  and compute the split of a total load that minimises total power (equal-marginal-cost rule), with the saving vs
  how the load was actually shared. Works for compressors, pumps, generators, chillers, fans.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sigint.utils import to_events


def energy_baseline(power: pd.Series, drivers: pd.DataFrame, train: Any, model: str = "ridge", freq: str = "1h",
                    degree: int = 2, threshold_pct: float = 5.0, min_duration: str = "6h", price: float | None = None,
                    running: pd.Series | None = None) -> dict[str, Any]:
    """Expected energy from drivers, and the excess over it.

    ``power`` in kW (or any rate, e.g. fuel MMBtu/h); drivers are resampled to ``freq`` (mean). The model is a
    ridge regression on the drivers and their squares (``degree=2``) - or ``"gbm"`` - fitted on ``train`` (a
    slice / ``(start, end)`` of known-good operation). Events are periods where actual exceeds expected by more
    than ``threshold_pct`` % for at least ``min_duration``; each carries ``excess_energy`` (power x hours, e.g.
    kWh) and ``cost`` (if ``price`` per unit energy is given). ``running`` masks shutdowns.
    """
    from sklearn.linear_model import Ridge

    from sigint.preprocessing import resample

    x = resample(drivers, freq, method="mean")
    y = resample(power.to_frame("p"), freq, method="mean")["p"].reindex(x.index)
    feats = x.copy()
    if degree >= 2:
        for c in x.columns:
            feats[c + "^2"] = x[c] ** 2
    if running is not None:
        r = resample(running.astype(float).to_frame("r"), freq, method="mean")["r"].reindex(x.index) > 0.5
    else:
        r = pd.Series(True, index=x.index)
    sl = slice(*train) if isinstance(train, tuple) else train
    tr = feats.loc[sl].index
    ok = feats.loc[tr].notna().all(axis=1) & y.loc[tr].notna() & r.loc[tr]
    mu, sd = feats.loc[tr][ok].mean(), feats.loc[tr][ok].std().replace(0, 1)
    if model == "gbm":
        from sklearn.ensemble import GradientBoostingRegressor

        m = GradientBoostingRegressor(n_estimators=200, max_depth=3, learning_rate=0.05)
    else:
        m = Ridge(alpha=1.0)
    m.fit(((feats.loc[tr][ok] - mu) / sd).to_numpy(), y.loc[tr][ok].to_numpy())
    okall = feats.notna().all(axis=1)
    exp = pd.Series(np.nan, index=x.index)
    exp[okall] = m.predict(((feats[okall] - mu) / sd).to_numpy())
    excess = (y - exp).where(r)
    pct = 100 * excess / exp.where(exp.abs() > 1e-9)
    hours = pd.Timedelta(freq) / pd.Timedelta("1h")
    ev = to_events(pct > threshold_pct, pct, merge_gap=freq, min_duration=min_duration)
    if len(ev):
        ev["excess_energy"] = [float(excess.loc[a:b].clip(lower=0).sum() * hours) for a, b in zip(ev.start, ev.end,
                                                                                                    strict=True)]
        ev["mean_excess_pct"] = [float(pct.loc[a:b].mean()) for a, b in zip(ev.start, ev.end, strict=True)]
        if price is not None:
            ev["cost"] = ev["excess_energy"] * price
    else:
        ev = ev.reindex(columns=[*ev.columns, "excess_energy", "mean_excess_pct", *(["cost"] if price else [])])
    resid_tr = excess.loc[tr][ok]
    return {"expected": exp, "actual": y, "excess": excess, "excess_pct": pct, "events": ev,
            "model_rmse_pct": float(100 * resid_tr.std() / y.loc[tr][ok].mean()) if ok.any() else np.nan,
            "total_excess_energy": float(excess.clip(lower=0).sum() * hours)}


def specific_energy(energy_rate: pd.Series, throughput: pd.Series, freq: str = "1D",
                    min_throughput: float | None = None) -> pd.Series:
    """Energy per unit throughput over ``freq`` buckets (ratio of sums, not mean of ratios)."""
    e = energy_rate.resample(freq).mean()
    q = throughput.resample(freq).mean()
    lo = min_throughput if min_throughput is not None else 0.2 * float(q.median())
    return (e / q).where(q > lo)


def recycle_energy(recycle_flow: pd.Series, total_flow: pd.Series, power: pd.Series, freq: str = "1h",
                   price: float | None = None) -> pd.DataFrame:
    """Power attributable to recycle: ``power x recycle / total`` (first-order; head per unit flow unchanged)."""
    df = pd.DataFrame({"r": recycle_flow, "t": total_flow, "p": power}).resample(freq).mean()
    frac = (df["r"] / df["t"]).clip(0, 1).where(df["t"] > 0)
    kw = df["p"] * frac
    out = pd.DataFrame({"recycle_fraction": frac, "recycle_power": kw})
    hours = pd.Timedelta(freq) / pd.Timedelta("1h")
    out["recycle_energy"] = kw * hours
    if price is not None:
        out["cost"] = out["recycle_energy"] * price
    return out


class UnitCurves:
    """Power-vs-load curve per parallel unit, fitted from operating history.

    ``loads`` and ``powers``: frames with one column per unit (same names). Each unit gets a quadratic
    ``P = a + b L + c L^2`` (convex, ``c >= 0`` enforced) over the loads it actually ran at; ``min_load`` /
    ``max_load`` are its observed 2nd / 98th percentiles (the optimiser stays inside what was seen).
    """

    def __init__(self, loads: pd.DataFrame, powers: pd.DataFrame, min_on: float | None = None):
        from scipy.optimize import lsq_linear

        self.units = list(loads.columns)
        self.curves: dict[str, dict[str, float]] = {}
        for u in self.units:
            L, P = loads[u], powers[u]
            on = (L > (min_on if min_on is not None else 0.1 * L.quantile(0.95))) & P.notna() & L.notna()
            x, y = L[on].to_numpy(float), P[on].to_numpy(float)
            A = np.column_stack([np.ones_like(x), x, x**2])
            r = lsq_linear(A, y, bounds=([-np.inf, -np.inf, 0], [np.inf, np.inf, np.inf]))
            pred = A @ r.x
            ss = np.sum((y - y.mean()) ** 2)
            self.curves[u] = {"a": float(r.x[0]), "b": float(r.x[1]), "c": float(r.x[2]),
                              "min_load": float(np.quantile(x, 0.02)), "max_load": float(np.quantile(x, 0.98)),
                              "r2": float(1 - np.sum((y - pred) ** 2) / ss) if ss > 0 else np.nan,
                              "n": int(len(x))}

    def power(self, unit: str, load: Any) -> Any:
        c = self.curves[unit]
        return c["a"] + c["b"] * load + c["c"] * np.asarray(load) ** 2

    def marginal(self, unit: str, load: Any) -> Any:
        c = self.curves[unit]
        return c["b"] + 2 * c["c"] * np.asarray(load)

    def table(self) -> pd.DataFrame:
        return pd.DataFrame(self.curves).T


def optimal_load_split(curves: UnitCurves, total: float, available: list[str] | None = None) -> dict[str, Any]:
    """Split ``total`` across the available units to minimise total power (equal marginal power, within each
    unit's observed min / max load). Also tries every subset of units (one may be better off) when <= 6 units."""
    from itertools import combinations

    from scipy.optimize import minimize

    avail = available or curves.units

    def solve(units: list[str]) -> tuple[float, dict[str, float]] | None:
        lo = np.array([curves.curves[u]["min_load"] for u in units])
        hi = np.array([curves.curves[u]["max_load"] for u in units])
        if total < lo.sum() - 1e-9 or total > hi.sum() + 1e-9:
            return None
        x0 = lo + (hi - lo) * (total - lo.sum()) / max(hi.sum() - lo.sum(), 1e-9)
        res = minimize(lambda x: sum(curves.power(u, xi) for u, xi in zip(units, x, strict=True)), x0,
                       bounds=list(zip(lo, hi, strict=True)),
                       constraints=[{"type": "eq", "fun": lambda x: x.sum() - total}], method="SLSQP")
        if not res.success:
            return None
        return float(res.fun), dict(zip(units, map(float, res.x), strict=True))

    best = None
    subsets = [list(s) for k in range(1, len(avail) + 1) for s in combinations(avail, k)] if len(avail) <= 6 \
        else [avail]
    for s in subsets:
        r = solve(s)
        if r and (best is None or r[0] < best[0]):
            best = r
    if best is None:
        return {"feasible": False, "total": total}
    return {"feasible": True, "total": total, "power": best[0], "loads": best[1],
            "running": sorted(best[1])}


def load_sharing_savings(curves: UnitCurves, loads: pd.DataFrame, powers: pd.DataFrame, freq: str = "1h",
                         min_total: float | None = None) -> pd.DataFrame:
    """Hour by hour: actual total power vs the optimal split of the same total load (model-based for both, so
    curve error cancels). Returns ``total_load, actual_power_model, optimal_power, saving, saving_pct, optimal``."""
    L = loads.resample(freq).mean()
    rows = []
    for t, row in L.iterrows():
        on = [u for u in curves.units if row[u] > curves.curves[u]["min_load"] * 0.8]
        tot = float(row[on].sum())
        if not on or (min_total is not None and tot < min_total):
            continue
        act = float(sum(curves.power(u, row[u]) for u in on))
        opt = optimal_load_split(curves, tot, available=curves.units)
        if not opt["feasible"]:
            continue
        rows.append({"time": t, "total_load": tot, "running": ",".join(on), "actual_power_model": act,
                     "optimal_power": opt["power"], "saving": act - opt["power"],
                     "saving_pct": 100 * (act - opt["power"]) / act if act else np.nan,
                     "optimal": {k: round(v, 2) for k, v in opt["loads"].items()}})
    _ = powers
    return pd.DataFrame(rows).set_index("time") if rows else pd.DataFrame()
