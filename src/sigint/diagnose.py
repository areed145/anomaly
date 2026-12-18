"""Root-cause hints for detected events.

Deterministic evidence first, LLM narrative optional:

* :func:`tag_deviations` - for every tag, how far it moved during the event
  versus a pre-event baseline (robust z), its direction, and *when it first
  deviated*. The earliest movers are often the cause; later movers effects.
* :func:`diagnose` - per event: first movers, largest deviations, detector
  contributions (PCA SPE contributions, broken correlation pairs, proxy
  residual, failing sensor in a fusion group), the operating regime, and any
  matching fault signatures from an asset template.
* :class:`CauseModel` / :func:`rank_causes` - rank likely causes on a lead/lag graph
  (from :func:`~sigint.discover`). Each tag is predicted from the tags that lead it,
  fitted on normal data; a tag that breaks from that prediction is where a fault
  entered, while one that moved but is explained by its drivers is a downstream
  victim. Candidates are boosted when the tags downstream of them are also off,
  and each comes with its path to the alarmed tag. Adapted from the regression
  hypothesis test and descendant adjustment in PyRCA (Salesforce, BSD-3).
* :func:`rank_accuracy` - how often the true cause is in the top k (PR@k).
* :func:`narrate` - optional: hand the evidence to Claude for a ranked list of
  hypotheses and the field checks that would confirm each. Needs the
  ``anthropic`` package and credentials (``ant auth login`` or
  ``ANTHROPIC_API_KEY``). The evidence, not raw data, is sent.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from .utils import robust_location_scale


def tag_deviations(df: pd.DataFrame, start: Any, end: Any, baseline: Any = None, z_first: float = 3.0,
                   lookback: Any = None) -> pd.DataFrame:
    """Deviation of each column during [start, end] vs. a baseline window before ``start``.

    ``baseline`` defaults to 3x the event length (at least 1 h on time data);
    ``lookback`` (default = event length) is how far before ``start`` to search
    for the first deviation, since causes often lead the alarm.
    """
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    dur = max(end - start, pd.Timedelta("10min"))
    base_len = pd.Timedelta(baseline) if baseline is not None else max(3 * dur, pd.Timedelta("1h"))
    look = pd.Timedelta(lookback) if lookback is not None else dur
    base = df[(df.index >= start - look - base_len) & (df.index < start - look)]
    win = df[(df.index >= start - look) & (df.index <= end)]
    ev = df[(df.index >= start) & (df.index <= end)]
    rows = []
    for c in df.columns:
        b = base[c].dropna()
        if len(b) < 5 or ev[c].dropna().empty:
            continue
        loc, sc = robust_location_scale(b.to_numpy())
        z_ev = (ev[c] - loc) / sc
        peak_i = z_ev.abs().idxmax()
        zw = ((win[c] - loc) / sc).abs()
        first = zw[zw > z_first].index.min() if (zw > z_first).any() else pd.NaT
        rows.append({"tag": c, "baseline": loc, "baseline_sd": sc, "event_mean": float(ev[c].mean()),
                     "z_mean": float(z_ev.mean()), "z_peak": float(z_ev.loc[peak_i]),
                     "direction": "up" if z_ev.mean() > 0 else "down", "first_deviation": first})
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["abs_z"] = out["z_mean"].abs()
    return out.sort_values(["first_deviation", "abs_z"], ascending=[True, False], na_position="last") \
        .reset_index(drop=True)


def _contrib(explain: Any, start: Any, end: Any, top: int = 5) -> dict[str, float] | None:
    if not isinstance(explain, pd.DataFrame):
        return None
    seg = explain.loc[start:end].select_dtypes("number")
    if seg.empty:
        return None
    if {"actual", "expected", "residual"} <= set(seg.columns):
        return {"proxy_residual_mean": float(seg["residual"].mean()),
                "proxy_expected_mean": float(seg["expected"].mean()),
                "proxy_actual_mean": float(seg["actual"].mean())}
    seg = seg.drop(columns=[c for c in ("fused", "regime", "novelty") if c in seg], errors="ignore")
    m = seg.abs().mean().sort_values(ascending=False).head(top)
    return {str(k): float(v) for k, v in m.items() if np.isfinite(v)}


def diagnose(df: pd.DataFrame, events: pd.DataFrame, explain: Any = None, regimes: pd.Series | None = None,
             signatures: list[dict] | None = None, monitor: str | None = None, max_events: int = 20,
             causes: CauseModel | None = None) -> list[dict]:
    """Evidence bundle for each event (most severe first).

    With a fitted ``causes`` model (:class:`CauseModel`), each finding also carries ``likely_causes``: the
    top candidates with how much of their move their drivers do not explain, and their path to the tag
    that moved most.
    """
    out = []
    if events is None or events.empty:
        return out
    evs = events.sort_values("peak_score", ascending=False).head(max_events)
    for _, e in evs.iterrows():
        dev = tag_deviations(df, e["start"], e["end"])
        finding: dict[str, Any] = {
            "monitor": monitor,
            "start": str(e["start"]), "end": str(e["end"]), "peak_score": float(e["peak_score"]),
            "first_movers": [], "largest_deviations": [],
        }
        if not dev.empty:
            fm = dev.dropna(subset=["first_deviation"]).head(3)
            finding["first_movers"] = [{"tag": r.tag, "first_deviation": str(r.first_deviation),
                                        "direction": r.direction, "z": round(r.z_mean, 2)} for r in fm.itertuples()]
            big = dev.sort_values("abs_z", ascending=False).head(5)
            finding["largest_deviations"] = [{"tag": r.tag, "direction": r.direction, "z": round(r.z_mean, 2),
                                              "baseline": round(r.baseline, 4), "event_mean": round(r.event_mean, 4)}
                                             for r in big.itertuples()]
        if causes is not None:
            target = finding["largest_deviations"][0]["tag"] if finding["largest_deviations"] else None
            rk = causes.rank(df, e["start"], e["end"], target=target, top=3)
            finding["likely_causes"] = [_cause_row(r) for r in rk.to_dict("records")]
        c = _contrib(explain, e["start"], e["end"])
        if c:
            finding["detector_contributions"] = c
        if regimes is not None:
            seg = regimes.loc[e["start"] : e["end"]]
            if len(seg):
                finding["regime"] = int(seg.mode().iloc[0])
                before = regimes.loc[: e["start"]].iloc[-50:-1]
                if len(before) and int(before.mode().iloc[0]) != finding["regime"]:
                    finding["regime_change_near_event"] = True
        if signatures:
            finding["signature_matches"] = match_signatures(finding, signatures)
        out.append(finding)
    return out


# ---------------------------------------------------------------------- cause ranking
def _graph_edges(graph: Any) -> tuple[pd.DataFrame, pd.Timedelta | None]:
    """Directed edges (lag > 0) and the sample interval their lags are counted in."""
    if hasattr(graph, "edges") and hasattr(graph, "freq"):  # ProcessMap
        edges, freq = graph.edges, graph.freq
    else:
        edges, freq = graph, None
    freq = pd.Timedelta(freq) if freq else None
    e = edges[edges["lag"] > 0] if "lag" in edges else edges
    if "strength" not in e:
        e = e.assign(strength=1.0)
    return e.reset_index(drop=True), freq


class CauseModel:
    """Per-tag regression on its upstream drivers, fitted on normal data, used to rank likely causes.

    ``graph`` is a :class:`~sigint.discovery.ProcessMap` or an edge frame (``source, target, lag``
    and optionally ``strength``; ``lag`` in samples of ``freq``). Only directed links (lag > 0) are used:
    a simultaneous link does not say which way the cause runs. Each tag is fitted on up to ``max_parents``
    of its strongest drivers, each at a few delays up to twice its lead time, with a small ridge penalty.
    Tags with no drivers are scored on their raw deviation.

    Domain knowledge, as in PyRCA's graph constraints: ``roots`` are tags nothing else drives (status,
    setpoints, ambient, feed), so links into them are dropped; ``leaves`` drive nothing (analyzers,
    calculated values), so links out of them are dropped. Lagged correlation can point the wrong way
    between slow signals, and a cause that is "explained" by its own effects would never rank.
    """

    def __init__(self, graph: Any, freq: Any = None, max_parents: int = 4, ridge: float = 1e-2,
                 roots: list[str] | None = None, leaves: list[str] | None = None):
        self.edges, gf = _graph_edges(graph)
        self.roots, self.leaves = list(roots or []), list(leaves or [])
        self.edges = self.edges[~self.edges["target"].isin(self.roots) & ~self.edges["source"].isin(self.leaves)]
        self.freq = pd.Timedelta(freq) if freq is not None else gf
        self.max_parents = max_parents
        self.ridge = ridge
        self.z_cap = 1000.0
        self.parents: dict[str, list[tuple[str, int]]] = {}
        self.models: dict[str, dict[str, Any]] = {}
        self.children: dict[str, list[str]] = {}

    @classmethod
    def learn(cls, normal: pd.DataFrame, max_lag: Any = "1h", freq: Any = None, min_corr: float = 0.3,
              **kw) -> CauseModel:
        """Learn the lead/lag graph from ``normal`` and fit on it.

        Uses :func:`~sigint.discovery.lead_lag` *without* prewhitening: on process data the propagated
        part of a signal is the slow movement (setpoint and rate changes), and prewhitening leaves mostly
        measurement noise, which does not propagate. ``freq`` defaults to the median sample interval.
        Status, setpoint and constant tags (by :func:`~sigint.discovery.classify_tags`) are added to ``roots``.
        """
        from .discovery import classify_tags, lead_lag

        num = normal.select_dtypes("number")
        if freq is None and isinstance(num.index, pd.DatetimeIndex) and len(num) > 1:
            freq = pd.Series(num.index).diff().median()
        f = pd.Timedelta(freq) if freq is not None else None
        grid = num.resample(f).mean() if f is not None and isinstance(num.index, pd.DatetimeIndex) else num
        grid = grid.loc[:, grid.notna().mean() > 0.5]
        grid = grid.loc[:, grid.std() > 0]
        lag = int(pd.Timedelta(max_lag) / f) if f is not None and isinstance(max_lag, str) else int(max_lag)
        edges = lead_lag(grid, max_lag=max(lag, 2), min_corr=min_corr, prewhiten=False)
        kinds = classify_tags(num.resample(f).mean() if f is not None and isinstance(num.index, pd.DatetimeIndex) else num)
        auto = list(kinds.index[kinds["kind"].isin(["status", "setpoint", "constant"])])
        kw["roots"] = list(dict.fromkeys([*(kw.get("roots") or []), *auto]))
        return cls(edges, freq=f, **kw).fit(normal)

    # -- helpers
    def _grid(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.select_dtypes("number")
        if self.freq is not None and isinstance(df.index, pd.DatetimeIndex):
            df = df.resample(self.freq).mean()
        return df.interpolate(limit=5, limit_direction="both")

    @staticmethod
    def _taps(lag: int) -> list[int]:
        return sorted({0, max(lag // 2, 1), lag, lag + max(lag // 2, 1), 2 * lag})

    def _design(self, df: pd.DataFrame, tag: str) -> np.ndarray | None:
        cols = []
        for p, lag in self.parents.get(tag, []):
            x = df[p].to_numpy(float)
            for k in self._taps(lag):
                cols.append(np.concatenate([np.full(k, np.nan), x[: len(x) - k]]) if k else x)
        return np.column_stack(cols) if cols else None

    def fit(self, normal: pd.DataFrame) -> CauseModel:
        """Fit each tag on its drivers over ``normal`` (a stretch without the fault)."""
        df = self._grid(normal)
        e = self.edges[self.edges["source"].isin(df.columns) & self.edges["target"].isin(df.columns)]
        e = e.sort_values("strength", ascending=False)
        self.parents = {t: [(s, int(lag)) for s, lag in g[["source", "lag"]].head(self.max_parents).itertuples(index=False)]
                        for t, g in e.groupby("target", sort=False)}
        self.children = {}
        for t, ps in self.parents.items():
            for p, _ in ps:
                self.children.setdefault(p, []).append(t)
        self.models = {}
        for tag in df.columns:
            y = df[tag].to_numpy(float)
            X = self._design(df, tag)
            m: dict[str, Any] = {}
            if X is not None:
                ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
                if ok.sum() > 10 * X.shape[1]:
                    mu, sd = X[ok].mean(axis=0), X[ok].std(axis=0)
                    sd[sd == 0] = 1.0
                    Z = np.column_stack([(X[ok] - mu) / sd, np.ones(ok.sum())])
                    A = Z.T @ Z + self.ridge * ok.sum() * np.diag([1.0] * (Z.shape[1] - 1) + [0.0])
                    beta = np.linalg.solve(A, Z.T @ y[ok])
                    r = y[ok] - Z @ beta
                    m = {"mu": mu, "sd": sd, "beta": beta, "r2": float(1 - r.var() / max(y[ok].var(), 1e-300))}
                    m["loc"], m["scale"] = robust_location_scale(r)
            if not m:
                m["loc"], m["scale"] = robust_location_scale(y)
            m["raw_loc"], m["raw_scale"] = robust_location_scale(y)
            self.models[tag] = m
        return self

    def residual_z(self, df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(unexplained z, raw z) per tag on the model's grid."""
        df = self._grid(df)
        un, raw = {}, {}
        for tag, m in self.models.items():
            if tag not in df:
                continue
            y = df[tag].to_numpy(float)
            raw[tag] = (y - m["raw_loc"]) / m["raw_scale"]
            if "beta" in m:
                X = self._design(df, tag)
                Z = np.column_stack([(X - m["mu"]) / m["sd"], np.ones(len(y))])
                un[tag] = (y - Z @ m["beta"] - m["loc"]) / m["scale"]
            else:
                un[tag] = raw[tag]
        # status tags that never changed while fitting have ~zero scale; cap so one flip reads as large, not 1e12
        return (pd.DataFrame(un, index=df.index).clip(-self.z_cap, self.z_cap),
                pd.DataFrame(raw, index=df.index).clip(-self.z_cap, self.z_cap))

    def _descendants(self, tag: str, depth: int = 3) -> dict[str, int]:
        seen, frontier = {}, [tag]
        for d in range(1, depth + 1):
            nxt = []
            for t in frontier:
                for c in self.children.get(t, []):
                    if c not in seen and c != tag:
                        seen[c] = d
                        nxt.append(c)
            frontier = nxt
        return seen

    def path(self, source: str, target: str) -> list[str] | None:
        """Shortest driver path from ``source`` to ``target`` (None if not connected)."""
        if source == target:
            return [source]
        prev, frontier = {source: None}, [source]
        while frontier:
            nxt = []
            for t in frontier:
                for c in self.children.get(t, []):
                    if c not in prev:
                        prev[c] = t
                        if c == target:
                            out = [c]
                            while prev[out[-1]] is not None:
                                out.append(prev[out[-1]])
                            return out[::-1]
                        nxt.append(c)
            frontier = nxt
        return None

    def _path_lag(self, path: list[str]) -> pd.Timedelta | int | None:
        lag = 0
        for a, b in zip(path, path[1:]):
            lag += dict(self.parents.get(b, [])).get(a, 0)
        return lag * self.freq if self.freq is not None else lag

    def rank(self, df: pd.DataFrame, start: Any, end: Any, target: str | None = None, lookback: Any = None,
             z_first: float = 3.0, boost: float = 0.5, top: int | None = None) -> pd.DataFrame:
        """Likely causes of an event in [start, end], strongest first.

        Columns: ``tag``, ``unexplained`` (RMS z of what its drivers do not explain, during the event),
        ``raw`` (RMS z of the tag itself), ``downstream`` (largest raw deviation among tags it drives,
        up to three links away), ``cause_score``, ``first_unexplained`` (when it first broke from its
        drivers, searching ``lookback`` before ``start``), ``explained_by`` (its drivers), and, with a
        ``target`` (the alarmed tag), ``path`` and ``path_lag`` from the candidate to it and
        ``timing_consistent`` (the candidate broke no later than the target first deviated).
        """
        start, end = pd.Timestamp(start), pd.Timestamp(end)
        look = pd.Timedelta(lookback) if lookback is not None else max(end - start, pd.Timedelta("10min"))
        un, raw = self.residual_z(df.loc[start - look - 4 * self._max_span(): end])
        ev = (un.index >= start) & (un.index <= end)
        win = (un.index >= start - look) & (un.index <= end)
        rms_u = np.sqrt((un[ev] ** 2).mean())
        rms_r = np.sqrt((raw[ev] ** 2).mean())
        rows = []
        for tag in un.columns:
            u, r = float(rms_u.get(tag, np.nan)), float(rms_r.get(tag, np.nan))
            if not np.isfinite(u):
                continue
            desc = self._descendants(tag)
            down = max([float(rms_r.get(d, 0.0)) for d in desc] or [0.0])
            down = 0.0 if not np.isfinite(down) else down
            score = u + (boost * min(down, 2 * u) if u >= 2 else 0.0)
            zu = un.loc[win, tag].abs()
            first = zu[zu > z_first].index.min() if (zu > z_first).any() else pd.NaT
            rows.append({"tag": tag, "cause_score": round(score, 3), "unexplained": round(u, 3), "raw": round(r, 3),
                         "downstream": round(down, 3), "first_unexplained": first,
                         "explained_by": [p for p, _ in self.parents.get(tag, [])]})
        out = pd.DataFrame(rows)
        if out.empty:
            return out
        out = out.sort_values(["cause_score", "first_unexplained"], ascending=[False, True],
                              na_position="last").reset_index(drop=True)
        if target is not None:
            zr = raw.loc[win, target].abs() if target in raw else pd.Series(dtype=float)
            t_first = zr[zr > z_first].index.min() if (zr > z_first).any() else pd.NaT
            paths = [self.path(t, target) for t in out["tag"]]
            out["path"] = paths
            out["path_lag"] = [self._path_lag(p) if p else None for p in paths]
            out["timing_consistent"] = [bool(pd.notna(f) and pd.notna(t_first) and f <= t_first) if p else None
                                        for f, p in zip(out["first_unexplained"], paths)]
        return out.head(top) if top else out

    def _max_span(self) -> pd.Timedelta:
        lag = max([2 * lag for ps in self.parents.values() for _, lag in ps] or [0])
        return lag * self.freq if self.freq is not None else pd.Timedelta(0)


