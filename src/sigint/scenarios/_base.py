"""Shared scaffolding for the scenario simulators."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from scipy.signal import lfilter


@dataclass
class Scenario:
    """A simulated plant record with ground truth.

    Attributes
    ----------
    name:   short id.
    data:   wide frame (time x tag). Irregularly polled tags carry NaN between polls,
            exactly like a PI/ADX pivot; resample with :func:`sigint.resample`.
    truth:  one row per injected event: ``id, kind, type, tags, start, end, description, cause``.
            ``kind`` is ``"fault"`` (something should be raised), ``"operational"``
            (a deliberate change that should be recognised as a regime / setpoint
            move, not alarmed) or ``"data"`` (instrument / data-quality issue).
            ``cause`` is the measured tag where the fault enters, where one does
            (None otherwise), for scoring root-cause ranking.
    tags:   tag -> description (engineering units).
    meta:   anything else (setpoints, hierarchy, well tests, nominations, ...).
    """

    name: str
    data: pd.DataFrame
    truth: pd.DataFrame
    tags: dict[str, str]
    meta: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------ helpers
    def long(self) -> pd.DataFrame:
        """PI / Eventhouse style long table (Timestamp, TagName, Value), NaNs dropped."""
        d = self.data.rename_axis("Timestamp").reset_index().melt("Timestamp", var_name="TagName", value_name="Value")
        return d.dropna().sort_values(["TagName", "Timestamp"]).reset_index(drop=True)

    def hierarchy(self) -> pd.DataFrame:
        """AF-style hierarchy (element, template, attribute, tag) if the scenario defines one."""
        return self.meta.get("hierarchy", pd.DataFrame(columns=["element", "template", "attribute", "tag"]))

    def labels(self, index: pd.Index | None = None, kinds: tuple[str, ...] = ("fault", "data"),
               tags: list[str] | None = None) -> pd.Series:
        """Boolean series: inside any truth event of the given kinds (optionally touching ``tags``)."""
        index = self.data.index if index is None else index
        y = np.zeros(len(index), bool)
        for _, e in self.truth.iterrows():
            if e["kind"] not in kinds:
                continue
            if tags is not None and not set(e["tags"]) & set(tags):
                continue
            y |= (index >= e["start"]) & (index <= e["end"])
        return pd.Series(y, index=index)

    def evaluate(self, events: pd.DataFrame | list[dict], kinds: tuple[str, ...] = ("fault", "data"),
                 tolerance: Any = "0s", after: Any = None, by_tag: bool = True) -> dict[str, Any]:
        """Event-level scoring of detected ``events`` (columns start/end) against the truth.

        Returns hits (with detection delay), misses, and false events (detections
        overlapping no truth event of any kind, including operational ones; those
        are reported separately as ``operational_hits`` since alarming on a
        planned change is a nuisance). ``after`` ignores truth/detections before a
        time (e.g. the training period). If events carry a ``tag`` column (a tag or an
        element prefix such as ``"GL-13"``) and ``by_tag``, a detection only counts for
        truth events touching that tag/element.
        """
        ev = pd.DataFrame(events) if not isinstance(events, pd.DataFrame) else events
        tol = pd.Timedelta(tolerance)
        truth = self.truth if after is None else self.truth[self.truth["end"] >= pd.Timestamp(after)]
        if after is not None and len(ev):
            ev = ev[ev["end"] >= pd.Timestamp(after)]
        rows, used = [], np.zeros(len(ev), bool)
        has_tag = by_tag and len(ev) and "tag" in ev.columns
        for _, t in truth.iterrows():
            hit = (ev["start"] <= t["end"] + tol) & (ev["end"] >= t["start"] - tol) if len(ev) else pd.Series([], dtype=bool)
            if has_tag:
                def rel(tag: Any, tt: list = t["tags"]) -> bool:
                    if not isinstance(tag, str) or not tag:
                        return True
                    return any(x == tag or x.startswith(tag + ".") or tag.startswith(x) for x in tt)
                hit = hit & ev["tag"].map(rel).to_numpy()
            if len(ev):
                used |= hit.to_numpy()
            first = ev.loc[hit, "start"].min() if len(ev) and hit.any() else None
            rows.append({"id": t["id"], "kind": t["kind"], "type": t["type"], "detected": bool(first is not None),
                         "delay": (max(first, t["start"]) - t["start"]) if first is not None else None})
        res = pd.DataFrame(rows)
        faults = res[res["kind"].isin(kinds)] if len(res) else res
        ops = res[~res["kind"].isin(kinds)] if len(res) else res
        return {
            "recall": float(faults["detected"].mean()) if len(faults) else float("nan"),
            "hits": faults[faults["detected"]][["id", "type", "delay"]].to_dict("records") if len(faults) else [],
            "missed": faults[~faults["detected"]]["id"].tolist() if len(faults) else [],
            "operational_alarmed": ops[ops["detected"]]["id"].tolist() if len(ops) else [],
            "false_events": int((~used).sum()),
            "n_detected": len(ev),
            "table": res,
        }

    def summary(self) -> str:
        span = f"{self.data.index[0]} .. {self.data.index[-1]}"
        lines = [f"{self.name}: {self.data.shape[1]} tags, {len(self.data)} rows ({span})"]
        for _, e in self.truth.iterrows():
            lines.append(f"  [{e['kind']:<11}] {e['id']:<22} {e['start']:%m-%d %H:%M} -> {e['end']:%m-%d %H:%M}  "
                         f"{e['description']}")
        return "\n".join(lines)


class _Truth:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, id: str, kind: str, type: str, tags: list[str], start: Any, end: Any, description: str,
            cause: str | None = None) -> None:
        self.rows.append({"id": id, "kind": kind, "type": type, "tags": list(tags), "start": pd.Timestamp(start),
                          "end": pd.Timestamp(end), "description": description, "cause": cause})

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=["id", "kind", "type", "tags", "start", "end", "description", "cause"])


# ---------------------------------------------------------------------- signal helpers
def ar1(n: int, phi: float, sd: float, rng: np.random.Generator) -> np.ndarray:
    """AR(1) noise with stationary standard deviation ``sd``."""
    e = rng.normal(0, sd * np.sqrt(1 - phi ** 2), n)
    return lfilter([1.0], [1.0, -phi], e)


def lag(x: np.ndarray, tau: float) -> np.ndarray:
    """First-order lag with time constant ``tau`` samples (initialised at x[0])."""
    if tau <= 0:
        return np.asarray(x, float)
    a = np.exp(-1.0 / tau)
    y, _ = lfilter([1 - a], [1, -a], x, zi=[a * x[0]])
    return y


def ramp(t: np.ndarray, t0: float, t1: float) -> np.ndarray:
    """0 before t0, linear to 1 at t1, 1 after."""
    return np.clip((t - t0) / max(t1 - t0, 1e-12), 0, 1)


def window(t: np.ndarray, t0: float, t1: float, rise: float = 0.0) -> np.ndarray:
    """1 inside [t0, t1] with optional linear rise/fall of length ``rise``."""
    if rise <= 0:
        return ((t >= t0) & (t <= t1)).astype(float)
    return np.clip(np.minimum((t - t0) / rise, (t1 - t) / rise), 0, 1)


def steps(n: int, every: int, lo: float, hi: float, rng: np.random.Generator, smooth: float = 0) -> np.ndarray:
    """Piecewise-constant random setpoint profile, optionally lagged."""
    v = np.repeat(rng.uniform(lo, hi, n // every + 1), every)[:n]
    return lag(v, smooth) if smooth else v


def poll(values: np.ndarray, idx: pd.DatetimeIndex, every: str, jitter: float, rng: np.random.Generator,
         drop: float = 0.0) -> np.ndarray:
    """Keep only samples at irregular poll times (mean spacing ``every``, +/- jitter fraction); NaN elsewhere."""
    step = pd.Timedelta(every) / (idx[1] - idx[0])
    out = np.full(len(values), np.nan)
    i = rng.uniform(0, step)
    while i < len(values):
        j = int(i)
        if rng.random() >= drop:
            out[j] = values[j]
        i += step * (1 + rng.uniform(-jitter, jitter))
    return out


def stuck(x: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Freeze ``x`` at its value on entering each True run of ``mask``."""
    y = x.copy()
    on = np.flatnonzero(mask)
    if len(on):
        starts = on[np.r_[True, np.diff(on) > 1]]
        for s in starts:
            e = s
            while e + 1 < len(mask) and mask[e + 1]:
                e += 1
            y[s:e + 1] = x[max(s - 1, 0)]
    return y


