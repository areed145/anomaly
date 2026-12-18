"""A small PI Web API simulator: one AF asset server and one PI data server, for demos and tests.

It serves the part of the PI Web API that :class:`~sigint.connectors.pi_webapi.PIWebAPIClient` uses:

* **AF**: ``assetservers``, their ``assetdatabases``, the element tree (``elements``, ``searchFullHierarchy``) with
  element templates, and ``attributes`` whose data reference is a PI Point (``ConfigString`` =
  ``\\\\DATASERVER\\TAG``)
* **Data archive**: ``dataservers``, ``points`` by path or name filter, and ``streams`` / ``streamsets`` recorded
  values and current value, from any timestamp up to the clock

Values become visible as the clock passes their timestamp, so a frame planned ahead streams in real time. Missing
values are simply not archived, as with exception reporting. Everything is read-only; nothing a client does changes
the archive. Run it with ``uvicorn`` (``pip install sigint-ops[service]``)::

    from sigint.connectors.pi_sim import PISimulator
    sim = PISimulator(data, hierarchy, parents={"ESP-01": "North Field\\\\Pad A", ...})
    uvicorn.run(sim.app(), port=8440)          # then pi+http://127.0.0.1:8440/piwebapi

``hierarchy`` is the ``element, template, attribute, tag`` table onboarding takes; ``tag`` names columns of
``data``. ``parents`` places elements in the tree (default: at the top of the database).
"""

from __future__ import annotations

import base64
import re
from typing import Any

import pandas as pd


def _wid(kind: str, path: str) -> str:
    return kind + base64.urlsafe_b64encode(path.encode()).decode().rstrip("=")


def parse_time(s: str | None, now: pd.Timestamp) -> pd.Timestamp:
    """PI time: ``*``, ``*-1d``, ``*+2h``, ``t``, ``y``, or ISO 8601."""
    if s is None or s.strip() in ("", "*"):
        return now
    s = s.strip()
    m = re.fullmatch(r"([*ty])\s*(?:([+-])\s*(\d+(?:\.\d+)?)\s*(s|m|h|d|w))?", s, re.I)
    if m:
        base = {"*": now, "t": now.floor("D"), "y": now.floor("D") - pd.Timedelta("1D")}[m.group(1).lower()]
        if m.group(2):
            unit = {"s": "s", "m": "min", "h": "h", "d": "D", "w": "W"}[m.group(4).lower()]
            off = pd.Timedelta(float(m.group(3)), unit=unit)
            base = base + off if m.group(2) == "+" else base - off
        return base
    t = pd.Timestamp(s)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


