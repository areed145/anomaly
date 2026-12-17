"""Versioned, pickle-free persistence for detectors, pipelines and monitor state.

Why not pickle: loading a pickle runs whatever code it names, so a shared
Redis or SQLite state store becomes a way to run code on every worker, and a
pickle written by one library version often fails to load in the next.

This format is compressed JSON with numpy arrays embedded as ``.npy`` bytes
(``allow_pickle=False``). Objects are rebuilt only from an allow-list:
classes defined in ``sigint`` and scikit-learn estimators (plus the
scikit-learn tree structure they contain). Functions, lambdas and any other
class raise :class:`SerializationError` on save, and an unknown class in a
file raises it on load, so a crafted state blob cannot run code.

Every blob carries a format version and the sigint, numpy, pandas and
scikit-learn versions that wrote it. Loading a newer format fails clearly;
loading a blob written by a different scikit-learn version warns, so a
monitor can be refitted instead of failing silently.

Legacy pickled state (before this format) is refused unless
``allow_pickle=True`` or ``SIGINT_ALLOW_PICKLE_STATE=1``; use that once, on a
store you trust, to migrate (:func:`sigint.state.migrate_store`).
"""

from __future__ import annotations

import base64
import datetime as _dt
import importlib
import io
import json
import os
import warnings
import zlib
from collections import deque
from typing import Any

import numpy as np
import pandas as pd

MAGIC = b"SIGINT-STATE\n"
FORMAT_VERSION = 1


class SerializationError(ValueError):
    """An object cannot be saved, or a blob is not a loadable sigint state."""


class LegacyPickleError(SerializationError):
    """The blob is a legacy pickle and pickle loading is not allowed."""


# ---------------------------------------------------------------------------- allow-list
def _class_path(cls: type) -> str:
    return f"{cls.__module__}:{cls.__qualname__}"


def _is_sklearn_estimator(cls: type) -> bool:
    if not cls.__module__.startswith("sklearn."):
        return False
    try:
        from sklearn.base import BaseEstimator
    except ImportError:  # pragma: no cover
        return False
    return isinstance(cls, type) and issubclass(cls, BaseEstimator)


def _is_sklearn_tree(cls: type) -> bool:
    return cls.__module__ == "sklearn.tree._tree" and cls.__qualname__ == "Tree"


# Plain-data helper classes inside scikit-learn estimators (their state is numpy arrays and numbers).
_SKLEARN_HELPERS = {"sklearn.ensemble._hist_gradient_boosting.predictor:TreePredictor"}
# Estimator attributes that hold compiled objects: dropped on save, rebuilt on load (see _rebuild).
_SKLEARN_DERIVED = {"_loss"}


def _allowed(cls: type) -> bool:
    return (cls.__module__.split(".")[0] == "sigint" or _is_sklearn_estimator(cls) or _is_sklearn_tree(cls)
            or _class_path(cls) in _SKLEARN_HELPERS)


def _rebuild(obj: Any) -> None:
    """Restore what :data:`_SKLEARN_DERIVED` dropped. Histogram gradient boosting keeps its loss as a
    compiled object; it is a pure function of the estimator's settings, so it is rebuilt from them."""
    if "_loss" not in vars(obj) and hasattr(obj, "_get_loss") and hasattr(obj, "_predictors"):
        obj._loss = obj._get_loss(sample_weight=None)


def _resolve(path: str) -> type:
    module, _, qual = path.partition(":")
    if not (module == "sigint" or module.startswith("sigint.") or module.startswith("sklearn.")):
        raise SerializationError(f"class {path!r} is not on the allow-list")
    obj: Any = importlib.import_module(module)
    for part in qual.split("."):
        if part.startswith("__") or part == "<locals>":
            raise SerializationError(f"class {path!r} is not on the allow-list")
        obj = getattr(obj, part)
    if not isinstance(obj, type) or not _allowed(obj):
        raise SerializationError(f"class {path!r} is not on the allow-list")
    return obj


