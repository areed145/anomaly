"""Transport-independent service logic shared by the REST API, the MCP server and the console.

Data payload formats accepted everywhere (``data`` field):

1. Per-tag series (tags may have different, irregular timestamps)::

       {"series": {"suction_p": {"timestamps": ["2026-01-01T00:00:00Z", ...], "values": [301.2, ...]},
                   "discharge_p": {"timestamps": [...], "values": [...]}}}

2. Long records (PI-style)::

       {"records": [{"timestamp": "...", "tag": "suction_p", "value": 301.2}, ...]}

3. Wide table::

       {"timestamps": [...], "columns": {"suction_p": [...], "discharge_p": [...]}}

Values may be numbers, null, or PI state strings ("I/O Timeout") which become NaN.
"""

from __future__ import annotations

import math
import os
import threading
from typing import Any

import numpy as np
import pandas as pd

from ..pipeline import Pipeline
from ..preprocessing import clean_pi_values, find_gaps, infer_sampling, long_to_wide
from ..registry import describe_detectors
from ..state import Monitor, StateStore, make_store


# ---------------------------------------------------------------------- parsing
def parse_data(data: dict[str, Any]) -> pd.DataFrame:
    if data is None:
        raise ValueError("no data given")
    if "records" in data:
        return long_to_wide(pd.DataFrame(data["records"]), "timestamp", "tag", "value")
    if "series" in data:
        cols = []
        for tag, s in data["series"].items():
            idx = pd.to_datetime(s["timestamps"], utc=True, format="ISO8601")
            ser = clean_pi_values(pd.Series(s["values"], index=idx, name=tag, dtype=object))
            cols.append(ser[~ser.index.duplicated(keep="last")])
        return pd.concat(cols, axis=1).sort_index()
    if "columns" in data:
        idx = pd.to_datetime(data["timestamps"], utc=True, format="ISO8601") if "timestamps" in data else None
        df = pd.DataFrame({k: pd.Series(v, dtype=object) for k, v in data["columns"].items()})
        if idx is not None:
            df.index = idx
        return clean_pi_values(df).sort_index()
    raise ValueError("data must contain 'series', 'records' or 'columns'")


def _num(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (float, np.floating)):
        return None if not math.isfinite(float(v)) else round(float(v), 6)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (pd.Timestamp,)):
        return v.isoformat()
    if isinstance(v, pd.Timedelta):
        return v.total_seconds()
    return v


def frame_to_json(df: pd.DataFrame | pd.Series) -> dict[str, Any]:
    if isinstance(df, pd.Series):
        df = df.to_frame(df.name or "value")
    idx = [i.isoformat() if isinstance(i, pd.Timestamp) else _num(i) for i in df.index]
    return {"timestamps": idx, "columns": {str(c): [_num(v) for v in df[c].to_numpy()] for c in df.columns}}


def events_to_json(ev: pd.DataFrame) -> list[dict[str, Any]]:
    return [{k: _num(v) for k, v in row.items()} for row in ev.to_dict("records")]


def _explain_events(explain: Any, events: pd.DataFrame, top: int = 3) -> list[dict[str, Any]]:
    """For each event, which tags / pairs / members contributed most (when the detector can tell)."""
    if not isinstance(explain, pd.DataFrame) or events.empty:
        return []
    num = explain.select_dtypes("number")
    if "fused" in num:
        num = num.drop(columns="fused")
    if {"actual", "expected"} <= set(num.columns):
        out = []
        for _, e in events.iterrows():
            seg = explain.loc[e["start"] : e["end"]]
            out.append({"start": _num(e["start"]), "mean_actual": _num(seg["actual"].mean()),
                        "mean_expected": _num(seg["expected"].mean())})
        return out
    out = []
    for _, e in events.iterrows():
        seg = num.loc[e["start"] : e["end"]].abs().mean().sort_values(ascending=False)
        out.append({"start": _num(e["start"]), "top_contributors": {str(k): _num(v) for k, v in seg.head(top).items()}})
    return out


