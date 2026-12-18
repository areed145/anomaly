"""Asset registry and automated onboarding: point Sigint at the data and let it work out what to run.

The registry records every monitored asset: its tags, the template it matched (if any), what discovery
found, the mapping QC result, and an inventory of the monitors scheduled on it and the analysis methods
its tags support. Monitor state stays in the usual store; the registry sits beside it under its own
namespace (a separate SQLite table, directory or Redis prefix), so ``Fleet`` and the service never mistake
an asset record for a monitor.

Onboarding, in order:

1. **Find assets.** From an AF-style hierarchy (``element, attribute, tag[, template]``) when there is one,
   otherwise from tag names (``ESP-01.intake_p`` -> asset ``ESP-01``, attribute ``intake_p``).
2. **Check the mapping** with :func:`~sigint.metadata_qc.qc_mapping`, across all assets at once so
   peers can be compared.
3. **Discover** each asset's process with :func:`~sigint.discovery.discover`: tag kinds, units, loops and
   the running condition.
4. **Choose monitors.** An asset template (compressor, ESP, ...) when the attributes fit one, otherwise the
   monitors discovery suggests.
5. **Fit and register.** Each monitor is fitted on the history and its state saved; the asset record goes
   in the registry. Assets with high-severity mapping issues or no working monitor wait for review.

Running :func:`onboard` again on newer data skips assets that are already registered, so a scheduled
re-scan picks up new assets without touching the rest. :func:`run_assets` feeds new data to every active
asset.
"""

from __future__ import annotations

import json
import re
import time
import warnings
from dataclasses import asdict, dataclass, field
from typing import Any

import pandas as pd

from .state import Monitor, StateStore, make_store

#: Analysis methods beyond the scheduled monitors, offered per template when the roles they need are mapped.
METHODS: dict[str, list[dict[str, Any]]] = {
    "compressor": [
        {"method": "equipment.compressor_performance", "needs": ["suction_p", "discharge_p", "suction_t", "discharge_t"],
         "gives": "polytropic efficiency, head and power"},
        {"method": "equipment.remaining_life", "needs": ["discharge_t"], "gives": "time to a limit with a band"},
        {"method": "energy.specific_energy", "needs": ["flow"], "gives": "energy per unit of gas moved"},
    ],
    "reciprocating_compressor": [
        {"method": "equipment.compressor_performance", "needs": ["suction_p", "discharge_p", "suction_t", "discharge_t"],
         "gives": "stage efficiency and temperature ratio"},
        {"method": "equipment.remaining_life", "needs": ["valve_cap_t_discharge"], "gives": "valve wear trend"},
    ],
    "centrifugal_compressor": [
        {"method": "equipment.compressor_performance", "needs": ["suction_p", "discharge_p", "suction_t", "discharge_t"],
         "gives": "efficiency and head against the curve"},
        {"method": "energy.recycle_energy", "needs": ["recycle", "flow"], "gives": "energy lost to recycle"},
    ],
    "screw_compressor": [
        {"method": "equipment.remaining_life", "needs": ["separator_dp"], "gives": "separator element change-out date"},
    ],
    "air_compressor": [
        {"method": "energy.specific_energy", "needs": ["motor_amps", "flow"], "gives": "kW per scfm"},
    ],
    "esp": [
        {"method": "equipment.pump_performance", "needs": ["intake_p", "discharge_p", "rate"],
         "gives": "head per Hz and hydraulic efficiency"},
        {"method": "deferment.well_deferment", "needs": ["rate"], "gives": "lost volume by cause"},
    ],
    "centrifugal_pump": [
        {"method": "equipment.pump_performance", "needs": ["suction_p", "discharge_p", "flow"],
         "gives": "head and efficiency against the curve"},
        {"method": "equipment.remaining_life", "needs": ["bearing_t"], "gives": "bearing temperature to limit"},
    ],
    "heat_exchanger": [
        {"method": "equipment.heat_exchanger", "needs": ["hot_in", "hot_out", "cold_in"], "gives": "UA, fouling, effectiveness"},
    ],
    "well_daily": [
        {"method": "deferment.well_deferment", "needs": ["oil"], "gives": "lost volume by cause"},
        {"method": "flow_assurance.liquid_loading", "needs": ["gas", "tubing_p"], "gives": "Turner critical rate margin"},
        {"method": "flow_assurance.choke_coefficient", "needs": ["choke", "tubing_p"], "gives": "erosion or plugging"},
    ],
    "pipeline": [
        {"method": "leaks.network_balance", "needs": ["flow_in", "flow_out"], "gives": "mass balance with line pack"},
        {"method": "leaks.pressure_residuals", "needs": ["inlet_p", "outlet_p"], "gives": "hydraulic leak signature"},
    ],
    "separator": [
        {"method": "loops.assess_loop", "needs": ["level", "lcv_op"], "gives": "level loop performance"},
    ],
}

