"""A small ADX / Fabric Eventhouse simulator: the time-series and AF tables, answering the KQL that
:class:`~sigint.connectors.kusto.KustoSource` sends. For demos and tests.

It is not a KQL engine. It recognises the four query shapes ``KustoSource`` builds (raw values, binned aggregates,
latest values and the AF hierarchy), applies their parameters (tags, time range, bin size, AF root and template)
with pandas, and returns the frame the real cluster would. Values become visible as its clock passes them, so a
frame planned ahead streams in real time.

In process, hand it to ``KustoSource`` as the client::

    from sigint.connectors.kusto import KustoSource
    from sigint.connectors.kusto_sim import KustoSimulator
    src = KustoSource("https://sim", "Demo", client=KustoSimulator(data, hierarchy))

Over HTTP, :meth:`KustoSimulator.app` serves it (``POST /kusto/query``) and the source URL
``adxsim://127.0.0.1:8440/Demo`` connects to it (see :func:`sigint.runner.source_from_url`).
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from .kusto import KustoSchema


class KustoSimulator:
    """``data``: wide frame (time × tag); ``hierarchy``: ``element, template, attribute, tag`` (element paths are
    the ``ElementPath`` column); ``schema`` names the tables and columns, as for ``KustoSource``."""

    def __init__(self, data: pd.DataFrame, hierarchy: pd.DataFrame | None = None,
                 schema: KustoSchema | None = None, database: str = "Demo", clock: Any = None):
        d = data.sort_index()
        d.index = pd.DatetimeIndex(d.index)
        d.index = d.index.tz_localize("UTC") if d.index.tz is None else d.index.tz_convert("UTC")
        self.data = d.select_dtypes("number")
        self.hierarchy = hierarchy if hierarchy is not None else pd.DataFrame(
            columns=["element", "template", "attribute", "tag"])
        self.schema = schema or KustoSchema()
        self.database = database
        self.clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))
        self.queries = 0

    # ------------------------------------------------------------------ the KustoClient side
    def query_df(self, database: str, kql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
        """Answer one of ``KustoSource``'s queries with its parameters, as a DataFrame."""
        self.queries += 1
        if database != self.database:
            raise ValueError(f"database {database!r} not found (this simulator has {self.database!r})")
        p = dict(params or {})
        s = self.schema
        body = kql.split(";\n", 1)[-1] if kql.startswith("declare query_parameters") else kql
        if body.lstrip().startswith(s.af_table):
            return self._hierarchy(p)
        if "arg_max(" in body:
            return self._latest(p)
        m = re.search(r"summarize v=(\w+)\(v(?:,\s*(\d+))?\)", body)
        if m:
            return self._binned(p, m.group(1), m.group(2))
        if "| project t=" in body:
            return self._raw(p)
        raise ValueError(f"the simulator does not understand this query:\n{kql[:300]}")

    def _window(self, p: dict) -> pd.DataFrame:
        now = self.clock()
        t0, t1 = _utc(p.get("t0")), min(_utc(p.get("t1")) or now, now)
        tags = [t for t in p.get("tags", []) if t in self.data.columns]
        d = self.data[tags]
        if t0 is not None:
            d = d.loc[d.index >= t0]
        return d.loc[d.index <= t1]

    def _raw(self, p: dict) -> pd.DataFrame:
        d = self._window(p)
        long = d.rename_axis("t").reset_index().melt(id_vars="t", var_name="tag", value_name="v").dropna()
        return long.sort_values("t", kind="stable").reset_index(drop=True)

    def _binned(self, p: dict, fn: str, pct: str | None) -> pd.DataFrame:
        d = self._window(p)
        step = pd.Timedelta(p.get("step", "1min"))
        g = d.groupby(d.index.floor(step))
        kql_to_pandas = {"avg": "mean", "min": "min", "max": "max", "sum": "sum", "count": "count",
                         "stdev": "std", "variance": "var"}
        if fn == "percentile":
            agg = g.quantile(int(pct) / 100)
        elif fn in kql_to_pandas:
            agg = getattr(g, kql_to_pandas[fn])()
        else:
            raise ValueError(f"the simulator has no aggregate {fn!r}")
        long = agg.rename_axis("t").reset_index().melt(id_vars="t", var_name="tag", value_name="v").dropna()
        return long.sort_values("t", kind="stable").reset_index(drop=True)

    def _latest(self, p: dict) -> pd.DataFrame:
        now = self.clock()
        lb = pd.Timedelta(p.get("lb", "1D"))
        s = self.schema
        rows = []
        for tag in [t for t in p.get("tags", []) if t in self.data.columns]:
            col = self.data[tag]
            col = col[(col.index > now - lb) & (col.index <= now)].dropna()
            if len(col):
                rows.append({s.ts_tag: tag, s.ts_time: col.index[-1], s.ts_value: float(col.iloc[-1])})
        return pd.DataFrame(rows, columns=[s.ts_tag, s.ts_time, s.ts_value])

    def _hierarchy(self, p: dict) -> pd.DataFrame:
        h = self.hierarchy
        out = pd.DataFrame({"element": h["element"].astype(str), "attribute": h["attribute"].astype(str),
                            "tag": h["tag"].astype(str),
                            "template": (h["template"] if "template" in h else pd.Series("", index=h.index))
                            .fillna("").astype(str)})
        if p.get("root"):
            out = out[out["element"].str.startswith(str(p["root"]))]
        if p.get("tmpl"):
            out = out[out["template"] == str(p["tmpl"])]
        return out.reset_index(drop=True)

    # ------------------------------------------------------------------ http
    def app(self, prefix: str = "/kusto"):
        from fastapi import FastAPI, HTTPException

        api = FastAPI(title="ADX simulator", docs_url=None, redoc_url=None)

        @api.post(prefix + "/query")
        def query(body: dict):
            params = {k: _decode(v) for k, v in (body.get("params") or {}).items()}
            try:
                df = self.query_df(body.get("database", ""), body.get("kql", ""), params)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            out = df.copy()
            types = []
            for c in out.columns:
                is_t = pd.api.types.is_datetime64_any_dtype(out[c])
                types.append("datetime" if is_t else "dynamic")
                if is_t:
                    out[c] = out[c].map(lambda t: t.isoformat())
            return {"columns": list(out.columns), "types": types,
                    "rows": out.astype(object).where(out.notna(), None).values.tolist()}

        return api


