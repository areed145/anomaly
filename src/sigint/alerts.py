"""Alert lifecycle and delivery (sinks).

Detectors produce scores every sample; people and systems want *alerts*:
one notification when something starts, an update if it gets worse, and one
when it clears. :class:`AlertManager` turns detection results into that
lifecycle per source (open -> escalate -> close, with a quiet period before
closing so a flickering condition does not spam), and fans the transitions
out to sinks:

* :class:`LogSink`, :class:`JSONLSink` - logs / files (ingest anywhere)
* :class:`WebhookSink` - generic JSON, Microsoft Teams or Slack formats
* :class:`KafkaSink`, :class:`MQTTSink` - message buses (optional deps)
* :class:`PIWriteSink` - write scores / alert state back to PI tags (PI Vision)
* :class:`CallbackSink` - any Python callable (e.g. trigger an agent)

AlertManager state is a plain dict and is persisted by
:class:`~sigint.state.Monitor` alongside the detector state.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

log = logging.getLogger("sigint.alerts")


@dataclass
class Alert:
    id: str
    source: str
    kind: str  # anomaly | forecast | drift | data_quality | limit
    transition: str  # open | escalate | close
    severity: str  # low | medium | high
    start: str
    end: str | None
    peak_score: float
    threshold: float | None
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def severity_of(score: float, threshold: float | None) -> str:
    if threshold is None or not np.isfinite(threshold) or threshold <= 0:
        return "medium"
    r = score / threshold
    return "high" if r >= 4 else ("medium" if r >= 2 else "low")


_RANK = {"low": 0, "medium": 1, "high": 2}


class AlertManager:
    """Open/escalate/close alerts per source from detection results.

    Parameters
    ----------
    clear_after:  quiet time (duration or samples) without flags before an
                  open alert closes.
    min_severity: don't emit alerts below this severity.
    """

    def __init__(self, clear_after: Any = "15min", min_severity: str = "low", sinks: list | None = None):
        self.clear_after = clear_after
        self.min_severity = min_severity
        self.sinks = sinks or []
        self.open: dict[str, dict[str, Any]] = {}

    def get_state(self) -> dict:
        return {"open": self.open}

    def set_state(self, s: dict) -> None:
        self.open = dict(s.get("open", {}))

    def _quiet(self, last_flag: pd.Timestamp, now: pd.Timestamp, n_since: int) -> bool:
        if isinstance(self.clear_after, (int, float)):
            return n_since >= self.clear_after
        return (now - last_flag) >= pd.Timedelta(self.clear_after)

    def update(self, source: str, result, kind: str = "anomaly", message: str | None = None,
               details: dict | None = None) -> list[Alert]:
        """Feed a :class:`~sigint.base.DetectionResult` (new points only); returns transitions."""
        out: list[Alert] = []
        flags = result.any_flag
        if len(flags) == 0:
            return out
        scores = result.max_score
        thr = result.threshold
        st = self.open.get(source)
        idx = flags.index
        f = flags.to_numpy()
        s = scores.to_numpy(dtype=float)
        since = int(st["n_since"]) if st else 0
        for i in range(len(f)):
            t = idx[i]
            if f[i]:
                sc = float(s[i]) if np.isfinite(s[i]) else 0.0
                if st is None:
                    st = {"id": uuid.uuid4().hex[:12], "start": str(t), "last_flag": str(t), "peak": sc,
                          "severity": severity_of(sc, thr), "n_since": 0}
                    out.append(self._alert(source, kind, "open", st, thr, None, message, details))
                else:
                    st["last_flag"] = str(t)
                    st["n_since"] = 0
                    if sc > st["peak"]:
                        st["peak"] = sc
                        sev = severity_of(sc, thr)
                        if _RANK[sev] > _RANK[st["severity"]]:
                            st["severity"] = sev
                            out.append(self._alert(source, kind, "escalate", st, thr, None, message, details))
                since = 0
            elif st is not None:
                since += 1
                st["n_since"] = since
                last = pd.Timestamp(st["last_flag"])
                now = t if isinstance(t, pd.Timestamp) else last
                if self._quiet(last, now, since):
                    out.append(self._alert(source, kind, "close", st, thr, str(t), message, details))
                    st = None
        if st is None:
            self.open.pop(source, None)
        else:
            self.open[source] = st
        out = [a for a in out if _RANK[a.severity] >= _RANK[self.min_severity] or a.transition == "close"]
        self.emit(out)
        return out

    def _alert(self, source, kind, transition, st, thr, end, message, details) -> Alert:
        msg = message or f"{kind} on {source}: peak score {st['peak']:.2f} (threshold {thr})"
        return Alert(id=st["id"], source=source, kind=kind, transition=transition, severity=st["severity"],
                     start=st["start"], end=end, peak_score=float(st["peak"]),
                     threshold=None if thr is None else float(thr), message=msg, details=details or {})

    def emit(self, alerts: list[Alert]) -> None:
        for a in alerts:
            for sink in self.sinks:
                try:
                    sink.send(a)
                except Exception as e:  # a broken sink must never stop monitoring
                    log.warning("sink %s failed: %s", type(sink).__name__, e)


# ---------------------------------------------------------------------------- sinks
class LogSink:
    def __init__(self, logger: logging.Logger | None = None):
        self.logger = logger or log

    def send(self, a: Alert) -> None:
        self.logger.warning("[%s] %s %s %s: %s", a.severity.upper(), a.transition, a.kind, a.source, a.message)


class JSONLSink:
    def __init__(self, path: str):
        self.path = path

    def send(self, a: Alert) -> None:
        with open(self.path, "a") as f:
            f.write(json.dumps(a.to_dict(), default=str) + "\n")


class CallbackSink:
    def __init__(self, fn: Callable[[Alert], Any]):
        self.fn = fn

    def send(self, a: Alert) -> None:
        self.fn(a)


class WebhookSink:
    """POST alerts to a URL. ``style``: ``json`` (raw alert), ``teams`` or ``slack``."""

    def __init__(self, url: str, style: str = "json", headers: dict | None = None, timeout: float = 10.0):
        self.url = url
        self.style = style
        self.headers = headers or {}
        self.timeout = timeout

    def payload(self, a: Alert) -> dict:
        icon = {"open": "🔴", "escalate": "🟠", "close": "🟢"}.get(a.transition, "")
        text = f"{icon} {a.transition.upper()} {a.severity} {a.kind} - {a.source}\n{a.message}\nstart {a.start}" + (
            f", end {a.end}" if a.end else "")
        if self.style == "slack":
            return {"text": text}
        if self.style == "teams":
            return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                    "content": {"type": "AdaptiveCard", "version": "1.4",
                                "body": [{"type": "TextBlock", "text": text, "wrap": True}]}}]}
        return a.to_dict()

    def send(self, a: Alert) -> None:
        import requests

        r = requests.post(self.url, json=self.payload(a), headers=self.headers, timeout=self.timeout)
        r.raise_for_status()


class KafkaSink:  # pragma: no cover - needs a broker
    def __init__(self, bootstrap_servers: str, topic: str, **kw):
        from kafka import KafkaProducer  # kafka-python

        self.topic = topic
        self.p = KafkaProducer(bootstrap_servers=bootstrap_servers,
                               value_serializer=lambda v: json.dumps(v, default=str).encode(), **kw)

    def send(self, a: Alert) -> None:
        self.p.send(self.topic, key=a.source.encode(), value=a.to_dict())

    def flush(self, timeout: float | None = None) -> None:
        self.p.flush(timeout=timeout)


class MQTTSink:  # pragma: no cover - needs a broker
    def __init__(self, host: str, topic: str = "sigint/alerts", port: int = 1883, **kw):
        import paho.mqtt.publish as publish

        self._publish = publish
        self.host, self.topic, self.port, self.kw = host, topic, port, kw

    def send(self, a: Alert) -> None:
        self._publish.single(f"{self.topic}/{a.source}", json.dumps(a.to_dict(), default=str), hostname=self.host,
                             port=self.port, **self.kw)


class PIWriteSink:
    """Write alert state (1 open / 0 closed) and peak score to PI tags via PI Web API.

    ``tag_for(source, field)`` maps a source to a PI point path, e.g.
    ``lambda src, f: rf"\\\\PISRV\\ANOM.{src}.{f}"`` (fields: ``state``, ``score``).
    The points must exist and the account needs write access.
    """

    def __init__(self, client, tag_for: Callable[[str, str], str]):
        self.client = client
        self.tag_for = tag_for

    def send(self, a: Alert) -> None:
        ts = a.end if a.transition == "close" else a.start
        self.client.write_value(self.tag_for(a.source, "state"), 0 if a.transition == "close" else 1, ts)
        self.client.write_value(self.tag_for(a.source, "score"), a.peak_score, ts)


# ---------------------------------------------------------------------------- sinks from the command line
def sink_from_url(url: str):
    """A sink from one string, as ``--sink`` takes it:

    ``log`` · ``jsonl:alerts.jsonl`` (or any path ending ``.jsonl``) · ``https://hooks.example/...`` (JSON) ·
    ``teams+https://...`` · ``slack+https://...`` · ``mqtt://host:1883/topic`` · ``kafka://host:9092/topic``
    """
    from urllib.parse import urlparse

    u = url.strip()
    if u in ("log", "log:"):
        return LogSink()
    if u.startswith("jsonl:"):
        return JSONLSink(u[len("jsonl:"):])
    if u.endswith(".jsonl") and "://" not in u:
        return JSONLSink(u)
    for style in ("teams", "slack", "json"):
        if u.startswith(f"{style}+http"):
            return WebhookSink(u[len(style) + 1:], style=style)
    if u.startswith(("http://", "https://")):
        return WebhookSink(u)
    p = urlparse(u)
    if p.scheme == "mqtt":
        return MQTTSink(p.hostname or "localhost", topic=p.path.strip("/") or "sigint/alerts", port=p.port or 1883)
    if p.scheme == "kafka":
        return KafkaSink(f"{p.hostname}:{p.port or 9092}", topic=p.path.strip("/") or "sigint-alerts")
    raise ValueError(f"unknown sink {url!r}: use log, jsonl:PATH, https://..., teams+https://..., slack+https://..., "
                     "mqtt://host/topic or kafka://host/topic")


def load_sinks(urls: list[str] | None = None, path: str | None = None) -> list[tuple[str, Any]]:
    """``(name, sink)`` pairs from ``--sink`` strings and a YAML file (``sinks: [{name: ..., url: ...}, ...]``,
    or a plain list of URLs). ``SIGINT_SINKS`` (comma separated) is used when neither is given."""
    import os

    items: list[tuple[str, str]] = []
    if path:
        import yaml

        with open(path) as f:
            doc = yaml.safe_load(f) or {}
        for x in (doc.get("sinks", []) if isinstance(doc, dict) else doc):
            if isinstance(x, str):
                items.append((x, x))
            else:
                items.append((str(x.get("name") or x["url"]), str(x["url"])))
    items += [(u, u) for u in urls or []]
    if not items and os.environ.get("SIGINT_SINKS"):
        items = [(u, u) for u in os.environ["SIGINT_SINKS"].split(",") if u.strip()]
    return [(name, sink_from_url(url)) for name, url in items]


def redact(url: str) -> str:
    """A sink URL safe to print: webhook paths (which carry the secret) are cut to their host."""
    from urllib.parse import urlparse

    if "http" not in url:
        return url
    pre, _, rest = url.partition("+") if url.split("://")[0].count("+") else ("", "", url)
    p = urlparse(rest)
    return f"{pre + '+' if pre else ''}{p.scheme}://{p.hostname}/…" if p.path.strip("/") else url


def _short_error(e: Exception, url: str) -> str:
    """The reason a send failed, without the webhook path (which carries the secret)."""
    import re
    from urllib.parse import urlparse

    msg = re.sub(r"with url: \S+", "", str(e))
    path = urlparse(url.split("+", 1)[-1]).path
    if path and path != "/":
        msg = msg.replace(path, "/…")
    m = re.search(r"(Failed to establish a new connection: \[Errno -?\d+\] [^'\")]+|Tunnel connection failed: "
                  r"[^'\")]+|Read timed out|\d{3} \w+ Error[^'\")]*)", msg)
    return f"{type(e).__name__}: {(m.group(1) if m else msg).strip()}"[:200]


def sample_alert(source: str = "sigint/sink-test") -> Alert:
    now = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    return Alert(id=f"test-{uuid.uuid4().hex[:8]}", source=source, kind="test", transition="open", severity="low",
                 start=now, end=None, peak_score=0.0, threshold=None,
                 message="Test alert from the Sigint console (Sinks tab). No action needed.", details={"test": True})


def check_sinks(sinks: list[tuple[str, Any]], alert: Alert | None = None) -> list[dict[str, Any]]:
    """Send one test alert through each sink, returning delivered / failed with the time it took and the error."""
    import time

    a = alert or sample_alert()
    out = []
    for name, sink in sinks:
        t0 = time.perf_counter()
        try:
            sink.send(a)
            if hasattr(sink, "flush"):
                sink.flush(10)
            ok, err = True, ""
        except Exception as e:
            ok, err = False, _short_error(e, name)
        out.append({"sink": redact(name), "type": type(sink).__name__, "delivered": ok,
                    "ms": round(1000 * (time.perf_counter() - t0), 1), "error": err, "alert_id": a.id})
    return out
