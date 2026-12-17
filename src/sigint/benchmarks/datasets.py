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
* **TSB-AD-U / TSB-AD-M** - the curated TSB-AD benchmark (Liu & Paparrizos,
  NeurIPS 2024): 350 + 180 evaluation series from 40 sources (UCR, Yahoo,
  NAB, SMD, Exathlon, MSL/SMAP, SWaT, ...) with fixed train prefixes and a
  separate *tuning* split. https://github.com/TheDatumOrg/TSB-AD (Apache-2.0
  curation; each source keeps its own license). Use ``tsbad_u_tuning`` /
  ``tsbad_m_tuning`` to choose defaults and ``tsbad_u`` / ``tsbad_m`` only to
  report them.
* **UCR** - the UCR Time Series Anomaly Archive (Wu & Keogh 2021): 250
  univariate series with one anomaly each and an anomaly-free train prefix.
  https://www.cs.ucr.edu/~eamonn/time_series_data_2018/
* **synthetic** - the library's own compressor generator (oil & gas shaped).
  A smoke test only: it is never used to choose defaults and is reported
  separately from the public benchmarks.

Priority: public benchmarks set defaults and gate CI; ``synthetic`` only checks
that the oil and gas paths still run. Large archives can be read from a local
copy (``SIGINT_TSBAD_DIR`` / ``SIGINT_UCR_ZIP``) instead of downloading.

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
from typing import Any

import numpy as np
import pandas as pd

NAB_RAW = "https://raw.githubusercontent.com/numenta/NAB/master"
SKAB_RAW = "https://raw.githubusercontent.com/waico/SKAB/master/data"
TEP_RAW = "https://raw.githubusercontent.com/camaramm/tennessee-eastman-profBraatz/master"
TSBAD_RAW = "https://raw.githubusercontent.com/TheDatumOrg/TSB-AD/main/Datasets/File_List"
TSBAD_ZIP = "https://www.thedatum.org/datasets/TSB-AD-{v}.zip"
UCR_ZIP = "https://www.cs.ucr.edu/~eamonn/time_series_data_2018/UCR_TimeSeriesAnomalyDatasets2021.zip"
#: nominal sampling for series without timestamps (only used to express false alerts per day)
UNTIMED_FREQ = "1min"
#: fewest clean samples to fit on when a TSB-AD file has an anomaly inside its train prefix
MIN_CLEAN_TRAIN = 100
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
    p = Path(path or os.environ.get("SIGINT_CACHE", Path.home() / ".cache" / "sigint"))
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


def _untimed_index(n: int) -> pd.DatetimeIndex:
    return pd.date_range("2000-01-01", periods=n, freq=UNTIMED_FREQ)


def _tsbad_archive(variant: str, cache: str | None) -> Any:
    """Path to the extracted TSB-AD-<variant> folder or its zip (downloaded once, ~GBs for M)."""
    import zipfile

    local = os.environ.get("SIGINT_TSBAD_DIR")
    if local:
        d = Path(local) / f"TSB-AD-{variant}"
        if d.is_dir():
            return d
    root = cache_dir(cache) / "tsbad"
    z = root / f"TSB-AD-{variant}.zip"
    if not z.exists():
        _download(TSBAD_ZIP.format(v=variant), z)
    return zipfile.ZipFile(z)


def _download(url: str, dest: Path) -> None:
    import requests

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    tmp.replace(dest)


def _archive_read(arc: Any, name: str) -> bytes:
    if isinstance(arc, Path):
        return (arc / name).read_bytes()
    members = getattr(arc, "_sigint_members", None)
    if members is None:
        members = {Path(m).name: m for m in arc.namelist() if not m.endswith("/")}
        arc._sigint_members = members
    return arc.read(members[name])


def parse_tsbad_name(name: str) -> dict[str, Any]:
    """``001_NAB_id_1_Facility_tr_1007_1st_2014.csv`` -> source, train length, first anomaly."""
    parts = Path(name).stem.split("_")
    out: dict[str, Any] = {"source": parts[1] if len(parts) > 1 else "", "n_train": 0, "first_anomaly": None}
    for key, field_ in (("tr", "n_train"), ("1st", "first_anomaly")):
        if key in parts:
            i = parts.index(key)
            if i + 1 < len(parts) and parts[i + 1].isdigit():
                out[field_] = int(parts[i + 1])
    return out