_SEPARATORS = (".", "/", ":", "|", "\\")
_STATUSES = ("active", "review", "paused")


@dataclass
class MonitorEntry:
    """One scheduled monitor on an asset."""

    name: str
    monitor_id: str
    source: str  # template | discovered | limits | forecast
    detector: str
    kind: str
    columns: list[str] | None
    status: str = "unfitted"  # fitted | error | unfitted
    threshold: float | None = None
    error: str | None = None


@dataclass
class Asset:
    """A registry record: what the asset is, how it is monitored and what else can be run on it."""

    id: str
    tags: dict[str, str]  # attribute -> historian tag
    template: str | None = None
    template_hint: str | None = None  # the AF template name, when there was one
    coverage: float | None = None  # share of the asset's attributes the template uses
    status: str = "active"
    reasons: list[str] = field(default_factory=list)  # why it is waiting for review
    monitors: list[MonitorEntry] = field(default_factory=list)
    methods: list[dict[str, Any]] = field(default_factory=list)
    discovery: dict[str, Any] = field(default_factory=dict)
    qc: dict[str, Any] = field(default_factory=dict)
    setpoints: dict[str, dict] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    last_run: dict[str, Any] | None = None
    tz: str | None = None  # time zone of the onboarding data's index (None: naive timestamps, taken as UTC)
    cursor: str | None = None  # newest timestamp read from a historian source (see sigint.runner)
    last_data: str | None = None  # when the source last returned data for this asset

    @property
    def tag_map(self) -> dict[str, str]:
        """Template role -> tag (only the attributes the template knows)."""
        if not self.template:
            return {}
        from .templates import TEMPLATES

        roles = TEMPLATES[self.template]["roles"]
        return {a: t for a, t in self.tags.items() if a in roles}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Asset:
        from dataclasses import fields

        known = {f.name for f in fields(cls)}
        d = {k: v for k, v in d.items() if k in known}  # records from a newer version keep loading
        d["monitors"] = [MonitorEntry(**m) for m in d.get("monitors", [])]
        return cls(**d)


class AssetRegistry:
    """Asset records, kept beside the monitor state at the same store URL.

    ``AssetRegistry.from_url("sqlite:///state.db")`` uses the table ``assets`` in that file.
    """

    def __init__(self, store: StateStore):
        self.store = store

    @classmethod
    def from_url(cls, url: str | None) -> AssetRegistry:
        return cls(make_store(url, namespace="assets"))

    def get(self, asset_id: str) -> Asset | None:
        raw = self.store.get(asset_id)
        return None if raw is None else Asset.from_dict(json.loads(raw))

    def __contains__(self, asset_id: str) -> bool:
        return self.store.get(asset_id) is not None

    def put(self, asset: Asset) -> None:
        asset.updated = time.time()
        self.store.put(asset.id, json.dumps(asset.to_dict(), default=_json_default).encode())

    def delete(self, asset_id: str, monitor_store: StateStore | None = None) -> None:
        """Remove the record and, with ``monitor_store``, the state of its monitors."""
        a = self.get(asset_id)
        if a is not None and monitor_store is not None:
            for m in a.monitors:
                monitor_store.delete(m.monitor_id)
        self.store.delete(asset_id)

    def ids(self) -> list[str]:
        return sorted(self.store.keys())

    def all(self) -> list[Asset]:
        return [a for i in self.ids() if (a := self.get(i)) is not None]

    def set_status(self, asset_id: str, status: str) -> Asset:
        if status not in _STATUSES:
            raise ValueError(f"status must be one of {_STATUSES}")
        a = self.get(asset_id)
        if a is None:
            raise KeyError(asset_id)
        a.status = status
        if status == "active":
            a.reasons = []
        self.put(a)
        return a

    def table(self) -> pd.DataFrame:
        rows = []
        for a in self.all():
            fitted = sum(m.status == "fitted" for m in a.monitors)
            rows.append({"asset": a.id, "status": a.status, "template": a.template or "generic",
                         "tags": len(a.tags), "monitors": len(a.monitors), "fitted": fitted,
                         "errors": sum(m.status == "error" for m in a.monitors), "methods": len(a.methods),
                         "qc_issues": a.qc.get("n_issues", 0),
                         "last_run": (a.last_run or {}).get("at"), "open_events": (a.last_run or {}).get("events", 0)})
        return pd.DataFrame(rows, columns=["asset", "status", "template", "tags", "monitors", "fitted", "errors",
                                           "methods", "qc_issues", "last_run", "open_events"])