def rank_causes(df: pd.DataFrame, start: Any, end: Any, graph: Any = None, target: str | None = None,
                fit_window: Any = None, lookback: Any = None, max_lag: Any = "1h", method: str = "cause",
                **kw) -> pd.DataFrame:
    """One-shot :meth:`CauseModel.rank`, fitted on the stretch before the event.

    ``fit_window`` (default 10x the event length, at least 1 day) ends where the lookback starts, so the
    event itself never trains the model. Without a ``graph`` one is learned from that stretch
    (:meth:`CauseModel.learn`). For repeated use, fit a :class:`CauseModel` once on normal data.

    Neither ordering wins everywhere yet (see ``benchmarks/RCA.md``; both sources are Sigint's own simulators),
    so the result carries both: ``cause_score`` order and ``deviation_rank``, the plain largest-deviation order
    the console's explain view uses. ``method="largest"`` sorts by ``deviation_rank`` instead. Treat the
    ranking as a lead to check, not a verdict.
    """
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    dur = max(end - start, pd.Timedelta("10min"))
    look = pd.Timedelta(lookback) if lookback is not None else dur
    fw = pd.Timedelta(fit_window) if fit_window is not None else max(10 * dur, pd.Timedelta("1D"))
    normal = df[(df.index >= start - look - fw) & (df.index < start - look)]
    model = CauseModel.learn(normal, max_lag=max_lag, **kw) if graph is None else CauseModel(graph, **kw).fit(normal)
    out = model.rank(df, start, end, target=target, lookback=look)
    if len(out):
        # the plain largest-deviation order beside it: on the built-in scenarios it puts the true cause first more
        # often (8 of 13 vs 6 of 13), on random process networks far less often (18% vs 79%); show both
        dev = tag_deviations(df[[c for c in df.columns if c in set(out["tag"])]], start, end, lookback=look)
        order = {t: i + 1 for i, t in enumerate(dev.sort_values("abs_z", ascending=False)["tag"])} if len(dev) else {}
        out["deviation_rank"] = [order.get(t) for t in out["tag"]]
        if method == "largest":
            out = out.sort_values("deviation_rank", na_position="last").reset_index(drop=True)
    return out


