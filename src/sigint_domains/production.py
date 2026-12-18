"""Virtual well testing and lift-gas optimisation from facility totals + surface data.

The problem: well tests are infrequent, stale, or taken at non-standard conditions,
so allocation (and decisions about which wells to work over or how to split lift
gas) rests on numbers nobody trusts. But every hour the facility meter measures
the *sum* of all wells, and SCADA shows each well's surface pressures, injection
and on/off status. Whenever wells move differently - a shut-in, a choke or
injection change, an upset that hits wells unequally - the facility total moves
by that well's contribution. Over days to weeks that is enough to estimate each
well's current rate and its response to lift gas.

Model (per estimation window)::

    Q_facility(t) = sum_i on_i(t) * ( r_i + sum_k b_ik * (x_ik(t) - mean_ik) ) + noise

``r_i`` = well i's average rate while on; ``x_ik`` = optional drivers (lift-gas
injection, tubing - flowline dP, choke ...); ``b_ik`` = sensitivities (for lift gas:
the marginal barrels per Mscf). Solved as bounded, regularised least squares with
the well tests as a *prior* whose weight falls with test age and non-standard test
conditions - so a good recent test dominates when the data can't tell wells apart,
and the data dominate when they can. Posterior standard deviations say which wells
are actually identified (``informed``).

Outputs: :func:`virtual_well_tests` (rates, uncertainty, vs-test ratio, ranking,
retest flags, optional rolling trend), :func:`infer_on_status` (shut-ins from
pressure), :func:`reallocate_lift_gas` (equal-marginal reallocation with bounds and
expected uplift).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear

from sigint.preprocessing import resample


def infer_on_status(tubing_p: pd.DataFrame, flowline_p: pd.DataFrame | None = None, k: float = 6.0,
                    min_jump: float = 50.0, smooth: int = 3, min_off: int = 2) -> pd.DataFrame:
    """1 = producing, 0 = shut in, from tubing pressure (shut-in -> tubing builds well above its flowing level).

    Per well: tubing (or tubing - flowline) is median-smoothed over ``smooth`` samples (kills heading /
    slugging oscillation), and the well counts as shut in when it exceeds its median by more than
    ``max(k * MAD, min_jump)`` for at least ``min_off`` consecutive samples. NaN where no data.
    """
    x = tubing_p - flowline_p.reindex_like(tubing_p).to_numpy() if flowline_p is not None else tubing_p
    xs = x.rolling(smooth, center=True, min_periods=1).median() if smooth > 1 else x
    med = xs.median()
    mad = (xs - med).abs().median() * 1.4826
    thr = med + np.maximum(k * mad, min_jump)
    off = (xs > thr)
    if min_off > 1:  # drop isolated off-blips
        def keep(col: pd.Series) -> pd.Series:
            runs = col.ne(col.shift()).cumsum()
            return col & (col.groupby(runs).transform("size") >= min_off)

        off = off.apply(keep)
    return (~off).astype(float).where(x.notna())


def step_tests(facility: pd.Series, on: pd.DataFrame, freq: str = "5min", window: str = "90min",
               settle: str = "20min", isolation: str | None = None) -> pd.DataFrame:
    """Per-event "shut-in tests": the facility total's step when one well shuts in or comes back.

    For each on/off transition of a single well with no other well changing within ``isolation``
    (default = ``window``), compare the facility mean over ``window`` before the event with the mean over
    ``window`` after it (skipping ``settle`` for transit/flush). Returns one row per event: ``well, time,
    direction, rate`` (estimated rate of the well), ``std``. Robust to slow changes elsewhere, which level
    regression is not.
    """
    Q = resample(facility.to_frame("Q"), freq, method="time_weighted")["Q"]
    O = resample(on, freq, method="time_weighted").reindex(Q.index).ffill().round()
    w = int(pd.Timedelta(window) / pd.Timedelta(freq))
    st = int(pd.Timedelta(settle) / pd.Timedelta(freq))
    iso = int(pd.Timedelta(isolation or window) / pd.Timedelta(freq))
    ch = O.diff().fillna(0)
    events = [(i, c, ch.iat[i, j]) for j, c in enumerate(O.columns) for i in np.flatnonzero(ch.iloc[:, j].to_numpy())]
    any_change = (ch != 0).sum(axis=1).to_numpy()
    q = Q.to_numpy()
    rows = []
    for i, well, dirn in events:
        a0, a1 = i - st - w, i - st
        b0, b1 = i + st, i + st + w
        if a0 < 0 or b1 > len(q):
            continue
        lo, hi = max(i - iso - st, 0), min(i + iso + st + 1, len(q))
        if any_change[lo:hi].sum() > 1:  # another well moved too: not isolated
            continue
        before, after = q[a0:a1], q[b0:b1]
        if np.isnan(before).mean() > 0.3 or np.isnan(after).mean() > 0.3:
            continue
        # joint fit across both windows: level + common slope + step at the event (robust to ramps elsewhere)
        tt = np.r_[np.arange(a0, a1), np.arange(b0, b1)] - i
        yy = np.r_[before, after]
        ss = np.r_[np.zeros(a1 - a0), np.ones(b1 - b0)]
        f = np.isfinite(yy)
        X = np.column_stack([np.ones(f.sum()), tt[f], ss[f]])
        coef, *_ = np.linalg.lstsq(X, yy[f], rcond=None)
        delta = coef[2]
        res = yy[f] - X @ coef
        cov = np.linalg.pinv(X.T @ X) * np.var(res)
        sd = np.sqrt(max(cov[2, 2], 0)) * 2.0  # x2: serially correlated noise
        # slopes either side disagree -> something else is moving non-linearly: inflate the uncertainty
        tb, ta = np.arange(a0, a1) - i, np.arange(b0, b1) - i
        fb, fa = np.isfinite(before), np.isfinite(after)
        slope_gap = abs(np.polyfit(ta[fa], after[fa], 1)[0] - np.polyfit(tb[fb], before[fb], 1)[0])
        sd = float(np.hypot(sd, slope_gap * w / 2))
        rate = -delta if dirn < 0 else delta
        rows.append({"well": well, "time": Q.index[i], "direction": "shut-in" if dirn < 0 else "restart",
                     "rate": float(rate), "std": float(max(sd, 1e-9))})
    return pd.DataFrame(rows, columns=["well", "time", "direction", "rate", "std"])


def _test_prior(tests: pd.DataFrame | None, wells: list[str], at: pd.Timestamp, value: str, half_life: str,
                cond_weight: dict[str, float]) -> pd.DataFrame:
    """Latest test per well and its confidence weight (0-1) from age and conditions."""
    out = pd.DataFrame(index=wells, columns=["test_rate", "test_date", "test_age_days", "test_weight", "condition"],
                       dtype=object)
    if tests is None or not len(tests):
        return out
    t = tests[tests["date"] <= at].sort_values("date").groupby("well").tail(1).set_index("well")
    for w in wells:
        if w not in t.index:
            continue
        r = t.loc[w]
        age = (at - pd.Timestamp(r["date"])) / pd.Timedelta(days=1)
        cond = r.get("condition", "standard") if hasattr(r, "get") else "standard"
        wgt = 0.5 ** (age / (pd.Timedelta(half_life) / pd.Timedelta(days=1))) * cond_weight.get(str(cond), 0.5)
        out.loc[w] = [float(r[value]), r["date"], float(age), float(wgt), cond]
    return out


def virtual_well_tests(facility: pd.Series, on: pd.DataFrame, drivers: dict[str, pd.DataFrame] | None = None,
                       tests: pd.DataFrame | None = None, value: str = "oil", freq: str = "1h",
                       window: str | None = None, step: str = "1D", prior_strength: float = 1.0,
                       test_half_life: str = "60D", condition_weight: dict[str, float] | None = None,
                       slope_ridge: float = 1.0, use_steps: bool = True, step_freq: str = "5min") -> dict[str, Any]:
    """Estimate each well's current rate (and driver sensitivities) from the facility total.

    Parameters
    ----------
    facility:  facility meter (rate units, e.g. bbl/d), any sampling.
    on:        wells x time on-fraction (1 producing, 0 shut in; ``hours_on/24`` for daily data),
               e.g. from :func:`infer_on_status`.
    drivers:   ``{"inj": wells x time frame, "dp": ...}`` - per-well signals that move the rate.
    tests:     well tests (``well, date, <value>[, condition]``); the prior.
    window:    estimate over rolling windows of this length (e.g. ``"7D"``), stepping by ``step``,
               to see trends; ``None`` = one estimate over the whole record.
    prior_strength: how hard a perfect (fresh, standard) test pulls, relative to the data.
    condition_weight: confidence per test condition (default standard 1, others 0.3).
    use_steps: add isolated shut-in / restart steps of the facility total (:func:`step_tests`) as direct
               rate observations - the most trustworthy information when wells cycle.

    Returns ``{"wells": DataFrame, "sensitivities": DataFrame, "fit": {...}, "trend": DataFrame | None}``.
    ``wells`` columns: ``rate, rate_std, informed`` (data, not the prior, set the number), ``test_rate``,
    ``vs_test`` (rate / test), ``share``, ``rank``, ``flag``.
    """
    cw = {"standard": 1.0, **(condition_weight or {})}
    cw.setdefault("_other", 0.3)
    cond_w = {k: v for k, v in cw.items()}
    wells = list(on.columns)
    Q = resample(facility.to_frame("Q"), freq, method="time_weighted")["Q"]
    O = resample(on, freq, method="time_weighted").reindex(Q.index).clip(0, 1)
    D = {k: resample(v[wells], freq, method="time_weighted").reindex(Q.index) for k, v in (drivers or {}).items()}
    steps_all = step_tests(facility, on, freq=step_freq) if use_steps else None

    def solve(sl: slice) -> dict[str, Any]:
        st = None
        if steps_all is not None and len(steps_all):
            st = steps_all[(steps_all["time"] >= Q.loc[sl].index[0]) & (steps_all["time"] <= Q.loc[sl].index[-1])] \
                if len(Q.loc[sl]) else steps_all.iloc[:0]
        r = _solve(Q.loc[sl], O.loc[sl], {k: v.loc[sl] for k, v in D.items()}, tests, value, prior_strength,
                   test_half_life, cond_w, slope_ridge, wells, st)
        return r

    if window is None:
        res = solve(slice(None))
        res["trend"] = None
        res["steps"] = steps_all
        return res
    out, ends = [], pd.date_range(Q.index[0] + pd.Timedelta(window), Q.index[-1], freq=step)
    for e in ends:
        out.append(solve(slice(e - pd.Timedelta(window), e))["wells"]["rate"].rename(e))
    res = solve(slice(ends[-1] - pd.Timedelta(window), None)) if len(ends) else solve(slice(None))
    res["trend"] = pd.DataFrame(out) if out else None
    res["steps"] = steps_all
    return res


def _solve(Q, O, D, tests, value, prior_strength, half_life, cond_w, slope_ridge, wells, steps=None) -> dict[str, Any]:
    ok = Q.notna() & O.notna().all(axis=1)
    for v in D.values():
        ok &= v.notna().all(axis=1) | (O.fillna(0) == 0).all(axis=1) | True
    Q, O = Q[ok], O[ok].fillna(0)
    n, m = len(Q), len(wells)
    cols = [O.to_numpy()]
    names = [("rate", w) for w in wells]
    means = {}
    for k, v in D.items():
        v = v.loc[Q.index].astype(float)
        mu = v.where(O > 0).mean()
        means[k] = mu
        dev = (v - mu).fillna(0).to_numpy() * O.to_numpy()
        cols.append(dev)
        names += [(k, w) for w in wells]
    A = np.hstack(cols)
    y = Q.to_numpy(float)
    scale_y = np.nanstd(y) if np.nanstd(y) > 0 else 1.0
    # prior rows ----------------------------------------------------------
    pri = _test_prior(tests, wells, Q.index[-1] if n else pd.Timestamp.now(), value, half_life,
                      {**cond_w, **{c: cond_w.get(c, cond_w["_other"]) for c in ["high_backpressure",
                                                                                   "different_injection"]}})
    typical = float(np.nanmean(y)) / max(m, 1) if n else 1.0
    P, py = [], []
    n_eff = max(n, 1)
    for i, w in enumerate(wells):
        tw = pri.loc[w, "test_weight"]
        if pd.notna(tw) and tw > 0:
            row = np.zeros(A.shape[1])
            lam = np.sqrt(prior_strength * tw * n_eff / m) * scale_y / max(pri.loc[w, "test_rate"], typical * 0.05) * 0.3
            row[i] = lam
            P.append(row)
            py.append(lam * pri.loc[w, "test_rate"])
        else:  # weak pull toward an equal share so unidentified wells stay sane
            row = np.zeros(A.shape[1])
            lam = np.sqrt(0.02 * n_eff / m) * scale_y / max(typical, 1e-9) * 0.3
            row[i] = lam
            P.append(row)
            py.append(lam * typical)
    resid_sd = scale_y * 0.05
    lw = 1.0
    if n > A.shape[1]:  # rough residual scale from an unregularised fit, to weigh step observations
        th0 = np.linalg.lstsq(A, y, rcond=None)[0]
        r0 = y - A @ th0
        resid_sd = max(float(np.std(r0)), 1e-9)
        # level-regression residuals are serially correlated (other wells drift, slugging...): count
        # n / ((1 + rho) / (1 - rho)) effective rows, so they don't drown the isolated step tests
        rho = float(np.clip(np.corrcoef(r0[:-1], r0[1:])[0, 1], 0, 0.98)) if n > 3 else 0.0
        lw = float(np.sqrt((1 - rho) / (1 + rho)))
    n_steps = np.zeros(m)
    if steps is not None and len(steps):
        pos = {w: i for i, w in enumerate(wells)}
        for _, e in steps.iterrows():
            if e["well"] not in pos:
                continue
            row = np.zeros(A.shape[1])
            wgt = resid_sd / max(e["std"], resid_sd * 0.05)
            row[pos[e["well"]]] = wgt
            P.append(row)
            py.append(wgt * e["rate"])
            n_steps[pos[e["well"]]] += 1
    for j in range(m, A.shape[1]):  # ridge on sensitivities
        row = np.zeros(A.shape[1])
        sd = np.std(A[:, j]) or 1.0
        row[j] = np.sqrt(slope_ridge) * sd
        P.append(row)
        py.append(0.0)
    Af = np.vstack([A * lw, np.array(P)])
    yf = np.r_[y * lw, py]
    lb = np.r_[np.zeros(m), np.full(A.shape[1] - m, -np.inf)]
    sol = lsq_linear(Af, yf, bounds=(lb, np.full(A.shape[1], np.inf)), lsmr_tol="auto")
    theta = sol.x
    resid = y - A @ theta
    sigma2 = float(resid @ resid / max(n - A.shape[1] / 2, 1))
    try:
        cov = np.linalg.pinv(Af.T @ Af) * sigma2
        std = np.sqrt(np.clip(np.diag(cov), 0, None))
        Ad = np.vstack([A * lw] + ([np.array(P)[-int(n_steps.sum()) - (A.shape[1] - m):][: int(n_steps.sum())]]
                              if n_steps.sum() else []))
        cov_d = np.linalg.pinv(Ad.T @ Ad + 1e-9 * np.eye(A.shape[1])) * sigma2  # data (+ steps), no prior
        std_d = np.sqrt(np.clip(np.diag(cov_d), 0, None))
    except np.linalg.LinAlgError:  # pragma: no cover
        std = std_d = np.full(A.shape[1], np.nan)
    rate = pd.Series(theta[:m], index=wells)
    out = pd.DataFrame({"rate": rate, "rate_std": std[:m]}, index=wells)
    # informed: the data alone pin the rate to within 25 %
    out["informed"] = std_d[:m] < 0.25 * np.maximum(rate.to_numpy(), typical * 0.1)
    out["n_step_tests"] = n_steps.astype(int)
    out = out.join(pri)
    out["vs_test"] = out["rate"] / pd.to_numeric(out["test_rate"], errors="coerce")
    out["share"] = out["rate"] / out["rate"].sum()
    out["rank"] = out["rate"].rank(ascending=False).astype(int)

    def flag(r: pd.Series) -> str:
        if pd.isna(r["test_rate"]):
            return "no test - estimate only" if r["informed"] else "no test, not identifiable - test it"
        if not r["informed"]:
            return "not identifiable from this data - rely on/refresh test"
        z = (r["rate"] - r["test_rate"]) / max(r["rate_std"], 1e-9)
        if r["vs_test"] < 0.8 and z < -2:
            return "below test - retest / investigate"
        if r["vs_test"] > 1.25 and z > 2:
            return "above test - test likely stale or non-standard"
        return "consistent with test"

    out["flag"] = out.apply(flag, axis=1)
    sens = pd.DataFrame({k: pd.Series(theta[m * (j + 1): m * (j + 2)], index=wells) for j, k in enumerate(D)})
    sens_std = pd.DataFrame({k: pd.Series(std[m * (j + 1): m * (j + 2)], index=wells) for j, k in enumerate(D)})
    if len(D):
        sens = sens.join(sens_std.add_suffix("_std"))
        for k in D:
            sens[f"{k}_mean"] = means[k]
    r2 = 1 - np.var(resid) / max(np.var(y), 1e-300) if n else float("nan")
    return {"wells": out.sort_values("rate", ascending=False), "sensitivities": sens,
            "fit": {"n": n, "r2": float(r2), "residual_std": float(np.sqrt(max(sigma2, 0))),
                    "facility_mean": float(np.mean(y)) if n else float("nan"),
                    "sum_of_tests": float(pd.to_numeric(out["test_rate"], errors="coerce").sum())}}


def reallocate_lift_gas(marginal: pd.Series, current: pd.Series, marginal_std: pd.Series | None = None,
                        total: float | None = None, max_change: float = 0.25, min_rate: float | pd.Series = 0.0,
                        max_rate: float | pd.Series = np.inf, step: float | None = None,
                        diminishing: float = 0.5, min_z: float = 2.0) -> pd.DataFrame:
    """Move lift gas from low-marginal to high-marginal wells (equal-slope rule) within bounds.

    ``marginal`` = d(rate)/d(injection) per well at today's injection (e.g. the ``inj`` sensitivity from
    :func:`virtual_well_tests`); uncertain marginals are shrunk by ``marginal_std`` (lower confidence
    bound for receivers, upper for donors). Each well may move at most ``max_change`` x its current
    injection; ``diminishing`` makes the marginal fall as a well gets more gas (gas-lift curves are
    concave: m(q) = m0 * (1 - diminishing * (q - q0)/q0)). Total injection is held at ``total``
    (default: current total). Wells whose marginal is not statistically clear (``|m| / std < min_z``)
    are left alone and marked ``needs_step_test`` - moving gas on noise loses oil. Returns per-well
    current/new injection, change, expected uplift and status.
    """
    wells = list(marginal.index)
    cur = current.reindex(wells).astype(float)
    m0 = marginal.astype(float).fillna(0)
    sd = (marginal_std.reindex(wells).fillna(0) if marginal_std is not None else pd.Series(0.0, index=wells))
    lo = np.maximum(cur * (1 - max_change), pd.Series(min_rate, index=wells) if np.isscalar(min_rate) else min_rate)
    hi = np.minimum(cur * (1 + max_change), pd.Series(max_rate, index=wells) if np.isscalar(max_rate) else max_rate)
    clear = (m0.abs() / sd.replace(0, np.nan)).fillna(np.inf) >= min_z
    lo = lo.where(clear, cur)
    hi = hi.where(clear, cur)
    q = cur.copy()
    step = step or max(float(cur.mean()) * 0.01, 1e-6)
    tot = float(cur.sum()) if total is None else float(total)

    def m_at(w: str, x: float, give: bool) -> float:
        base = (m0[w] + sd[w]) if give else (m0[w] - sd[w])  # conservative
        return base * (1 - diminishing * (x - cur[w]) / max(cur[w], 1e-9))

    # first reconcile the total, then swap while it pays
    for _ in range(100000):
        gap = tot - q.sum()
        if abs(gap) < step / 2:
            break
        if gap > 0:
            c = [w for w in wells if q[w] + step <= hi[w]]
            if not c:
                break
            w = max(c, key=lambda w: m_at(w, q[w], False))
            q[w] += step
        else:
            c = [w for w in wells if q[w] - step >= lo[w]]
            if not c:
                break
            w = min(c, key=lambda w: m_at(w, q[w], True))
            q[w] -= step
    for _ in range(100000):
        rec = [w for w in wells if q[w] + step <= hi[w]]
        don = [w for w in wells if q[w] - step >= lo[w]]
        if not rec or not don:
            break
        r = max(rec, key=lambda w: m_at(w, q[w], False))
        d = min(don, key=lambda w: m_at(w, q[w], True))
        if r == d or m_at(r, q[r], False) <= m_at(d, q[d], True) + 1e-12:
            break
        q[r] += step
        q[d] -= step
    out = pd.DataFrame({"current": cur, "new": q, "change": q - cur, "marginal": m0, "marginal_std": sd})
    # expected uplift with the concave marginal (integral of m)
    dq = out["change"]
    out["expected_uplift"] = m0 * dq - m0 * diminishing * dq ** 2 / (2 * cur.clip(lower=1e-9))
    out["status"] = np.where(~clear, "needs_step_test", np.where(dq > 0, "increase", np.where(dq < 0, "decrease", "hold")))
    return out.sort_values("change", ascending=False)


def facility_step_noise(facility: pd.Series, hold: str = "4h", freq: str = "5min",
                        on: pd.DataFrame | None = None) -> float:
    """Typical error of a before/after comparison of ``hold``-long facility averages (quiet-period estimate):
    robust std of the difference between consecutive ``hold`` means. Pass ``on`` (wells x time) to skip
    comparisons that span a shut-in or restart."""
    q = resample(facility.to_frame("Q"), freq, method="time_weighted")["Q"]
    m = q.rolling(hold).mean()
    dd = (m - m.shift(freq=pd.Timedelta(hold)).reindex(m.index))
    if on is not None:
        allon = (resample(on, freq, method="time_weighted").reindex(q.index).ffill().min(axis=1) >= 0.999)
        clean = allon.astype(float).rolling(pd.Timedelta(hold) * 2).min() >= 1
        dd = dd[clean.reindex(dd.index).fillna(False)]
    dd = dd.dropna()
    return float((dd - dd.median()).abs().median() * 1.4826)


def plan_step_tests(current_inj: pd.Series, facility_noise: float, marginal_guess: float | pd.Series = 0.08,
                    max_change: float = 0.3, z: float = 3.0, hold: str = "4h", gap: str = "2h",
                    start: Any = None) -> pd.DataFrame:
    """Design injection step tests that the *facility meter* can resolve, one well at a time.

    ``facility_noise`` = std of the facility-step estimate for a ``hold`` window (from
    :func:`step_tests` ``std`` column, or the meter's short-term noise). A step of ``d_inj`` in one well
    should move the facility by ``marginal * d_inj`` >= ``z * facility_noise``; the step is capped at
    ``max_change`` x current injection (wells where even that is too small are marked
    ``undetectable - use test separator``). Returns a schedule: well, step size, start/end (staggered so
    each step is isolated), expected facility response.
    """
    m = marginal_guess if isinstance(marginal_guess, pd.Series) else pd.Series(marginal_guess, index=current_inj.index)
    need = z * facility_noise / m.abs().clip(lower=1e-9)
    step = np.minimum(need, current_inj * max_change)
    detectable = need <= current_inj * max_change
    t0 = pd.Timestamp(start) if start is not None else pd.Timestamp.now().ceil("h")
    rows, t = [], t0
    for w in current_inj.sort_values(ascending=False).index:
        if not detectable[w]:
            rows.append({"well": w, "step_mscfd": float(step[w]), "start": None, "end": None,
                         "expected_facility_change": float(m[w] * step[w]), "status": "undetectable - use test separator"})
            continue
        rows.append({"well": w, "step_mscfd": float(round(step[w], 0)), "start": t, "end": t + pd.Timedelta(hold),
                     "expected_facility_change": float(m[w] * step[w]), "status": "scheduled"})
        t = t + pd.Timedelta(hold) + pd.Timedelta(gap)
    return pd.DataFrame(rows)
