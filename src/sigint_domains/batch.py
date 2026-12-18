"""Batch processes: split the record into batches and phases, align them, build a golden-batch envelope, score each
batch against it, and track batch-to-batch drift.

Batch data breaks the assumptions of continuous monitoring: every batch starts cold, ramps, holds and empties, so a
value that is normal at one point in the recipe is abnormal at another, and batches differ in length. The usual
answer is to compare like with like: align every batch onto the same recipe clock (each phase stretched to the same
number of points), take the good batches as the reference, and ask where a new batch leaves the band.

Typical use::

    b = batches_from_tag(d["B.batch_id"], phase=d["B.phase"])     # one row per batch and phase
    al = align(d[tags], b, n_points=50)                            # recipe-clock frame, one row per batch x point
    env = golden_envelope(al, good=reference_ids)                 # mean and band per phase point and tag
    sc = score_batches(al, env)                                    # per batch: max |z|, worst phase and tag
    f = batch_features(d[tags], b)                                 # per batch: duration, mean, max per phase
    drift = feature_drift(f, reference_ids)                        # CUSUM across batches

Batch id or phase tags often exist in PI (a batch id string, a step or phase number). Without them, derive them
from the process, for example a level crossing a threshold for charge and discharge, and pass the result.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

IDLE = (None, "", 0, "0", "idle", "IDLE")


def batches_from_tag(batch_id: pd.Series, phase: pd.Series | None = None, idle: tuple = IDLE,
                     min_duration: str = "5min") -> pd.DataFrame:
    """Batch and phase boundaries from a batch id tag (and optionally a phase/step tag).

    Returns one row per (batch, phase) with ``batch``, ``phase``, ``start``, ``end``, ``duration_h``. Without a
    phase tag each batch is one phase (``phase = 1``). Values in ``idle`` mean no batch is running."""
    s = batch_id.where(~batch_id.isin([v for v in idle if v is not None])).dropna()
    if phase is not None:
        ph = phase.reindex(s.index, method="ffill")
        key = s.astype(str) + "\x00" + ph.astype(str)
    else:
        ph = pd.Series(1, index=s.index)
        key = s.astype(str)
    run = key.ne(key.shift()).cumsum()
    idx = s.index.to_series()
    g = pd.DataFrame({"batch": s, "phase": ph, "run": run, "t": idx}).groupby("run")
    out = g.agg(batch=("batch", "first"), phase=("phase", "first"), start=("t", "first"), end=("t", "last"))
    out = out[(out["end"] - out["start"]) >= pd.Timedelta(min_duration)].reset_index(drop=True)
    out["duration_h"] = (out["end"] - out["start"]).dt.total_seconds() / 3600
    return out


def batches_from_condition(active: pd.Series, min_duration: str = "30min", prefix: str = "B") -> pd.DataFrame:
    """Batches from a boolean condition (e.g. ``level > 5``) when there is no batch id tag."""
    from sigint.utils import to_events

    ev = to_events(active, min_duration=min_duration)
    return pd.DataFrame({"batch": [f"{prefix}{i + 1:04d}" for i in range(len(ev))], "phase": 1,
                         "start": ev["start"].to_numpy(), "end": ev["end"].to_numpy(),
                         "duration_h": (ev["end"] - ev["start"]).dt.total_seconds().to_numpy() / 3600})


def align(df: pd.DataFrame, batches: pd.DataFrame, n_points: int | dict = 50) -> pd.DataFrame:
    """Put every batch on the same recipe clock.

    Each phase of each batch is linearly stretched or squeezed onto ``n_points`` points (or ``{phase: n}``), so
    point ``k`` of a phase means "the same fraction of the way through that phase" in every batch. Returns a long
    frame indexed by ``(batch, phase, point)`` with one column per tag, plus ``elapsed_h`` (real time into the
    phase) so phase length stays visible."""
    rows = []
    for r in batches.itertuples():
        seg = df.loc[r.start:r.end].select_dtypes("number")
        if len(seg) < 2:
            continue
        n = n_points.get(r.phase, 50) if isinstance(n_points, dict) else n_points
        t = (seg.index - seg.index[0]).total_seconds().to_numpy()
        frac = t / t[-1] if t[-1] > 0 else np.linspace(0, 1, len(t))
        grid = np.linspace(0, 1, n)
        block = {c: np.interp(grid, frac, seg[c].interpolate(limit_direction="both").to_numpy(float))
                 for c in seg.columns}
        block["elapsed_h"] = grid * t[-1] / 3600
        part = pd.DataFrame(block)
        part["batch"], part["phase"], part["point"] = r.batch, r.phase, np.arange(n)
        rows.append(part)
    if not rows:
        return pd.DataFrame()
    return pd.concat(rows, ignore_index=True).set_index(["batch", "phase", "point"]).sort_index()


def golden_envelope(aligned: pd.DataFrame, good: list | None = None, k: float = 3.0,
                    min_sd: dict | float | None = None) -> pd.DataFrame:
    """Mean and band per (phase, point) and tag from the reference (good) batches.

    Returns a frame indexed by ``(phase, point)`` with columns ``(tag, "mean" | "sd" | "lo" | "hi")``. ``min_sd``
    (per tag or one number) keeps the band from collapsing where the good batches happen to agree perfectly."""
    ref = aligned if good is None else aligned[aligned.index.get_level_values("batch").isin(good)]
    g = ref.groupby(level=["phase", "point"])
    mean, sd = g.mean(), g.std()
    if min_sd is not None:
        floor = pd.Series(min_sd, index=sd.columns) if not isinstance(min_sd, dict) else \
            pd.Series({c: min_sd.get(c, 0.0) for c in sd.columns})
        sd = sd.clip(lower=floor, axis=1)
    sd = sd.replace(0, np.nan).fillna(sd[sd > 0].median())
    env = pd.concat({"mean": mean, "sd": sd, "lo": mean - k * sd, "hi": mean + k * sd}, axis=1)
    env.columns = env.columns.swaplevel(0, 1)
    return env.sort_index(axis=1)


def batch_z(aligned: pd.DataFrame, envelope: pd.DataFrame) -> pd.DataFrame:
    """Signed z of every aligned point against the envelope (same shape as ``aligned``)."""
    tags = [c for c in aligned.columns if c in envelope.columns.get_level_values(0)]
    key = pd.MultiIndex.from_arrays([aligned.index.get_level_values("phase"), aligned.index.get_level_values("point")])
    out = {}
    for c in tags:
        mu = envelope[(c, "mean")].reindex(key).to_numpy()
        sd = envelope[(c, "sd")].reindex(key).to_numpy()
        out[c] = (aligned[c].to_numpy() - mu) / sd
    return pd.DataFrame(out, index=aligned.index)


def score_batches(aligned: pd.DataFrame, envelope: pd.DataFrame, k: float = 3.0, min_points: int = 3
                  ) -> pd.DataFrame:
    """One row per batch: worst ``|z|``, the share of points outside ``k`` sigma, and where it was worst.

    A batch is flagged when at least ``min_points`` aligned points of one tag in one phase are outside the band,
    which ignores single-point blips at phase edges. ``first_out`` is the first (phase, point) outside."""
    z = batch_z(aligned, envelope)
    rows = []
    for b, zb in z.groupby(level="batch"):
        az = zb.abs()
        out = az > k
        per = out.groupby(level="phase").sum()
        worst = az.stack().idxmax() if az.notna().any().any() else None
        hit = per.stack()
        hit = hit[hit >= min_points]
        first = None
        if len(hit):
            mask = out[[c for c in out.columns if c in hit.index.get_level_values(1)]].any(axis=1)
            first = mask[mask].index[0][1:] if mask.any() else None
        rows.append({"batch": b, "max_abs_z": float(az.max().max()), "frac_out": float(out.to_numpy().mean()),
                     "flagged": bool(len(hit)), "worst_phase": worst[1] if worst else None,
                     "worst_tag": worst[3] if worst else None,
                     "tags_out": sorted({t for _, t in hit.index}) if len(hit) else [],
                     "first_out": first})
    return pd.DataFrame(rows).set_index("batch")


def batch_features(df: pd.DataFrame, batches: pd.DataFrame, stats: tuple[str, ...] = ("mean", "max", "end")
                   ) -> pd.DataFrame:
    """Per-batch summary features: phase durations and ``stats`` of every tag in every phase.

    Columns are ``"{phase}:duration_h"`` and ``"{phase}:{tag}:{stat}"``; one row per batch in start order. This
    is the table for batch-to-batch drift, batch-level multivariate monitoring (PCA on the rows) and for relating
    process to end-of-batch quality."""
    num = df.select_dtypes("number")
    recs: dict[Any, dict[str, float]] = {}
    order: dict[Any, pd.Timestamp] = {}
    for r in batches.itertuples():
        seg = num.loc[r.start:r.end]
        rec = recs.setdefault(r.batch, {})
        order.setdefault(r.batch, r.start)
        rec[f"{r.phase}:duration_h"] = rec.get(f"{r.phase}:duration_h", 0.0) + r.duration_h
        if seg.empty:
            continue
        for c in seg.columns:
            for st in stats:
                v = seg[c].iloc[-1] if st == "end" else getattr(seg[c], st)()
                rec[f"{r.phase}:{c}:{st}"] = float(v)
    f = pd.DataFrame.from_dict(recs, orient="index")
    f["start"] = pd.Series(order)
    return f.sort_values("start")


def feature_drift(features: pd.DataFrame, reference: list, k: float = 0.5, h: float = 5.0, z_min: float = 3.0,
                  min_change: float = 0.03) -> pd.DataFrame:
    """Batch-to-batch drift: a two-sided CUSUM per feature across batches, standardised on the reference batches.

    Returns one row per feature that alarmed: ``feature``, ``first_batch`` (where the CUSUM crossed ``h``),
    ``direction``, ``z_last`` (the last batch against the reference) and ``change`` (last batch vs. the
    reference mean, as a fraction). ``min_change`` ignores features that moved by less than that fraction, so a
    near-constant signal with a tiny reference spread doesn't alarm on noise. Slow fouling, catalyst ageing or a
    drifting raw material show here long before any single batch is out of its envelope."""
    num = features.select_dtypes("number")
    ref = num.loc[num.index.isin(reference)]
    mu, sd = ref.mean(), ref.std().replace(0, np.nan)
    z = (num - mu) / sd
    rows = []
    for c in z.columns:
        x = z[c].dropna()
        if x.empty or not np.isfinite(sd.get(c, np.nan)):
            continue
        hi = lo = 0.0
        first, direction = None, None
        for b, v in x.items():
            hi, lo = max(0.0, hi + v - k), max(0.0, lo - v - k)
            if first is None and (hi > h or lo > h) and b not in reference:
                first, direction = b, "up" if hi > h else "down"
        change = float((num[c].dropna().iloc[-1] - mu[c]) / abs(mu[c])) if mu[c] else float("nan")
        if first is not None and abs(x.iloc[-1]) >= z_min and not abs(change) < min_change:
            rows.append({"feature": c, "first_batch": first, "direction": direction, "z_last": float(x.iloc[-1]),
                         "change": change})
    return pd.DataFrame(rows, columns=["feature", "first_batch", "direction", "z_last", "change"])


def batch_mspc(features: pd.DataFrame, reference: list, n_components: float = 0.8, margin: float = 1.1
               ) -> pd.DataFrame:
    """Batch-level multivariate check: PCA on the reference batches' features, Hotelling T² and SPE for all.

    Catches batches where every feature is inside its own range but the combination isn't (a long heat-up with a
    normal hold temperature, for example). With few reference batches a PCA fits them too well, so the limits
    come from leave-one-out: each reference batch is scored by a model fitted without it, and the limit is the
    largest of those times ``margin``. Expect it to need 10 or more reference batches. Returns ``t2``, ``spe``,
    their limits and ``flagged``."""
    from sklearn.decomposition import PCA

    num = features.select_dtypes("number").dropna(axis=1, how="any")
    ref = num.loc[num.index.isin(reference)]
    sd = ref.std()
    keep = sd[sd > 0].index

    def fit_score(train: pd.DataFrame, test: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        m_, s_ = train[keep].mean(), train[keep].std().replace(0, np.nan)
        zt = ((train[keep] - m_) / s_).fillna(0).to_numpy()
        zx = ((test[keep] - m_) / s_).fillna(0).to_numpy()
        pca = PCA(n_components=n_components, svd_solver="full").fit(zt)
        sc = pca.transform(zx)
        t2 = (sc ** 2 / pca.explained_variance_).sum(axis=1)
        spe = ((zx - pca.inverse_transform(sc)) ** 2).sum(axis=1)
        return t2, spe

    t2, spe = fit_score(ref, num)
    loo = [fit_score(ref.drop(index=b), ref.loc[[b]]) for b in ref.index]
    lt2 = margin * max(float(a[0][0]) for a in loo)
    lspe = margin * max(float(a[1][0]) for a in loo)
    return pd.DataFrame({"t2": t2, "spe": spe, "t2_limit": lt2, "spe_limit": lspe,
                         "flagged": (t2 > lt2) | (spe > lspe)}, index=num.index)


__all__ = ["align", "batch_features", "batch_mspc", "batch_z", "batches_from_condition", "batches_from_tag",
           "feature_drift", "golden_envelope", "score_batches"]
