"""AVEVA / OSIsoft PI Web API connector.

Pulls PI points or AF attributes into pandas, handling:

* tag lookup by path (``\\\\SERVER\\TAG``) or AF attribute path, cached WebIds
* the AF hierarchy (asset server -> database -> element tree -> attributes) as an element / template /
  attribute / tag table for onboarding, with PI Point data references resolved to their data-server tags
* recorded (raw, irregular), interpolated and summary (time-weighted average) data
* paging through large ranges (PI caps ``maxCount``) by walking time chunks
* multi-tag requests via ``streamsets`` in batches
* digital/system states ("I/O Timeout", "Shutdown", ...) and ``Good=false``
  values -> NaN (kept in a parallel quality column when requested)
* Basic, Kerberos or NTLM authentication
* retries with backoff on connection errors, 429 and 5xx responses
* :meth:`PIWebAPIClient.poll` keeps a high-water mark *per tag* and re-reads a
  ``late_window``, so values a PI interface buffers during a comms outage and
  flushes later (with their original, older timestamps) are still delivered

This module only needs ``requests`` (``pip install sigint-ops[pi]``). Nothing here
writes to PI
unless you call ``write_value`` / ``write_series`` (opt-in score write-back).

Example::

    from sigint.connectors import PIWebAPIClient
    pi = PIWebAPIClient("https://pi.example.com/piwebapi", auth="kerberos")
    df = pi.recorded_frame([r"\\\\PISRV\\COMP101.SUCT_P", r"\\\\PISRV\\COMP101.DISCH_P"],
                           start="*-7d", end="*")
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

import numpy as np
import pandas as pd


class PIWebAPIError(RuntimeError):
    pass


class PIWebAPIClient:
    def __init__(self, base_url: str, auth: Any = None, username: str | None = None, password: str | None = None,
                 verify: bool | str = True, timeout: float = 60.0, session: Any = None, max_count: int = 150_000,
                 retries: int = 3, backoff: float = 1.0):
        import requests

        self.base = base_url.rstrip("/")
        self.s = session or requests.Session()
        self.s.verify = verify
        self.s.headers.update({"Accept": "application/json", "X-Requested-With": "sigint"})
        self.timeout = timeout
        self.max_count = max_count
        self.retries = retries
        self.backoff = backoff
        if auth == "kerberos":
            from requests_kerberos import OPTIONAL, HTTPKerberosAuth  # type: ignore

            self.s.auth = HTTPKerberosAuth(mutual_authentication=OPTIONAL)
        elif auth == "ntlm":
            from requests_ntlm import HttpNtlmAuth  # type: ignore

            self.s.auth = HttpNtlmAuth(username, password)
        elif auth == "basic" or (auth is None and username):
            self.s.auth = (username, password)
        elif auth is not None and not isinstance(auth, str):
            self.s.auth = auth
        self._webids: dict[str, str] = {}

    # ------------------------------------------------------------------ http
    def _request(self, method: str, url: str, **kw) -> Any:
        """One HTTP call, retried on connection errors, 429 and 5xx (not on other 4xx)."""
        import time

        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                r = getattr(self.s, method)(url, timeout=self.timeout, **kw)
            except Exception as e:  # requests.ConnectionError, Timeout, ...
                if not _transient(e):
                    raise
                last = e
            else:
                if r.status_code < 400:
                    return r
                if r.status_code != 429 and r.status_code < 500:
                    raise PIWebAPIError(f"{r.status_code} {url}: {r.text[:300]}")
                last = PIWebAPIError(f"{r.status_code} {url}: {r.text[:300]}")
            if attempt < self.retries:
                time.sleep(self.backoff * 2 ** attempt)
        raise last if isinstance(last, PIWebAPIError) else PIWebAPIError(f"{url}: {last!r}")

    def _get(self, path: str, params: Any = None) -> dict:
        url = path if path.startswith("http") else f"{self.base}/{path.lstrip('/')}"
        return self._request("get", url, params=params).json()

    # ------------------------------------------------------------------ lookup
    def webid(self, path: str) -> str:
        """WebId for a PI point (``\\\\SERVER\\TAG``) or AF attribute (``\\\\AF\\DB\\Element|Attr``)."""
        if path in self._webids:
            return self._webids[path]
        endpoint = "attributes" if "|" in path else "points"
        wid = self._get(endpoint, {"path": path, "selectedFields": "WebId"})["WebId"]
        self._webids[path] = wid
        return wid

    def search_points(self, data_server_webid: str, name_filter: str, max_count: int = 1000) -> list[dict]:
        res = self._get(f"dataservers/{data_server_webid}/points",
                        {"nameFilter": name_filter, "maxCount": max_count})
        return res.get("Items", [])

    def dataservers(self) -> list[dict]:
        return self._get("dataservers").get("Items", [])

    # ------------------------------------------------------------------ AF
    def asset_servers(self) -> list[dict]:
        return self._get("assetservers").get("Items", [])

    def asset_databases(self) -> list[dict]:
        """Every AF database on every asset server."""
        return [d for srv in self.asset_servers()
                for d in self._get(f"assetservers/{srv['WebId']}/assetdatabases").get("Items", [])]

    def af_hierarchy(self, root: str | None = None, max_count: int = 100_000) -> pd.DataFrame:
        """The AF element tree as ``element, template, attribute, tag, path`` rows, one per attribute with data.

        ``root`` is an AF database (``\\\\AFSERVER\\Database``) or an element under one
        (``\\\\AFSERVER\\Database\\Field\\Pad A``); without it, the only database there is. ``tag`` is the
        PI point path (``\\\\DATASERVER\\TAG``) when the attribute's data reference is a resolved PI Point, else
        the attribute's own path (``...\\Element|Attribute``), which reads through AF. ``element`` is the
        element's name, or its path below the root where names repeat. Attributes without data are left out.
        """
        if root:
            parts = [x for x in str(root).strip().strip("\\").split("\\") if x]
            if len(parts) < 2:
                raise PIWebAPIError(f"AF root {root!r}: give \\\\server\\database[\\element...]")
            db = self._get("assetdatabases", {"path": "\\\\" + "\\".join(parts[:2])})
            under = parts[2:]
        else:
            dbs = self.asset_databases()
            if len(dbs) != 1:
                names = ", ".join(d.get("Path", d.get("Name", "?")) for d in dbs) or "none"
                raise PIWebAPIError(f"{len(dbs)} AF databases ({names}): give one as \\\\server\\database")
            db, under = dbs[0], []
        if under:
            top = self._get("elements", {"path": db["Path"] + "\\" + "\\".join(under)})
            elements = [top] + self._get(f"elements/{top['WebId']}/elements", {
                "searchFullHierarchy": "true", "maxCount": max_count}).get("Items", [])
            base = top["Path"].rsplit("\\", 1)[0]
        else:
            elements = self._get(f"assetdatabases/{db['WebId']}/elements", {
                "searchFullHierarchy": "true", "maxCount": max_count}).get("Items", [])
            base = db["Path"]
        rows = []
        for e in elements:
            attrs = self._get(f"elements/{e['WebId']}/attributes", {"maxCount": max_count}).get("Items", [])
            for a in attrs:
                ref = a.get("DataReferencePlugIn") or ""
                cfg = (a.get("ConfigString") or "").split("?")[0].split(";")[0]
                if ref == "PI Point" and cfg.startswith("\\\\") and "%" not in cfg:
                    tag = cfg
                elif ref:  # another data reference, or a PI Point with substitutions: read through AF
                    tag = a.get("Path") or f"{e['Path']}|{a['Name']}"
                else:
                    continue  # a static attribute: no time series
                rows.append({"element": e["Name"], "template": e.get("TemplateName") or "", "attribute": a["Name"],
                             "tag": tag, "path": e["Path"]})
        out = pd.DataFrame(rows, columns=["element", "template", "attribute", "tag", "path"])
        if len(out) and out.groupby("element")["path"].nunique().gt(1).any():  # names repeat: use the path
            out["element"] = out["path"].str.removeprefix(base).str.strip("\\")
        return out

    def _post(self, path: str, body: Any, params: Any = None) -> None:
        url = f"{self.base}/{path.lstrip('/')}"
        self._request("post", url, json=body, params=params)

    # ------------------------------------------------------------------ write-back (opt-in)
    def write_value(self, path: str, value: float, timestamp: Any = None) -> None:
        """Write one value to a PI point / AF attribute (requires write permission)."""
        body = {"Value": value}
        if timestamp is not None:
            body["Timestamp"] = pd.Timestamp(timestamp).isoformat()
        self._post(f"streams/{self.webid(path)}/value", body)

    def write_series(self, path: str, s: pd.Series, buffer: bool = True) -> None:
        """Write a series of values (e.g. anomaly scores) to a PI point."""
        items = [{"Timestamp": pd.Timestamp(t).isoformat(), "Value": None if pd.isna(v) else float(v)}
                 for t, v in s.items()]
        for i in range(0, len(items), 10_000):
            self._post(f"streams/{self.webid(path)}/recorded", items[i : i + 10_000],
                       {"bufferOption": "Buffer" if buffer else "DoNotBuffer"})

    # ------------------------------------------------------------------ parsing
    @staticmethod
    def items_to_series(items: Iterable[dict], name: str | None = None, keep_quality: bool = False):
        ts, vals, good = [], [], []
        for it in items:
            v = it.get("Value")
            ok = bool(it.get("Good", True))
            if isinstance(v, dict):  # digital / system state
                num = np.nan if v.get("IsSystem", True) else v.get("Value", np.nan)
                ok = ok and not v.get("IsSystem", True)
            else:
                try:
                    num = float(v)
                except (TypeError, ValueError):
                    num, ok = np.nan, False
            ts.append(it.get("Timestamp"))
            vals.append(num if ok else np.nan)
            good.append(ok)
        idx = pd.to_datetime(ts, utc=True, format="ISO8601")
        s = pd.Series(vals, index=idx, name=name, dtype=float)
        s = s[~s.index.duplicated(keep="last")]
        if keep_quality:
            return s, pd.Series(good, index=idx, name=f"{name}_good")[~idx.duplicated(keep="last")]
        return s

    # ------------------------------------------------------------------ data
    def recorded(self, path: str, start: Any = "*-1d", end: Any = "*", boundary: str = "Inside") -> pd.Series:
        """Raw archived values (irregular). Pages automatically past ``max_count``."""
        wid = self.webid(path)
        chunks = []
        cur = start
        while True:
            res = self._get(f"streams/{wid}/recorded", {
                "startTime": _fmt(cur), "endTime": _fmt(end), "maxCount": self.max_count,
                "boundaryType": boundary, "selectedFields": "Items.Timestamp;Items.Value;Items.Good"})
            items = res.get("Items", [])
            if not items:
                break
            s = self.items_to_series(items, name=path)
            chunks.append(s)
            if len(items) < self.max_count:
                break
            cur = s.index[-1] + pd.Timedelta(microseconds=1)
        if not chunks:
            return pd.Series(dtype=float, name=path)
        out = pd.concat(chunks)
        return out[~out.index.duplicated(keep="last")]

    def interpolated(self, path: str, start: Any = "*-1d", end: Any = "*", interval: str = "1m") -> pd.Series:
        wid = self.webid(path)
        res = self._get(f"streams/{wid}/interpolated", {"startTime": _fmt(start), "endTime": _fmt(end),
                                                         "interval": interval})
        return self.items_to_series(res.get("Items", []), name=path)

    def summary(self, path: str, start: Any = "*-30d", end: Any = "*", interval: str = "1d",
                summary_type: str = "Average", calculation_basis: str = "TimeWeighted") -> pd.Series:
        """Server-side summaries (PI's own time-weighted averages, min, max, count, ...)."""
        wid = self.webid(path)
        res = self._get(f"streams/{wid}/summary", {
            "startTime": _fmt(start), "endTime": _fmt(end), "summaryDuration": interval,
            "summaryType": summary_type, "calculationBasis": calculation_basis})
        items = [it["Value"] for it in res.get("Items", [])]
        return self.items_to_series(items, name=path)

    def current(self, paths: list[str]) -> dict[str, tuple[pd.Timestamp, float]]:
        """Latest value of several tags in one call (streamsets/value)."""
        wids = [self.webid(p) for p in paths]
        res = self._get("streamsets/value", [("webId", w) for w in wids])
        out = {}
        for p, item in _match_items(paths, wids, res.get("Items", [])):
            s = self.items_to_series([item["Value"]], name=p)
            out[p] = (s.index[0], float(s.iloc[0])) if len(s) else (pd.NaT, np.nan)
        return out

    def recorded_frame(self, paths: list[str], start: Any = "*-1d", end: Any = "*", batch: int = 50) -> pd.DataFrame:
        """Raw data for many tags -> one irregular wide frame (outer-joined timestamps).

        Tags the server failed on are left out and listed in ``frame.attrs["errors"]`` (tag -> messages); if
        every tag failed, :class:`PIWebAPIError` is raised so the runner reports a read failure, not "no data"."""
        series = []
        errors: dict[str, list[str]] = {}
        for i in range(0, len(paths), batch):
            group = paths[i : i + batch]
            wids = [self.webid(p) for p in group]
            res = self._get("streamsets/recorded", [("webId", w) for w in wids] + [
                ("startTime", _fmt(start)), ("endTime", _fmt(end)), ("maxCount", self.max_count)])
            for p, item in _match_items(group, wids, res.get("Items", [])):
                if _item_errors(item):
                    errors[p] = _item_errors(item)
                    continue
                items = item.get("Items", [])
                if len(items) >= self.max_count:  # truncated: fall back to paged single-tag read
                    series.append(self.recorded(p, start, end))
                else:
                    series.append(self.items_to_series(items, name=p))
        if errors and not series:
            raise PIWebAPIError("every tag failed: " + "; ".join(f"{k}: {v[0]}" for k, v in list(errors.items())[:5]))
        out = pd.concat(series, axis=1).sort_index() if series else pd.DataFrame()
        if errors:
            out.attrs["errors"] = errors
        return out

    def interpolated_frame(self, paths: list[str], start: Any = "*-1d", end: Any = "*",
                           interval: str = "1m") -> pd.DataFrame:
        wids = [self.webid(p) for p in paths]
        res = self._get("streamsets/interpolated", [("webId", w) for w in wids] + [
            ("startTime", _fmt(start)), ("endTime", _fmt(end)), ("interval", interval)])
        cols = [self.items_to_series(item.get("Items", []), name=p)
                for p, item in _match_items(paths, wids, res.get("Items", []))]
        return pd.concat(cols, axis=1) if cols else pd.DataFrame()

    def poll(self, paths: list[str], every: float = 60.0, start: Any = None, late_window: Any = "1h",
             max_polls: int | None = None, clock: Any = None, sleep: Any = None) -> Iterator[pd.DataFrame]:
        """Yield new raw values for ``paths`` every ``every`` seconds (a simple streaming source).

        Each poll re-reads from ``late_window`` before the *oldest* per-tag
        high-water mark, so values that arrive late with their original
        timestamps (PI interface buffering after a comms outage, slow
        exception-reported tags next to fast ones) are not skipped. Values
        already yielded are not yielded again. The frame's ``attrs["late"]``
        counts values older than their tag's previous high-water mark; pair with
        :class:`sigint.Monitor` (its ``settle`` option waits for late data
        before scoring). Values later than ``late_window`` are lost: size it to
        your longest expected outage.
        """
        import time

        clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))
        sleep = sleep or time.sleep
        late = pd.Timedelta(late_window)
        first = pd.Timestamp(start) if start is not None else clock() - pd.Timedelta(seconds=every)
        if first.tzinfo is None:
            first = first.tz_localize("UTC")
        hw: dict[str, pd.Timestamp] = {p: first for p in paths}  # per-tag newest timestamp seen
        seen: dict[str, set] = {p: set() for p in paths}  # timestamps already yielded inside the late window
        n = 0
        while max_polls is None or n < max_polls:
            n += 1
            now = clock()
            read_from = min(hw.values()) - late
            df = self.recorded_frame(paths, start=read_from, end=now)
            parts, n_late = [], 0
            for p in paths:
                if p not in df:
                    continue
                col = df[p].dropna() if df[p].notna().any() else df[p].iloc[:0]
                col = col[col.index >= first]  # nothing from before ``start``
                col = col[[t not in seen[p] for t in col.index]] if len(col) else col
                if not len(col):
                    continue
                n_late += int((col.index <= hw[p]).sum())
                seen[p].update(col.index)
                hw[p] = max(hw[p], col.index.max())
                cutoff = hw[p] - late
                seen[p] = {t for t in seen[p] if t >= cutoff}
                parts.append(col.rename(p))
            if parts:
                out = pd.concat(parts, axis=1, sort=True)
                out.attrs["late"] = n_late
                yield out
            if max_polls is None or n < max_polls:
                sleep(every)


