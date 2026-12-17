"""Control loop performance monitoring (CLPM).

Given a loop's process variable (PV), setpoint (SP) and controller output
(OP) - and optionally its mode - :func:`assess_loop` reports:

* error statistics (bias, std, IAE, % time within tolerance)
* time in manual / cascade-broken (from ``mode`` or SP-tracks-PV heuristic)
* valve saturation (% time OP at its limits) and travel / reversals per hour
* oscillation: period and regularity from the error autocorrelation
  (Thornhill et al. 2003), plus Hägglund's IAE-between-zero-crossings count
* stiction indicators: Horch cross-correlation test and a PV-OP plateau measure
* Harris index (minimum-variance benchmark) for a given dead time
* a plain-language diagnosis and tuning hint

:func:`assess_loops` runs a fleet and ranks loops worst-first.
Data should be regularly sampled at a rate fast compared with the loop
dynamics (resample first if needed).
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd


def _acf(x: np.ndarray, nlags: int) -> np.ndarray:
    x = x - x.mean()
    n = len(x)
    f = np.fft.rfft(x, n=2 * n)
    ac = np.fft.irfft(f * np.conj(f))[: nlags + 1]
    return ac / ac[0] if ac[0] > 0 else np.zeros(nlags + 1)


def oscillation(err: np.ndarray, dt: float = 1.0) -> dict[str, Any]:
    """Thornhill regularity test on the error ACF. regularity > 1 => regular oscillation."""
    e = err[np.isfinite(err)]
    if len(e) < 50 or np.std(e) == 0:
        return {"oscillating": False, "period_s": None, "regularity": 0.0}
    ac = _acf(e, min(len(e) // 2, 5000))
    zc = np.flatnonzero(np.diff(np.sign(ac)) != 0)
    if len(zc) < 5:
        return {"oscillating": False, "period_s": None, "regularity": 0.0}
    intervals = np.diff(zc[:12]) * 2.0  # half-period between zero crossings -> period
    period = float(np.mean(intervals))
    sd = float(np.std(intervals))
    regularity = period / (3 * sd) if sd > 0 else 10.0
    # Hägglund: count large IAE excursions between error zero-crossings
    zce = np.flatnonzero(np.diff(np.sign(e)) != 0)
    iae = np.array([np.abs(e[a:b]).sum() for a, b in zip(zce[:-1], zce[1:], strict=True)]) if len(zce) > 2 else []
    big = int(np.sum(np.asarray(iae) > 2 * np.std(e) * max(period / 2, 1))) if len(iae) else 0
    return {"oscillating": bool(regularity > 1.0 and ac[zc[1] + 1:].max(initial=0) > 0.2), "period_s": period * dt,
            "regularity": float(regularity), "large_half_cycles": big}


def stiction(pv: np.ndarray, op: np.ndarray, max_lag: int = 200, integrating: bool = False) -> dict[str, Any]:
    """Horch test: CCF(OP, PV) is ~odd (zero at lag 0) for stiction, ~even (peak at 0) for tuning/disturbance.

    For integrating loops (levels) the test is applied to dPV/dt, as Horch recommends.
    """
    ok = np.isfinite(pv) & np.isfinite(op)
    pv, op = pv[ok], op[ok]
    if integrating and len(pv) > 2:
        pv, op = np.diff(pv), op[1:]
    if len(pv) < 100 or np.std(pv) == 0 or np.std(op) == 0:
        return {"stiction_likely": None}
    a = (op - op.mean()) / op.std()
    b = (pv - pv.mean()) / pv.std()
    lags = np.arange(-max_lag, max_lag + 1)
    ccf = np.array([np.mean(a[max(0, -k): len(a) - max(0, k)] * b[max(0, k): len(b) - max(0, -k)]) for k in lags])
    c0 = abs(ccf[max_lag])
    peak = np.max(np.abs(ccf))
    odd_ratio = 1 - c0 / peak if peak > 0 else 0.0
    # plateau measure: fraction of time PV is flat while OP is moving (stick phase)
    dpv, dop = np.abs(np.diff(pv)), np.abs(np.diff(op))
    stick = float(np.mean((dpv < 0.1 * np.median(dpv[dpv > 0]) if (dpv > 0).any() else dpv == 0) &
                          (dop > np.median(dop))))
    return {"stiction_likely": bool(odd_ratio > 0.6), "horch_odd_ratio": float(odd_ratio), "stick_fraction": stick}


def harris_index(err: np.ndarray, delay: int, ar_order: int = 20) -> float | None:
    """sigma^2_mv / sigma^2_y from an AR fit of the error (1 = minimum-variance, ~0 = poor)."""
    e = err[np.isfinite(err)]
    e = e - e.mean()
    p = ar_order
    if len(e) < 10 * p or delay < 1:
        return None
    X = np.column_stack([e[p - k - 1: len(e) - k - 1] for k in range(p)])
    y = e[p:]
    phi, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ phi
    s2a = resid.var()
    psi = np.zeros(delay)
    psi[0] = 1.0
    for i in range(1, delay):
        psi[i] = sum(phi[k] * psi[i - k - 1] for k in range(min(i, p)))
    s2mv = s2a * np.sum(psi**2)
    return float(min(s2mv / e.var(), 1.0)) if e.var() > 0 else None


def assess_loop(pv: pd.Series, sp: pd.Series | float, op: pd.Series | None = None, mode: pd.Series | None = None,
                op_limits: tuple[float, float] = (0.0, 100.0), tolerance: float | None = None, delay: int = 5,
                name: str | None = None, integrating: bool | None = None) -> dict[str, Any]:
    """Performance report for one control loop."""
    df = pd.DataFrame({"pv": pv})
    df["sp"] = sp if not isinstance(sp, pd.Series) else sp.reindex(df.index).ffill()
    if op is not None:
        df["op"] = op.reindex(df.index).ffill()
    if mode is not None:
        df["mode"] = mode.reindex(df.index).ffill()
    df = df.dropna(subset=["pv", "sp"])
    dt = float(np.median(np.diff(df.index.as_unit("ns").asi8)) / 1e9) if isinstance(df.index, pd.DatetimeIndex) else 1.0
    hours = len(df) * dt / 3600
    err = (df["sp"] - df["pv"]).to_numpy()
    span = float(np.nanpercentile(df["pv"], 99) - np.nanpercentile(df["pv"], 1)) or 1.0
    tol = tolerance if tolerance is not None else 0.02 * max(abs(float(df["sp"].median())), span)
    if "mode" in df:
        mnum = pd.to_numeric(df["mode"], errors="coerce")
        if mnum.notna().mean() > 0.9:
            auto = mnum >= 0.5
        else:
            auto = df["mode"].astype(str).str.upper().isin(["AUTO", "CAS", "CASCADE", "A", "1", "1.0", "TRUE"])
    else:  # SP tracking PV => probably manual with SP tracking
        auto = pd.Series(np.abs(err) > 1e-9 * span, index=df.index) | (df["sp"].diff().abs() < 1e-12)
    res: dict[str, Any] = {
        "loop": name,
        "n": len(df),
        "pct_auto": float(100 * auto.mean()),
        "error_bias": float(np.mean(err)),
        "error_std": float(np.std(err)),
        "iae_per_hour": float(np.sum(np.abs(err)) * dt / max(hours, 1e-9) / 3600),
        "pct_within_tolerance": float(100 * np.mean(np.abs(err) <= tol)),
        "tolerance": tol,
    }
    res.update({f"osc_{k}": v for k, v in oscillation(err[auto.to_numpy()], dt).items()})
    hi = None
    if "op" in df:
        o = df["op"].to_numpy()
        lo_, hi_ = op_limits
        rng = hi_ - lo_
        res["pct_op_saturated_low"] = float(100 * np.mean(o <= lo_ + 0.01 * rng))
        res["pct_op_saturated_high"] = float(100 * np.mean(o >= hi_ - 0.01 * rng))
        d = np.diff(o)
        d = d[np.abs(d) > 0.001 * rng]
        res["valve_travel_per_hour_pct"] = float(np.abs(d).sum() / max(hours, 1e-9) / rng * 100)
        res["reversals_per_hour"] = float(np.sum(np.diff(np.sign(d)) != 0) / max(hours, 1e-9))
        if integrating is None:  # level loops are integrating; guess from the name (LC_, LIC, LT, level)
            label = str(name or getattr(pv, "name", "") or "")
            integrating = bool(re.match(r"(?i)^(L[ICT]|LIC|level)", label)) or "level" in label.lower()
        res["integrating"] = integrating
        res.update(stiction(df["pv"].to_numpy(), o, integrating=integrating))
        hi = harris_index(err, delay)
    res["harris_index"] = hi
    res["diagnosis"], res["severity"] = _diagnose(res)
    return res


def _diagnose(r: dict[str, Any]) -> tuple[list[str], float]:
    msgs, sev = [], 0.0
    if r["pct_auto"] < 90:
        msgs.append(f"Loop in manual / not in normal mode {100 - r['pct_auto']:.0f}% of the time - find out why "
                    "operators take it out of auto.")
        sev += (100 - r["pct_auto"]) / 10
    if r.get("pct_op_saturated_high", 0) > 5 or r.get("pct_op_saturated_low", 0) > 5:
        msgs.append("Output saturated a significant fraction of the time - valve sizing, constraint, or "
                    "upstream limitation; consider anti-windup and an override/selector.")
        sev += max(r.get("pct_op_saturated_high", 0), r.get("pct_op_saturated_low", 0)) / 5
    if r.get("osc_oscillating"):
        if r.get("stiction_likely"):
            msgs.append(f"Regular oscillation (period {r['osc_period_s']:.0f}s) with a stiction signature - "
                        "inspect/maintain the valve before retuning.")
        else:
            msgs.append(f"Regular oscillation (period {r['osc_period_s']:.0f}s) without a stiction signature - "
                        "likely aggressive tuning (reduce gain / lengthen integral time) or an external "
                        "oscillating disturbance (check interacting loops with the same period).")
        sev += 3 * min(r.get("osc_regularity", 1), 3)
    if r["pct_within_tolerance"] < 80:
        msgs.append(f"Only {r['pct_within_tolerance']:.0f}% of time within tolerance of setpoint.")
        sev += (100 - r["pct_within_tolerance"]) / 20
    if abs(r["error_bias"]) > 2 * max(r["error_std"], 1e-12) and r["pct_auto"] > 90:
        msgs.append("Persistent offset from setpoint - integral action missing/too weak or output at a limit.")
        sev += 2
    hi = r.get("harris_index")
    if hi is not None and hi < 0.3 and not r.get("osc_oscillating"):
        msgs.append(f"Harris index {hi:.2f}: variance well above the minimum achievable - tuning improvement "
                    "likely possible (check for sluggish response).")
        sev += (0.3 - hi) * 5
    if r.get("reversals_per_hour", 0) > 60:
        msgs.append("Very frequent valve reversals - noisy PV or too much derivative/gain; add PV filtering.")
        sev += 1
    if not msgs:
        msgs.append("No significant issues.")
    return msgs, round(sev, 2)


def assess_loops(loops: dict[str, dict[str, Any]], **kw) -> pd.DataFrame:
    """``loops = {"FIC-101": {"pv": s, "sp": s, "op": s, "mode": s}, ...}`` -> ranked table (worst first)."""
    rows = [assess_loop(name=n, **{**kw, **d}) for n, d in loops.items()]
    return pd.DataFrame(rows).sort_values("severity", ascending=False).reset_index(drop=True)