def result_to_json(res, include_scores: bool = True, max_points: int | None = None) -> dict[str, Any]:
    ev = res.details.get("events")
    if ev is None:
        ev = res.events()
    out: dict[str, Any] = {
        "threshold": _num(res.threshold),
        "n_points": int(len(res.scores)),
        "n_flagged": int(res.any_flag.sum()),
        "max_score": _num(res.max_score.max()) if len(res.scores) else None,
        "events": events_to_json(ev),
        "event_explanations": _explain_events(res.details.get("explain"), ev),
    }
    if include_scores:
        sc = res.scores if isinstance(res.scores, pd.DataFrame) else res.scores.rename("score")
        fl = res.any_flag.rename("anomaly")
        tbl = pd.concat([sc, fl], axis=1)
        if max_points and len(tbl) > max_points:
            tbl = tbl.iloc[-max_points:]
        out["scores"] = frame_to_json(tbl)
    return out


# ---------------------------------------------------------------------- operations
def profile(df: pd.DataFrame) -> dict[str, Any]:
    """Describe each tag: sampling, gaps, range, flat stretches. Useful before choosing detectors."""
    out = {}
    for c in df.columns:
        s = df[c].dropna()
        info = infer_sampling(s.index) if isinstance(s.index, pd.DatetimeIndex) else {"n": len(s)}
        med = info.get("median")
        gaps = find_gaps(s, med * 10) if med is not None else pd.DataFrame()
        out[str(c)] = {
            "n": int(len(s)),
            "missing_fraction": _num(1 - len(s) / max(len(df), 1)),
            "start": _num(s.index.min()) if len(s) else None,
            "end": _num(s.index.max()) if len(s) else None,
            "median_interval_s": _num(med.total_seconds()) if med is not None else None,
            "p95_interval_s": _num(info["p95"].total_seconds()) if info.get("p95") is not None else None,
            "regular": info.get("regular"),
            "suggested_freq": info.get("suggested_freq"),
            "n_long_gaps": int(len(gaps)),
            "min": _num(s.min()), "max": _num(s.max()), "mean": _num(s.mean()), "std": _num(s.std()),
            "fraction_unchanged": _num(float((s.diff() == 0).mean())) if len(s) > 1 else None,
        }
    if df.shape[1] > 1:
        corr = df.corr()
        pairs = [(a, b, corr.loc[a, b]) for i, a in enumerate(df.columns) for b in df.columns[i + 1:]]
        pairs = sorted([p for p in pairs if np.isfinite(p[2])], key=lambda p: -abs(p[2]))[:20]
        strongly = [{"a": str(a), "b": str(b), "corr": _num(r)} for a, b, r in pairs]
    else:
        strongly = []
    return {"tags": out, "top_correlations": strongly, "suggestions": _suggest(out, strongly)}


def _suggest(tags: dict, corr: list) -> list[str]:
    tips = []
    if any(not t.get("regular") for t in tags.values()):
        tips.append("Irregular sampling: use resample={'freq': <suggested_freq>, 'method': 'time_weighted', "
                    "'max_gap': ...} or time-based windows (e.g. window='2h').")
    if any((t.get("fraction_unchanged") or 0) > 0.3 for t in tags.values()):
        tips.append("Some tags repeat values often: add a 'flatline' detector to catch stuck sensors.")
    if any(abs(c["corr"] or 0) > 0.8 for c in corr):
        tips.append("Strongly correlated tags: try 'pca' (statistic='spe'), 'correlation_break', a 'proxy' "
                    "model, or 'sensor_fusion' for redundant instruments.")
    if len(tags) == 1:
        tips.append("Univariate: start with 'robust_z' (window ~ a few hours) plus 'flatline'; 'kalman' for "
                    "noisy irregular signals; 'seasonal' for daily cycles; 'cusum' for slow drift.")
    return tips