def _transient(e: Exception) -> bool:
    name = type(e).__name__
    return name in ("ConnectionError", "Timeout", "ReadTimeout", "ConnectTimeout", "ChunkedEncodingError") or \
        isinstance(e, (ConnectionError, TimeoutError))


def _match_items(paths: list[str], wids: list[str], items: list[dict]) -> list[tuple[str, dict]]:
    """Pair streamset items with the requested paths by WebId (falling back to order)."""
    by_wid = {it.get("WebId"): it for it in items if it.get("WebId")}
    if by_wid and all(w in by_wid for w in wids):
        return [(p, by_wid[w]) for p, w in zip(paths, wids, strict=True)]
    return list(zip(paths, items, strict=False))


def _fmt(t: Any) -> str:
    if isinstance(t, str):
        return t  # PI time syntax like "*-7d", "t", "y+6h" passes through
    ts = pd.Timestamp(t)
    # PI reads a time with no offset as the *server's* local time: a naive timestamp would shift by the server's
    # UTC offset, and by an extra hour around daylight-saving changes. Sigint's naive times are UTC.
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    return ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _item_errors(item: dict) -> list[str]:
    """A streamset item that failed (HTTP 207 Multi-Status: bad WebId, point deleted, no access) carries
    ``Exception`` or ``Errors`` instead of data; without this it would read as a tag with no new values."""
    errs = item.get("Errors") or []
    exc = item.get("Exception")
    if isinstance(exc, dict):
        errs = [*errs, *(exc.get("Errors") or [str(exc)])]
    elif exc:
        errs = [*errs, str(exc)]
    return [str(e) for e in errs]