# ---------------------------------------------------------------------------- encode
def _nd(a: np.ndarray) -> dict:
    if a.dtype.hasobject:
        return {"__ndo__": [_enc(v) for v in a.ravel().tolist()], "shape": list(a.shape)}
    buf = io.BytesIO()
    np.save(buf, np.ascontiguousarray(a), allow_pickle=False)
    return {"__nd__": base64.b64encode(buf.getvalue()).decode("ascii")}


def _index(ix: pd.Index) -> dict:
    if isinstance(ix, pd.RangeIndex):
        return {"__range__": [ix.start, ix.stop, ix.step], "name": _enc(ix.name)}
    if isinstance(ix, pd.DatetimeIndex):
        return {"__dtidx__": _nd(ix.asi8), "unit": ix.unit, "tz": str(ix.tz) if ix.tz is not None else None,
                "name": _enc(ix.name), "freq": ix.freqstr if ix.freq is not None else None}
    if isinstance(ix, pd.TimedeltaIndex):
        return {"__tdidx__": _nd(ix.asi8), "unit": ix.unit, "name": _enc(ix.name)}
    if isinstance(ix, pd.MultiIndex):
        return {"__mindex__": [_enc(t) for t in ix.tolist()], "names": [_enc(n) for n in ix.names]}
    return {"__index__": _col(ix), "name": _enc(ix.name)}


def _col(values: Any) -> dict:
    """A column / series values, keeping datetime, timedelta and nullable dtypes."""
    if isinstance(values, (pd.Index, pd.Series)):
        dtype = values.dtype
        if isinstance(dtype, pd.DatetimeTZDtype) or str(dtype).startswith("datetime64"):
            dti = pd.DatetimeIndex(values)
            return {"__dtcol__": _nd(dti.asi8), "unit": dti.unit, "tz": str(dti.tz) if dti.tz is not None else None}
        if str(dtype).startswith("timedelta64"):
            tdi = pd.TimedeltaIndex(values)
            return {"__tdcol__": _nd(tdi.asi8), "unit": tdi.unit}
        if np.dtype("O") == dtype or isinstance(dtype, pd.api.extensions.ExtensionDtype):  # categorical, strings
            return {"__objcol__": [_enc(v) for v in values.tolist()], "dtype": str(dtype)}
        return _nd(values.to_numpy())
    return _enc(np.asarray(values))


