"""AVEVA / OSIsoft PI Web API connector.

Pulls PI points or AF attributes into pandas, handling:

* tag lookup by path (``\\\\SERVER\\TAG``) or AF attribute path, cached WebIds
* recorded (raw, irregular), interpolated and summary (time-weighted average) data
* paging through large ranges (PI caps ``maxCount``) by walking time chunks
* multi-tag requests via ``streamsets`` in batches
* digital/system states ("I/O Timeout", "Shutdown", ...) and ``Good=false``
  values -> NaN (kept in a parallel quality column when requested)
* Basic, Kerberos or NTLM authentication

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
                 verify: bool | str = True, timeout: float = 60.0, session: Any = None, max_count: int = 150_000):
        import requests

        self.base = base_url.rstrip("/")
        self.s = session or requests.Session()
        self.s.verify = verify
        self.s.headers.update({"Accept": "application/json", "X-Requested-With": "sigint"})
        self.timeout = timeout
        self.max_count = max_count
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
    def _get(self, path: str, params: Any = None) -> dict:
        url = path if path.startswith("http") else f"{self.base}/{path.lstrip('/')}"
        r = self.s.get(url, params=params, timeout=self.timeout)
        if r.status_code >= 400:
            raise PIWebAPIError(f"{r.status_code} {url}: {r.text[:300]}")
        return r.json()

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

    def _post(self, path: str, body: Any, params: Any = None) -> None:
        url = f"{self.base}/{path.lstrip('/')}"
        r = self.s.post(url, json=body, params=params, timeout=self.timeout)
        if r.status_code >= 400:
            raise PIWebAPIError(f"{r.status_code} {url}: {r.text[:300]}")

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
        for p, item in zip(paths, res.get("Items", []), strict=False):
            s = self.items_to_series([item["Value"]], name=p)
            out[p] = (s.index[0], float(s.iloc[0])) if len(s) else (pd.NaT, np.nan)
        return out

    def recorded_frame(self, paths: list[str], start: Any = "*-1d", end: Any = "*", batch: int = 50) -> pd.DataFrame:
        """Raw data for many tags -> one irregular wide frame (outer-joined timestamps)."""
        series = []
        for i in range(0, len(paths), batch):
            group = paths[i : i + batch]
            wids = [self.webid(p) for p in group]
            res = self._get("streamsets/recorded", [("webId", w) for w in wids] + [
                ("startTime", _fmt(start)), ("endTime", _fmt(end)), ("maxCount", self.max_count)])
            for p, item in zip(group, res.get("Items", []), strict=False):
                items = item.get("Items", [])
                if len(items) >= self.max_count:  # truncated: fall back to paged single-tag read
                    series.append(self.recorded(p, start, end))
                else:
                    series.append(self.items_to_series(items, name=p))
        return pd.concat(series, axis=1).sort_index() if series else pd.DataFrame()

    def interpolated_frame(self, paths: list[str], start: Any = "*-1d", end: Any = "*",
                           interval: str = "1m") -> pd.DataFrame:
        wids = [self.webid(p) for p in paths]
        res = self._get("streamsets/interpolated", [("webId", w) for w in wids] + [
            ("startTime", _fmt(start)), ("endTime", _fmt(end)), ("interval", interval)])
        cols = [self.items_to_series(item.get("Items", []), name=p)
                for p, item in zip(paths, res.get("Items", []), strict=False)]
        return pd.concat(cols, axis=1) if cols else pd.DataFrame()

    def poll(self, paths: list[str], every: float = 60.0, start: Any = None) -> Iterator[pd.DataFrame]:
        """Yield new raw values for ``paths`` every ``every`` seconds (simple streaming source).

        Pair with :class:`sigint.Monitor` which de-duplicates overlap, so it is
        safe that each poll re-reads a little history.
        """
        import time

        last = pd.Timestamp(start) if start is not None else pd.Timestamp.now(tz="UTC") - pd.Timedelta(seconds=every)
        while True:
            now = pd.Timestamp.now(tz="UTC")
            df = self.recorded_frame(paths, start=last - pd.Timedelta(seconds=every), end=now)
            if len(df):
                yield df
                last = df.index.max()
            time.sleep(every)


def _fmt(t: Any) -> str:
    if isinstance(t, str):
        return t  # PI time syntax like "*-7d", "t", "y+6h" passes through
    return pd.Timestamp(t).isoformat()
