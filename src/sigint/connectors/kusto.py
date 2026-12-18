"""Azure Data Explorer (ADX) / Microsoft Fabric Eventhouse connector (KQL).

Built for historian data landed by an ingestion layer such as Fusion Data
Hub, where time series sit in a long table (time, tag, value[, quality]) and
the PI AF hierarchy sits in metadata table(s) (element path, attribute,
tag, element template). Table and column names vary by installation, so
they are configuration (:class:`KustoSchema`) - nothing is hard-coded.

Features
--------
* raw or server-side binned reads (``summarize ... by bin()`` runs in the
  Eventhouse, so only the needed resolution crosses the wire)
* parameterised queries (``declare query_parameters``) - tag lists and times
  never get string-spliced into KQL
* AF hierarchy -> :class:`~sigint.templates.AssetMonitor` objects: map an AF
  element template (e.g. ``"Compressor"``) to one of our templates and its
  attributes to roles, and every matching element is monitored automatically
* write-back of scores / alerts / forecasts to an Eventhouse table (queued
  ingestion) so results sit beside the source data for KQL dashboards, Power
  BI and Fabric Activator rules

Install: ``pip install "sigint-ops[kusto]"`` (``azure-kusto-data``, ``azure-kusto-ingest``,
``azure-identity``). Auth: Azure CLI login, managed identity, or service principal.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from ..preprocessing import clean_pi_values


@dataclass
class KustoSchema:
    """Where things live. Override to match your Fusion / ADX deployment."""

    ts_table: str = "TimeSeries"
    ts_time: str = "Timestamp"
    ts_tag: str = "TagName"
    ts_value: str = "Value"
    ts_quality: str | None = None  # e.g. "Quality"; rows whose quality is not in good_quality are dropped
    good_quality: tuple = ("Good", "good", "GOOD", 0, 192)
    af_table: str = "AssetHierarchy"
    af_element: str = "ElementPath"
    af_attribute: str = "AttributeName"
    af_tag: str = "TagName"
    af_template: str = "TemplateName"
    extra: dict = field(default_factory=dict)


def _auth(cluster: str, auth: str, **kw):
    from azure.kusto.data import KustoConnectionStringBuilder as K

    if auth == "az_cli":
        return K.with_az_cli_authentication(cluster)
    if auth == "managed_identity":
        return K.with_aad_managed_service_identity_authentication(cluster, client_id=kw.get("client_id"))
    if auth == "service_principal":
        return K.with_aad_application_key_authentication(cluster, kw["client_id"], kw["client_secret"],
                                                        kw["tenant_id"])
    if auth == "device":
        return K.with_aad_device_authentication(cluster)
    raise ValueError(f"unknown auth {auth!r}")


class KustoSource:
    """Read time series + AF hierarchy from ADX / Fabric Eventhouse; write results back.

    Parameters
    ----------
    cluster:   query URI, e.g. ``https://<eventhouse>.kusto.fabric.microsoft.com`` or
               ``https://<cluster>.<region>.kusto.windows.net``
    database:  KQL database name
    schema:    :class:`KustoSchema`
    auth:      ``az_cli`` | ``managed_identity`` | ``service_principal`` | ``device``
    ingest_uri: ingestion URI for write-back (``https://ingest-...``); optional
    client:    an existing ``KustoClient`` (tests / custom auth)
    """

    def __init__(self, cluster: str, database: str, schema: KustoSchema | None = None, auth: str = "az_cli",
                 ingest_uri: str | None = None, client: Any = None, **auth_kw):
        self.cluster = cluster
        self.database = database
        self.schema = schema or KustoSchema()
        self.auth = auth
        self.auth_kw = auth_kw
        self.ingest_uri = ingest_uri
        if client is None:
            from azure.kusto.data import KustoClient

            client = KustoClient(_auth(cluster, auth, **auth_kw))
        self.client = client

    # ------------------------------------------------------------------ query plumbing
    def query(self, kql: str, params: dict[str, Any] | None = None) -> pd.DataFrame:
        """Run KQL with typed query parameters; returns a DataFrame."""
        if hasattr(self.client, "query_df"):  # a client that answers with frames (the simulator)
            decl = [f"{k}:{_kql_type(v)}" for k, v in (params or {}).items()]
            if decl:
                kql = f"declare query_parameters({', '.join(decl)});\n{kql}"
            return self.client.query_df(self.database, kql, dict(params or {}))
        from azure.kusto.data import ClientRequestProperties
        from azure.kusto.data.helpers import dataframe_from_result_table

        crp = ClientRequestProperties()
        decl = []
        for k, v in (params or {}).items():
            if isinstance(v, (list, tuple)):
                crp.set_parameter(k, "dynamic(" + pd.Series(list(v)).to_json(orient="values") + ")")
                decl.append(f"{k}:dynamic")
            elif isinstance(v, pd.Timestamp):
                crp.set_parameter(k, v.isoformat())
                decl.append(f"{k}:datetime")
            elif isinstance(v, pd.Timedelta):
                crp.set_parameter(k, f"time({v.total_seconds()}s)")
                decl.append(f"{k}:timespan")
            else:
                crp.set_parameter(k, str(v))
                decl.append(f"{k}:string")
        if decl:
            kql = f"declare query_parameters({', '.join(decl)});\n{kql}"
        res = self.client.execute(self.database, kql, crp)
        return dataframe_from_result_table(res.primary_results[0])

    # ------------------------------------------------------------------ time series
    def _filters(self) -> str:
        s = self.schema
        q = f"| where {s.ts_time} between (t0 .. t1) and {s.ts_tag} in (tags)"
        if s.ts_quality:
            good = ", ".join(_kql_str(g) for g in s.good_quality)  # compared as strings after tostring()
            q += f"\n| where tostring({s.ts_quality}) in ({good})"
        return q

    def raw(self, tags: Iterable[str], start: Any, end: Any) -> pd.DataFrame:
        """Raw (irregular) values -> wide frame, one column per tag."""
        s = self.schema
        kql = (f"{s.ts_table}\n{self._filters()}\n"
               f"| project t={s.ts_time}, tag={s.ts_tag}, v=todouble({s.ts_value})\n| order by t asc")
        df = self.query(kql, {"tags": list(tags), "t0": _ts(start), "t1": _ts(end)})
        return _wide(df)

    def binned(self, tags: Iterable[str], start: Any, end: Any, interval: str = "1m",
               agg: str = "avg") -> pd.DataFrame:
        """Server-side aggregation per ``interval`` (``avg``, ``min``, ``max``, ``percentile50`` ...).

        Note: ``avg`` is a sample average; for exception/compressed PI data prefer
        :meth:`raw` + :func:`sigint.resample` (time-weighted) when accuracy matters.
        """
        s = self.schema
        fn = "percentile(v, 50)" if agg in ("median", "percentile50") else f"{agg}(v)"
        kql = (f"{s.ts_table}\n{self._filters()}\n| extend v=todouble({s.ts_value})\n"
               f"| summarize v={fn} by tag={s.ts_tag}, t=bin({s.ts_time}, step)\n| order by t asc")
        df = self.query(kql, {"tags": list(tags), "t0": _ts(start), "t1": _ts(end), "step": pd.Timedelta(interval)})
        return _wide(df)

    def latest(self, tags: Iterable[str], lookback: str = "1d") -> pd.DataFrame:
        s = self.schema
        kql = (f"{s.ts_table}\n| where {s.ts_time} > ago(lb) and {s.ts_tag} in (tags)\n"
               f"| summarize arg_max({s.ts_time}, {s.ts_value}) by {s.ts_tag}")
        return self.query(kql, {"tags": list(tags), "lb": pd.Timedelta(lookback)})

    # ------------------------------------------------------------------ AF hierarchy
    def hierarchy(self, root: str | None = None, template: str | None = None) -> pd.DataFrame:
        """Element / attribute / tag / template rows (optionally under ``root`` or for one template)."""
        s = self.schema
        q = (f"{s.af_table}\n| project element={s.af_element}, attribute={s.af_attribute}, tag={s.af_tag}, "
             f"template={s.af_template}")
        params: dict[str, Any] = {}
        if root:
            q += "\n| where element startswith root"
            params["root"] = root
        if template:
            q += "\n| where template == tmpl"
            params["tmpl"] = template
        return self.query(q, params)

    def asset_monitors(self, mapping: dict[str, dict[str, Any]], root: str | None = None, store=None,
                       **monitor_kw) -> dict[str, Any]:
        """Build an :class:`~sigint.templates.AssetMonitor` for every AF element whose template is mapped.

        ``mapping = {"Compressor": {"template": "compressor", "roles": {"Suction Pressure": "suction_p", ...},
        "setpoints": {...}, "params": {...}}}``. Elements missing a required role are skipped (and reported).
        """
        from ..templates import AssetMonitor

        h = self.hierarchy(root)
        out, skipped = {}, {}
        for (element, tmpl), g in h.groupby(["element", "template"]):
            if tmpl not in mapping:
                continue
            m = mapping[tmpl]
            tag_map = {m["roles"][a]: t for a, t in zip(g["attribute"], g["tag"], strict=True) if a in m["roles"]}
            try:
                out[element] = AssetMonitor(element, m["template"], tag_map, setpoints=m.get("setpoints"),
                                            params=m.get("params"), store=store, **monitor_kw)
            except ValueError as e:
                skipped[element] = str(e)
        self.skipped_ = skipped
        return out

    # ------------------------------------------------------------------ write-back
    def write(self, df: pd.DataFrame, table: str) -> None:
        """Queue-ingest a DataFrame into ``table`` (create the table and its mapping first)."""
        from azure.kusto.ingest import IngestionProperties, QueuedIngestClient

        if not self.ingest_uri:
            raise ValueError("ingest_uri is required for write-back")
        ing = QueuedIngestClient(_auth(self.ingest_uri, self.auth, **self.auth_kw))
        ing.ingest_from_dataframe(df.reset_index(), ingestion_properties=IngestionProperties(
            database=self.database, table=table))


def _kql_str(v: Any) -> str:
    """A KQL string literal (single quotes, escaped)."""
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _ts(t: Any) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts


def _kql_type(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return "dynamic"
    if isinstance(v, pd.Timestamp):
        return "datetime"
    if isinstance(v, pd.Timedelta):
        return "timespan"
    return "string"


def _wide(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    df["t"] = pd.to_datetime(df["t"], utc=True)
    df["v"] = clean_pi_values(df["v"])
    w = df.pivot_table(index="t", columns="tag", values="v", aggfunc="last").sort_index()
    w.columns.name = None
    return w


RESULTS_TABLE_KQL = """// Suggested result tables for write-back
.create-merge table AnomalyScores (Timestamp: datetime, Source: string, Monitor: string, Score: real, Anomaly: bool)
.create-merge table AnomalyAlerts (Id: string, Source: string, Kind: string, Transition: string, Severity: string,
    Start: datetime, End: datetime, PeakScore: real, Threshold: real, Message: string, Details: dynamic)
.create-merge table AnomalyForecasts (AsOf: datetime, Source: string, Tag: string, Status: string, Level: real,
    SlopePerHour: real, Setpoint: string, Probability: real, Eta: datetime)
"""
