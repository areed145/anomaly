"""Automated process identification and key-variable identification.

Point it at a few days of historian data for a unit, facility or field (tens to
hundreds of tags) and it works out, without a P&ID or AF template:

* **what each tag is** - continuous measurement, setpoint-like (piecewise
  constant), status/binary, counter/totaliser, oscillating (with its period),
  constant/dead (:func:`classify_tags`);
* **control loops** - PV/SP/OP(/MODE) groups from naming conventions, plus
  SP->PV pairing from behaviour when names don't help (:func:`find_loops`);
* **who moves whom, and how fast** - prewhitened lagged cross-correlation
  between every pair of tags gives a directed lead/lag graph, optionally
  confirmed with Granger tests (:func:`lead_lag`, :func:`granger`);
* **process units** - clusters of tags that move together (:func:`cluster_tags`);
* **key variables** - ranked by centrality in the lead/lag graph, share of
  process variance (PCA), how many others they drive, and how predictable they
  are from the rest (:func:`rank_key_variables`); redundant instruments are
  grouped;
* **dynamic models** - first-order-plus-dead-time (gain, time constant, dead
  time) from a driver to a responder or from controller output to PV
  (:func:`fit_fopdt`);
* **a monitoring plan** - :meth:`ProcessMap.suggest_monitors` turns all of
  that into pipeline configs (PCA per unit, proxy models for key variables from
  their drivers, sensor fusion for redundant groups, flatline for every
  measurement, loop assessments).

Everything is plain numpy/scipy, so it runs in seconds on a few hundred tags.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

from .preprocessing import infer_sampling, resample

# ---------------------------------------------------------------------- tag typing
_SUFFIX = re.compile(r"^(?P<base>.+?)[\.\-_ :/](?P<suffix>PV|SP|SV|OP|OUT|MV|CO|OUTPUT|MODE|MD|AUTO)$", re.I)
_ROLE = {"PV": "pv", "SP": "sp", "SV": "sp", "OP": "op", "OUT": "op", "MV": "op", "CO": "op", "OUTPUT": "op",
         "MODE": "mode", "MD": "mode", "AUTO": "mode"}


def classify_tags(df: pd.DataFrame) -> pd.DataFrame:
    """One row per tag: ``kind`` (constant | status | setpoint | counter | oscillating | continuous),
    ``n_levels``, ``hold_fraction`` (share of unchanged steps), ``period`` (if oscillating), ``std``."""
    rows = []
    for c in df.columns:
        s = pd.to_numeric(df[c], errors="coerce").dropna()
        r: dict[str, Any] = {"tag": c, "n": len(s), "std": float(s.std()) if len(s) > 1 else 0.0, "period": None}
        if len(s) < 10 or not np.isfinite(r["std"]) or r["std"] <= 1e-9 * (abs(s.mean()) + 1):
            r.update(kind="constant", n_levels=int(s.nunique()), hold_fraction=1.0)
            rows.append(r)
            continue
        v = s.to_numpy()
        dv = np.diff(v)
        n_levels = int(s.nunique())
        hold = float(np.mean(np.abs(dv) <= 1e-9 * (np.abs(v[:-1]) + 1)))
        r.update(n_levels=n_levels, hold_fraction=hold)
        if n_levels <= 3 and np.allclose(v, np.round(v)):
            r["kind"] = "status"
        elif np.mean(dv >= 0) > 0.98 and v[-1] - v[0] > 5 * r["std"] * 0.1 and hold < 0.9:
            r["kind"] = "counter"
        elif hold > 0.9 and n_levels < max(30, len(v) * 0.01):
            r["kind"] = "setpoint"
        else:
            p = _dominant_period(v)
            r["period"] = p * _step(df.index) if p is not None else None
            if p is not None and len(v) / p >= 8:
                r["kind"] = "oscillating"
            else:
                r["kind"] = "continuous"
        rows.append(r)
    return pd.DataFrame(rows).set_index("tag")


def _step(idx: pd.Index) -> Any:
    if isinstance(idx, pd.DatetimeIndex) and len(idx) > 1:
        return pd.Timedelta(np.median(np.diff(idx.as_unit("ns").asi8)), "ns")
    return 1


def _dominant_period(v: np.ndarray, min_share: float = 0.4) -> float | None:
    """Period (samples) of a clear spectral peak of the detrended signal, else None."""
    x = v - np.polyval(np.polyfit(np.arange(len(v)), v, 1), np.arange(len(v)))
    if len(x) < 64:
        return None
    p = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    p[:3] = 0  # ignore trend / very slow drift
    k = int(np.argmax(p))
    band = p[max(k - 2, 0):k + 3].sum()
    if k == 0 or band / p.sum() < min_share:
        return None
    return len(x) / k


# ---------------------------------------------------------------------- loops
def find_loops(df: pd.DataFrame, kinds: pd.DataFrame | None = None, min_track: float = 0.8) -> dict[str, dict[str, str]]:
    """Control loops ``{name: {"pv": tag, "sp": tag, "op": tag, "mode": tag}}``.

    1. Naming: ``FIC-101.PV / .SP / .OUT / .MODE`` and variants (``_PV``, ``:SV``, ``.MV``, ``.CO``...).
    2. Behaviour (for setpoint-like tags not matched by name): the continuous tag that *tracks* it -
       high correlation of levels and small mean |PV - SP| relative to the SP moves.
    """
    loops: dict[str, dict[str, str]] = {}
    for c in df.columns:
        m = _SUFFIX.match(str(c))
        if m:
            loops.setdefault(m["base"], {})[_ROLE[m["suffix"].upper()]] = c
    loops = {k: v for k, v in loops.items() if "pv" in v and ("sp" in v or "op" in v)}
    used = {t for v in loops.values() for t in v.values()}
    kinds = classify_tags(df) if kinds is None else kinds
    sps = [t for t in kinds.index[kinds["kind"] == "setpoint"] if t not in used]
    cand = [t for t in kinds.index[kinds["kind"].isin(["continuous", "oscillating"])] if t not in used]
    for sp in sps:
        s = df[sp]
        if s.std() == 0:
            continue
        best, score = None, min_track
        for pv in cand:
            x = df[pv]
            ok = s.notna() & x.notna()
            if ok.sum() < 20:
                continue
            r = np.corrcoef(s[ok], x[ok])[0, 1]
            err = np.mean(np.abs(x[ok] - s[ok])) / (s[ok].std() + 1e-12)
            sc = r - 0.1 * err
            if r > min_track and err < 1.0 and sc > score:
                best, score = pv, sc
        if best is not None:
            loops[f"{best}<-{sp}"] = {"pv": best, "sp": sp}
            cand.remove(best)
    return loops


# ---------------------------------------------------------------------- lead / lag
def _prewhiten(x: np.ndarray, order: int = 2) -> np.ndarray:
    """Residuals of an AR(order) fit (removes autocorrelation so cross-correlation peaks mean something)."""
    x = x - np.nanmean(x)
    x = np.nan_to_num(x)
    n = len(x)
    if n <= order + 5:
        return x
    X = np.column_stack([x[order - k - 1:n - k - 1] for k in range(order)])
    y = x[order:]
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = np.zeros(n)
    e[order:] = y - X @ coef
    return e


def _xcorr_block(F: np.ndarray, i: int, cols: np.ndarray, nfft: int, n: int, L: int):
    """Best lag and value of the cross-correlation of column ``i`` with ``cols`` (both directions)."""
    cc = np.fft.irfft(F[:, [i]].conj() * F[:, cols], nfft, axis=0) / n  # cc[k, j] = corr(z_i[t], z_j[t+k])
    pos = cc[: L + 1]  # i leads j by k
    r = np.arange(pos.shape[1])
    kp = np.abs(pos).argmax(axis=0)
    vp = pos[kp, r]
    if L > 0:
        neg = cc[-L:][::-1]  # j leads i by k (k=1..L)
        kn = np.abs(neg).argmax(axis=0)
        vn = neg[kn, r]
    else:
        kn, vn = np.zeros_like(kp), np.zeros_like(vp)
    return kp, vp, kn, vn, pos[0]


def _prep(X: np.ndarray, prewhiten: bool) -> tuple[np.ndarray, np.ndarray]:
    Z = np.column_stack([_prewhiten(X[:, j]) if prewhiten else X[:, j] - X[:, j].mean() for j in range(X.shape[1])])
    sd = Z.std(axis=0)
    keep = sd > 1e-12
    return Z[:, keep] / sd[keep], keep


def lead_lag(df: pd.DataFrame, max_lag: int = 60, min_corr: float = 0.25, prewhiten: bool = True,
             tags: list[str] | None = None, smooth: int | None = None, screen_above: int = 150,
             screen_factor: float = 0.5) -> pd.DataFrame:
    """All-pairs lagged cross-correlation (FFT), one row per related pair.

    Columns: ``source, target, lag`` (samples, >= 0; ``source`` leads), ``corr`` (signed, at that lag),
    ``corr0`` (at lag 0), ``strength`` = |corr|. ``lag == 0`` means simultaneous (direction unknown).

    Signals are lightly smoothed (``smooth`` samples, default ``max_lag // 20``) before prewhitening so
    that independent measurement noise does not swamp the process dynamics.

    Scaling: the work grows with the square of the tag count. Above ``screen_above`` tags a coarse pass
    on block-averaged data (about 2,000 rows) finds candidate pairs, keeping any whose coarse correlation
    reaches ``screen_factor * min_corr``, and only those are computed at full resolution. Set
    ``screen_above=None`` to always compute every pair at full resolution.
    """
    tags = list(df.columns) if tags is None else tags
    w = max(1, max_lag // 20) if smooth is None else max(int(smooth), 1)
    X = df[tags].interpolate(limit_direction="both").rolling(w, min_periods=1).mean().to_numpy(float)
    n = len(X)
    Z, keep = _prep(X, prewhiten)
    names = [t for t, k in zip(tags, keep, strict=True) if k]
    K = len(names)
    L = min(max_lag, n // 4)
    nfft = 1 << int(np.ceil(np.log2(n + L + 1)))  # enough padding for lags up to L without wrap-around
    F = np.fft.rfft(Z, nfft, axis=0)

    candidates: list[np.ndarray] | None = None
    if screen_above is not None and K > screen_above and n > 4000:
        d = int(np.ceil(n / 2000))
        m = n // d
        Xc = X[: m * d][:, keep]
        Xc = Xc.reshape(m, d, -1).mean(axis=1)
        Zc, keep_c = _prep(Xc, prewhiten)
        Lc = max(1, int(np.ceil(L / d)))
        nfc = 1 << int(np.ceil(np.log2(m + Lc + 1)))
        Fc = np.zeros((nfc // 2 + 1, K), dtype=complex)
        Fc[:, keep_c] = np.fft.rfft(Zc, nfc, axis=0)
        candidates = []
        for i in range(K - 1):
            cols = np.arange(i + 1, K)
            _, vp, _, vn, _ = _xcorr_block(Fc, i, cols, nfc, m, Lc)
            best = np.maximum(np.abs(vp), np.abs(vn))
            candidates.append(cols[(best >= screen_factor * min_corr) | ~keep_c[cols]])

    src_l, tgt_l, lag_l, v_l, c0_l = [], [], [], [], []
    names_a = np.array(names, dtype=object)
    for i in range(K - 1):
        cols = np.arange(i + 1, K) if candidates is None else candidates[i]
        if not len(cols):
            continue
        kp, vp, kn, vn, c0 = _xcorr_block(F, i, cols, nfft, n, L)
        hit = np.maximum(np.abs(vp), np.abs(vn)) >= min_corr
        if not hit.any():
            continue
        cols, kp, vp, kn, vn, c0 = cols[hit], kp[hit], vp[hit], kn[hit], vn[hit], c0[hit]
        fwd = np.abs(vp) >= np.abs(vn)
        src_l.append(np.where(fwd, i, cols))
        tgt_l.append(np.where(fwd, cols, i))
        lag_l.append(np.where(fwd, kp, kn + 1))
        v_l.append(np.where(fwd, vp, vn))
        c0_l.append(c0)
    if src_l:
        v = np.concatenate(v_l)
        out = pd.DataFrame({"source": names_a[np.concatenate(src_l)], "target": names_a[np.concatenate(tgt_l)],
                            "lag": np.concatenate(lag_l).astype(int), "corr": v.astype(float),
                            "corr0": np.concatenate(c0_l).astype(float), "strength": np.abs(v).astype(float)})
    else:
        out = pd.DataFrame(columns=["source", "target", "lag", "corr", "corr0", "strength"])
    return out.sort_values("strength", ascending=False, kind="stable").reset_index(drop=True)


def granger(x: pd.Series | np.ndarray, y: pd.Series | np.ndarray, lags: int = 5) -> dict[str, float]:
    """Does ``x`` help predict ``y`` beyond ``y``'s own past?  F-test of nested linear models."""
    x = np.nan_to_num(np.asarray(x, float) - np.nanmean(x))
    y = np.nan_to_num(np.asarray(y, float) - np.nanmean(y))
    n = len(y)
    if n < 3 * lags + 10:
        return {"F": float("nan"), "p": float("nan")}
    Y = y[lags:]
    own = np.column_stack([y[lags - k:n - k] for k in range(1, lags + 1)] + [np.ones(n - lags)])
    full = np.column_stack([own] + [x[lags - k:n - k] for k in range(1, lags + 1)])
    r0 = Y - own @ np.linalg.lstsq(own, Y, rcond=None)[0]
    r1 = Y - full @ np.linalg.lstsq(full, Y, rcond=None)[0]
    s0, s1 = r0 @ r0, r1 @ r1
    df1, df2 = lags, len(Y) - full.shape[1]
    F = ((s0 - s1) / df1) / max(s1 / df2, 1e-300)
    return {"F": float(F), "p": float(stats.f.sf(F, df1, df2))}


# ---------------------------------------------------------------------- clustering
def cluster_tags(df: pd.DataFrame, threshold: float = 0.6, edges: pd.DataFrame | None = None) -> dict[str, list[str]]:
    """Group tags that move together (average-linkage on 1 - |r|, using the larger of the level
    correlation and the best lagged prewhitened correlation). ``threshold`` is the |r| needed to join."""
    cols = list(df.columns)
    if len(cols) < 2:
        return {"unit_1": cols}
    filled = df.interpolate(limit_direction="both")
    vals = filled.to_numpy(dtype=float)
    if np.isfinite(vals).all():  # fast path: numpy correlation, no pairwise NaN handling needed
        with np.errstate(invalid="ignore", divide="ignore"):
            c = np.nan_to_num(np.abs(np.corrcoef(vals, rowvar=False)), nan=0.0)
    else:
        c = filled.corr().abs().fillna(0).to_numpy().copy()
    if edges is not None and len(edges):
        pos = {t: i for i, t in enumerate(cols)}
        for s, t, v in edges[["source", "target", "strength"]].itertuples(index=False):
            if s in pos and t in pos:
                i, j = pos[s], pos[t]
                c[i, j] = c[j, i] = max(c[i, j], v)
    np.fill_diagonal(c, 1)
    dist = squareform(np.clip(1 - c, 0, 1), checks=False)
    lab = fcluster(linkage(dist, "average"), 1 - threshold, criterion="distance")
    groups: dict[str, list[str]] = {}
    for t, g in zip(cols, lab, strict=True):
        groups.setdefault(int(g), []).append(t)
    named, singles = {}, []
    for k, (_, g) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1]))):
        if len(g) == 1:
            singles += g
        else:
            named[f"unit_{k + 1}"] = g
    if singles:
        named["independent"] = singles
    return named