def detect(data: dict, pipeline: dict, fit_data: dict | None = None, train_fraction: float | None = None,
           include_scores: bool = True, max_points: int | None = None) -> dict[str, Any]:
    """One-shot batch detection. Fits on ``fit_data``, else the first ``train_fraction``, else on ``data``."""
    df = parse_data(data)
    p = Pipeline.from_config(pipeline)
    if fit_data is not None:
        p.fit(parse_data(fit_data))
    elif train_fraction:
        p.fit(df.iloc[: max(int(len(df) * train_fraction), 5)])
    elif p.detector.requires_fit:
        p.fit(df)
    res = p.detect(df)
    return result_to_json(res, include_scores=include_scores, max_points=max_points)


class MonitorService:
    """Thread-safe registry of persistent :class:`~sigint.state.Monitor` objects."""

    def __init__(self, store: StateStore | str | None = None):
        if store is None or isinstance(store, str):
            store = make_store(store or os.environ.get("SIGINT_STATE_URL", "sqlite:///sigint_state.db"))
        self.store = store
        self._locks: dict[str, threading.Lock] = {}
        self._glock = threading.Lock()

    def _lock(self, sid: str) -> threading.Lock:
        with self._glock:
            return self._locks.setdefault(sid, threading.Lock())

    def create(self, series_id: str, pipeline: dict, fit_data: dict | None = None, lookback: Any = None,
               replace: bool = False) -> dict[str, Any]:
        with self._lock(series_id):
            if self.store.get(series_id) is not None and not replace:
                raise FileExistsError(f"monitor {series_id!r} exists (use replace=true)")
            m = Monitor(series_id, Pipeline.from_config(pipeline), store=self.store, lookback=lookback, reset=True)
            if fit_data is not None:
                m.fit(parse_data(fit_data))
            else:
                m.save()
            return m.info()

    def fit(self, series_id: str, data: dict) -> dict[str, Any]:
        with self._lock(series_id):
            m = Monitor(series_id, store=self.store)
            m.fit(parse_data(data))
            return m.info()

    def process(self, series_id: str, data: dict, include_scores: bool = True) -> dict[str, Any]:
        with self._lock(series_id):
            m = Monitor(series_id, store=self.store)
            res = m.process(parse_data(data))
            out = result_to_json(res, include_scores=include_scores)
            out["watermark"] = _num(m.state["watermark"])
            return out

    def drift(self, series_id: str) -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).drift_report())

    def label(self, series_id: str, start: str, end: str, label: str, note: str = "") -> dict[str, Any]:
        with self._lock(series_id):
            m = Monitor(series_id, store=self.store)
            m.label(start, end, label, note)
            return {"labels": len(m.state["labels"])}

    def tune(self, series_id: str, apply: bool = True) -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).tune_threshold(apply=apply))

    def maintenance(self, series_id: str, start: str, end: str, note: str = "") -> dict[str, Any]:
        with self._lock(series_id):
            m = Monitor(series_id, store=self.store)
            m.add_maintenance(start, end, note)
            return {"suppress": m.pipeline.suppress}

    def shadow_start(self, series_id: str, data: dict, pipeline: dict | None = None, note: str = "") -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).start_shadow(parse_data(data), pipeline, note))

    def shadow_report(self, series_id: str) -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).shadow_report())

    def shadow_promote(self, series_id: str) -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).promote_shadow())

    def shadow_drop(self, series_id: str) -> None:
        with self._lock(series_id):
            Monitor(series_id, store=self.store).drop_shadow()

    def info(self, series_id: str) -> dict[str, Any]:
        with self._lock(series_id):
            return _clean(Monitor(series_id, store=self.store).info())

    def list(self) -> list[str]:
        return self.store.keys()

    def delete(self, series_id: str) -> None:
        with self._lock(series_id):
            self.store.delete(series_id)

    def exists(self, series_id: str) -> bool:
        return self.store.get(series_id) is not None


def catalogue() -> list[dict[str, Any]]:
    return describe_detectors()


