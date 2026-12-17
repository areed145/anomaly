"""Metadata QC: check an asset/tag mapping (PI AF hierarchy, template tag maps) against the data.

In practice AF attributes point at the wrong tag, units differ between sites,
transmitters get swapped, tags die quietly, and some sources are hours out
of step. :func:`qc_mapping` checks every mapped tag and returns issues with a
suggested fix and a confidence, so the mapping can be cleaned up once and kept
clean (run it again on a schedule - new problems show up as equipment changes).

Checks
------
* ``missing``        tag not in the data / no values
* ``dead``           no change for most of the window (flatline) or no data recently (stale)
* ``non_numeric``    a large share of digital states / text
* ``units``          level is out of family with the same attribute on peer elements by a
                     recognisable unit factor (kPa/psi, bar/psi, degC/degF, x1000 ...)
* ``out_of_family``  level is out of family with peers by no recognisable factor
* ``order``          physically ordered pairs violated most of the time (discharge > suction,
                     inlet > outlet, casing > tubing on gas lift ...) - likely swapped
* ``duplicate``      the same tag mapped twice, or two tags carrying identical data
* ``wrong_element``  the tag moves with another element's tags, not its own siblings
* ``time_offset``    the tag leads/lags its siblings by a whole number of hours (timezone / DST)
* ``missing_role``   template-required attribute not mapped
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from .preprocessing import resample

UNIT_FACTORS = {
    "kPa->psi": 1 / 6.894757, "psi->kPa": 6.894757, "bar->psi": 14.5038, "psi->bar": 1 / 14.5038,
    "MPa->psi": 145.038, "x1000": 1000.0, "/1000": 0.001, "x100 (fraction->%)": 100.0, "/100 (%->fraction)": 0.01,
    "m3->bbl": 6.2898, "bbl->m3": 1 / 6.2898, "e3m3->Mscf": 35.3147, "Mscf->e3m3": 1 / 35.3147,
}
_TEMP = re.compile(r"(?i)temp|_t$|\.t$|_t_|tt[-_]?\d")
_PRESS = re.compile(r"(?i)press|_p$|\.p$|_p_|psi|pt[-_]?\d|header")
_VOL = re.compile(r"(?i)rate|flow|oil|gas|water|inj|vol|liquid|bbl|mscf")
_SETPOINT = re.compile(r"(?i)(^|[._])(sp|sv|setpoint|target|limit|hi|lo|mode|status|state|cmd|nom)([._]|$)|_sp$|setpoint")
_GROUPS = {"pressure": ["kPa->psi", "psi->kPa", "bar->psi", "psi->bar", "MPa->psi"],
           "volume": ["x1000", "/1000", "m3->bbl", "bbl->m3", "e3m3->Mscf", "Mscf->e3m3"],
           "other": list(UNIT_FACTORS)}


def _attr_class(a: str) -> str:
    a = str(a)
    if _TEMP.search(a):
        return "temperature"
    if _PRESS.search(a):
        return "pressure"
    if _VOL.search(a):
        return "volume"
    return "other"

# (lower, higher) attribute-name patterns that should hold most of the time when both run
ORDER_RULES = [
    (r"(?i)suction.*_?p(ress)?", r"(?i)discharge.*_?p(ress)?"),
    (r"(?i)outlet.*_?p|outlet_p", r"(?i)inlet.*_?p|inlet_p"),
    (r"(?i)tubing.*p", r"(?i)casing.*p"),
    (r"(?i)flowline.*p", r"(?i)tubing.*p"),
    (r"(?i)intake.*p", r"(?i)discharge.*p"),
    (r"(?i)suction.*t(emp)?$", r"(?i)discharge.*t(emp)?$"),
]


def _peer_key(attr: str) -> str:
    return re.sub(r"\d+", "#", str(attr)).lower()


def qc_mapping(data: pd.DataFrame, mapping: pd.DataFrame, required: dict[str, list[str]] | None = None,
               freq: str = "1h", dead_fraction: float = 0.95, stale: str | None = "1D",
               min_peers: int = 3, wrong_element_margin: float = 0.25, max_offset_h: int = 12) -> dict[str, Any]:
    """Check a mapping ``(element, attribute, tag[, template])`` against ``data`` (wide, columns = tags).

    ``required`` = ``{template: [attributes]}`` for the missing-role check. Returns
    ``{"issues": DataFrame(element, attribute, tag, check, severity, detail, suggestion, confidence),
    "elements": DataFrame(element, n_tags, n_issues, quality)}`` - quality is the share of mapped tags
    without a high-severity issue.
    """
    m = mapping.copy()
    if "template" not in m:
        m["template"] = ""
    issues: list[dict[str, Any]] = []

    def add(r: pd.Series | dict, check: str, sev: str, detail: str, suggestion: str, conf: float) -> None:
        issues.append({"element": r["element"], "attribute": r["attribute"], "tag": r["tag"], "check": check,
                       "severity": sev, "detail": detail, "suggestion": suggestion, "confidence": round(conf, 2)})

    num = data.apply(pd.to_numeric, errors="coerce")
    present = [t for t in m["tag"].unique() if t in num.columns and num[t].notna().any()]
    # a constant value is normal for an attribute when most peers are constant too (setpoints, nameplate...)
    flat = {t: bool(num[t].dropna().nunique() <= 1 or (num[t].dropna().diff().iloc[1:] == 0).mean() >= dead_fraction)
            for t in present}
    dead_is_normal = {k: (np.mean([flat.get(t, False) for t in g["tag"]]) > 0.5) if len(g) >= min_peers else False
                      for k, g in m.assign(peer=m["attribute"].map(_peer_key)).groupby(["template", "peer"])}
    # ---- missing / non-numeric / dead / stale ---------------------------------------
    for _, r in m.iterrows():
        t = r["tag"]
        if t not in data.columns or not num[t].notna().any():
            add(r, "missing", "high", "tag not found or has no numeric values", "fix the tag reference", 0.95)
            continue
        raw = data[t].dropna()
        nn = 1 - num[t].notna().sum() / max(len(raw), 1)
        if nn > 0.2:
            add(r, "non_numeric", "medium", f"{nn:.0%} of values are digital states / text",
                "check the point source / interface; mapped to the right point?", 0.8)
        v = num[t].dropna()
        if len(v) > 10:
            unchanged = float((v.diff().iloc[1:] == 0).mean())
            if (unchanged >= dead_fraction or v.std() == 0) and not _SETPOINT.search(str(r["attribute"])) \
                    and not dead_is_normal.get((r["template"], _peer_key(r["attribute"])), False):
                add(r, "dead", "high", f"value unchanged {unchanged:.0%} of samples (last {v.iloc[-1]:g})",
                    "instrument / interface failure, or a stale substitute tag", 0.9)
            if stale and data.index[-1] - v.index[-1] > pd.Timedelta(stale):
                add(r, "dead", "high", f"no data since {v.index[-1]}", "interface / scan class stopped", 0.9)
    # ---- duplicates --------------------------------------------------------------------
    for _t, g in m.groupby("tag"):
        if len(g) > 1:
            for _, r in g.iterrows():
                add(r, "duplicate", "high", f"tag mapped {len(g)} times: " + ", ".join(
                    f"{e}/{a}" for e, a in zip(g["element"], g["attribute"], strict=True)),
                    "one of these mappings is wrong", 0.9)
    H = resample(num[present], freq, method="time_weighted") if present else pd.DataFrame()
    if len(H):
        hv = H.loc[:, H.std() > 0]
        if hv.shape[1] > 1:
            c = np.corrcoef(hv.ffill().bfill().to_numpy().T)
            cols = list(hv.columns)
            for i in range(len(cols)):
                for j in range(i + 1, len(cols)):
                    a, b = hv[cols[i]], hv[cols[j]]
                    if c[i, j] > 0.9999 and np.allclose(a.dropna(), b.reindex(a.dropna().index), rtol=1e-6,
                                                        equal_nan=True):
                        for tt in (cols[i], cols[j]):
                            for _, r in m[m["tag"] == tt].iterrows():
                                add(r, "duplicate", "medium", f"{cols[i]} and {cols[j]} carry identical data",
                                    "one is probably a copy / wrong point", 0.8)
    m["peer"] = m["attribute"].map(_peer_key)
    lvl = num[present].median() if present else pd.Series(dtype=float)
    peer_ref = {k: float(np.nanmedian(lvl.reindex(g["tag"]).to_numpy(float)))
                for k, g in m.groupby(["template", "peer"]) if g["tag"].isin(lvl.index).sum() >= min_peers}
    # ---- order rules within each element -----------------------------------------------
    swapped_tags: set[str] = set()
    for _el, g in m.groupby("element"):
        attrs = dict(zip(g["attribute"], g["tag"], strict=False))
        for lo_pat, hi_pat in ORDER_RULES:
            lo = [a for a in attrs if re.search(lo_pat, str(a)) and not re.search(hi_pat, str(a))]
            hi = [a for a in attrs if re.search(hi_pat, str(a)) and not re.search(lo_pat, str(a))]
            if len(lo) != 1 or len(hi) != 1:
                continue
            tl, th = attrs[lo[0]], attrs[hi[0]]
            if tl not in H or th not in H:
                continue
            both = H[[tl, th]].dropna()
            if len(both) < 10:
                continue
            viol = float((both[tl] > both[th]).mean())
            # if peers exist, a swap must explain both levels (otherwise it's probably a units problem)
            k_lo = (g[g["attribute"] == lo[0]]["template"].iloc[0], _peer_key(lo[0]))
            k_hi = (g[g["attribute"] == hi[0]]["template"].iloc[0], _peer_key(hi[0]))
            if viol > 0.8 and k_lo in peer_ref and k_hi in peer_ref:
                ok = abs(lvl[tl] / peer_ref[k_hi] - 1) < 0.25 and abs(lvl[th] / peer_ref[k_lo] - 1) < 0.25
                viol = viol if ok else 0.0
            if viol > 0.8:
                r = g[g["attribute"] == lo[0]].iloc[0]
                add(r, "order", "high", f"{lo[0]} > {hi[0]} {viol:.0%} of the time",
                    f"swap the tags for {lo[0]} and {hi[0]}", min(0.6 + 0.4 * viol, 0.98))
                swapped_tags |= {tl, th}
    # ---- peer comparison (units / out of family) ---------------------------------------
    for (_tmpl, _peer), g in m.groupby(["template", "peer"]):
        g = g[g["tag"].isin(lvl.index)]
        if len(g) < min_peers:
            continue
        vals = lvl.reindex(g["tag"]).to_numpy(float)
        ref = np.nanmedian(vals)
        spread = np.nanmedian(np.abs(vals - ref)) * 1.4826 + 1e-9 * (abs(ref) + 1)
        for (_, r), v in zip(g.iterrows(), vals, strict=True):
            if r["tag"] in swapped_tags or not np.isfinite(v) or abs(v - ref) <= max(6 * spread, 0.5 * abs(ref)):
                continue
            best, err = None, np.inf
            cls = _attr_class(r["attribute"])
            fixes = [(k, lambda x, f=UNIT_FACTORS[k]: x * f) for k in _GROUPS.get(cls, _GROUPS["other"])]
            if cls == "temperature":
                fixes = [("degC->degF", lambda x: x * 9 / 5 + 32), ("degF->degC", lambda x: (x - 32) * 5 / 9),
                          ("K->degF", lambda x: (x - 273.15) * 9 / 5 + 32)]
            for k, f in fixes:
                e = abs(f(v) - ref) / max(spread, 1e-9)
                if e < err:
                    best, err = k, e
            if best is not None and err <= 6:
                add(r, "units", "high", f"median {v:.4g} vs peers {ref:.4g}; matches {best}",
                    f"convert ({best}) or fix the UOM on the AF attribute", 0.85)
            else:
                add(r, "out_of_family", "medium", f"median {v:.4g} vs peers {ref:.4g} (robust spread {spread:.3g})",
                    "check the tag reference, the scaling, or whether this element is really comparable", 0.6)
    # ---- wrong element & time offset (correlation with siblings vs others) ----------------
    if len(H) > 24 and H.shape[1] > 3:
        D = H.diff().iloc[1:]
        D = D.loc[:, D.std() > 0]
        Z = (D - D.mean()) / D.std()
        Z = Z.fillna(0)
        C = Z.T @ Z / len(Z)
        el_of = m.drop_duplicates("tag").set_index("tag")["element"]
        peer_of = m.drop_duplicates("tag").set_index("tag").apply(lambda r: (r["template"], _peer_key(r["attribute"])),
                                                                  axis=1)
        attr_of = m.drop_duplicates("tag").set_index("tag")["attribute"]
        for t in C.columns:
            el = el_of.get(t)
            if _SETPOINT.search(str(attr_of.get(t, ""))):
                continue
            sib = [s for s in C.columns if el_of.get(s) == el and s != t]
            peers = [s for s in C.columns if el_of.get(s) != el and peer_of.get(s) == peer_of.get(t)]
            if sib and len(peers) >= 2:
                own = float(C.loc[t, sib].abs().max())
                pc = C.loc[t, peers].abs()
                best_o, other = pc.idxmax(), float(pc.max())
                typical = float(pc.drop(best_o).median())
                # specific to one other element (not a common-mode driver like a shared header)
                if other > 0.9 and other > own + wrong_element_margin and other > typical + 0.3:
                    r = m[m["tag"] == t].iloc[0]
                    add(r, "wrong_element", "high",
                        f"moves with {el_of[best_o]} ({best_o}: r={other:.2f}) more than its own element "
                        f"(max r={own:.2f}; typical peer r={typical:.2f})",
                        f"check whether this tag belongs to {el_of[best_o]}", min(0.5 + other - own, 0.95))
            # time offset: whole-hour lag that lines the tag up with its most related sibling
            if sib and max_offset_h:
                lags = list(range(-max_offset_h, max_offset_h + 1))
                votes = []
                for s_ in sib:
                    rl = np.array([abs(Z[t].corr(Z[s_].shift(k))) for k in lags])
                    k = int(np.nanargmax(rl))
                    if rl[k] > 0.3:
                        votes.append((lags[k], rl[k], rl[lags.index(0)], s_))
                shifted = [v for v in votes if abs(v[0]) >= 2 and v[1] > 1.5 * v[2]]
                if shifted:
                    k0 = max(set(v[0] for v in shifted), key=lambda k: sum(v[0] == k for v in shifted))
                    agree = [v for v in shifted if v[0] == k0]
                    if len(agree) >= min(2, len(votes)) and len(agree) > len(votes) / 2:
                        r = m[m["tag"] == t].iloc[0]
                        best = max(agree, key=lambda v: v[1])
                        add(r, "time_offset", "medium",
                            f"lines up with {len(agree)} sibling(s) (e.g. {best[3]}) when shifted {-k0:+d} h "
                            f"(r={best[1]:.2f} vs {best[2]:.2f} unshifted)",
                            "check the interface/timezone or DST handling for this source", 0.7)
    # ---- missing required roles ------------------------------------------------------------
    for (el, tmpl), g in m.groupby(["element", "template"]):
        for need in (required or {}).get(tmpl, []):
            if need not in set(g["attribute"]):
                add({"element": el, "attribute": need, "tag": None}, "missing_role", "medium",
                    f"template {tmpl!r} requires {need!r}", "map the attribute (or mark the element as not applicable)",
                    0.95)
    iss = pd.DataFrame(issues, columns=["element", "attribute", "tag", "check", "severity", "detail", "suggestion",
                                        "confidence"])
    iss = iss.drop_duplicates(["element", "attribute", "tag", "check"]).sort_values(
        ["severity", "confidence"], ascending=[True, False], key=lambda s: s.map({"high": 0, "medium": 1, "low": 2})
        if s.name == "severity" else s).reset_index(drop=True)
    bad = iss[iss["severity"] == "high"].groupby("element")["tag"].nunique()
    el = m.groupby("element")["tag"].nunique().rename("n_tags").to_frame()
    el["n_issues"] = iss.groupby("element").size().reindex(el.index).fillna(0).astype(int)
    el["quality"] = (1 - bad.reindex(el.index).fillna(0) / el["n_tags"]).round(3)
    return {"issues": iss, "elements": el.sort_values("quality").reset_index()}


def apply_fixes(mapping: pd.DataFrame, data: pd.DataFrame, issues: pd.DataFrame, accept: list[int] | None = None
                ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Apply accepted fixes (by issue row index): ``order`` swaps the two tags, ``units`` rescales the data
    column. Other checks need a human. Returns ``(mapping, data)`` copies."""
    m, d = mapping.copy(), data.copy()
    for i in (accept if accept is not None else issues.index):
        r = issues.loc[i]
        if r["check"] == "order":
            g = m[m["element"] == r["element"]]
            parts = re.match(r"(.+?) > (.+?) ", r["detail"])
            if parts:
                a, b = parts.group(1), parts.group(2)
                ia = g.index[g["attribute"] == a][0]
                ib = g.index[g["attribute"] == b][0]
                m.loc[ia, "tag"], m.loc[ib, "tag"] = m.loc[ib, "tag"], m.loc[ia, "tag"]
        elif r["check"] == "units":
            k = r["detail"].split("matches ")[-1]
            if k in UNIT_FACTORS:
                d[r["tag"]] = pd.to_numeric(d[r["tag"]], errors="coerce") * UNIT_FACTORS[k]
            elif k == "degC->degF":
                d[r["tag"]] = pd.to_numeric(d[r["tag"]], errors="coerce") * 9 / 5 + 32
            elif k == "degF->degC":
                d[r["tag"]] = (pd.to_numeric(d[r["tag"]], errors="coerce") - 32) * 5 / 9
    return m, d
