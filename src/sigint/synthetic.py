"""Synthetic oil & gas style data with labelled anomalies, for tests, demos and tuning.

* :func:`make_compressor` - high-rate multivariate compressor data with physics-
  linked tags, redundant transmitters, a daily ambient cycle, a planned
  shutdown, and injected faults (spike, stuck sensor, transmitter drift,
  process fault that breaks a relationship).
* :func:`make_well_daily` - daily well production with hyperbolic decline,
  shut-ins, a sudden rate loss and water breakthrough.
* :func:`compress` - PI-style exception/deadband compression to turn a regular
  signal into an irregular one.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def compress(s: pd.Series, deadband: float, max_interval: str | None = "1h") -> pd.Series:
    """Keep a sample only when it moved more than ``deadband`` from the last kept value
    (or ``max_interval`` elapsed) - like PI exception reporting. Produces irregular data."""
    v = s.to_numpy(dtype=float)
    t = s.index.as_unit("ns").asi8
    keep = np.zeros(len(v), bool)
    last_v, last_t = None, None
    mi = pd.Timedelta(max_interval).value if max_interval else None
    for i in range(len(v)):
        if not np.isfinite(v[i]):
            continue
        if last_v is None or abs(v[i] - last_v) > deadband or (mi is not None and t[i] - last_t >= mi):
            keep[i] = True
            last_v, last_t = v[i], t[i]
    keep[-1] = True
    return s[keep]


def make_compressor(hours: float = 72, freq: str = "10s", seed: int = 0, start: str = "2026-01-01",
                    anomalies: bool = True) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """Return ``(data, labels, events)``.

    Faults are all after 50 % of the record, so the first half (which contains
    a full daily cycle and a planned shutdown) can be used for training.
    ``data`` columns: speed, suction_p, discharge_p_a, discharge_p_b (redundant
    transmitters), suction_t, discharge_t, flow, vibration. ``labels`` is a
    boolean frame (same index) marking anomalous samples per tag plus ``any``.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(hours=hours) / pd.Timedelta(freq)), freq=freq)
    n = len(idx)
    hrs = (idx - idx[0]).total_seconds().to_numpy() / 3600
    # load profile: random setpoint changes, smoothed
    sp = np.repeat(rng.uniform(850, 1150, size=n // 1000 + 1), 1000)[:n]
    speed = pd.Series(sp).ewm(span=60).mean().to_numpy() + rng.normal(0, 3, n)
    ambient = 25 + 8 * np.sin(2 * np.pi * (hrs - 9) / 24)
    suction_p = 300 + 0.6 * (ambient - 25) + np.cumsum(rng.normal(0, 0.02, n)) + rng.normal(0, 0.8, n)
    ratio = 1.0 + 2.2 * (speed / 1000) ** 2
    discharge_true = suction_p * ratio
    suction_t = ambient + 5 + rng.normal(0, 0.3, n)
    k = 1.28
    discharge_t = (suction_t + 273.15) * ratio ** ((k - 1) / k) - 273.15 + rng.normal(0, 0.5, n)
    flow = 12.0 * speed / 1000 * (suction_p / 300) + rng.normal(0, 0.1, n)
    vibration = 2.0 + 0.002 * (speed - 1000) + np.abs(rng.normal(0, 0.15, n))

    data = pd.DataFrame({
        "speed": speed,
        "suction_p": suction_p,
        "discharge_p_a": discharge_true + rng.normal(0, 1.5, n),
        "discharge_p_b": 0.995 * discharge_true + 3 + rng.normal(0, 2.0, n),
        "suction_t": suction_t,
        "discharge_t": discharge_t,
        "flow": flow,
        "vibration": vibration,
    }, index=idx)
    labels = pd.DataFrame(False, index=idx, columns=data.columns)
    events: list[dict] = []

    # planned shutdown (NOT an anomaly - should be masked by an operating condition)
    sd = slice(int(n * 0.40), int(n * 0.43))
    data.iloc[sd, data.columns.get_loc("speed")] = rng.normal(0, 1, sd.stop - sd.start).clip(0)
    for c in ("discharge_p_a", "discharge_p_b"):
        data.iloc[sd, data.columns.get_loc(c)] = data["suction_p"].iloc[sd] + rng.normal(0, 1, sd.stop - sd.start)
    data.iloc[sd, data.columns.get_loc("flow")] = rng.normal(0, 0.05, sd.stop - sd.start)
    data.iloc[sd, data.columns.get_loc("discharge_t")] = data["suction_t"].iloc[sd] + 3
    data.iloc[sd, data.columns.get_loc("vibration")] = np.abs(rng.normal(0, 0.05, sd.stop - sd.start))

    if anomalies:
        def mark(tag: str, a: int, b: int, kind: str):
            labels.iloc[a:b, labels.columns.get_loc(tag)] = True
            events.append({"tag": tag, "type": kind, "start": idx[a], "end": idx[b - 1]})

        # 1. vibration spikes (bearing impact)
        for f in (0.52, 0.53):
            i = int(n * f)
            data.iloc[i:i + 3, data.columns.get_loc("vibration")] += 4.0
            mark("vibration", i, i + 3, "spike")
        # 2. stuck suction temperature transmitter for ~3h
        a = int(n * 0.60)
        b = a + int(pd.Timedelta("3h") / pd.Timedelta(freq))
        data.iloc[a:b, data.columns.get_loc("suction_t")] = data["suction_t"].iloc[a]
        mark("suction_t", a, b, "stuck")
        # 3. transmitter B drifts away from A (calibration drift)
        a, b = int(n * 0.66), int(n * 0.80)
        data.iloc[a:b, data.columns.get_loc("discharge_p_b")] += np.linspace(0, 40, b - a)
        mark("discharge_p_b", a + int((b - a) * 0.15), b, "drift")
        # 4. valve fault: discharge temp rises without a matching ratio change
        a, b = int(n * 0.85), int(n * 0.89)
        data.iloc[a:b, data.columns.get_loc("discharge_t")] += np.linspace(4, 15, b - a)
        mark("discharge_t", a, b, "process_fault")
        # 5. flow meter level shift (fouled meter)
        a, b = int(n * 0.93), int(n * 0.96)
        data.iloc[a:b, data.columns.get_loc("flow")] *= 0.8
        mark("flow", a, b, "level_shift")

    labels["any"] = labels.any(axis=1)
    return data, labels, events


def make_well_daily(days: int = 730, seed: int = 1, start: str = "2024-01-01",
                    anomalies: bool = True) -> tuple[pd.DataFrame, pd.DataFrame, list[dict]]:
    """Daily oil/gas/water rates and pressures for one well with decline, shut-ins and faults."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days, freq="D")
    t = np.arange(days)
    qi, di, b = 800.0, 0.004, 0.9
    oil = qi / (1 + b * di * t) ** (1 / b) * np.exp(rng.normal(0, 0.04, days))
    gor = 1.2 + 0.0004 * t
    gas = oil * gor * np.exp(rng.normal(0, 0.03, days))
    wc = 0.2 + 0.0002 * t
    water = oil * wc / (1 - wc) * np.exp(rng.normal(0, 0.05, days))
    ftp = 150 + 0.25 * oil + rng.normal(0, 4, days)
    casing = ftp + 80 + rng.normal(0, 3, days)
    df = pd.DataFrame({"oil": oil, "gas": gas, "water": water, "ftp": ftp, "casing_p": casing}, index=idx)
    labels = pd.DataFrame(False, index=idx, columns=df.columns)
    events: list[dict] = []
    # shut-ins (planned workovers): rates 0
    for s in (120, 400):
        df.iloc[s:s + 5, :3] = 0.0
    if anomalies:
        a = 250
        df.iloc[a:a + 20, df.columns.get_loc("oil")] *= 0.55  # sudden rate loss (e.g. ESP issue)
        labels.iloc[a:a + 20, labels.columns.get_loc("oil")] = True
        events.append({"tag": "oil", "type": "rate_loss", "start": idx[a], "end": idx[a + 19]})
        a = 560
        df.iloc[a:, df.columns.get_loc("water")] *= np.linspace(1, 3, days - a)
        labels.iloc[a + 10:, labels.columns.get_loc("water")] = True
        events.append({"tag": "water", "type": "water_breakthrough", "start": idx[a + 10], "end": idx[-1]})
    labels["any"] = labels.any(axis=1)
    return df, labels, events