def forecast(data: dict, tag: str | None = None, setpoints: dict | None = None, horizon: str = "24h",
             fit_fraction: float | None = None) -> dict[str, Any]:
    """Time-to-setpoint forecast for one tag from its recent history."""
    from ..forecast import SetpointForecaster

    df = parse_data(data)
    col = tag or df.columns[0]
    s = df[col].dropna()
    f = SetpointForecaster(horizon=horizon, **(setpoints or {}))
    if fit_fraction:
        f.fit(s.iloc[: int(len(s) * fit_fraction)])
        f.score(s.iloc[int(len(s) * fit_fraction):])
    else:
        f.score(s)
    out = f.forecast()
    out["tag"] = str(col)
    out["path"] = frame_to_json(f.predict_path(12, pd.Timedelta(horizon) / 12)) if out.get("status") != \
        "insufficient_data" else None
    return _clean(out)


def assess_loop(data: dict, pv: str, sp: str | float, op: str | None = None, mode: str | None = None,
                **kw) -> dict[str, Any]:
    from ..loops import assess_loop as _assess

    df = parse_data(data)
    spv = df[sp] if isinstance(sp, str) and sp in df else float(sp)
    return _clean(_assess(df[pv], spv, df[op] if op else None, df[mode] if mode else None, name=pv, **kw))


def alarm_kpis(records: list[dict], **kw) -> dict[str, Any]:
    from ..alarms import alarm_kpis as _k

    return _clean(_k(pd.DataFrame(records), **kw))


def templates() -> list[dict[str, Any]]:
    from ..templates import list_templates

    return list_templates()


def _clean(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return _num(o)


# ------------------------------------------------------------ discovery & QC tools
def _jsonable(obj: Any) -> Any:
    """DataFrames -> records, timestamps -> ISO strings, numpy scalars -> python, recursively."""
    if isinstance(obj, pd.DataFrame):
        df = obj.reset_index() if not isinstance(obj.index, pd.RangeIndex) else obj
        return [{k: _jsonable(v) for k, v in r.items()} for r in df.to_dict("records")]
    if isinstance(obj, pd.Series):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, pd.Timestamp | pd.Timedelta):
        return None if pd.isna(obj) else obj.isoformat()
    if isinstance(obj, np.generic):
        return _num(obj.item())
    return _num(obj)


def discover_process(data: dict, freq: str | None = None, max_lag: str = "2h", max_proxies: int = 10) -> dict[str, Any]:
    """Automated process identification: tag kinds, control loops, lead/lag map, units, key variables,
    FOPDT models, running condition, and suggested monitor configs."""
    from ..discovery import discover

    pm = discover(parse_data(data), freq=freq, max_lag=max_lag)
    out = _jsonable(pm.to_dict())
    out["summary"] = pm.summary()
    out["suggested_monitors"] = _jsonable(pm.suggest_monitors(max_proxies=max_proxies))
    return out


def running_condition(data: dict) -> dict[str, Any]:
    """Infer a 'running' rule (e.g. ``speed > 310``) and shutdown periods with no configuration."""
    from ..discovery import infer_running

    return _jsonable(infer_running(parse_data(data)))


def metadata_qc(data: dict, mapping: list[dict[str, Any]], required: dict[str, list[str]] | None = None,
                freq: str = "1h") -> dict[str, Any]:
    """QC an AF-style mapping ``[{element, attribute, tag, template?}]`` against the data."""
    from ..metadata_qc import qc_mapping

    return _jsonable(qc_mapping(parse_data(data), pd.DataFrame(mapping), required=required, freq=freq))


