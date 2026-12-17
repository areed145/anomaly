"""Equipment health: performance calculations, fouling / plugging indices and remaining useful life.

All functions take pandas Series (aligned on a DatetimeIndex) or scalars and return Series / frames, so they
compose with :class:`~anomaly.Pipeline` (monitor the *derived* signal, not the raw tags) and with
:func:`remaining_life` (time until a derived health index crosses a limit).

Units are stated per function. Pressures are absolute unless noted - pass ``p_atm`` to convert gauge readings.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

R_GAS = 8.314462618  # J/(mol K)


def _abs_t(t: Any, unit: str) -> Any:
    return {"C": t + 273.15, "F": (t + 459.67) * 5 / 9, "K": t, "R": t * 5 / 9}[unit]


def compressor_performance(suction_p: pd.Series, discharge_p: pd.Series, suction_t: pd.Series,
                           discharge_t: pd.Series, flow: pd.Series | None = None, power: pd.Series | None = None,
                           k: float = 1.28, mw: float = 19.0, z: float = 0.95, t_unit: str = "F",
                           p_atm: float = 0.0, flow_unit: str = "MMscfd") -> pd.DataFrame:
    """Polytropic performance of one compression stage from pressures and temperatures.

    ``(n-1)/n = ln(Td/Ts) / ln(Pd/Ps)``; polytropic efficiency ``eta_p = ((k-1)/k) / ((n-1)/n)``.
    Polytropic head (kJ/kg) ``= z R Ts / MW * n/(n-1) * ((Pd/Ps)^((n-1)/n) - 1)``. With ``flow`` the gas power
    (kW) follows; with ``power`` (kW, driver output) the overall efficiency ``gas_power / power`` too.

    A falling ``eta_p`` at the same ratio is the classic signature of valve leakage (reciprocating), fouling or
    wear (centrifugal), or recirculation. Temperatures in ``t_unit`` (C/F/K/R); pressures in any absolute unit
    (or gauge + ``p_atm``). ``flow`` in MMscfd (or ``"kg/s"``).
    """
    ps, pdis = suction_p + p_atm, discharge_p + p_atm
    ts, td = _abs_t(suction_t, t_unit), _abs_t(discharge_t, t_unit)
    ratio = (pdis / ps).where((pdis > ps) & (ps > 0))
    m = np.log(td / ts) / np.log(ratio)  # (n-1)/n
    m = m.where(m > 0)
    eta = ((k - 1) / k) / m
    head = z * R_GAS * ts / (mw / 1000) * (1 / m) * (ratio ** m - 1) / 1000  # kJ/kg
    out = pd.DataFrame({"ratio": ratio, "n": 1 / (1 - m), "eta_poly": eta.clip(upper=1.2), "head_kj_kg": head})
    if flow is not None:
        kg_s = flow if flow_unit == "kg/s" else flow * 1e6 / 379.5 * mw * 0.45359237 / 86400  # MMscfd
        out["mass_flow_kg_s"] = kg_s
        out["gas_power_kw"] = kg_s * head / eta
    if power is not None and "gas_power_kw" in out:
        out["overall_eff"] = (out["gas_power_kw"] * eta / power).where(power > 0)
    return out


def pump_performance(suction_p: pd.Series, discharge_p: pd.Series, flow: pd.Series, power: pd.Series | None = None,
                     sg: float = 1.0, units: str = "field") -> pd.DataFrame:
    """Pump head, hydraulic power and wire-to-water efficiency.

    ``units="field"``: psi, gpm, kW (power) -> head ft. ``units="si"``: kPa, m3/h, kW -> head m.
    Track efficiency (or head at a given flow, see :func:`curve_deviation`) for impeller wear, recirculation
    and worn wear rings.
    """
    dp = discharge_p - suction_p
    if units == "field":
        head = dp * 2.31 / sg
        hyd_kw = dp * flow / 1714 * 0.7457
    else:
        head = dp / (9.80665 * sg)
        hyd_kw = dp * flow / 3600
    out = pd.DataFrame({"dp": dp, "head": head, "hydraulic_kw": hyd_kw})
    if power is not None:
        out["efficiency"] = (hyd_kw / power).where(power > 0.05 * np.nanmax(np.asarray(power, float)))
    return out


def lmtd(th_in: Any, th_out: Any, tc_in: Any, tc_out: Any, flow: str = "counter") -> Any:
    """Log-mean temperature difference (counter- or co-current)."""
    if flow == "counter":
        d1, d2 = th_in - tc_out, th_out - tc_in
    else:
        d1, d2 = th_in - tc_in, th_out - tc_out
    d1 = d1.where(d1 > 0) if isinstance(d1, pd.Series) else (d1 if d1 > 0 else np.nan)
    d2 = d2.where(d2 > 0) if isinstance(d2, pd.Series) else (d2 if d2 > 0 else np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (d1 - d2) / np.log(d1 / d2)
    eq = np.isclose(d1, d2)
    return r.where(~eq, d1) if isinstance(r, pd.Series) else (d1 if eq else r)


def heat_exchanger(th_in: pd.Series, th_out: pd.Series, tc_in: pd.Series, tc_out: pd.Series,
                   duty: pd.Series | None = None, hot_flow: pd.Series | None = None, hot_cp: float = 1.0,
                   clean_ua: float | None = None, clean_period: Any = None, flow: str = "counter") -> pd.DataFrame:
    """UA, fouling resistance and approach for a heat exchanger or air cooler.

    ``duty`` directly, or ``hot_flow * hot_cp * (th_in - th_out)`` (any consistent units). The clean UA is
    ``clean_ua`` or the median UA over ``clean_period`` (a slice / ``(start, end)``), else the 95th percentile.
    ``fouling = 1/UA - 1/UA_clean`` (>0 = fouled). With no flow at all, the *approach* ``th_out - tc_in`` and the
    *effectiveness* ``(th_in - th_out) / (th_in - tc_in)`` still track fouling at steady load.
    """
    q = duty if duty is not None else (hot_flow * hot_cp * (th_in - th_out) if hot_flow is not None else None)
    lm = lmtd(th_in, th_out, tc_in, tc_out, flow)
    out = pd.DataFrame({"lmtd": lm, "approach": th_out - tc_in,
                        "effectiveness": ((th_in - th_out) / (th_in - tc_in)).where((th_in - tc_in) > 1e-6)})
    if q is not None:
        ua = (q / lm).where(q > 0)
        if clean_ua is None:
            ref = ua.loc[slice(*clean_period)] if isinstance(clean_period, tuple) else (
                ua.loc[clean_period] if clean_period is not None else None)
            clean_ua = float(ref.median()) if ref is not None and ref.notna().any() else float(ua.quantile(0.95))
        out["ua"] = ua
        out["ua_ratio"] = ua / clean_ua
        out["fouling"] = 1 / ua - 1 / clean_ua
    return out


def resistance(dp: pd.Series, flow: pd.Series, density: pd.Series | float | None = None, exponent: float = 2.0,
               min_flow: float | None = None) -> pd.Series:
    """Flow-normalised pressure drop ``K = dp / (rho * q^exponent)`` (``rho`` optional).

    For a filter, strainer, exchanger, choke or flowline ``dp`` scales with ``q^2`` (turbulent), so a rising
    ``K`` means plugging, fouling, wax, scale or hydrate build-up *independent of rate* - a raw dP alarm
    can't tell a dirty filter from a high rate. Points below ``min_flow`` (default 10 % of the median) are NaN.
    """
    q = flow.astype(float)
    lo = min_flow if min_flow is not None else 0.1 * float(np.nanmedian(q[q > 0])) if (q > 0).any() else 0.0
    k = dp / (q.where(q > lo) ** exponent)
    if density is not None:
        k = k / density
    return k


def curve_deviation(x: pd.Series, y: pd.Series, train: Any = None, degree: int = 2) -> pd.DataFrame:
    """Deviation of ``y`` from a polynomial curve ``y = f(x)`` fitted on ``train`` (slice or boolean mask).

    Use for pump head vs flow, compressor head vs flow/speed^2, power vs load, motor amps vs frequency... Returns
    ``expected``, ``deviation`` (y - expected) and ``ratio`` (y / expected).
    """
    ok = x.notna() & y.notna()
    sel = ok if train is None else ok & _mask(x.index, train)
    coef = np.polyfit(x[sel].to_numpy(float), y[sel].to_numpy(float), degree)
    exp = pd.Series(np.polyval(coef, x.to_numpy(float)), index=x.index)
    return pd.DataFrame({"expected": exp, "deviation": y - exp, "ratio": y / exp.where(exp.abs() > 1e-12)})


def _mask(index: pd.Index, sel: Any) -> pd.Series:
    if isinstance(sel, pd.Series):
        return sel.reindex(index).fillna(False).astype(bool)
    if isinstance(sel, tuple):
        sel = slice(*sel)
    m = pd.Series(False, index=index)
    m.loc[sel] = True
    return m


def _theil_sen(t: np.ndarray, y: np.ndarray, max_pairs: int = 20000, rng: np.random.Generator | None = None
               ) -> tuple[float, float]:
    n = len(t)
    rng = rng or np.random.default_rng(0)
    if n * (n - 1) / 2 > max_pairs:
        i = rng.integers(0, n, max_pairs)
        j = rng.integers(0, n, max_pairs)
    else:
        i, j = np.triu_indices(n, 1)
    keep = t[j] != t[i]
    s = np.median((y[j][keep] - y[i][keep]) / (t[j][keep] - t[i][keep]))
    b = np.median(y - s * t)
    return float(s), float(b)


def remaining_life(health: pd.Series, limit: float, window: Any = "14D", model: str = "linear",
                   direction: str | None = None, q: tuple[float, float] = (0.1, 0.9), n_boot: int = 200,
                   min_points: int = 20, as_of: Any = None, seed: int = 0) -> dict[str, Any]:
    """Time until a health index reaches ``limit``, with an uncertainty band.

    Fits a robust (Theil-Sen) trend to the last ``window`` of ``health`` - ``"linear"`` or ``"exp"`` (linear in
    log |health|, for accelerating wear such as bearing vibration) - and extrapolates to ``limit``. The band comes
    from a block bootstrap of the residuals (``q`` quantiles of the crossing time). ``direction`` is ``"up"`` /
    ``"down"`` (default: the side of the limit the series is on).

    Returns ``{status, eta, eta_low, eta_high, rul_days, rul_days_low, rul_days_high, rate_per_day, level,
    r2}``; ``status`` is ``"exceeded"``, ``"degrading"``, ``"stable"`` (no trend toward the limit) or
    ``"insufficient_data"``. Use it on derived indices (efficiency, fouling, filter K, vibration) rather than raw
    tags, and refresh it every run: it is a projection of the recent trend, not a failure model.
    """
    s = health.dropna()
    if as_of is not None:
        s = s.loc[:as_of]
    if len(s) == 0:
        return {"status": "insufficient_data"}
    end = s.index[-1]
    s = s.loc[end - pd.Timedelta(window):] if not isinstance(window, int) else s.iloc[-window:]
    if len(s) < min_points:
        return {"status": "insufficient_data", "n": len(s)}
    t = (s.index - end).total_seconds().to_numpy() / 86400.0
    y = s.to_numpy(float)
    level_now = float(np.median(y[-max(3, len(y) // 20):]))
    up = direction == "up" if direction else level_now < limit
    if (up and level_now >= limit) or (not up and level_now <= limit):
        return {"status": "exceeded", "level": level_now, "limit": limit, "as_of": end.isoformat()}
    if model == "exp":
        if np.any(y <= 0) or limit <= 0:
            raise ValueError("model='exp' needs a positive health index and limit")
        yt, lt = np.log(y), np.log(limit)
    else:
        yt, lt = y, limit
    rng = np.random.default_rng(seed)
    slope, icpt = _theil_sen(t, yt, rng=rng)
    fit = icpt + slope * t
    resid = yt - fit
    ss = np.sum((yt - yt.mean()) ** 2)
    r2 = float(1 - np.sum(resid**2) / ss) if ss > 0 else 0.0
    toward = slope > 0 if up else slope < 0

    def cross(sl: float, b: float) -> float:
        if (up and sl <= 0) or (not up and sl >= 0):
            return np.inf
        return max((lt - b) / sl, 0.0)

    eta_d = cross(slope, icpt)
    blk = max(len(y) // 10, 1)
    etas = []
    for _ in range(n_boot):
        starts = rng.integers(0, len(y) - blk + 1, int(np.ceil(len(y) / blk)))
        rb = np.concatenate([resid[s0:s0 + blk] for s0 in starts])[: len(y)]
        sl, b = _theil_sen(t, fit + rb, max_pairs=4000, rng=rng)
        etas.append(cross(sl, b))
    etas = np.asarray(etas)
    lo, hi = np.quantile(etas, q[0]), np.quantile(etas, q[1])
    rate = slope * (np.exp(fit[-1]) if model == "exp" else 1.0)

    def ts(dd: float) -> str | None:
        return (end + pd.Timedelta(days=float(dd))).isoformat() if np.isfinite(dd) and dd < 36500 else None

    status = "degrading" if toward and np.isfinite(eta_d) and np.mean(np.isfinite(etas)) > 0.5 else "stable"
    return {"status": status, "level": level_now, "limit": limit, "as_of": end.isoformat(),
            "rate_per_day": float(rate), "r2": r2, "eta": ts(eta_d), "eta_low": ts(lo), "eta_high": ts(hi),
            "rul_days": float(eta_d) if np.isfinite(eta_d) else None,
            "rul_days_low": float(lo) if np.isfinite(lo) else None,
            "rul_days_high": float(hi) if np.isfinite(hi) else None}