def tsbad_case(name: str, raw: bytes, dataset: str) -> Case:
    df = pd.read_csv(io.BytesIO(raw))
    lab = df.pop("Label").astype(int).astype(bool)
    df = df.apply(pd.to_numeric, errors="coerce")
    if df.shape[1] == 1:
        df.columns = ["value"]
    meta = parse_tsbad_name(name)
    n_train = max(int(meta["n_train"]), 10)
    first = int(lab.to_numpy().argmax()) if lab.any() else len(lab)
    # 63 of the 598 listed files put the first anomaly inside the ``_tr_`` prefix.
    # Fit only on the clean part before it; with under MIN_CLEAN_TRAIN clean samples, fit on the
    # prefix as TSB-AD does and score the whole series, so no labelled anomaly is dropped.
    contaminated = first < n_train
    if contaminated and first >= MIN_CLEAN_TRAIN:
        n_train = eval_start = first
    else:
        eval_start = 0 if contaminated else n_train
    df.index = lab.index = _untimed_index(len(df))
    return Case(dataset, Path(name).stem, df.iloc[:n_train], df, lab,
                {**meta, "n_train": eval_start, "n_fit": n_train, "contaminated_train": contaminated,
                 "untimed": True})


def load_tsbad(variant: str = "U", split: str = "Eva", cache: str | None = None, limit: int | None = None,
               sources: list[str] | None = None) -> Iterator[Case]:
    """TSB-AD-U or TSB-AD-M, ``split`` "Eva" (report) or "Tuning" (choose defaults).

    Each file's train prefix (``_tr_N_``) is used for fitting and calibration;
    metrics are computed after it.
    """
    variant = variant.upper()
    lst = _fetch(f"{TSBAD_RAW}/TSB-AD-{variant}-{split}.csv", cache_dir(cache) / "tsbad" / f"{variant}-{split}.csv")
    names = pd.read_csv(io.BytesIO(lst))["file_name"].tolist()
    if sources:
        names = [n for n in names if parse_tsbad_name(n)["source"] in set(sources)]
    arc = _tsbad_archive(variant, cache)
    ds = f"tsbad_{variant.lower()}" + ("_tuning" if split.lower().startswith("tun") else "")
    for name in names[:limit]:
        yield tsbad_case(name, _archive_read(arc, name), ds)


def parse_ucr_name(name: str) -> dict[str, Any]:
    """``001_UCR_Anomaly_DISTORTED1sddb40_35000_52000_52620.txt`` -> train end, anomaly start/end."""
    parts = Path(name).stem.split("_")
    tail = [int(p) for p in parts[-3:]]
    return {"n_train": tail[0], "anomaly_start": tail[1], "anomaly_end": tail[2], "series": "_".join(parts[3:-3])}


def ucr_case(name: str, raw: bytes) -> Case:
    vals = np.array(raw.decode().split(), dtype=float)
    meta = parse_ucr_name(name)
    idx = _untimed_index(len(vals))
    df = pd.DataFrame({"value": vals}, index=idx)
    lab = pd.Series(False, index=idx)
    lab.iloc[meta["anomaly_start"] - 1: meta["anomaly_end"]] = True  # 1-based, inclusive
    return Case("ucr", Path(name).stem, df.iloc[: meta["n_train"]], df, lab, {**meta, "untimed": True})


def load_ucr(cache: str | None = None, limit: int | None = None) -> Iterator[Case]:
    """UCR Anomaly Archive 2021 (250 series, one anomaly each, train prefix in the file name)."""
    import zipfile

    z = Path(os.environ.get("SIGINT_UCR_ZIP") or cache_dir(cache) / "ucr" / "UCR_Anomaly_2021.zip")
    if not z.exists():
        _download(UCR_ZIP, z)
    arc = zipfile.ZipFile(z)
    # the archive also ships a copy of series 170 under introducingMERLIN/: keep one file per name
    members: dict[str, str] = {}
    for m in arc.namelist():
        base = Path(m).name
        if "_UCR_Anomaly_" in base and base.endswith(".txt") and ("UCR_Anomaly_FullData/" in m or base not in members):
            members[base] = m
    names = [members[k] for k in sorted(members)]
    for m in names[:limit]:
        yield ucr_case(Path(m).name, arc.read(m))


LOADERS = {
    "nab": load_nab, "skab": load_skab, "tep": load_tep, "synthetic": load_synthetic,
    "tsbad_u": lambda cache=None, limit=None: load_tsbad("U", "Eva", cache, limit),
    "tsbad_u_tuning": lambda cache=None, limit=None: load_tsbad("U", "Tuning", cache, limit),
    "tsbad_m": lambda cache=None, limit=None: load_tsbad("M", "Eva", cache, limit),
    "tsbad_m_tuning": lambda cache=None, limit=None: load_tsbad("M", "Tuning", cache, limit),
    "ucr": load_ucr,
}

#: public benchmarks, in reporting order; ``synthetic`` is a smoke test and always comes last
PUBLIC_DATASETS = ["tsbad_u", "tsbad_m", "ucr", "tep", "skab", "nab"]
