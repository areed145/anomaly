"""Alarm journal for a production facility, with recurring floods and known root causes."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1

# cause -> ordered cascade of (tag, delay seconds after the root, priority); the first is the root alarm
_CASCADES: dict[str, list[tuple[str, float, str]]] = {
    "K101_trip": [("K-101.TRIP", 0, "high"), ("K-101.SPEED.LO", 4, "high"), ("V-100.PRESS.HI", 40, "high"),
                  ("FLARE.FLOW.HI", 55, "medium"), ("V-100.PRESS.HIHI", 95, "high"), ("PSV-100.OPEN", 110, "high"),
                  ("K-102.SUCT.PRESS.HI", 130, "medium"), ("K-102.LOAD.HI", 150, "medium"),
                  ("V-200.LEVEL.HI", 180, "medium"), ("FLARE.KO.LEVEL.HI", 210, "medium"),
                  ("WELLS.HDR.PRESS.HI", 240, "medium"), ("FIC-300.DEV", 260, "low"), ("TIC-310.DEV", 290, "low"),
                  ("GL-COMP.SUCT.PRESS.HI", 300, "medium"), ("FIC-301.DEV", 320, "low"),
                  ("SALES.FLOW.LO", 360, "high"), ("K-102.DISCH.TEMP.HI", 420, "medium"),
                  ("FLARE.FLOW.HIHI", 450, "high")],
    "power_dip": [("MCC-2.UNDERVOLT", 0, "high"), ("P-201A.TRIP", 2, "high"), ("P-201B.TRIP", 3, "high"),
                  ("P-305.TRIP", 3, "high"), ("FIC-201.LO", 20, "medium"), ("LIC-210.HI", 70, "medium"),
                  ("FIC-305.LO", 25, "medium"), ("V-210.LEVEL.HIHI", 160, "high"), ("WATER.INJ.FLOW.LO", 60, "medium"),
                  ("WATER.INJ.PRESS.LO", 75, "medium"), ("T-400.LEVEL.HI", 300, "low"), ("P-201A.AUTOSTART.FAIL", 30,
                                                                                         "high"),
                  ("CHEM.INJ.FLOW.LO", 90, "low"), ("AIRCOMP.PRESS.LO", 120, "high")],
    # the root is a stuck level valve - no alarm of its own; the first alarm is a consequence
    "lv100_stuck": [("V-100.LEVEL.HI", 0, "medium"), ("V-100.LEVEL.HIHI", 240, "high"),
                    ("K-101.SCRUBBER.LEVEL.HI", 300, "high"), ("K-101.SCRUBBER.LEVEL.HIHI", 380, "high"),
                    ("K-101.TRIP", 400, "high"), ("K-101.SPEED.LO", 404, "high"), ("V-100.PRESS.HI", 450, "high"),
                    ("FLARE.FLOW.HI", 460, "medium"), ("V-100.PRESS.HIHI", 500, "high"), ("PSV-100.OPEN", 515, "high"),
                    ("K-102.SUCT.PRESS.HI", 530, "medium"), ("SALES.FLOW.LO", 700, "high"),
                    ("WATER.TREAT.OIL.HI", 520, "medium"), ("FLARE.KO.LEVEL.HI", 560, "medium"),
                    ("K-102.LOAD.HI", 580, "medium"), ("WELLS.HDR.PRESS.HI", 600, "medium")],
}
_NUISANCE = ["TI-501.HI", "PI-777.LO", "LI-650.HI", "AI-901.H2S.HI", "FI-430.LO", "TI-502.HI", "ZSO-120.MISMATCH"]
_BACKGROUND = [f"{a}-{n}.{s}" for a in ("PI", "TI", "LI", "FI") for n in range(400, 430) for s in ("HI", "LO")]


def alarm_journal(days_: float = 28, seed: int = 5, start: str = "2026-09-01") -> Scenario:
    """Facility alarm journal (``meta["log"]``: timestamp, tag, priority, end) plus 1-minute process data
    (``data``) for the tags involved in the level-valve failure.

    Floods (truth ``kind="fault"``, ``tags`` = the root):

    * ``K101_trip`` x3 - compressor trip; the trip alarm is first and is the root.
    * ``power_dip`` x2 - MCC undervoltage trips several pumps at once.
    * ``lv100_stuck`` x2 - separator level valve sticks closed. **No alarm for the root**: the first alarm is
      ``V-100.LEVEL.HI``; the process data shows ``LV-100.op`` stuck while ``V-100.level`` climbs ~10 minutes
      earlier.

    Background: chattering / nuisance alarms (``_NUISANCE`` tags, the top bad actors), random single alarms, and
    cascades with jittered delays and occasional missing members (real floods are never identical).
    """
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp(start)
    end = t0 + pd.Timedelta(days=days_)
    tr = _Truth()
    rows: list[dict] = []
    plan = [("K101_trip", 3.3), ("power_dip", 6.6), ("lv100_stuck", 9.4), ("K101_trip", 13.1), ("power_dip", 17.8),
            ("lv100_stuck", 21.25), ("K101_trip", 25.6)]
    for k, (cause, day) in enumerate(plan):
        ts = t0 + pd.Timedelta(days=day) + pd.Timedelta(minutes=int(rng.integers(0, 600)))
        cas = _CASCADES[cause]
        root = "LV-100.op" if cause == "lv100_stuck" else cas[0][0]
        for tag, delay, pri in cas:
            if tag != cas[0][0] and rng.random() < 0.1:
                continue  # sometimes an alarm doesn't come in (shelved, already active)
            at = ts + pd.Timedelta(seconds=delay * rng.uniform(0.8, 1.25) + rng.uniform(0, 3))
            rows.append({"timestamp": at, "tag": tag, "priority": pri,
                         "end": at + pd.Timedelta(minutes=float(rng.uniform(5, 90)))})
            if rng.random() < 0.25:  # some flood alarms chatter
                for _ in range(int(rng.integers(1, 4))):
                    at = at + pd.Timedelta(seconds=float(rng.uniform(20, 90)))
                    rows.append({"timestamp": at, "tag": tag, "priority": pri,
                                 "end": at + pd.Timedelta(seconds=float(rng.uniform(5, 40)))})
        tr.add(f"flood_{k + 1}_{cause}", "fault", cause, [root], ts - (pd.Timedelta("12min") if cause ==
                                                                        "lv100_stuck" else pd.Timedelta(0)),
               ts + pd.Timedelta(minutes=12), f"{cause.replace('_', ' ')}: root {root}")
    # nuisance: chattering tags
    for tag in _NUISANCE:
        rate = rng.uniform(3, 10)  # bursts per day
        t = t0
        while True:
            t = t + pd.Timedelta(hours=float(rng.exponential(24 / rate)))
            if t >= end:
                break
            for _ in range(int(rng.integers(1, 5))):
                rows.append({"timestamp": t, "tag": tag, "priority": "low",
                             "end": t + pd.Timedelta(seconds=float(rng.uniform(2, 30)))})
                t = t + pd.Timedelta(seconds=float(rng.uniform(10, 50)))
    # background singles
    n_bg = int(days_ * 40)
    for _ in range(n_bg):
        at = t0 + pd.Timedelta(seconds=float(rng.uniform(0, days_ * 86400)))
        rows.append({"timestamp": at, "tag": str(rng.choice(_BACKGROUND)), "priority": str(rng.choice(
            ["low", "medium", "high"], p=[0.6, 0.3, 0.1])), "end": at + pd.Timedelta(minutes=float(rng.uniform(1, 60)))})
    log = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    # process data for the level-valve failure (and normal operation elsewhere)
    idx = pd.date_range(t0, end, freq="1min", inclusive="left").as_unit("ns")
    n = len(idx)
    level = 50 + ar1(n, 0.95, 1.2, rng)
    op = 45 + ar1(n, 0.98, 3, rng)
    inflow = 1000 + ar1(n, 0.995, 20, rng)
    press = 250 + ar1(n, 0.99, 2, rng)
    speed = 9000 + ar1(n, 0.99, 15, rng)
    for e in tr.rows:
        i0 = idx.searchsorted(e["start"])
        if e["type"] == "lv100_stuck":
            stuck_at = op[i0]
            j = np.arange(i0, min(i0 + 60, n))
            op[j] = stuck_at
            level[j] = level[i0] + np.minimum((j - i0) * 2.2, 48)
            k1 = idx.searchsorted(e["start"] + pd.Timedelta("19min"))
            speed[k1: k1 + 120] = 0
            press[k1: k1 + 60] += np.linspace(0, 40, len(press[k1: k1 + 60]))
        elif e["type"] == "K101_trip":
            speed[i0: i0 + 120] = 0
            press[i0: i0 + 60] += np.linspace(0, 40, len(press[i0: i0 + 60]))
    data = pd.DataFrame({"V-100.level": level, "LV-100.op": op, "V-100.inflow": inflow, "V-100.press": press,
                         "K-101.speed": speed}, index=idx).round(3)
    return Scenario("alarm_journal", data, tr.frame(), {c: c for c in data.columns},
                    {"log": log, "train_end": t0 + pd.Timedelta(days=2)})