def _enc(o: Any) -> Any:
    if o is None or isinstance(o, (bool, str)):
        return o
    if isinstance(o, int) and not isinstance(o, bool):
        return o
    if isinstance(o, float):
        return o
    if isinstance(o, np.generic):
        if isinstance(o, np.datetime64):
            return {"__ts__": str(pd.Timestamp(o).isoformat())}
        return {"__np__": o.dtype.str, "v": o.item() if not isinstance(o, np.void) else None}
    if isinstance(o, np.ndarray):
        return _nd(o)
    if isinstance(o, np.dtype):
        return {"__dtype__": o.str if o.fields is None else _nd(np.zeros(0, dtype=o))}
    if isinstance(o, bytes):
        return {"__b__": base64.b64encode(o).decode("ascii")}
    if o is pd.NaT:
        return {"__nat__": 1}
    if isinstance(o, pd.Timestamp):
        return {"__ts__": o.isoformat()}
    if isinstance(o, pd.Timedelta):
        return {"__td__": int(o.value)}
    if isinstance(o, _dt.datetime):
        return {"__ts__": pd.Timestamp(o).isoformat(), "py": 1}
    if isinstance(o, _dt.date):
        return {"__date__": o.isoformat()}
    if isinstance(o, _dt.timedelta):
        return {"__td__": int(pd.Timedelta(o).value), "py": 1}
    if isinstance(o, pd.DataFrame):
        return {"__frame__": {"columns": _index(o.columns), "index": _index(o.index),
                              "data": [_col(o.iloc[:, i]) for i in range(o.shape[1])]}}
    if isinstance(o, pd.Series):
        return {"__series__": {"values": _col(o), "index": _index(o.index), "name": _enc(o.name)}}
    if isinstance(o, pd.Index):
        return _index(o)
    if isinstance(o, pd.DateOffset):
        return {"__offset__": o.freqstr}
    if isinstance(o, list):
        return [_enc(v) for v in o]
    if isinstance(o, tuple):
        return {"__tuple__": [_enc(v) for v in o]}
    if isinstance(o, (set, frozenset)):
        return {"__set__": [_enc(v) for v in o], "frozen": isinstance(o, frozenset)}
    if isinstance(o, deque):
        return {"__deque__": [_enc(v) for v in o], "maxlen": o.maxlen}
    if isinstance(o, dict):
        return {"__dict__": [[_enc(k), _enc(v)] for k, v in o.items()]}
    if isinstance(o, slice):
        return {"__slice__": [_enc(o.start), _enc(o.stop), _enc(o.step)]}
    if isinstance(o, np.random.RandomState):
        return {"__rs__": _enc(o.get_state())}
    if isinstance(o, np.random.Generator):
        return {"__gen__": _enc(o.bit_generator.state)}
    if isinstance(o, type):
        if not _allowed(o):
            raise SerializationError(f"cannot save a reference to class {_class_path(o)}")
        return {"__cls__": _class_path(o)}
    cls = type(o)
    if _is_sklearn_tree(cls):
        args = o.__reduce__()[1]
        return {"__sktree__": _enc(tuple(args)), "state": _enc(o.__getstate__())}
    if _allowed(cls):
        if hasattr(o, "__slots__") and not hasattr(o, "__dict__"):
            raise SerializationError(f"cannot save slotted object {_class_path(cls)}")
        state = o.__getstate__() if _is_sklearn_estimator(cls) else vars(o)  # sklearn adds its version
        if not isinstance(state, dict):
            raise SerializationError(f"cannot save {_class_path(cls)}: non-dict state")
        if _is_sklearn_estimator(cls):
            state = {k: v for k, v in state.items() if k not in _SKLEARN_DERIVED}
        return {"__obj__": _class_path(cls), "state": _enc(dict(state))}
    if callable(o):
        name = getattr(o, "__qualname__", repr(o))
        raise SerializationError(f"cannot save a function or callable ({name}); use plain data or a registered "
                                 "detector instead")
    raise SerializationError(f"cannot save object of type {_class_path(cls)}")


# ---------------------------------------------------------------------------- decode
def _from_nd(d: dict) -> np.ndarray:
    return np.load(io.BytesIO(base64.b64decode(d["__nd__"])), allow_pickle=False)


def _unit(u: Any) -> str:
    if u not in (None, "s", "ms", "us", "ns"):
        raise SerializationError(f"bad time unit {u!r}")
    return u or "ns"


def _dt_index(nd: dict, unit: Any, tz: Any) -> pd.DatetimeIndex:
    ix = pd.DatetimeIndex(_from_nd(nd).astype(f"datetime64[{_unit(unit)}]"))
    return ix.tz_localize("UTC").tz_convert(tz) if tz else ix


def _dec_col(d: Any) -> Any:
    if isinstance(d, dict):
        if "__dtcol__" in d:
            return _dt_index(d["__dtcol__"], d.get("unit"), d.get("tz"))
        if "__tdcol__" in d:
            return pd.TimedeltaIndex(_from_nd(d["__tdcol__"]).astype(f"timedelta64[{_unit(d.get('unit'))}]"))
        if "__objcol__" in d:
            vals = [_dec(v) for v in d["__objcol__"]]
            try:
                return pd.array(vals, dtype=d.get("dtype")) if d.get("dtype") not in (None, "object") else \
                    np.array(vals, dtype=object)
            except (TypeError, ValueError):
                return np.array(vals, dtype=object)
    return _dec(d)