class KustoSimClient:
    """Talks to :meth:`KustoSimulator.app` over HTTP; ``KustoSource(client=KustoSimClient(url))``."""

    def __init__(self, base_url: str, timeout: float = 120.0, session: Any = None):
        self.base, self.timeout = base_url.rstrip("/"), timeout
        if session is None:
            import requests

            session = requests.Session()
        self.s = session

    def query_df(self, database: str, kql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
        r = self.s.post(f"{self.base}/query", json={"database": database, "kql": kql,
                                                    "params": {k: _encode(v) for k, v in (params or {}).items()}},
                        **({"timeout": self.timeout} if not hasattr(self.s, "app") else {}))
        if r.status_code >= 400:
            raise RuntimeError(f"ADX simulator: {r.status_code} {r.text[:300]}")
        js = r.json()
        df = pd.DataFrame(js["rows"], columns=js["columns"])
        for c, kind in zip(js["columns"], js.get("types", []), strict=False):
            if kind == "datetime":
                df[c] = pd.to_datetime(df[c], utc=True, format="ISO8601")
        return df


def _utc(v: Any) -> pd.Timestamp | None:
    if v is None:
        return None
    t = pd.Timestamp(v)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _encode(v: Any) -> Any:
    if isinstance(v, pd.Timestamp):
        return {"$t": v.isoformat()}
    if isinstance(v, pd.Timedelta):
        return {"$d": v.total_seconds()}
    if isinstance(v, (list, tuple)):
        return [_encode(x) for x in v]
    if hasattr(v, "item"):
        return v.item()
    return v


def _decode(v: Any) -> Any:
    if isinstance(v, dict) and "$t" in v:
        return pd.Timestamp(v["$t"])
    if isinstance(v, dict) and "$d" in v:
        return pd.Timedelta(seconds=v["$d"])
    if isinstance(v, list):
        return [_decode(x) for x in v]
    return v