def rank_accuracy(rankings: list[list[str]], causes: list[str | list[str]], k: int = 3) -> dict[str, float]:
    """PR@k style scores: ``top1``, ``top{k}`` (share of events whose cause is in the first k) and
    ``avg@k`` (mean of top1..topk), as in PyRCA's evaluation. ``causes`` may give several valid tags per event."""
    hits = np.zeros((len(rankings), k))
    for i, (r, c) in enumerate(zip(rankings, causes, strict=True)):
        cs = {c} if isinstance(c, str) else set(c)
        for j in range(k):
            hits[i, j] = bool(cs & set(r[: j + 1]))
    if not len(rankings):
        return {"top1": float("nan"), f"top{k}": float("nan"), f"avg@{k}": float("nan"), "n": 0}
    return {"top1": float(hits[:, 0].mean()), f"top{k}": float(hits[:, -1].mean()),
            f"avg@{k}": float(hits.mean()), "n": len(rankings)}


def _cause_row(r: dict) -> dict:
    out = {"tag": r["tag"], "score": r["cause_score"], "unexplained_z": r["unexplained"], "raw_z": r["raw"],
           "explained_by": r["explained_by"],
           "first_unexplained": None if pd.isna(r["first_unexplained"]) else str(r["first_unexplained"])}
    if r.get("path"):
        out["path"] = r["path"]
        out["path_lag"] = str(r["path_lag"])
        out["timing_consistent"] = r["timing_consistent"]
    return out


