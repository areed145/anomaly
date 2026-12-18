"""Record PI Web API traffic once against a real server, then replay it in tests.

The PI connector is tested against fakes and the built-in simulator, which only behave the way we think PI
behaves. A *cassette* is the real thing: every GET the client made (method, URL path and query) and the JSON
the server answered, one per line. Record one against a live server with::

    python -m sigint.connectors.pi_replay record --url https://pi.example.com/piwebapi --auth kerberos \\
        --tag '\\\\PISRV\\COMP101.SUCT_P' --tag '\\\\PISRV\\COMP101.DISCH_P' --since 2d --out site.jsonl

and replay it with ``PIWebAPIClient(base_url, session=ReplaySession("site.jsonl"))``. Only response bodies
and request paths are kept: no headers, so no credentials or cookies. Host names are replaced with
``pi.recorded`` unless ``--keep-host`` is given. Check a cassette before committing it: tag names and
values are your plant's data.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

_HOST = "https://pi.recorded/piwebapi"


def _key(method: str, url: str, params: Any = None) -> str:
    parts = urlsplit(url)
    path = parts.path.split("/piwebapi", 1)[-1] if "/piwebapi" in parts.path else parts.path
    q = parts.query
    if params:
        items = list(params.items()) if isinstance(params, dict) else list(params)
        q = "&".join(x for x in (q, urlencode(sorted((str(k), str(v)) for k, v in items))) if x)
    return f"{method.upper()} {path}?{q}"


class _Response:
    def __init__(self, status: int, body: Any):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)[:2000]

    def json(self) -> Any:
        return self._body


class RecordingSession:
    """Wraps a ``requests.Session``: passes every call through and appends it to ``path``."""

    def __init__(self, session: Any, path: str | Path, keep_host: bool = False):
        self.s, self.path, self.keep_host = session, Path(path), keep_host

    def __getattr__(self, name: str) -> Any:  # verify, headers, auth ... go to the real session
        return getattr(self.s, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("s", "path", "keep_host"):
            object.__setattr__(self, name, value)
        else:
            setattr(self.s, name, value)

    def get(self, url: str, params: Any = None, **kw) -> Any:
        r = self.s.get(url, params=params, **kw)
        try:
            body = r.json()
        except ValueError:
            body = {"_text": r.text[:2000]}
        if not self.keep_host:
            body = json.loads(json.dumps(body).replace(urlsplit(url).scheme + "://" + urlsplit(url).netloc, "https://pi.recorded"))
        with self.path.open("a") as f:
            f.write(json.dumps({"key": _key("get", url, params), "status": r.status_code, "body": body}) + "\n")
        return r


class ReplaySession:
    """Answers GETs from a cassette. An unrecorded request raises ``KeyError`` with the request it wanted.

    When the same request was recorded more than once, the answers are given in the order recorded and the
    last one repeats."""

    def __init__(self, path: str | Path | None = None, entries: list[dict] | None = None):
        rows = entries if entries is not None else [json.loads(x) for x in Path(path).read_text().splitlines()
                                                     if x.strip()]
        self._answers: dict[str, list[dict]] = {}
        for row in rows:
            self._answers.setdefault(row["key"], []).append(row)
        self._used: dict[str, int] = {}
        self.verify, self.headers, self.auth = True, {}, None
        self.requests: list[str] = []

    def get(self, url: str, params: Any = None, **kw) -> _Response:
        k = _key("get", url, params)
        self.requests.append(k)
        if k not in self._answers:
            raise KeyError(f"not in the cassette: {k}")
        i = self._used.get(k, 0)
        rows = self._answers[k]
        self._used[k] = i + 1
        row = rows[min(i, len(rows) - 1)]
        return _Response(int(row.get("status", 200)), row["body"])

    def post(self, *a, **kw):  # write-back is never replayed: a test must not think it wrote to PI
        raise RuntimeError("ReplaySession is read-only")


def record(url: str, tags: list[str], since: str = "1d", out: str = "cassette.jsonl", auth: str | None = None,
           username: str | None = None, password: str | None = None, verify: bool | str = True,
           keep_host: bool = False) -> Path:
    """Read ``tags`` over the last ``since`` (recorded, interpolated and current values) through a recording
    session, so the cassette covers what the runner and onboarding read."""
    import requests

    from .pi_webapi import PIWebAPIClient

    path = Path(out)
    path.write_text("")
    rec = RecordingSession(requests.Session(), path, keep_host=keep_host)
    pi = PIWebAPIClient(url, auth=auth, username=username, password=password, verify=verify, session=rec)
    start, end = f"*-{since}", "*"
    pi.recorded_frame(tags, start, end)
    pi.interpolated_frame(tags, start, end, interval="15m")
    pi.current(tags)
    for t in tags:
        pi.recorded(t, start, end)
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sigint.connectors.pi_replay", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="record a cassette against a live PI Web API")
    r.add_argument("--url", required=True)
    r.add_argument("--tag", action="append", required=True)
    r.add_argument("--since", default="1d")
    r.add_argument("--out", default="cassette.jsonl")
    r.add_argument("--auth", choices=["kerberos", "ntlm", "basic"])
    r.add_argument("--username")
    r.add_argument("--password")
    r.add_argument("--no-verify", action="store_true")
    r.add_argument("--keep-host", action="store_true")
    a = ap.parse_args(argv)
    p = record(a.url, a.tag, a.since, a.out, a.auth, a.username, a.password, verify=not a.no_verify,
               keep_host=a.keep_host)
    print(f"wrote {sum(1 for _ in p.open())} responses to {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