# ---------------------------------------------------------------------- key variables
def rank_key_variables(df: pd.DataFrame, edges: pd.DataFrame, kinds: pd.DataFrame | None = None,
                       loops: dict | None = None, redundant_r: float = 0.98) -> pd.DataFrame:
    """Rank measurements by how much of the process they explain / drive.

    Columns: ``key_score`` (0-1), ``centrality`` (sum of edge strengths), ``drives`` / ``driven_by``
    (lagged out / in edges), ``pca_share`` (share of variance in the leading PCs), ``predictability``
    (R^2 from all other tags - high = good soft-sensor/proxy target, low = independent input or noise),
    ``role`` (driver | responder | hub | independent | setpoint | status ...), ``redundant_with``.
    """
    kinds = classify_tags(df) if kinds is None else kinds
    meas = [t for t in df.columns if kinds.loc[t, "kind"] in ("continuous", "oscillating")]
    X = df[meas].interpolate(limit_direction="both")
    X = (X - X.mean()) / X.std().replace(0, np.nan)
    X = X.dropna(axis=1)
    meas = list(X.columns)
    out = pd.DataFrame(index=list(df.columns))
    out["kind"] = kinds["kind"]
    if not meas:
        return out
    C = np.corrcoef(X.to_numpy().T) if len(meas) > 1 else np.ones((1, 1))
    # PCA share
    w, V = np.linalg.eigh(C)
    w, V = w[::-1], V[:, ::-1]
    k = int(np.searchsorted(np.cumsum(w) / w.sum(), 0.8) + 1)
    share = (V[:, :k] ** 2 * w[:k]).sum(axis=1) / w[:k].sum()
    out.loc[meas, "pca_share"] = share / share.max()
    # predictability (R^2 from the others) via the inverse correlation matrix
    try:
        Ci = np.linalg.pinv(C + 1e-6 * np.eye(len(meas)))
        out.loc[meas, "predictability"] = np.clip(1 - 1 / np.diag(Ci), 0, 1)
    except np.linalg.LinAlgError:  # pragma: no cover
        pass
    e = edges[edges["source"].isin(df.columns) & edges["target"].isin(df.columns)]
    directed = e[e["lag"] > 0]
    out["drives"] = directed.groupby("source")["strength"].sum().reindex(out.index).fillna(0)
    out["driven_by"] = directed.groupby("target")["strength"].sum().reindex(out.index).fillna(0)
    tot = pd.concat([e.groupby("source")["strength"].sum(), e.groupby("target")["strength"].sum()], axis=1).sum(axis=1)
    out["centrality"] = tot.reindex(out.index).fillna(0)
    out["n_links"] = pd.concat([e["source"], e["target"]]).value_counts().reindex(out.index).fillna(0).astype(int)

    def norm(s: pd.Series) -> pd.Series:
        s = s.fillna(0)
        return s / s.max() if s.max() > 0 else s

    score = 0.4 * norm(out["centrality"]) + 0.3 * norm(out.get("pca_share", 0 * out["centrality"])) + \
        0.3 * norm(out["drives"])
    score[~out.index.isin(meas)] = 0
    out["key_score"] = score.round(3)
    # roles
    loop_role = {}
    for name, lp in (loops or {}).items():
        for r, t in lp.items():
            loop_role[t] = {"pv": "controlled", "sp": "setpoint", "op": "manipulated", "mode": "mode"}[r] + f" ({name})"

    def role(t: str) -> str:
        if t in loop_role:
            return loop_role[t]
        kd = out.loc[t, "kind"]
        if kd not in ("continuous", "oscillating"):
            return kd
        d, b = out.loc[t, "drives"], out.loc[t, "driven_by"]
        if out.loc[t, "n_links"] == 0:
            return "independent"
        if d > 1.5 * b and d > 0:
            return "driver"
        if b > 1.5 * d and b > 0:
            return "responder"
        return "hub"

    out["role"] = [role(t) for t in out.index]
    red = {}
    if len(meas) > 1:
        for i, a in enumerate(meas):
            mates = [meas[j] for j in np.flatnonzero(np.abs(C[i]) >= redundant_r) if j != i]
            if mates:
                red[a] = mates
    out["redundant_with"] = [red.get(t, []) for t in out.index]
    return out.sort_values("key_score", ascending=False)