def match_signatures(finding: dict, signatures: list[dict], min_score: float = 0.5) -> list[dict]:
    """Score template fault signatures against an event's evidence.

    A signature is ``{"name", "monitors": [...], "up": [...], "down": [...], "steady": [...], "checks": [...]}``;
    each listed condition that holds adds to its score (fraction matched).
    """
    dev = {d["tag"]: d for d in finding.get("largest_deviations", [])}
    allz = {d["tag"]: d["z"] for d in finding.get("largest_deviations", [])}
    allz.update({d["tag"]: d["z"] for d in finding.get("first_movers", [])})
    res = []
    for sig in signatures:
        conds, hits = 0, 0
        if sig.get("monitors"):  # any of the listed monitors counts as one condition
            conds += 1
            hits += int(finding.get("monitor") in sig["monitors"])
        for t in sig.get("up", []):
            conds += 1
            hits += int(t in dev and dev[t]["direction"] == "up" and abs(dev[t]["z"]) >= 2)
        for t in sig.get("down", []):
            conds += 1
            hits += int(t in dev and dev[t]["direction"] == "down" and abs(dev[t]["z"]) >= 2)
        for t in sig.get("steady", []):
            conds += 1
            hits += int(abs(allz.get(t, 0.0)) < 2)
        score = hits / conds if conds else 0.0
        if score >= min_score:
            res.append({"name": sig["name"], "score": round(score, 2), "checks": sig.get("checks", [])})
    return sorted(res, key=lambda r: -r["score"])


NARRATIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "hypotheses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "cause": {"type": "string"},
                    "likelihood": {"type": "string", "enum": ["high", "medium", "low"]},
                    "evidence": {"type": "string"},
                    "checks": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["cause", "likelihood", "evidence", "checks"],
                "additionalProperties": False,
            },
        },
        "urgency": {"type": "string", "enum": ["immediate", "soon", "monitor", "none"]},
        "data_quality_concern": {"type": "boolean"},
    },
    "required": ["summary", "hypotheses", "urgency", "data_quality_concern"],
    "additionalProperties": False,
}

_SYSTEM = (
    "You are a senior reliability and process engineer for oil & gas and industrial operations. You receive "
    "statistical evidence about an anomaly on an asset (which tags moved first, by how much, which learned "
    "relationships broke, operating regime, matching fault signatures). Rank plausible root causes, separating "
    "instrumentation/data problems from real process or equipment problems. Be specific to the asset type, cite "
    "the evidence for each hypothesis, and give concrete field or data checks that would confirm or rule it out. "
    "Do not invent measurements that are not in the evidence. If the evidence is weak, say so."
)


def narrate(findings: list[dict] | dict, context: dict | None = None, model: str = "claude-opus-5-5",
            client: Any = None, effort: str = "medium") -> dict:
    """Ask Claude to turn evidence into ranked root-cause hypotheses (structured JSON).

    ``context`` can carry asset type, tag descriptions, units, recent work orders -
    anything an engineer would want. Returns the parsed JSON (see ``NARRATIVE_SCHEMA``).
    """
    import anthropic

    client = client or anthropic.Anthropic()
    payload = {"context": context or {}, "findings": findings}
    response = client.messages.create(
        model=model,
        max_tokens=16000,
        system=_SYSTEM,
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": NARRATIVE_SCHEMA}},
        messages=[{"role": "user", "content": "Evidence:\n" + json.dumps(payload, default=str, indent=1)}],
    )
    if response.stop_reason == "refusal":
        return {"summary": "Model declined to answer.", "hypotheses": [], "urgency": "none",
                "data_quality_concern": False}
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