def _dec_index(d: dict) -> pd.Index:
    if "__range__" in d:
        a, b, c = d["__range__"]
        return pd.RangeIndex(a, b, c, name=_dec(d.get("name")))
    if "__dtidx__" in d:
        ix = _dt_index(d["__dtidx__"], d.get("unit"), d.get("tz")).rename(_dec(d.get("name")))
        if d.get("freq"):
            try:
                ix.freq = pd.tseries.frequencies.to_offset(d["freq"])
            except (ValueError, TypeError):
                pass
        return ix
    if "__tdidx__" in d:
        return pd.TimedeltaIndex(_from_nd(d["__tdidx__"]).astype(f"timedelta64[{_unit(d.get('unit'))}]"),
                                 name=_dec(d.get("name")))
    if "__mindex__" in d:
        return pd.MultiIndex.from_tuples([_dec(t) for t in d["__mindex__"]], names=[_dec(n) for n in d["names"]])
    vals = _dec_col(d["__index__"])
    return pd.Index(vals, name=_dec(d.get("name")))


def _dec(d: Any) -> Any:
    if d is None or isinstance(d, (bool, int, float, str)):
        return d
    if isinstance(d, list):
        return [_dec(v) for v in d]
    if not isinstance(d, dict) or len(d) == 0:
        raise SerializationError("malformed state")
    key = next(iter(d))
    if key == "__dict__":
        return {_dec(k): _dec(v) for k, v in d["__dict__"]}
    if key == "__nd__":
        return _from_nd(d)
    if key == "__ndo__":
        arr = np.empty(len(d["__ndo__"]), dtype=object)
        arr[:] = [_dec(v) for v in d["__ndo__"]]
        return arr.reshape(d["shape"])
    if key == "__np__":
        return np.dtype(d["__np__"]).type(d["v"])
    if key == "__dtype__":
        v = d["__dtype__"]
        return np.dtype(v) if isinstance(v, str) else _from_nd(v).dtype
    if key == "__b__":
        return base64.b64decode(d["__b__"])
    if key == "__nat__":
        return pd.NaT
    if key == "__ts__":
        ts = pd.Timestamp(d["__ts__"])
        return ts.to_pydatetime() if d.get("py") else ts
    if key == "__td__":
        td = pd.Timedelta(d["__td__"])
        return td.to_pytimedelta() if d.get("py") else td
    if key == "__date__":
        return _dt.date.fromisoformat(d["__date__"])
    if key == "__frame__":
        f = d["__frame__"]
        cols = _dec_index(f["columns"])
        index = _dec_index(f["index"])
        data = {i: _dec_col(c) for i, c in enumerate(f["data"])}
        df = pd.DataFrame(data, index=index)
        df.columns = cols
        return df
    if key == "__series__":
        f = d["__series__"]
        return pd.Series(_dec_col(f["values"]), index=_dec_index(f["index"]), name=_dec(f["name"]))
    if key in ("__range__", "__dtidx__", "__tdidx__", "__mindex__", "__index__"):
        return _dec_index(d)
    if key == "__offset__":
        return pd.tseries.frequencies.to_offset(d["__offset__"])
    if key == "__tuple__":
        return tuple(_dec(v) for v in d["__tuple__"])
    if key == "__set__":
        vals = [_dec(v) for v in d["__set__"]]
        return frozenset(vals) if d.get("frozen") else set(vals)
    if key == "__deque__":
        return deque([_dec(v) for v in d["__deque__"]], maxlen=d.get("maxlen"))
    if key == "__slice__":
        return slice(*[_dec(v) for v in d["__slice__"]])
    if key == "__rs__":
        rs = np.random.RandomState()
        rs.set_state(_dec(d["__rs__"]))
        return rs
    if key == "__gen__":
        state = _dec(d["__gen__"])
        name = state.get("bit_generator", "PCG64")
        if name not in ("PCG64", "PCG64DXSM", "MT19937", "Philox", "SFC64"):
            raise SerializationError(f"unknown bit generator {name!r}")
        bg = getattr(np.random, name)()
        bg.state = state
        return np.random.Generator(bg)
    if key == "__cls__":
        return _resolve(d["__cls__"])
    if key == "__sktree__":
        from sklearn.tree._tree import Tree

        args = _dec(d["__sktree__"])
        tree = Tree(*args)
        tree.__setstate__(_dec(d["state"]))
        return tree
    if key == "__obj__":
        cls = _resolve(d["__obj__"])
        state = _dec(d["state"])
        if not isinstance(state, dict):
            raise SerializationError("malformed object state")
        obj = cls.__new__(cls)
        if _is_sklearn_estimator(cls):
            obj.__setstate__(state)  # scikit-learn warns here if the file came from another version
            _rebuild(obj)
        else:
            obj.__dict__.update(state)
        return obj
    raise SerializationError(f"unknown tag {key!r}")