def virtual_well_tests(data: dict, facility: str, wells: list[str], status: dict[str, str] | None = None,
                       pressure: dict[str, str] | None = None, drivers: dict[str, dict[str, str]] | None = None,
                       tests: list[dict[str, Any]] | None = None, freq: str = "1h",
                       window: str | None = None) -> dict[str, Any]:
    """Estimate per-well rates from a facility total.

    ``status`` maps well -> on/off tag; wells without one get on/off inferred from ``pressure`` (well ->
    tubing pressure tag). ``drivers`` = ``{driver_name: {well: tag}}`` (e.g. lift-gas injection).
    ``tests`` = ``[{well, date, rate, condition?}]``.
    """
    from sigint_domains.production import infer_on_status
    from sigint_domains.production import virtual_well_tests as vwt

    df = parse_data(data)
    on = pd.DataFrame(index=df.index)
    for w in wells:
        if status and w in status:
            on[w] = (df[status[w]] > 0.5).astype(float)
    todo = [w for w in wells if w not in on and pressure and w in pressure]
    if todo:
        inf = infer_on_status(df[[pressure[w] for w in todo]].set_axis(todo, axis=1))
        on = on.join(inf)
    drv = {k: df[list(m.values())].set_axis(list(m.keys()), axis=1) for k, m in (drivers or {}).items()}
    t = pd.DataFrame(tests) if tests else None
    if t is not None:
        t["date"] = pd.to_datetime(t["date"])
        t = t.rename(columns={"rate": "oil"})
    res = vwt(df[facility], on[wells], drivers=drv or None, tests=t, value="oil", freq=freq, window=window)
    return _jsonable({k: v for k, v in res.items() if k in ("wells", "sensitivities", "fit")})


def remaining_life(data: dict, tag: str, limit: float, window: str = "14D", model: str = "linear",
                   direction: str | None = None) -> dict[str, Any]:
    """Time until a (health-index) tag reaches ``limit``, with an uncertainty band."""
    from ..equipment import remaining_life as rl

    df = parse_data(data)
    return _jsonable(rl(df[tag], limit, window=window, model=model, direction=direction))


def alarm_floods(records: list[dict[str, Any]], process: dict | None = None, chatter: str | None = "2min",
                 threshold: int = 10) -> dict[str, Any]:
    """Floods, root-cause candidates per flood, recurring flood families and consequential alarm pairs."""
    from ..alarm_floods import consequential_alarms, find_floods, flood_roots, similar_floods

    log = pd.DataFrame(records)
    log["timestamp"] = pd.to_datetime(log["timestamp"], utc=True).dt.tz_localize(None)
    fl = find_floods(log, chatter=chatter, threshold=threshold)
    proc = parse_data(process) if process else None
    return _jsonable({"floods": similar_floods(log, fl) if len(fl) else fl,
                      "roots": flood_roots(log, fl, process=proc) if len(fl) else [],
                      "consequential": consequential_alarms(log).head(50)})


def deferment(data: dict, rate: str, causes: dict[str, str] | None = None, potential: str | None = None,
              window: str = "7D", min_loss: float = 0.05, min_duration: str = "2h", freq: str = "1h",
              rate_per: str = "1D") -> dict[str, Any]:
    """Deferment events and Pareto for one rate tag. ``causes`` maps a cause name to a pandas ``eval`` rule over
    the data that is true while the cause is active (e.g. ``{"compressor down": "`GLC.speed` < 300"}``)."""
    from sigint_domains.deferment import deferment_events, deferment_summary, potential_rate

    df = parse_data(data)
    pot = df[potential] if potential else potential_rate(df[rate], window=window, freq=freq)
    cs = {k: df.eval(v).astype(bool) for k, v in (causes or {}).items()}
    ev = deferment_events(df[rate], pot, cs, freq=freq, min_loss=min_loss, min_duration=min_duration,
                          rate_per=rate_per)
    summ = deferment_summary(ev)
    return _jsonable({"events": ev, **summ})


