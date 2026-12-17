"""Alarm-flood analysis: find floods, the alarm (or process change) that started each one, and the
consequential alarms that follow it every time.

Operators in a flood see 50 alarms in 10 minutes; the useful questions are *what started it*, *which of these
always come together* (suppression / state-based alarming candidates) and *has this flood happened before*.

* :func:`find_floods` - flood episodes (ISA-18.2: > 10 alarms per 10 min per operator), with a lead-in window.
* :func:`flood_roots` - per flood, rank candidate root alarms: first to activate, how often that alarm starts
  floods across history (vs how often it appears at all), and how many of the flood's alarms it habitually
  precedes. Optionally scores process tags that moved *before* the first alarm (the true root is often a
  process change with no alarm of its own).
* :func:`consequential_alarms` - A -> B pairs where B follows A within ``max_lag`` with high confidence and lift:
  candidates for suppression, grouping or a single first-out alarm.
* :func:`similar_floods` - floods with the same alarm signature (Jaccard on alarm sets + first-alarm match),
  so a recurring upset is recognised as one problem.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _prep(log: pd.DataFrame, time_col: str, tag_col: str) -> pd.DataFrame:
    df = log[[time_col, tag_col] + [c for c in log.columns if c not in (time_col, tag_col)]].copy()
    df[time_col] = pd.to_datetime(df[time_col])
    return df.sort_values(time_col).reset_index(drop=True).rename(columns={time_col: "time", tag_col: "tag"})


def dedupe(log: pd.DataFrame, time_col: str = "timestamp", tag_col: str = "tag", within: str = "2min"
           ) -> pd.DataFrame:
    """Drop re-activations of the same tag within ``within`` of its previous activation (chatter), so floods are
    counted in *distinct* alarms rather than one bad actor flapping."""
    df = log.assign(**{time_col: pd.to_datetime(log[time_col])}).sort_values(time_col)
    gap = df.groupby(tag_col)[time_col].diff()
    return df[gap.isna() | (gap > pd.Timedelta(within))]


def find_floods(log: pd.DataFrame, time_col: str = "timestamp", tag_col: str = "tag", threshold: int = 10,
                window: str = "10min", operators: int = 1, merge_gap: str = "10min", chatter: str | None = None
                ) -> pd.DataFrame:
    """Flood episodes: periods where any sliding ``window`` holds more than ``threshold`` x ``operators`` alarms.

    ``chatter`` (e.g. ``"2min"``) first removes re-activations of a tag within that time (:func:`dedupe`) - the
    ISA-18.2 count includes chatter, but for root-cause work a flood of one flapping alarm is not a flood.
    Returns ``start`` (first alarm in the flood), ``end``, ``n_alarms``, ``n_tags``, ``peak_per_window``.
    """
    if chatter:
        log = dedupe(log, time_col, tag_col, chatter)
    df = _prep(log, time_col, tag_col)
    if df.empty:
        return pd.DataFrame(columns=["start", "end", "n_alarms", "n_tags", "peak_per_window"])
    t = df["time"].to_numpy()
    w = pd.Timedelta(window).to_timedelta64()
    cnt = np.searchsorted(t, t + w, side="right") - np.arange(len(t))
    hot = cnt > threshold * operators
    spans = []
    for i in np.flatnonzero(hot):
        j = np.searchsorted(t, t[i] + w, side="right") - 1
        spans.append([t[i], t[j]])
    if not spans:
        return pd.DataFrame(columns=["start", "end", "n_alarms", "n_tags", "peak_per_window"])
    merged = [spans[0]]
    gap = pd.Timedelta(merge_gap).to_timedelta64()
    for a, b in spans[1:]:
        if a <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    rows = []
    for a, b in merged:
        sel = df[(df["time"] >= a) & (df["time"] <= b)]
        ii = np.flatnonzero((t >= a) & (t <= b))
        rows.append({"start": pd.Timestamp(a), "end": pd.Timestamp(b), "n_alarms": len(sel),
                     "n_tags": sel["tag"].nunique(), "peak_per_window": int(cnt[ii].max())})
    return pd.DataFrame(rows)


def consequential_alarms(log: pd.DataFrame, time_col: str = "timestamp", tag_col: str = "tag",
                         max_lag: str = "5min", min_support: int = 3, min_confidence: float = 0.6,
                         min_lift: float = 3.0) -> pd.DataFrame:
    """Pairs ``A -> B``: after A activates, B activates within ``max_lag``.

    ``support`` = number of A activations followed by B; ``confidence`` = support / count(A);
    ``lift`` = confidence / P(B activates in a random ``max_lag`` window); ``median_lag_s``.
    High-confidence, high-lift pairs are consequential alarms (B is a consequence of A).
    """
    df = _prep(log, time_col, tag_col)
    if df.empty:
        return pd.DataFrame(columns=["a", "b", "support", "confidence", "lift", "median_lag_s"])
    lag = pd.Timedelta(max_lag)
    span = max((df["time"].max() - df["time"].min()) / lag, 1.0)
    times = {k: g["time"].to_numpy() for k, g in df.groupby("tag")}
    base = {k: min(len(v) / span, 1.0) for k, v in times.items()}
    rows = []
    lag64 = lag.to_timedelta64()
    for a, ta in times.items():
        if len(ta) < min_support:
            continue
        for b, tb in times.items():
            if a == b or len(tb) < min_support:
                continue
            j = np.searchsorted(tb, ta, side="right")  # first B strictly after each A
            ok = j < len(tb)
            dl = np.full(len(ta), np.timedelta64("NaT", "ns"), dtype="timedelta64[ns]")
            dl[ok] = tb[j[ok]] - ta[ok]
            hit = ok & (dl <= lag64)
            sup = int(hit.sum())
            if sup < min_support:
                continue
            conf = sup / len(ta)
            lift = conf / max(base[b], 1e-9)
            if conf >= min_confidence and lift >= min_lift:
                rows.append({"a": a, "b": b, "support": sup, "confidence": round(conf, 3), "lift": round(lift, 1),
                             "median_lag_s": float(np.median(dl[hit].astype("timedelta64[s]").astype(float)))})
    out = pd.DataFrame(rows, columns=["a", "b", "support", "confidence", "lift", "median_lag_s"])
    return out.sort_values(["confidence", "support"], ascending=False).reset_index(drop=True)


def flood_roots(log: pd.DataFrame, floods: pd.DataFrame | None = None, time_col: str = "timestamp",
                tag_col: str = "tag", first_n: int = 5, max_lag: str = "5min", process: pd.DataFrame | None = None,
                lead: str = "30min", baseline: str = "6h", top: int = 3, min_specificity: float = 0.5,
                align: str = "2min", **flood_kw: Any) -> pd.DataFrame:
    """Rank root-cause candidates for every flood.

    Alarm candidates are the first ``first_n`` alarms of the flood. Each gets a score from:

    * ``first`` - 1 for the very first alarm, decreasing for later ones;
    * ``specificity`` - share of the tag's activations (all history) that fall inside floods: a root alarm fires
      when things go wrong; a nuisance alarm that happens to be first fires all the time;
    * ``explains`` - share of this flood's other alarms that habitually follow it
      (:func:`consequential_alarms`).

    Candidates are taken from alarms with ``specificity >= min_specificity`` (chattering bad actors that happen
    to be first are skipped). With ``process`` (wide frame of process tags), tags that deviated (robust z > 4
    vs the preceding ``baseline``) or *stopped moving* in the ``lead`` window before the first specific alarm
    (plus ``align`` for clock skew between journal and historian) are listed, earliest onset first - the change
    that probably set the alarms off.

    Returns one row per flood x candidate: ``flood, start, candidate, kind (alarm | process), score, evidence``.
    """
    df = _prep(log, time_col, tag_col)
    fl = floods if floods is not None else find_floods(log, time_col, tag_col, **flood_kw)
    if fl.empty:
        return pd.DataFrame(columns=["flood", "start", "candidate", "kind", "score", "evidence"])
    cons = consequential_alarms(log, time_col, tag_col, max_lag=max_lag, min_support=2, min_confidence=0.5,
                                min_lift=2.0)
    follows = cons.groupby("a")["b"].apply(set).to_dict() if len(cons) else {}
    in_flood = pd.Series(False, index=df.index)
    per_flood = []
    for i, f in fl.iterrows():
        m = (df["time"] >= f["start"]) & (df["time"] <= f["end"])
        in_flood |= m
        sel = df[m]
        per_flood.append((i, f, sel, list(dict.fromkeys(sel["tag"]))))
    spec = in_flood.groupby(df["tag"]).mean().to_dict()
    total = df["tag"].value_counts().to_dict()
    rows = []
    for i, f, sel, order in per_flood:
        others = set(order)
        # alarms that mostly fire in floods; a chattering bad actor that happens to come first is not a lead
        specific = [t for t in order if spec.get(t, 0.0) >= min_specificity] or order
        for k, c in enumerate(specific[:first_n]):
            first = 1.0 / (k + 1)
            sp = spec.get(c, 0.0)
            expl = len(follows.get(c, set()) & (others - {c})) / max(len(others) - 1, 1)
            score = 0.3 * first + 0.35 * sp + 0.35 * expl
            rows.append({"flood": i, "start": f["start"], "candidate": c, "kind": "alarm", "score": round(score, 3),
                         "evidence": f"#{k + 1} specific alarm to activate; {sp:.0%} of its {total.get(c, 0)} "
                                     f"activations are in floods; habitually followed by {expl:.0%} of this "
                                     "flood's alarms"})
        if process is not None and len(sel):
            t0 = sel.loc[sel["tag"].isin(specific), "time"].iloc[0] if sel["tag"].isin(specific).any() \
                else sel["time"].iloc[0]
            t1 = t0 + pd.Timedelta(align)
            pre = process.loc[t0 - pd.Timedelta(lead) - pd.Timedelta(baseline): t0 - pd.Timedelta(lead)]
            win = process.loc[t0 - pd.Timedelta(lead): t1]
            if len(pre) > 5 and len(win):
                med = pre.median()
                mad = (pre - med).abs().median() * 1.4826
                mad = mad.where(mad > 0, pre.std()).replace(0, np.nan)
                z = ((win - med) / mad).abs()
                found = []
                for tag in z.columns:
                    over = z[tag] > 4
                    if over.any() and z[tag].max() >= 4:
                        found.append((over.idxmax(), tag, f"moved {z[tag].max():.0f} sigma (from "
                                                          f"{over.idxmax():%H:%M:%S})"))
                # a tag that *stopped moving* (stuck valve, frozen controller output, dead transmitter)
                sd_pre = pre.std()
                for tag in sd_pre.index:
                    if not sd_pre[tag] > 0:
                        continue
                    flat = (win[tag].diff().abs() < 1e-9 * max(abs(med[tag]), 1.0)).rolling(5).sum() >= 5
                    if flat.any():
                        onset = flat.idxmax() - (win.index[1] - win.index[0]) * 4
                        found.append((onset, tag, f"stopped moving (from {onset:%H:%M:%S}) - stuck valve / "
                                                  "frozen output?"))
                found.sort()
                for r_, (onset, tag, txt) in enumerate(found[:top]):
                    lead_min = (t0 - onset).total_seconds() / 60
                    rows.append({"flood": i, "start": f["start"], "candidate": tag, "kind": "process",
                                 "score": round(1.0 - 0.1 * r_, 3),
                                 "evidence": f"{txt}; {abs(lead_min):.0f} min "
                                             f"{'before' if lead_min >= 0 else 'after'} the first specific alarm"})
    out = pd.DataFrame(rows)
    return out.sort_values(["flood", "kind", "score"], ascending=[True, True, False]).reset_index(drop=True)


def similar_floods(log: pd.DataFrame, floods: pd.DataFrame | None = None, time_col: str = "timestamp",
                   tag_col: str = "tag", min_similarity: float = 0.5, **flood_kw: Any) -> pd.DataFrame:
    """Group floods by alarm signature (Jaccard of alarm sets, +0.25 if they share the first alarm).

    Returns the floods with a ``family`` id; families with several members are recurring upsets.
    """
    df = _prep(log, time_col, tag_col)
    fl = (floods if floods is not None else find_floods(log, time_col, tag_col, **flood_kw)).copy()
    sets, firsts = [], []
    for _, f in fl.iterrows():
        sel = df[(df["time"] >= f["start"]) & (df["time"] <= f["end"])]
        sets.append(set(sel["tag"]))
        firsts.append(sel["tag"].iloc[0] if len(sel) else None)
    fam = list(range(len(fl)))
    for i in range(len(fl)):
        for j in range(i):
            jac = len(sets[i] & sets[j]) / max(len(sets[i] | sets[j]), 1)
            sim = min(jac + (0.25 if firsts[i] == firsts[j] else 0.0), 1.0)
            if sim >= min_similarity:
                fam[i] = fam[j]
                break
    fl["first_alarm"] = firsts
    fl["family"] = pd.factorize(pd.Series(fam))[0]
    fl["family_size"] = fl.groupby("family")["family"].transform("size")
    return fl