# ---------------------------------------------------------------------------- public api
def _versions() -> dict[str, str]:
    from . import __version__

    out = {"sigint": __version__, "numpy": np.__version__, "pandas": pd.__version__}
    try:
        import sklearn

        out["sklearn"] = sklearn.__version__
    except ImportError:  # pragma: no cover
        pass
    return out


def dumps(obj: Any) -> bytes:
    """Serialise ``obj`` (a detector, pipeline, monitor state dict, ...) to bytes."""
    payload = {"format": "sigint-state", "version": FORMAT_VERSION, "written_by": _versions(), "data": _enc(obj)}
    return MAGIC + zlib.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"), 6)


def is_legacy_pickle(raw: bytes) -> bool:
    return bool(raw) and raw[:1] == b"\x80" and not raw.startswith(MAGIC)


def loads(raw: bytes, allow_pickle: bool | None = None) -> Any:
    """Inverse of :func:`dumps`. Legacy pickles load only with ``allow_pickle`` (or the
    ``SIGINT_ALLOW_PICKLE_STATE=1`` environment variable): only do that for a store you trust."""
    if raw.startswith(MAGIC):
        try:
            payload = json.loads(zlib.decompress(raw[len(MAGIC):]).decode("utf-8"))
        except (zlib.error, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise SerializationError(f"corrupt sigint state: {e}") from e
        if payload.get("format") != "sigint-state":
            raise SerializationError("not a sigint state blob")
        ver = int(payload.get("version", 0))
        if ver > FORMAT_VERSION:
            raise SerializationError(f"state format {ver} is newer than this sigint supports ({FORMAT_VERSION}); "
                                     "upgrade sigint")
        wrote = payload.get("written_by", {})
        here = _versions()
        if wrote.get("sklearn") and here.get("sklearn") and wrote["sklearn"].split(".")[:2] != \
                here["sklearn"].split(".")[:2]:
            warnings.warn(f"state was written with scikit-learn {wrote['sklearn']}, running {here['sklearn']}; "
                          "refit the model if scores look wrong", UserWarning, stacklevel=2)
        return _dec(payload["data"])
    if is_legacy_pickle(raw):
        if allow_pickle is None:
            allow_pickle = os.environ.get("SIGINT_ALLOW_PICKLE_STATE", "") in ("1", "true", "yes")
        if not allow_pickle:
            raise LegacyPickleError("this state was saved by an older sigint as a pickle; loading pickles can run "
                                    "code. If the store is trusted, migrate it once with "
                                    "sigint.state.migrate_store(store) or set SIGINT_ALLOW_PICKLE_STATE=1")
        import pickle

        return pickle.loads(raw)  # noqa: S301 - explicit opt-in for trusted legacy stores
    raise SerializationError("not a sigint state blob")


def to_dict(obj: Any) -> Any:
    """The JSON-ready tree :func:`dumps` would write (handy for inspection and tests)."""
    return _enc(obj)


def from_dict(tree: Any) -> Any:
    return _dec(tree)


__all__ = ["FORMAT_VERSION", "LegacyPickleError", "SerializationError", "dumps", "from_dict", "is_legacy_pickle",
           "loads", "to_dict"]