class PISimulator:
    def __init__(self, data: pd.DataFrame, hierarchy: pd.DataFrame, af_server: str = "SIGINT-AF",
                 database: str = "Demo", data_server: str = "SIGINT-DA", parents: dict[str, str] | None = None,
                 clock: Any = None):
        d = data.sort_index()
        d.index = pd.DatetimeIndex(d.index)
        d.index = d.index.tz_localize("UTC") if d.index.tz is None else d.index.tz_convert("UTC")
        self.data = d
        self.clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))
        self.af_server, self.database, self.data_server = af_server, database, data_server
        self.db_path = f"\\\\{af_server}\\{database}"
        # points: one per tag in the hierarchy that the data has
        h = hierarchy[hierarchy["tag"].astype(str).isin(d.columns)]
        self.points = {str(t): f"\\\\{data_server}\\{t}" for t in h["tag"].astype(str).unique()}
        self.point_by_wid = {_wid("P", p): (tag, p) for tag, p in self.points.items()}
        # the element tree: parents first, then each element with its attributes
        parents = parents or {}
        self.elements: dict[str, dict] = {}  # element path -> record

        def add(path: str, name: str, template: str = "") -> dict:
            if path not in self.elements:
                self.elements[path] = {"Name": name, "Path": path, "TemplateName": template, "WebId": _wid("E", path),
                                       "attributes": []}
            return self.elements[path]

        for el, g in h.groupby("element", sort=False):
            parent = self.db_path
            for part in [x for x in str(parents.get(el, "")).split("\\") if x]:
                parent = f"{parent}\\{part}"
                add(parent, part)
            tmpl = str(g["template"].iloc[0]) if "template" in g and pd.notna(g["template"].iloc[0]) else ""
            rec = add(f"{parent}\\{el}", str(el), tmpl)
            for attr, tag in zip(g["attribute"].astype(str), g["tag"].astype(str), strict=True):
                ap = f"{rec['Path']}|{attr}"
                rec["attributes"].append({"Name": attr, "Path": ap, "WebId": _wid("A", ap),
                                          "DataReferencePlugIn": "PI Point", "ConfigString": self.points[tag],
                                          "tag": tag})
        self.attr_by_wid = {a["WebId"]: a for e in self.elements.values() for a in e["attributes"]}
        self.attr_by_path = {a["Path"].lower(): a for e in self.elements.values() for a in e["attributes"]}
        self.el_by_wid = {e["WebId"]: e for e in self.elements.values()}
        self.el_by_path = {p.lower(): e for p, e in self.elements.items()}

    # ------------------------------------------------------------------ objects
    def _el(self, e: dict) -> dict:
        kids = any(p.startswith(e["Path"] + "\\") for p in self.elements)
        return {k: e[k] for k in ("Name", "Path", "TemplateName", "WebId")} | {"HasChildren": kids}

    def _children(self, path: str, full: bool) -> list[dict]:
        depth = path.count("\\")
        return [self._el(e) for p, e in self.elements.items()
                if p.startswith(path + "\\") and (full or p.count("\\") == depth + 1)]

    def _tag_of(self, wid: str) -> str | None:
        if wid in self.point_by_wid:
            return self.point_by_wid[wid][0]
        a = self.attr_by_wid.get(wid)
        return a["tag"] if a else None

    def recorded(self, tag: str, start: Any, end: Any, max_count: int = 150_000) -> list[dict]:
        now = self.clock()
        t0, t1 = parse_time(start, now), min(parse_time(end, now), now)
        s = self.data[tag]
        s = s[(s.index >= t0) & (s.index <= t1)].dropna().iloc[:max_count]
        return [{"Timestamp": t.isoformat().replace("+00:00", "Z"), "Value": float(v), "Good": True,
                 "Questionable": False, "Substituted": False} for t, v in s.items()]

    def current(self, tag: str) -> dict:
        s = self.data[tag]
        s = s[s.index <= self.clock()].dropna()
        if not len(s):
            return {"Timestamp": self.clock().isoformat(), "Value": {"Name": "No Data", "IsSystem": True},
                    "Good": False}
        return {"Timestamp": s.index[-1].isoformat().replace("+00:00", "Z"), "Value": float(s.iloc[-1]), "Good": True}

    # ------------------------------------------------------------------ http
    def app(self, prefix: str = "/piwebapi"):
        from fastapi import FastAPI, HTTPException, Query

        api = FastAPI(title="PI Web API simulator", docs_url=None, redoc_url=None)
        srv_af, srv_da = _wid("S", self.af_server), _wid("D", self.data_server)
        db = {"Name": self.database, "Path": self.db_path, "WebId": _wid("B", self.db_path)}

        def items(xs: list) -> dict:
            return {"Links": {}, "Items": xs}

        def need(x, what):
            if x is None:
                raise HTTPException(404, f"{what} not found")
            return x

        @api.get(prefix)
        def root():
            return {"Links": {k: f"{prefix}/{k.lower()}" for k in ("AssetServers", "DataServers")},
                    "ProductTitle": "PI Web API (sigint simulator)", "ProductVersion": "sim"}

        @api.get(prefix + "/assetservers")
        def assetservers():
            return items([{"Name": self.af_server, "Path": f"\\\\{self.af_server}", "WebId": srv_af}])

        @api.get(prefix + "/assetservers/{wid}/assetdatabases")
        def assetdatabases(wid: str):
            need(wid == srv_af or None, "asset server")
            return items([db])

        @api.get(prefix + "/assetdatabases")
        def assetdatabase_by_path(path: str):
            return need(db if path.lower().rstrip("\\") == self.db_path.lower() else None, f"database {path}")

        @api.get(prefix + "/assetdatabases/{wid}/elements")
        def db_elements(wid: str, searchFullHierarchy: str = "false"):  # noqa: N803 (PI's parameter name)
            need(wid == db["WebId"] or None, "database")
            return items(self._children(self.db_path, searchFullHierarchy.lower() == "true"))

        @api.get(prefix + "/elements")
        def element_by_path(path: str):
            return self._el(need(self.el_by_path.get(path.lower().rstrip("\\")), f"element {path}"))

        @api.get(prefix + "/elements/{wid}/elements")
        def el_elements(wid: str, searchFullHierarchy: str = "false"):  # noqa: N803
            e = need(self.el_by_wid.get(wid), "element")
            return items(self._children(e["Path"], searchFullHierarchy.lower() == "true"))

        @api.get(prefix + "/elements/{wid}/attributes")
        def el_attributes(wid: str):
            e = need(self.el_by_wid.get(wid), "element")
            return items([{k: v for k, v in a.items() if k != "tag"} for a in e["attributes"]])

        @api.get(prefix + "/attributes")
        def attribute_by_path(path: str):
            a = need(self.attr_by_path.get(path.lower()), f"attribute {path}")
            return {k: v for k, v in a.items() if k != "tag"}

        @api.get(prefix + "/dataservers")
        def dataservers():
            return items([{"Name": self.data_server, "Path": f"\\\\{self.data_server}", "WebId": srv_da,
                           "IsConnected": True}])

        @api.get(prefix + "/dataservers/{wid}/points")
        def search(wid: str, nameFilter: str = "*", maxCount: int = 1000):  # noqa: N803
            need(wid == srv_da or None, "data server")
            rx = re.compile("^" + re.escape(nameFilter).replace(r"\*", ".*").replace(r"\?", ".") + "$", re.I)
            return items([{"Name": t, "Path": p, "WebId": _wid("P", p)} for t, p in self.points.items()
                          if rx.match(t)][:maxCount])

        @api.get(prefix + "/points")
        def point_by_path(path: str):
            hit = next((t for t, p in self.points.items() if p.lower() == path.lower()), None)
            p = self.points[need(hit, f"point {path}")]
            return {"Name": hit, "Path": p, "WebId": _wid("P", p), "PointType": "Float64"}

        @api.get(prefix + "/streams/{wid}/recorded")
        def stream_recorded(wid: str, startTime: str = "*-1d", endTime: str = "*",  # noqa: N803
                            maxCount: int = 1000):  # noqa: N803
            return items(self.recorded(need(self._tag_of(wid), "stream"), startTime, endTime, maxCount))

        @api.get(prefix + "/streams/{wid}/value")
        def stream_value(wid: str):
            return self.current(need(self._tag_of(wid), "stream"))

        @api.get(prefix + "/streamsets/recorded")
        def streamset_recorded(startTime: str = "*-1d", endTime: str = "*", maxCount: int = 1000,  # noqa: N803
                               webId: list[str] = Query(default=[])):  # noqa: N803, B008
            out = []
            for w in webId:
                tag = need(self._tag_of(w), f"stream {w}")
                out.append({"WebId": w, "Name": tag, "Items": self.recorded(tag, startTime, endTime, maxCount)})
            return items(out)

        @api.get(prefix + "/streamsets/value")
        def streamset_value(webId: list[str] = Query(default=[])):  # noqa: N803, B008
            return items([{"WebId": w, "Name": self._tag_of(w), "Value": self.current(need(self._tag_of(w), "stream"))}
                          for w in webId])

        return api
