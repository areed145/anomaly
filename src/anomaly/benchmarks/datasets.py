"""Public benchmark loaders (downloaded on first use, cached).

* **NAB** - Numenta Anomaly Benchmark: 58 univariate real/artificial series
  (server metrics, traffic, machine temperature, ...) with labelled anomaly
  windows. https://github.com/numenta/NAB (AGPL-3.0, data downloaded, not vendored)
* **SKAB** - Skoltech Anomaly Benchmark: an industrial water-circulation
  testbed (pump, valves; vibration, current, pressure, temperature, flow) with
  34 labelled multivariate experiments. https://github.com/waico/SKAB (GPL-3.0)
* **TEP** - Tennessee Eastman Process (Braatz group data): 52-variable
  chemical process simulation with 21 fault types; the classic process-
  monitoring benchmark. Test runs have the fault introduced at sample 160.
  https://github.com/camaramm/tennessee-eastman-profBraatz
* **synthetic** - the library's own compressor generator (oil & gas shaped).

Each loader yields :class:`Case` objects: ``train`` (assumed normal),
``test``, boolean ``labels`` aligned to ``test``.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

NAB_RAW = "https://raw.githubusercontent.com/numenta/NAB/master"
SKAB_RAW = "https://raw.githubusercontent.com/waico/SKAB/master/data"
TEP_RAW = "https://raw.githubusercontent.com/camaramm/tennessee-eastman-profBraatz/master"
SKAB_FILES = [f"valve1/{i}" for i in range(16)] + [f"valve2/{i}" for i in range(4)] + \
             [f"other/{i}" for i in range(1, 15)]


@dataclass
class Case:
    dataset: str
    name: str
    train: pd.DataFrame
    test: pd.DataFrame
    labels: pd.Series
    meta: dict = field(default_factory=dict)

    @property
    def multivariate(self) -> bool:
        return self.test.shape[1] > 1


def cache_dir(path: str | None = None) -> Path:
    p = Path(path or os.environ.get("ANOMALY_CACHE", Path.home() / ".cache" / "anomaly"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _fetch(url: str, dest: Path) -> bytes:
    if dest.exists():
        return dest.read_bytes()
    import requests

    r = requests.get(url, timeout=60)
    r.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
    return r.content


def load_nab(cache: str | None = None, limit: int | None = None, train_fraction: float = 0.15) -> Iterator[Case]:
    """NAB series. The first 15 % (NAB's 'probationary period') is used for fitting."""
    root = cache_dir(cache) / "nab"
    windows = json.loads(_fetch(f"{NAB_RAW}/labels/combined_windows.json", root / "combined_windows.json"))
    names = [k for k, v in windows.items() if v][:limit]
    for name in names:
        raw = _fetch(f"{NAB_RAW}/data/{name}", root / "data" / name)
        df = pd.read_csv(io.BytesIO(raw), parse_dates=["timestamp"]).set_index("timestamp")
        df = df[~df.index.duplicated()].sort_index()
        lab = np.zeros(len(df), bool)
        for a, b in windows[name]:
            lab |= (df.index >= pd.Timestamp(a)) & (df.index <= pd.Timestamp(b))
        n = max(int(len(df) * train_fraction), 50)
        yield Case("nab", name, df.iloc[:n][["value"]], df[["value"]], pd.Series(lab, index=df.index),
                   {"n_train": n})


def load_skab(cache: str | None = None, limit: int | None = None, n_train: int = 400) -> Iterator[Case]:
    """SKAB experiments; the first ``n_train`` rows of each (anomaly-free by design) are used for fitting."""
    root = cache_dir(cache) / "skab"
    for name in SKAB_FILES[:limit]:
        raw = _fetch(f"{SKAB_RAW}/{name}.csv", root / f"{name}.csv")
        df = pd.read_csv(io.BytesIO(raw), sep=";", parse_dates=["datetime"]).set_index("datetime").sort_index()
        lab = df.pop("anomaly").astype(bool)
        df = df.drop(columns=["changepoint"])
        yield Case("skab", name, df.iloc[:n_train], df, lab, {"n_train": n_train})


def _read_tep(raw: bytes) -> pd.DataFrame:
    arr = np.loadtxt(io.BytesIO(raw))
    if arr.shape[0] == 52 and arr.shape[1] != 52:
        arr = arr.T
    cols = [f"XMEAS{i}" for i in range(1, 42)] + [f"XMV{i}" for i in range(1, 12)]
    return pd.DataFrame(arr, columns=cols)


def load_tep(cache: str | None = None, limit: int | None = None, faults: list[int] | None = None) -> Iterator[Case]:
    """TEP: fit on normal run d00, test each fault run dXX_te (fault from sample 160, 3-min sampling)."""
    root = cache_dir(cache) / "tep"
    train = _read_tep(_fetch(f"{TEP_RAW}/d00.dat", root / "d00.dat"))
    idx_train = pd.date_range("2000-01-01", periods=len(train), freq="3min")
    train.index = idx_train
    faults = faults or list(range(1, 22))
    for k in faults[:limit]:
        test = _read_tep(_fetch(f"{TEP_RAW}/d{k:02d}_te.dat", root / f"d{k:02d}_te.dat"))
        test.index = pd.date_range("2000-02-01", periods=len(test), freq="3min")
        lab = pd.Series(np.arange(len(test)) >= 160, index=test.index)
        yield Case("tep", f"fault_{k:02d}", train, test, lab, {"fault": k})


def load_synthetic(limit: int | None = None) -> Iterator[Case]:
    from ..synthetic import make_compressor

    for seed in range(limit or 3):
        d, lab, _ = make_compressor(hours=72, seed=seed)
        d = d[d["speed"] > 300]
        lab = lab.loc[d.index, "any"]
        n = len(d) // 2
        yield Case("synthetic", f"compressor_seed{seed}", d.iloc[:n], d, lab, {"n_train": n})


LOADERS = {"nab": load_nab, "skab": load_skab, "tep": load_tep, "synthetic": load_synthetic}