# ---------------------------------------------------------------------- FOPDT identification
def _fo_response(u: np.ndarray, a: float) -> np.ndarray:
    """Unit-gain first-order response to ``u`` (pole ``a``), started in steady state."""
    from scipy.signal import lfilter

    return lfilter([1 - a], [1, -a], u, zi=[a * u[0]])[0]


def fit_fopdt(u: pd.Series | np.ndarray, y: pd.Series | np.ndarray, max_deadtime: int = 30,
              dt: Any = None, n_tau: int = 40) -> dict[str, Any]:
    """First-order-plus-dead-time model ``y = K / (tau s + 1) e^{-theta s} u + c`` from data.

    Output-error fit (the model is *simulated* from ``u`` alone and compared with ``y``), which is far
    less biased than one-step ARX regression on noisy or closed-loop data: grid over dead time and a
    log-spaced grid of time constants (gain and offset solved exactly), then a local refinement of tau.
    Also tries an integrating model (levels, line pack) and keeps whichever simulates better.

    Returns gain ``K``, ``tau_samples``, ``deadtime_samples`` (and ``tau`` / ``deadtime`` as timedeltas when
    a DatetimeIndex or ``dt`` is given), ``r2_sim`` (free-run fit) and ``ok`` (fit is usable: r2_sim > 0.3).
    Needs the input to move (steps, setpoint changes, controller action); for loops in automatic the
    result is a starting point, not a substitute for a bump test.
    """
    from scipy.optimize import minimize_scalar

    if dt is None and isinstance(u, pd.Series) and isinstance(u.index, pd.DatetimeIndex):
        dt = _step(u.index)
    u = np.asarray(pd.Series(np.asarray(u, float)).interpolate(limit_direction="both"))
    y = np.asarray(pd.Series(np.asarray(y, float)).interpolate(limit_direction="both"))
    n = len(y)
    max_deadtime = int(min(max_deadtime, max(n // 5, 0)))
    if n < 30 or np.std(u) == 0 or np.std(y) == 0:
        return {"ok": False, "why": "too short or no movement"}
    vy = np.var(y)

    def shifted(d: int) -> np.ndarray:
        return np.r_[np.full(d + 1, u[0]), u[: n - d - 1]]

    def sse(a: float, us: np.ndarray) -> tuple[float, float, float]:
        x = _fo_response(us, a)
        A = np.column_stack([x, np.ones(n)])
        (k, c), *_ = np.linalg.lstsq(A, y, rcond=None)
        r = y - A @ np.array([k, c])
        return float(r @ r), float(k), float(c)

    taus = np.geomspace(0.3, max(n / 5, 1.0), n_tau)
    best = None
    for d in range(0, max_deadtime + 1):
        us = shifted(d)
        for tau in taus:
            e, k, c = sse(float(np.exp(-1 / tau)), us)
            if best is None or e < best[0] * (1 - 1e-6):  # ties -> shorter dead time, faster tau
                best = (e, d, tau, k, c)
    e, d, tau, k, c = best
    us = shifted(d)
    lo, hi = np.log(tau / 1.5), np.log(tau * 1.5)
    opt = minimize_scalar(lambda lt: sse(float(np.exp(-1 / np.exp(lt))), us)[0], bounds=(lo, hi), method="bounded")
    if opt.fun < e:
        tau = float(np.exp(opt.x))
        e, k, c = sse(float(np.exp(-1 / tau)), us)
    r2 = 1 - e / n / vy
    out: dict[str, Any] = {"ok": bool(r2 > 0.3), "type": "fopdt", "gain": k, "tau_samples": float(tau),
                           "deadtime_samples": int(d), "r2_sim": float(r2)}
    # integrating alternative: y = y0 + K * cumsum(u - u_ref)
    best_i = None
    for di in range(0, max_deadtime + 1, max(1, max_deadtime // 20)):
        cu = np.cumsum(shifted(di) - np.mean(u))
        A = np.column_stack([cu, np.arange(n), np.ones(n)])
        cf, *_ = np.linalg.lstsq(A, y, rcond=None)
        r2i = 1 - np.var(y - A @ cf) / vy
        if best_i is None or r2i > best_i[0]:
            best_i = (r2i, di, cf)
    if best_i is not None and best_i[0] > r2 + 0.1 and best_i[0] > 0.3:
        out = {"ok": True, "type": "integrating", "gain": float(best_i[2][0]), "tau_samples": None,
               "deadtime_samples": int(best_i[1]), "r2_sim": float(best_i[0])}
    if not out["ok"]:
        out["why"] = "poor free-run fit: little excitation, closed-loop masking, or not a first-order path"
    if isinstance(dt, pd.Timedelta):
        if out.get("tau_samples") is not None:
            out["tau"] = str(pd.Timedelta(dt * out["tau_samples"]).round("1s"))
        out["deadtime"] = str(pd.Timedelta(dt * out["deadtime_samples"]).round("1s"))
    return out


def identify_loop(pv: pd.Series, op: pd.Series, sp: pd.Series | None = None, mode: pd.Series | None = None,
                  window: int = 240, max_deadtime: int = 30, min_step: float = 0.02) -> dict[str, Any]:
    """Process model (OP -> PV) for a control loop from routine data.

    Fitting OP -> PV over long closed-loop stretches is biased (the controller hides the process), so
    this looks for *excitation episodes* - setpoint changes, and OP steps while in manual - fits FOPDT
    on a window after each, and returns the median of the usable fits plus the per-episode results.
    """
    sp_moves = []
    if sp is not None and sp.std() > 0:
        d = sp.diff().abs()
        rng_ = sp.max() - sp.min()
        sp_moves = list(np.flatnonzero((d > min_step * max(rng_, 1e-12)).to_numpy()))
    if mode is not None:
        man = (mode.fillna(1) < 0.5).to_numpy()
        dop = op.diff().abs().to_numpy()
        thr = min_step * max(op.max() - op.min(), 1e-12)
        sp_moves += list(np.flatnonzero(man & (dop > thr)))
    sp_moves = sorted(sp_moves)
    starts = []
    for i in sp_moves:
        if not starts or i - starts[-1] > window:
            starts.append(i)
    fits = []
    for i in starts:
        a, b = max(i - window // 6, 0), min(i + window, len(pv))
        f = fit_fopdt(op.iloc[a:b], pv.iloc[a:b], max_deadtime=max_deadtime)
        f["start"] = pv.index[i]
        fits.append(f)
    good = [f for f in fits if f.get("ok") and f.get("type") == "fopdt"]
    if not good:
        f = fit_fopdt(op, pv, max_deadtime=max_deadtime)
        f.update({"method": "whole record (closed loop - treat as indicative)", "n_episodes": 0})
        if f.get("ok"):
            f["ok"] = False
            f["why"] = "no setpoint changes or manual OP steps to identify from; closed-loop fit is biased"
        return f
    med = {k: float(np.median([g[k] for g in good])) for k in ("gain", "tau_samples", "deadtime_samples", "r2_sim")}
    out = {"ok": True, "type": "fopdt", **med, "deadtime_samples": int(round(med["deadtime_samples"])),
           "method": "setpoint/manual-step episodes", "n_episodes": len(good),
           "episodes": [{k: v for k, v in g.items() if k in ("start", "gain", "tau_samples", "deadtime_samples", "r2_sim")}
                        for g in good]}
    if isinstance(pv.index, pd.DatetimeIndex):
        dt = _step(pv.index)
        out["tau"] = str(pd.Timedelta(dt * out["tau_samples"]).round("1s"))
        out["deadtime"] = str(pd.Timedelta(dt * out["deadtime_samples"]).round("1s"))
    return out


# ---------------------------------------------------------------------- running condition
_RUN_HINT = re.compile(r"(?i)speed|rpm|run|status|state|amps|current|hz|freq|load")


def _q(tag: str) -> str:
    return tag if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(tag)) else f"`{tag}`"


def infer_running(df: pd.DataFrame, kinds: pd.DataFrame | None = None, min_down: float = 0.002,
                  max_down: float = 0.6, min_separation: float = 4.0, agree: float = 0.6) -> dict[str, Any]:
    """Infer the running condition (when is the equipment actually operating?).

    For every tag, look for a two-cluster split "near zero / off" vs "operating band" (1-D 2-means on the
    values, accepted when the gap between clusters is ``min_separation`` x their spread and the off share is
    between ``min_down`` and ``max_down``). Tags whose off-periods coincide (Jaccard >= ``agree``) are grouped;
    the largest group gives the suggested rule (its best-separated tag, e.g. ``"speed > 310"``) and the
    shutdown periods it implies. Returns ``{"rule", "candidates" (DataFrame), "groups", "down_periods",
    "down_fraction"}``; ``rule`` is ``None`` when the record shows no shutdowns.
    """
    from .utils import to_events

    kinds = classify_tags(df) if kinds is None else kinds
    rows, masks = [], {}
    for c in df.columns:
        if kinds.loc[c, "kind"] in ("constant", "counter", "setpoint"):
            continue
        v = pd.to_numeric(df[c], errors="coerce").dropna()
        if len(v) < 50 or v.nunique() < 2:
            continue
        x = v.to_numpy()
        lo_c, hi_c = np.quantile(x, min_down / 2), np.quantile(x, 0.98)
        if hi_c <= lo_c:
            continue
        thr = (lo_c + hi_c) / 2
        for _ in range(20):  # 1-D 2-means
            a, b_ = x[x <= thr], x[x > thr]
            if not len(a) or not len(b_):
                break
            new_t = (np.median(a) + np.median(b_)) / 2
            if abs(new_t - thr) < 1e-9 * (abs(thr) + 1):
                break
            thr = new_t
        a, b_ = x[x <= thr], x[x > thr]
        if not len(a) or not len(b_):
            continue
        down = len(a) / len(x)
        if not (min_down <= down <= max_down):
            continue
        spread = np.std(a) + np.std(b_) + 1e-12
        gap = np.quantile(b_, 0.05) - np.quantile(a, 0.95)
        sep = (np.median(b_) - np.median(a)) / spread
        near_zero = abs(np.median(a)) < 0.2 * abs(np.median(b_)) + 1e-9
        if sep < min_separation or gap <= 0:
            continue
        cut = float(np.quantile(a, 0.95) + gap / 2)
        cut = float(np.round(cut, max(0, 2 - int(np.floor(np.log10(abs(cut) + 1e-12))))))
        m = (pd.to_numeric(df[c], errors="coerce") <= cut)
        masks[c] = m.fillna(False).to_numpy()
        rows.append({"tag": c, "rule": f"{_q(c)} > {cut:g}", "cut": cut, "down_fraction": float(down),
                     "separation": float(sep), "near_zero_when_off": bool(near_zero)})
    cand = pd.DataFrame(rows, columns=["tag", "rule", "cut", "down_fraction", "separation", "near_zero_when_off"])
    if cand.empty:
        return {"rule": None, "candidates": cand, "groups": [], "down_periods": pd.DataFrame(), "down_fraction": 0.0}
    cand["name_hint"] = cand["tag"].astype(str).str.contains(_RUN_HINT)
    cand = cand.sort_values(["near_zero_when_off", "name_hint", "separation"], ascending=False).reset_index(drop=True)
    groups: list[list[str]] = []
    for t in cand["tag"]:
        for g in groups:
            a, b_ = masks[t], masks[g[0]]
            j = (a & b_).sum() / max((a | b_).sum(), 1)
            if j >= agree:
                g.append(t)
                break
        else:
            groups.append([t])
    cand["group"] = [next(i for i, g in enumerate(groups) if t in g) for t in cand["tag"]]
    nz = cand[cand["near_zero_when_off"]]
    if nz.empty:  # two operating modes but nothing actually stops
        return {"rule": None, "candidates": cand, "groups": groups, "down_periods": pd.DataFrame(),
                "down_fraction": 0.0, "note": "no tag drops to ~0; splits found look like operating modes, not shutdowns"}
    sizes = nz.groupby("group").size()
    main = groups[int(sizes.idxmax())]
    lead = nz[nz["tag"].isin(main)].iloc[0]["tag"]
    rule = cand.set_index("tag").loc[lead, "rule"]
    down = pd.Series(masks[lead], index=df.index)
    ev = to_events(down, merge_gap=max(len(df) // 500, 2), min_duration=3)
    return {"rule": rule, "candidates": cand, "groups": groups, "down_periods": ev[["start", "end", "duration"]],
            "down_fraction": float(down.mean())}


# ---------------------------------------------------------------------- orchestration
@dataclass
class ProcessMap:
    """Result of :func:`discover`."""

    freq: str | None
    tags: pd.DataFrame
    loops: dict[str, dict[str, str]]
    edges: pd.DataFrame
    units: dict[str, list[str]]
    models: pd.DataFrame
    running: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def key_variables(self, n: int = 10) -> pd.DataFrame:
        cols = ["key_score", "role", "kind", "unit", "drives", "driven_by", "pca_share", "predictability", "redundant_with"]
        return self.tags[[c for c in cols if c in self.tags]].head(n)

    def drivers_of(self, tag: str, n: int = 5) -> pd.DataFrame:
        """Tags that lead ``tag`` (strongest first), with lag and sign."""
        e = self.edges
        sub = e[((e["target"] == tag) & (e["lag"] > 0)) | ((e["lag"] == 0) & ((e["target"] == tag) | (e["source"] == tag)))]
        sub = sub.assign(driver=np.where(sub["target"] == tag, sub["source"], sub["target"]))
        return sub[["driver", "lag", "corr", "strength"]].head(n).reset_index(drop=True)

    def suggest_monitors(self, max_proxies: int = 10, min_r2: float = 0.5) -> dict[str, dict]:
        """Pipeline configs for :class:`~sigint.Pipeline` / :class:`~sigint.Monitor` / the service."""
        res = {"freq": self.freq, "operating": (self.running or {}).get("rule")}
        cfg: dict[str, dict] = {}
        rs = {"freq": self.freq, "method": "time_weighted", "max_gap": "1h"} if self.freq else None
        meas = list(self.tags.index[self.tags["kind"].isin(["continuous", "oscillating"])])
        for u, g in self.units.items():
            g = [t for t in g if t in meas]
            if u != "independent" and len(g) >= 3:
                cfg[f"pca_{u}"] = {"columns": g, "resample": rs, "detector": {"name": "pca", "params": {"statistic": "both"}}}
        # proxies for key responders with good predictability
        for t, r in self.tags.iterrows():
            if len([k for k in cfg if k.startswith("proxy_")]) >= max_proxies:
                break
            if t not in meas or (r.get("predictability") or 0) < min_r2 or r["role"].startswith(("driver", "independent")):
                continue
            drv = [d for d in self.drivers_of(t, 6)["driver"] if d in meas and d not in r["redundant_with"]][:5]
            if len(drv) >= 2:
                cfg[f"proxy_{t}"] = {"columns": [t, *drv], "resample": rs,
                                     "detector": {"name": "proxy", "params": {"target": t, "features": drv}}}
        # redundant groups -> sensor fusion
        seen: set[str] = set()
        for t, r in self.tags.iterrows():
            if r.get("redundant_with") and t not in seen:
                grp = [t, *r["redundant_with"]]
                seen |= set(grp)
                cfg[f"fusion_{t}"] = {"columns": grp, "resample": rs, "detector": {"name": "sensor_fusion"}}
        if meas:
            cfg["stuck_sensors"] = {"columns": meas, "detector": {"name": "flatline", "params": {"min_duration": "2h"}}}
        if res["operating"]:
            for c in cfg.values():
                c["operating"] = res["operating"]
        res["monitors"] = cfg
        res["loops"] = self.loops
        res["regime_columns"] = list(self.tags.index[self.tags["kind"].isin(["setpoint", "status"])])
        return res

    def summary(self, n: int = 10) -> str:
        k = self.tags["kind"].value_counts().to_dict()
        lines = [f"{len(self.tags)} tags @ {self.freq}: {k}",
                 f"{len(self.loops)} control loops: {', '.join(list(self.loops)[:12])}",
                 f"{len(self.units)} units: " + "; ".join(f"{u} ({len(g)})" for u, g in self.units.items()),
                 f"running condition: {(self.running or {}).get('rule')} "
                 f"(down {100 * (self.running or {}).get('down_fraction', 0):.1f} % of the time)",
                 f"{len(self.edges)} lead/lag links; top key variables:"]
        for t, r in self.key_variables(n).iterrows():
            lines.append(f"  {t:<28} score={r['key_score']:.2f} role={r['role']}")
        lines += [f"note: {x}" for x in self.notes]
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        tags = self.tags.copy()
        tags["period"] = tags.get("period", pd.Series(dtype=object)).astype(str)
        run = dict(self.running or {})
        for k in ("candidates", "down_periods"):
            if isinstance(run.get(k), pd.DataFrame):
                run[k] = run[k].astype(str).to_dict("records") if k == "down_periods" else run[k].to_dict("records")
        return {"freq": self.freq, "running": run, "tags": tags.reset_index(names="tag").to_dict("records"),
                "loops": self.loops,
                "edges": self.edges.to_dict("records"), "units": self.units, "models": self.models.to_dict("records"),
                "notes": self.notes}


def discover(df: pd.DataFrame, freq: str | None = None, max_lag: Any = "2h", min_corr: float = 0.3,
             unit_threshold: float = 0.6, n_models: int = 20, max_rows: int = 20000) -> ProcessMap:
    """Identify the process from data: tag kinds, loops, lead/lag graph, units, key variables, FOPDT models.

    ``df`` may be irregular (it is resampled to ``freq``, default: the inferred median interval, made
    coarser if needed so at most ``max_rows`` rows are analysed). Use a window with some movement in it -
    setpoint changes, rate changes, upsets - a dead-steady week identifies little.
    """
    notes = []
    if isinstance(df.index, pd.DatetimeIndex):
        if freq is None:
            meds = [infer_sampling(df[c].dropna().index).get("median") for c in df.columns]
            meds = [m for m in meds if m is not None]
            base = max(pd.Series(meds).median(), pd.Timedelta("1s")) if meds else pd.Timedelta("1min")
            span = df.index[-1] - df.index[0]
            base = max(base, span / max_rows)
            freq = _nice(base)
        df = resample(df, freq, method="time_weighted", max_gap=pd.Timedelta(freq) * 20)
        lag_n = int(pd.Timedelta(max_lag) / pd.Timedelta(freq)) if isinstance(max_lag, str) else int(max_lag)
    else:
        lag_n = int(max_lag) if not isinstance(max_lag, str) else 60
    df = df.loc[:, df.notna().mean() > 0.5]
    kinds = classify_tags(df)
    loops = find_loops(df, kinds)
    active = [t for t in df.columns if kinds.loc[t, "kind"] not in ("constant",)]
    edges = lead_lag(df[active], max_lag=lag_n, min_corr=min_corr)
    meas = [t for t in active if kinds.loc[t, "kind"] in ("continuous", "oscillating")]
    units = cluster_tags(df[meas], unit_threshold, edges) if len(meas) > 1 else {"independent": meas}
    tags = rank_key_variables(df, edges, kinds, loops)
    unit_of = {t: u for u, g in units.items() for t in g}
    tags["unit"] = [unit_of.get(t) for t in tags.index]
    tags["period"] = kinds["period"].reindex(tags.index)
    # models: each loop OP->PV, then strongest directed driver->responder links
    rows = []
    for name, lp in loops.items():
        if "op" in lp and "pv" in lp:
            m = identify_loop(df[lp["pv"]], df[lp["op"]], df[lp["sp"]] if "sp" in lp else None,
                              df[lp["mode"]] if "mode" in lp else None, window=max(4 * lag_n, 60),
                              max_deadtime=min(lag_n, 60))
            m.pop("episodes", None)
            rows.append({"source": lp["op"], "target": lp["pv"], "kind": f"loop {name}", **m})
    ok_src, ok_tgt = ("continuous", "oscillating", "setpoint"), ("continuous", "oscillating")
    cand = edges[(edges["lag"] > 0) & edges["source"].map(kinds["kind"]).isin(ok_src)
                 & edges["target"].map(kinds["kind"]).isin(ok_tgt)]
    for _, e in cand.head(n_models).iterrows():
        m = fit_fopdt(df[e["source"]], df[e["target"]], max_deadtime=min(max(int(e["lag"]) * 2, 5), lag_n))
        rows.append({"source": e["source"], "target": e["target"], "kind": "lead/lag", **m})
    models = pd.DataFrame(rows)
    running = infer_running(df, kinds)
    if kinds["kind"].eq("constant").any():
        notes.append(f"{int(kinds['kind'].eq('constant').sum())} constant/dead tags ignored")
    if not loops:
        notes.append("no control loops found by name or behaviour")
    return ProcessMap(freq, tags, loops, edges, units, models, running, notes)


def _nice(td: pd.Timedelta) -> str:
    for f in ["1s", "5s", "10s", "30s", "1min", "2min", "5min", "10min", "15min", "30min", "1h", "2h", "6h", "12h", "1D"]:
        if pd.Timedelta(f) >= td:
            return f
    return "1D"
