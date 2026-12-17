"""Name -> detector class registry, and construction from plain config (dict / YAML / JSON)."""

from __future__ import annotations

import inspect
from typing import Any

from . import changepoint, forecast, regime, spectral
from .base import BaseDetector, StreamingDetector
from .detectors import kalman, multivariate, proxy, streaming, subsequence, univariate
from .ensemble import Ensemble

REGISTRY: dict[str, type[BaseDetector]] = {}


def register(cls: type[BaseDetector]) -> type[BaseDetector]:
    """Decorator / function to add a custom detector so configs and the service can use it."""
    REGISTRY[cls.name] = cls
    return cls


for _mod in (univariate, multivariate, streaming, subsequence, kalman, proxy, changepoint, forecast, regime, spectral):
    for _, _cls in inspect.getmembers(_mod, inspect.isclass):
        if issubclass(_cls, BaseDetector) and _cls.__module__ == _mod.__name__ and not _cls.__name__.startswith("_"):
            register(_cls)
register(Ensemble)


def create_detector(spec: Any) -> BaseDetector:
    """Build a detector from ``"robust_z"``, ``{"name": "robust_z", "params": {...}}``
    or ``{"name": "ensemble", "detectors": [...], "combine": "max"}``."""
    if isinstance(spec, BaseDetector):
        return spec
    if isinstance(spec, str):
        spec = {"name": spec}
    spec = dict(spec)
    name = spec.pop("name", None) or spec.pop("type", None)
    if name not in REGISTRY:
        raise KeyError(f"unknown detector {name!r}; available: {sorted(REGISTRY)}")
    cls = REGISTRY[name]
    params = dict(spec.pop("params", {}) or {})
    params.update(spec)  # allow flat specs too
    if cls is Ensemble:
        params["detectors"] = [create_detector(d) for d in params.get("detectors", [])]
    return cls(**params)


def describe_detectors() -> list[dict[str, Any]]:
    """Machine-readable catalogue (used by the REST service and MCP tools)."""
    out = []
    for name, cls in sorted(REGISTRY.items()):
        sig = inspect.signature(cls.__init__)
        params = {}
        for p, prm in sig.parameters.items():
            if p == "self":
                continue
            default = prm.default if prm.default is not inspect.Parameter.empty else None
            params[p] = default if isinstance(default, (int, float, str, bool, type(None), list, dict)) else repr(default)
        doc = (inspect.getdoc(cls) or "").strip()
        out.append({
            "name": name,
            "class": cls.__name__,
            "kind": "streaming" if issubclass(cls, StreamingDetector) else "batch",
            "multivariate": bool(cls.multivariate),
            "requires_fit": bool(getattr(cls, "requires_fit", False)) if not isinstance(
                getattr(cls, "requires_fit", False), property) else False,
            "default_threshold": cls.default_threshold if not isinstance(cls.default_threshold, property) else None,
            "summary": doc.split("\n\n")[0].replace("\n", " "),
            "params": params,
        })
    return out