def hours(idx: pd.DatetimeIndex) -> np.ndarray:
    return (idx - idx[0]).total_seconds().to_numpy() / 3600.0


def days(idx: pd.DatetimeIndex) -> np.ndarray:
    return hours(idx) / 24.0


def corrupt_metadata(scn: Scenario, seed: int = 0) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Inject typical AF / tag-mapping problems into a scenario's hierarchy and data.

    Returns ``(data, hierarchy, truth)`` where truth lists ``element, attribute, problem``:
    swapped pair, wrong units (kPa), tag mapped to the wrong element, dead tag, time offset (+6 h),
    duplicate mapping, and a missing attribute.
    """
    rng = np.random.default_rng(seed)
    data = scn.data.copy()
    h = scn.hierarchy().copy().reset_index(drop=True)
    els = [e for e in h["element"].unique() if (h["element"] == e).sum() >= 4]
    pick = list(rng.choice(els, 7, replace=False))
    truth = []

    def row(el: str, pat: str) -> int:
        idx = h.index[(h["element"] == el) & h["attribute"].str.contains(pat, regex=True)]
        return int(idx[0]) if len(idx) else int(h.index[h["element"] == el][0])

    # 1 swapped pair (casing/tubing or intake/discharge or first two)
    el = pick[0]
    a = row(el, "casing|discharge|outlet")
    b = row(el, "tubing|intake|suction|inlet")
    if a != b:
        h.loc[a, "tag"], h.loc[b, "tag"] = h.loc[b, "tag"], h.loc[a, "tag"]
        truth.append({"element": el, "attribute": h.loc[a, "attribute"], "problem": "swapped"})
    # 2 units: a pressure in kPa
    el = pick[1]
    i = row(el, "_p$|pressure|p$")
    data[h.loc[i, "tag"]] = data[h.loc[i, "tag"]] * 6.894757
    truth.append({"element": el, "attribute": h.loc[i, "attribute"], "problem": "units"})
    # 3 wrong element: point one attribute at another element's tag of the same attribute
    el, other = pick[2], pick[3]
    i = row(el, "tubing|motor_amps|_p$")
    j = h.index[(h["element"] == other) & (h["attribute"] == h.loc[i, "attribute"])]
    if len(j):
        h.loc[i, "tag"] = h.loc[int(j[0]), "tag"]
        truth.append({"element": el, "attribute": h.loc[i, "attribute"], "problem": "wrong_element"})
    # 4 dead tag
    el = pick[4]
    i = row(el, "inj_rate|rate|flow|amps")
    t = h.loc[i, "tag"]
    first = data[t].dropna()
    data[t] = data[t].where(data[t].isna(), float(first.iloc[0]) if len(first) else 0.0)
    truth.append({"element": el, "attribute": h.loc[i, "attribute"], "problem": "dead"})
    # 5 time offset +6 h on one element's tag (UTC vs local)
    el = pick[5]
    i = row(el, "casing|amps|_p$")
    t = h.loc[i, "tag"]
    data[t] = data[t].shift(freq="6h").reindex(data.index)
    truth.append({"element": el, "attribute": h.loc[i, "attribute"], "problem": "time_offset"})
    # 6 missing attribute
    el = pick[6]
    i = int(h.index[h["element"] == el][-1])
    truth.append({"element": el, "attribute": h.loc[i, "attribute"], "problem": "missing_role"})
    h = h.drop(index=i).reset_index(drop=True)
    return data, h, pd.DataFrame(truth)
