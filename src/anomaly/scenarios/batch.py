"""Jacketed batch reactor: charge, heat, react, cool, discharge. Built for the batch-process example."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth

PHASES = {1: "charge", 2: "heat", 3: "react", 4: "cool", 5: "discharge"}


def batch_reactor(n_batches: int = 60, freq: str = "30s", seed: int = 13, start: str = "2026-05-04") -> Scenario:
    """A jacketed, stirred batch reactor running one recipe (two grades), 30-second data.

    Tags: ``B.batch_id`` (``"B0001"``..., ``""`` when idle), ``B.phase`` (1 charge, 2 heat, 3 react, 4 cool,
    5 discharge, 0 idle), ``R.temp`` (F), ``R.pressure`` (psig), ``R.level`` (%), ``J.temp`` (F, jacket),
    ``J.valve`` (% steam / cooling valve), ``A.power`` (kW, agitator; rises with viscosity as the reaction
    proceeds). ``meta["quality"]`` has the end-of-batch lab viscosity per batch (spec 900-1100 cP).

    Truth (one row per affected batch)
    ----------------------------------
    * ``grade_change`` (operational) from batch 25: grade B, hold at 185 F instead of 180 F (new reference).
    * ``bad_feed`` (fault) batch 18: off-spec raw material, weak exotherm, the reaction runs long, quality low.
    * ``jacket_fouling`` (fault) batches 32-60: jacket heat transfer falls 1.5 % per batch: heat-up takes
      longer and the steam valve opens wider every batch. No single batch is out of its envelope until late.
    * ``overshoot`` (fault) batch 41: temperature controller retuned badly; 12 F overshoot into the react phase.
    * ``level_stuck`` (data) batch 50: level transmitter frozen through charge and heat.
    * ``agitator_wear`` (fault) batch 55: agitator gearbox: power noisy and 8 % high through the batch.
    """
    rng = np.random.default_rng(seed)
    dt = pd.Timedelta(freq).total_seconds()
    t0 = pd.Timestamp(start)
    tr = _Truth()
    frames, quality = [], {}
    t = t0
    ua = 1.0
    for i in range(1, n_batches + 1):
        bid = f"B{i:04d}"
        grade_b = i >= 25
        hold = 185.0 if grade_b else 180.0
        if i >= 32:
            ua = 1.0 - 0.015 * (i - 31)
        feed_bad = i == 18
        k_rx = (0.55 if feed_bad else 1.0) * rng.normal(1.0, 0.03)
        # ---- phase lengths (seconds) and signals, built phase by phase
        rows = []
        # idle gap before the batch
        gap = int(rng.uniform(25, 50) * 60 / dt)
        for _ in range(gap):
            rows.append((0, "", 75.0, 0.0, 2.0, 75.0, 0.0, 0.0))
        # 1 charge: level 0 -> 78 % in ~40 min
        n1 = int(rng.normal(40, 2) * 60 / dt)
        lvl_end = 78 + rng.normal(0, 0.8)
        temp = 72 + rng.normal(0, 1.5)
        for j in range(n1):
            f = (j + 1) / n1
            rows.append((1, bid, temp + 1 * f, 0.5 + 0.5 * f, lvl_end * f, 76.0, 0.0, 4 + 10 * f))
        # 2 heat: steam to the jacket until hold - 2
        T, J = temp + 1, 250.0
        tjac_sp = 320.0
        valve_tuning = 1.0
        n = 0
        while T < hold - 2 and n < int(6 * 3600 / dt):
            valve = min(100.0, 65 + 0.9 * (hold - T)) * valve_tuning
            J = J + (tjac_sp * valve / 100 + 80 * (1 - valve / 100) - J) * dt / 300
            T = T + ua * 0.0105 * (J - T) * dt / 60 * (78 / max(lvl_end, 1))
            rows.append((2, bid, T, 0.5 + 0.02 * (T - 72), lvl_end, J, valve, 14.0))
            n += 1
        # 3 react: hold, exotherm decays; conversion drives viscosity -> agitator power
        overshoot = 12.0 if i == 41 else 0.0
        conv = 0.0
        n3 = 0
        while conv < 0.97 and n3 < int(8 * 3600 / dt):
            rate = 0.0095 * k_rx * (1 - conv) * np.exp(0.03 * (T - 180)) * dt / 30
            conv = min(conv + rate, 1.0)
            exo = 260 * rate / (dt / 30)
            target = hold + overshoot * np.exp(-n3 * dt / 1500)
            T = T + (target - T) * 0.08 + exo * 0.02 + rng.normal(0, 0.15)
            valve = float(np.clip(30 + 4 * (target - T) - 40 * exo / 260 / max(ua, 0.3), 0, 100))
            J = 0.97 * J + 0.03 * (hold + 15 + 0.6 * valve)
            power = 14 + 22 * conv ** 1.5
            rows.append((3, bid, T, 2.0 + 0.04 * (T - 72) + 3 * exo / 260, lvl_end, J, valve, power))
            n3 += 1
        visc = 1000 * (conv / 0.97) ** 3 * rng.normal(1.0, 0.025) * (0.82 if feed_bad else 1.0)
        # 4 cool: cooling water to the jacket until 110 F
        while T > 110:
            J = 0.95 * J + 0.05 * 70
            T = T + ua * 0.006 * (J - T) * dt / 60
            rows.append((4, bid, T, max(0.5, 0.5 + 0.02 * (T - 72)), lvl_end, J, 100.0, 36.0 - 0.02 * (180 - T)))
        # 5 discharge: level falls in ~30 min
        n5 = int(rng.normal(30, 2) * 60 / dt)
        for j in range(n5):
            f = 1 - (j + 1) / n5
            rows.append((5, bid, T - 2 * (1 - f), 0.5, lvl_end * f, J, 0.0, 36.0 * f + 2))
        a = np.array([r[2:] for r in rows], float)
        idx = pd.date_range(t, periods=len(rows), freq=freq)
        fr = pd.DataFrame({"B.batch_id": [r[1] for r in rows], "B.phase": [r[0] for r in rows],
                           "R.temp": a[:, 0], "R.pressure": a[:, 1], "R.level": a[:, 2], "J.temp": a[:, 3],
                           "J.valve": a[:, 4], "A.power": a[:, 5]}, index=idx)
        active = fr["B.phase"] > 0
        bs, be = fr.index[active.argmax()], fr.index[-1]
        if i == 55:
            fr.loc[active, "A.power"] = fr.loc[active, "A.power"] * 1.08 + rng.normal(0, 1.2, active.sum())
            tr.add("agitator_wear", "fault", "mechanical", ["A.power"], bs, be,
                   f"{bid}: agitator gearbox wear, power noisy and 8 % high.")
        if i == 50:
            m = fr["B.phase"].isin([1, 2])
            fr.loc[m, "R.level"] = 0.0
            tr.add("level_stuck", "data", "frozen", ["R.level"], fr.index[m.argmax()], fr.index[m][-1],
                   f"{bid}: level transmitter frozen at 0 through charge and heat.")
        if feed_bad:
            tr.add("bad_feed", "fault", "raw_material", ["R.temp", "A.power"], bs, be,
                   f"{bid}: off-spec raw material; weak exotherm, long reaction, viscosity low.")
        if i == 41:
            tr.add("overshoot", "fault", "control", ["R.temp", "J.valve"], bs, be,
                   f"{bid}: temperature controller overshoot of 12 F into the react phase.")
        if i >= 32:
            tr.add(f"jacket_fouling_{i}", "fault", "fouling", ["J.valve", "R.temp"], bs, be,
                   f"{bid}: jacket fouling (heat transfer {ua:.0%} of clean).")
        if i == 25:
            tr.add("grade_change", "operational", "recipe", ["R.temp"], bs, be,
                   f"{bid}: first batch of grade B (hold 185 F).")
        quality[bid] = visc
        frames.append(fr)
        t = idx[-1] + pd.Timedelta(freq)
    df = pd.concat(frames)
    num = ["R.temp", "R.pressure", "R.level", "J.temp", "J.valve", "A.power"]
    noise = {"R.temp": 0.3, "R.pressure": 0.05, "R.level": 0.3, "J.temp": 0.8, "J.valve": 0.6, "A.power": 0.4}
    for c in num:
        df[c] = (df[c] + rng.normal(0, noise[c], len(df))).round(3)
    df.loc[df["B.batch_id"] == "B0050", "R.level"] = df.loc[df["B.batch_id"] == "B0050", "R.level"].where(
        ~df.loc[df["B.batch_id"] == "B0050", "B.phase"].isin([1, 2]), 0.0)
    tags = {"B.batch_id": "batch id", "B.phase": "phase (1 charge, 2 heat, 3 react, 4 cool, 5 discharge)",
            "R.temp": "reactor temperature, F", "R.pressure": "reactor pressure, psig", "R.level": "level, %",
            "J.temp": "jacket temperature, F", "J.valve": "jacket valve, %", "A.power": "agitator power, kW"}
    meta = {"phases": PHASES, "quality": pd.Series(quality, name="viscosity_cP"), "quality_spec": (900, 1100),
            "grade_b_from": 25, "reference_a": [f"B{i:04d}" for i in range(1, 16)],
            "reference_b": [f"B{i:04d}" for i in range(25, 31)]}
    return Scenario("batch_reactor", df, tr.frame(), tags, meta)