def air_system(data: dict, loads: dict[str, str], capacity: dict[str, float], flow: str | None = None,
               dew_point: str | None = None, tower: str | None = None, switch_every: str | None = None,
               dew_limit: float = -40.0, freq: str = "1h") -> dict[str, Any]:
    """Instrument or utility air: load cycles per compressor, air made (or metered), demand floor, N+1 margin and
    dryer checks. ``loads`` maps a unit name to its load-state tag; ``capacity`` maps it to its rated capacity."""
    from sigint_domains.air import baseline_demand, delivered_air, dryer_check, load_cycles, spare_capacity

    df = parse_data(data)
    made = delivered_air({u: df[t] for u, t in loads.items()}, capacity)
    demand = df[flow] if flow else made
    out: dict[str, Any] = {
        "cycles": {u: load_cycles(df[t], freq=freq).reset_index() for u, t in loads.items()},
        "demand_floor": baseline_demand(demand, freq=freq).dropna().rename("floor").reset_index(),
        "n_plus_1": spare_capacity(demand, capacity, freq=freq).reset_index(),
    }
    if dew_point:
        dry = dryer_check(df[dew_point], tower=df[tower] if tower else None, limit=dew_limit,
                          switch_every=switch_every)
        out["dryer"] = dry
    return _jsonable(out)


def _raw_column(data: dict, tag: str) -> pd.Series:
    """One column of a request without numeric coercion (batch ids, phase names, state strings)."""
    if "records" in data:
        r = pd.DataFrame(data["records"])
        r = r[r["tag"] == tag]
        idx = pd.to_datetime(r["timestamp"], utc=True, format="ISO8601")
        return pd.Series(r["value"].to_numpy(), index=idx).sort_index()
    if "series" in data:
        s_ = data["series"][tag]
        return pd.Series(s_["values"], index=pd.to_datetime(s_["timestamps"], utc=True, format="ISO8601"))
    idx = pd.to_datetime(data["timestamps"], utc=True, format="ISO8601") if "timestamps" in data else None
    return pd.Series(data["columns"][tag], index=idx)


def batch_compare(data: dict, batch_tag: str, phase_tag: str | None = None, tags: list[str] | None = None,
                  reference: list[str] | None = None, n_points: int = 50, k: float = 4.0) -> dict[str, Any]:
    """Batches and phases from a batch id (and phase) tag, a golden envelope from the ``reference`` batches
    (default: the first third), each batch scored against it, and batch-to-batch drift in phase features."""
    from sigint_domains.batch import align, batch_features, batches_from_tag, feature_drift, golden_envelope, score_batches

    df = parse_data(data)
    ids_raw = _raw_column(data, batch_tag).reindex(df.index).ffill().fillna("")  # keep string batch ids
    b = batches_from_tag(ids_raw, phase=df[phase_tag] if phase_tag else None)
    cols = tags or [c for c in df.select_dtypes("number").columns if c not in (batch_tag, phase_tag)]
    ids = list(dict.fromkeys(b["batch"]))
    ref = reference or ids[: max(3, len(ids) // 3)]
    al = align(df[cols], b, n_points=n_points)
    env = golden_envelope(al, good=ref, k=k)
    sc = score_batches(al, env, k=k)
    drift = feature_drift(batch_features(df[cols], b), ref)
    return _jsonable({"batches": b, "reference": ref, "scores": sc.reset_index(), "drift": drift})


def entity_health(entities: list[dict[str, Any]], rollups: dict[str, list[str]] | None = None,
                  weights: dict[str, float] | None = None, horizon_days: float = 30.0) -> dict[str, Any]:
    """Health scores (0-100, with reasons) for entities, and optional roll-ups.

    Each entity is ``{"entity", "alerts", "indices", "forecasts", "data_quality", "availability", "as_of"}`` (all
    but ``entity`` optional; see :func:`sigint.health.health_score`). ``rollups`` maps a parent to its children,
    in order, so parents can roll up other parents (``{"PAD-1": ["GL-01", ...], "FIELD": ["PAD-1", "PAD-2"]}``)."""
    from ..health import health_score, health_table, rollup_health

    keys = ("alerts", "indices", "forecasts", "data_quality", "availability", "as_of")
    scores = {e["entity"]: health_score(e["entity"], horizon_days=horizon_days, **{k: e.get(k) for k in keys})
              for e in entities}
    for parent, kids in (rollups or {}).items():
        scores[parent] = rollup_health({k: scores[k] for k in kids if k in scores}, parent, weights=weights)
    return _jsonable({"table": health_table(scores.values()), "entities": {k: v.to_dict() for k, v in scores.items()}})