# ---------------------------------------------------------------------------- finding assets
def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", str(s).strip().lower()).strip("_")


def split_assets(columns: list[str], hierarchy: pd.DataFrame | None = None, sep: str | None = None,
                 min_tags: int = 2, default_id: str = "asset") -> dict[str, dict[str, Any]]:
    """Group tags into assets: ``{asset_id: {"tags": {attribute: tag}, "template_hint": str | None}}``.

    With ``hierarchy`` (``element, attribute, tag[, template]``) the elements are the assets. Otherwise
    tags are split on ``sep`` (default: the separator that most tags share, from ``. / : | \\``) into
    asset and attribute. Groups with fewer than ``min_tags`` tags go into one ``shared`` asset, and with
    no separator at all every tag belongs to ``default_id``.
    """
    cols = [str(c) for c in columns]
    if hierarchy is not None:
        h = hierarchy[hierarchy["tag"].astype(str).isin(cols)]
        out: dict[str, dict[str, Any]] = {}
        for el, g in h.groupby("element", sort=True):
            hint = g["template"].dropna().astype(str).iloc[0] if "template" in g and g["template"].notna().any() else None
            out[str(el)] = {"tags": {_norm(a): str(t) for a, t in zip(g["attribute"], g["tag"], strict=True)},
                            "template_hint": hint or None}
        return out
    if sep is None:
        counts = {s: sum(s in c for c in cols) for s in _SEPARATORS}
        best = max(counts, key=counts.get)
        sep = best if counts[best] >= max(2, len(cols) // 2) else ""
    if not sep:
        return {default_id: {"tags": {_norm(c): c for c in cols}, "template_hint": None}}
    groups: dict[str, dict[str, str]] = {}
    for c in cols:
        head, _, tail = c.partition(sep) if sep in c else ("", "", c)
        groups.setdefault(head or "shared", {})[_norm(tail)] = c
    out, shared = {}, {}
    for el, tags in groups.items():
        if len(tags) < min_tags or el == "shared":
            shared.update({f"{_norm(el)}_{a}" if el != "shared" else a: t for a, t in tags.items()})
        else:
            out[el] = {"tags": tags, "template_hint": None}
    if shared:
        out["shared" if out else default_id] = {"tags": shared, "template_hint": None}
    return dict(sorted(out.items()))


def match_template(attributes: list[str], hint: str | None = None, min_roles: int = 3,
                   min_coverage: float = 0.5) -> tuple[str | None, float]:
    """The asset template whose required roles are all present, best coverage first.

    Returns ``(template, coverage)`` where coverage is the share of ``attributes`` the template uses, or
    ``(None, 0.0)`` when none fits. A template must use at least ``min_roles`` attributes and
    ``min_coverage`` of them, so a facility oil total is not taken for a well. An AF template name in
    ``hint`` that names a Sigint template wins when it fits.
    """
    from .templates import TEMPLATES

    attrs = {_norm(a) for a in attributes}
    scored = []
    for name, t in TEMPLATES.items():
        if not set(t["required"]) <= attrs:
            continue
        used = attrs & set(t["roles"])
        if len(used) < min_roles or len(used) / max(len(attrs), 1) < min_coverage:
            continue
        named = bool(hint) and _norm(hint) == name
        scored.append((named, len(used) / max(len(attrs), 1), len(used), name))
    if not scored:
        return None, 0.0
    best = max(scored)
    return best[3], round(float(best[1]), 3)


def fitting_templates(attributes: list[str]) -> list[str]:
    """Every template whose required roles are all among ``attributes`` (best coverage first), for overriding
    the one :func:`match_template` picks."""
    from .templates import TEMPLATES

    attrs = {_norm(a) for a in attributes}
    ok = [(len(attrs & set(t["roles"])), n) for n, t in TEMPLATES.items() if set(t["required"]) <= attrs]
    return [n for _, n in sorted(ok, reverse=True)]


def methods_for(template: str | None, attributes: list[str], discovery: dict[str, Any] | None = None) -> list[dict]:
    """Analysis methods the asset's tags support, beyond the scheduled monitors."""
    attrs = set(attributes)
    out = [{**m, "ready": set(m["needs"]) <= attrs, "missing": sorted(set(m["needs"]) - attrs)}
           for m in METHODS.get(template or "", [])]
    loops = (discovery or {}).get("loops") or {}
    if loops:
        out.append({"method": "loops.assess_loops", "needs": [], "ready": True, "missing": [],
                    "gives": f"control-loop performance for {len(loops)} loop(s) found by discovery"})
    if (discovery or {}).get("running_rule"):
        out.append({"method": "production.infer_on_status", "needs": [], "ready": True, "missing": [],
                    "gives": "run time and stops, from the discovered running condition"})
    return out


# ---------------------------------------------------------------------------- onboarding
def _detector_kinds() -> dict[str, str]:
    from .registry import describe_detectors

    return {d["name"]: d["kind"] for d in describe_detectors()}


def _discover(df: pd.DataFrame) -> tuple[dict[str, Any], dict[str, dict]]:
    """Discovery summary for the registry, plus the suggested monitor configs."""
    from .discovery import discover

    num = df.select_dtypes("number")
    if num.shape[1] == 0 or len(num.dropna(how="all")) < 50:
        return {"error": "not enough numeric data to discover"}, {}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            pm = discover(num)
    except Exception as e:  # discovery is advisory: keep onboarding
        return {"error": f"{type(e).__name__}: {e}"[:300]}, {}
    sug = pm.suggest_monitors()
    kinds = pm.tags["kind"].value_counts().to_dict()
    key = list(pm.key_variables(5).index)
    summary = {"freq": pm.freq, "kinds": {str(k): int(v) for k, v in kinds.items()},
               "units": {u: len(g) for u, g in pm.units.items()}, "loops": dict(pm.loops),
               "running_rule": (pm.running or {}).get("rule"),
               "down_fraction": float((pm.running or {}).get("down_fraction") or 0.0),
               "key_variables": key, "notes": list(pm.notes)}
    return summary, sug.get("monitors", {})


def _entries_for(asset: Asset, configs: dict[str, dict], source_of, kinds: dict[str, str]) -> list[MonitorEntry]:
    out = []
    for name, cfg in configs.items():
        det = cfg["detector"]["name"] if isinstance(cfg.get("detector"), dict) else str(cfg.get("detector"))
        out.append(MonitorEntry(name=name, monitor_id=f"{asset.id}:{name}", source=source_of(name), detector=det,
                                kind=kinds.get(det, "?"), columns=cfg.get("columns")))
    return out


def _template_source(name: str) -> str:
    return name.split(":", 1)[0] if name.startswith(("forecast:", "limits:")) else "template"


def onboard_asset(asset_id: str, data: pd.DataFrame, tags: dict[str, str], monitor_store: StateStore,
                  template_hint: str | None = None, template: str | None = None,
                  setpoints: dict[str, dict] | None = None, params: dict | None = None, fit: bool = True,
                  qc: dict[str, Any] | None = None, source: dict[str, Any] | None = None) -> Asset:
    """Build, fit and describe the monitors for one asset. Does not write to the registry.

    ``template`` forces a template; ``""`` forces none (discovered monitors); ``None`` matches one."""
    from .pipeline import Pipeline
    from .templates import TEMPLATES, AssetMonitor

    tags = {a: t for a, t in tags.items() if t in data.columns}
    guessed = False
    if template == "":  # no template: the monitors discovery suggests
        template, coverage = None, None
    elif template is None:
        template, coverage = match_template(list(tags), template_hint)
        guessed = template is not None and not (template_hint and _norm(template_hint) == template)
    else:
        if template not in TEMPLATES:
            raise ValueError(f"unknown template {template!r}; known: {sorted(TEMPLATES)}")
        coverage = round(len(set(tags) & set(TEMPLATES[template]["roles"])) / max(len(tags), 1), 3)
    tz = str(data.index.tz) if isinstance(data.index, pd.DatetimeIndex) and data.index.tz is not None else None
    asset = Asset(id=asset_id, tags=tags, template=template, template_hint=template_hint, coverage=coverage, tz=tz,
                  setpoints=setpoints or {}, params=params or {}, qc=qc or {}, source=source or {})
    raw = data[list(tags.values())]
    asset.discovery, suggested = _discover(raw)
    kinds = _detector_kinds()
    configs: dict[str, dict] = {}
    am = None
    if guessed and coverage < 0.8:
        asset.reasons.append(f"template {template!r} guessed from tag names ({coverage:.0%} of tags fit it)")
    if template:
        try:
            am = AssetMonitor(asset_id, template, asset.tag_map, setpoints=asset.setpoints, params=asset.params,
                              store=monitor_store)
            configs = am.pipelines()
            asset.monitors = _entries_for(asset, configs, _template_source, kinds)
        except ValueError as e:
            asset.reasons.append(f"template {template!r} could not be used: {e}")
            asset.template, am = None, None
    unmapped = [t for a, t in tags.items() if a not in asset.tag_map]
    if am is None:
        gen = {f"auto:{k}": v for k, v in suggested.items()}
        if not any(k != "auto:stuck_sensors" for k in gen):
            # discovery found no relationships to model: robust z on every tag, so values are still watched
            num = list(raw.select_dtypes("number").columns) or list(tags.values())
            gen["auto:robust_z"] = {"columns": num, "detector": {"name": "robust_z", "params": {}},
                                    **({"operating": asset.discovery["running_rule"]}
                                       if asset.discovery.get("running_rule") else {})}
        asset.monitors = _entries_for(asset, gen, lambda _n: "discovered", kinds)
        configs = gen
    elif unmapped:  # tags the template does not use still get a stuck-sensor check
        extra = {"auto:unmapped_stuck": {"columns": unmapped, "detector": {"name": "flatline",
                                                                          "params": {"min_duration": "2h"}}}}
        asset.monitors += _entries_for(asset, extra, lambda _n: "discovered", kinds)
        configs = {**configs, **extra}
    asset.methods = methods_for(asset.template, list(asset.tag_map) or list(tags), asset.discovery)
    if fit:
        frame = am.frame(raw) if am is not None else raw
        for m in asset.monitors:
            cfg = configs[m.name]
            X = raw if (am is None or m.name.startswith("auto:")) else frame
            try:
                mon = Monitor(m.monitor_id, Pipeline.from_config(cfg), store=monitor_store, reset=True)
                mon.fit(X)
                m.status, m.threshold = "fitted", _float(mon.pipeline.current_threshold)
            except Exception as e:  # one monitor that cannot fit must not stop the asset
                m.status, m.error = "error", f"{type(e).__name__}: {e}"[:300]
    high = int((qc or {}).get("by_severity", {}).get("high", 0))
    if high:
        asset.reasons.append(f"{high} high-severity mapping issue(s)")
    if fit and not any(m.status == "fitted" for m in asset.monitors):
        asset.reasons.append("no monitor could be fitted")
    if asset.reasons:
        asset.status = "review"
    return asset


def _qc_by_asset(data: pd.DataFrame, assets: dict[str, dict[str, Any]], hierarchy: pd.DataFrame | None) -> dict:
    from .metadata_qc import qc_mapping
    from .templates import TEMPLATES

    if hierarchy is not None:
        m = hierarchy[hierarchy["tag"].astype(str).isin(data.columns)].copy()
        m["attribute"] = m["attribute"].map(_norm)
    else:
        m = pd.DataFrame([{"element": el, "attribute": a, "tag": t, "template": ""}
                          for el, spec in assets.items() for a, t in spec["tags"].items()])
    if m.empty:
        return {}
    if "template" not in m:
        m["template"] = ""
    m["template"] = m["template"].fillna("").astype(str)
    required = {k: v["required"] for k, v in TEMPLATES.items()}
    try:
        res = qc_mapping(data, m, required=required)
    except Exception as e:  # QC is advisory
        return {el: {"error": f"{type(e).__name__}: {e}"[:300]} for el in assets}
    iss, out = res["issues"], {}
    q = res["elements"].set_index("element")["quality"] if len(res["elements"]) else pd.Series(dtype=float)
    for el in assets:
        g = iss[iss["element"] == el]
        out[el] = {"n_issues": int(len(g)), "by_severity": {str(k): int(v) for k, v in g["severity"].value_counts().items()},
                   "quality": _float(q.get(el)),
                   "issues": g.drop(columns="element").head(20).astype(object).where(g.notna(), None).to_dict("records")}
    return out


def onboard(data: pd.DataFrame, registry: AssetRegistry, monitor_store: StateStore,
            hierarchy: pd.DataFrame | None = None, sep: str | None = None, asset_id: str | None = None,
            template: str | None = None, train_until: Any = None, refit: bool = False, fit: bool = True,
            dry_run: bool = False, source: dict[str, Any] | None = None, setpoints: dict | None = None,
            min_tags: int = 2, only: list[str] | None = None, templates: dict[str, str] | None = None,
            progress: Any = None) -> list[dict[str, Any]]:
    """Find the assets in ``data``, check, discover, choose and fit their monitors, and register them.

    ``asset_id`` treats the whole frame as one asset. ``train_until`` limits fitting to history up to that
    time (default: everything given). Registered assets are skipped unless ``refit``, so running this on
    every new extract is how new assets get picked up. ``dry_run`` plans without fitting or saving.
    ``only`` onboards just these assets; ``templates`` overrides the template per asset (``""`` = none, use the
    monitors discovery suggests). ``progress(asset, done, total)`` is called before each asset.
    Returns one row per asset found: ``{asset, action, status, template, monitors, ...}``.
    """
    if asset_id:
        found = {asset_id: {"tags": {_norm(c): str(c) for c in data.columns}, "template_hint": template}}
    else:
        found = split_assets(list(data.columns), hierarchy, sep, min_tags=min_tags)
    if only is not None:
        found = {k: v for k, v in found.items() if k in set(only)}
    hist = data.loc[:train_until] if train_until is not None else data
    todo = {k: v for k, v in found.items() if refit or k not in registry}
    templates = templates or {}
    qc = _qc_by_asset(hist, todo, hierarchy) if todo else {}
    rows = []
    for i, (el, spec) in enumerate(found.items()):
        if progress is not None:
            progress(el, i, len(found))
        if el not in todo:
            a = registry.get(el)
            rows.append({"asset": el, "action": "skipped (registered)", "status": a.status, "template": a.template,
                         "tags": len(a.tags), "monitors": len(a.monitors), "reasons": a.reasons})
            continue
        a = onboard_asset(el, hist, spec["tags"], monitor_store, template_hint=spec.get("template_hint"),
                          template=template if asset_id else templates.get(el), setpoints=(setpoints or {}).get(el),
                          fit=fit and not dry_run, qc=qc.get(el), source=source)
        prev = registry.get(el)
        if not dry_run:
            if prev is not None:
                a.created = prev.created
            registry.put(a)
        action = "planned" if dry_run else ("refitted" if prev is not None else "added")
        rows.append({"asset": el, "action": action,
                     "status": a.status, "template": a.template, "tags": len(a.tags), "monitors": len(a.monitors),
                     "fitted": sum(m.status == "fitted" for m in a.monitors), "reasons": a.reasons})
    return rows


def plan_onboarding(data: pd.DataFrame, registry: AssetRegistry, monitor_store: StateStore,
                    hierarchy: pd.DataFrame | None = None, sep: str | None = None, min_tags: int = 2,
                    templates: dict[str, str] | None = None, progress: Any = None) -> list[tuple[Asset, bool]]:
    """What :func:`onboard` would do, asset by asset, without fitting or saving: ``[(asset, registered), ...]``.
    Each asset carries its mapping QC, discovery summary, chosen template and planned monitors, for review."""
    found = split_assets(list(data.columns), hierarchy, sep, min_tags=min_tags)
    qc = _qc_by_asset(data, found, hierarchy) if found else {}
    out = []
    for i, (el, spec) in enumerate(found.items()):
        if progress is not None:
            progress(el, i, len(found))
        a = onboard_asset(el, data, spec["tags"], monitor_store, template_hint=spec.get("template_hint"),
                          template=(templates or {}).get(el), fit=False, qc=qc.get(el))
        out.append((a, el in registry))
    return out


# ---------------------------------------------------------------------------- running
def run_assets(data: pd.DataFrame, registry: AssetRegistry, monitor_store: StateStore,
               ids: list[str] | None = None, include_review: bool = False, events: Any = None) -> list[dict[str, Any]]:
    """Feed new data to every active asset (``include_review`` adds those awaiting review).

    Each monitor only scores rows newer than what it has already seen, so the same extract can be
    passed twice safely. Returns one row per asset with events, open alerts and failures. With ``events`` (an
    :class:`~sigint.events.EventLog`) every event is also kept, for the console's Alerts tab.
    """
    rows = []
    for a in registry.all():
        if ids is not None and a.id not in ids:
            continue
        if not runnable(a, include_review):
            rows.append(_row(a, note="skipped"))
            continue
        rows.append(run_asset(a, data, monitor_store, registry, events=events))
    return rows


def runnable(asset: Asset, include_review: bool = False) -> bool:
    return asset.status == "active" or (asset.status == "review" and include_review)


def _row(a: Asset, ran: int = 0, events: int = 0, alerts: int = 0, errors: int = 0, note: str = "") -> dict:
    return {"asset": a.id, "status": a.status, "ran": ran, "events": events, "alerts": alerts, "errors": errors,
            "note": note}


def align_tz(data: pd.DataFrame, tz: str | None) -> pd.DataFrame:
    """Put ``data``'s index in the time zone the asset was onboarded with (``None`` = naive UTC)."""
    idx = data.index
    if not isinstance(idx, pd.DatetimeIndex):
        return data
    if tz is None and idx.tz is not None:
        return data.set_axis(idx.tz_convert("UTC").tz_localize(None))
    if tz is not None and idx.tz is None:
        return data.set_axis(idx.tz_localize("UTC").tz_convert(tz))
    if tz is not None and str(idx.tz) != tz:
        return data.set_axis(idx.tz_convert(tz))
    return data


def run_asset(a: Asset, data: pd.DataFrame, monitor_store: StateStore,
              registry: AssetRegistry | None = None, events: Any = None) -> dict[str, Any]:
    """Feed ``data`` to one asset's fitted monitors, record the run on the asset and return a summary row.

    With ``events`` (an :class:`~sigint.events.EventLog`) each monitor's events are added to the log."""
    from .templates import AssetMonitor

    present = [t for t in a.tags.values() if t in data.columns]
    if not present or data.empty:
        return _row(a, note="no tags in this data" if not present else "no new data")
    raw = align_tz(data[present], a.tz)
    ran = n_events = alerts = errors = 0
    per: dict[str, Any] = {}
    frame = None
    if a.template and any(m.source != "discovered" for m in a.monitors):
        am = AssetMonitor(a.id, a.template, a.tag_map, setpoints=a.setpoints, params=a.params, store=monitor_store)
        frame = am.frame(raw)
    for m in a.monitors:
        if m.status != "fitted":
            continue
        X = raw if (frame is None or m.source == "discovered") else frame
        try:
            res = Monitor(m.monitor_id, store=monitor_store).process(X)
            ev = res.details.get("events")
            n_ev = 0 if ev is None else len(ev)
            n_al = len(res.details.get("alerts", []))
            per[m.name] = {"points": int(len(res.scores)), "events": n_ev,
                           "late": int(res.details.get("late_points", 0) or 0)}
            if res.details.get("provisional"):
                per[m.name]["provisional"] = True
            if res.details.get("shadow"):
                per[m.name]["shadow"] = res.details["shadow"]
            if res.details.get("waiting_on"):
                per[m.name]["waiting_on"] = list(res.details["waiting_on"])
            ran, n_events, alerts = ran + 1, n_events + n_ev, alerts + n_al
            if events is not None and len(res.scores):
                cols = m.columns or list(a.tags.values())
                events.record(a.id, m, ev, res.threshold, tags=[c for c in cols if c in raw.columns] or present,
                              through=res.scores.index.max(), notify=not res.details.get("provisional"))
        except Exception as e:  # one failing monitor must not stop the asset
            errors += 1
            per[m.name] = {"error": f"{type(e).__name__}: {e}"[:300]}
    a.last_run = {"at": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"), "through": str(raw.index.max()),
                  "monitors": per, "events": n_events, "alerts": alerts, "errors": errors}
    if registry is not None:
        registry.put(a)
    return _row(a, ran, n_events, alerts, errors)


# ---------------------------------------------------------------------------- helpers
def _float(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def _json_default(o: Any) -> Any:
    if isinstance(o, (pd.Timestamp, pd.Timedelta)):
        return str(o)
    if hasattr(o, "item"):
        return o.item()
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)
