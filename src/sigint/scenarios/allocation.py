"""Production allocation: well tests + facility meters -> allocated daily volumes."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1
from .wells import arps


def allocation(n_wells: int = 12, days_: int = 365, seed: int = 5, start: str = "2026-01-01") -> Scenario:
    """A battery of wells allocated from a facility oil/gas/water meter by well-test proration.

    Columns: ``FAC.oil_meter, FAC.gas_meter, FAC.water_meter, FAC.oil_theoretical, FAC.proration_oil``,
    and per well ``Wnn.oil_alloc, Wnn.gas_alloc, Wnn.water_alloc, Wnn.hours_on, Wnn.tubing_p``.
    ``meta["tests"]`` is the well-test table (well, date, oil, gas, water).

    Allocation used: theoretical_i = last_test_i * hours_on_i / 24;
    allocated_i = theoretical_i * meter / sum(theoretical).

    Truth
    -----
    * ``W05_stale_test``     (data) W05 is not re-tested after day 150 while it declines fast ->
      it is over-allocated and everyone else under-allocated; proration factor drifts down.
    * ``oil_meter_drift``    (data) facility oil meter reads high, +6 % ramp over days 200-260.
    * ``W09_downtime_missed``(data) W09 shut in days 220-235 (tubing pressure builds) but
      hours_on was not entered -> still allocated.
    * ``W03_bad_test``       (data) W03 test on day 300 keyed at 2x.
    * ``water_meter_outage`` (data) facility water meter reads 0 for days 310-315.
    * ``W11_workover``       (operational) W11 down 5 days then back with a higher rate and a new test.
    Training-safe: first 120 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=days_, freq="D")
    n, t = days_, np.arange(days_, dtype=float)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    wells = [f"W{w:02d}" for w in range(1, n_wells + 1)]
    true = {}
    hours = {}
    tp = {}
    for w in wells:
        qi = rng.uniform(80, 400)
        di = 2.5 if w == "W05" else rng.uniform(0.4, 1.0)
        q = arps(t + rng.uniform(100, 700), qi, di, rng.uniform(0.5, 1.0))
        h = np.where(rng.random(n) < 0.03, rng.choice([0, 8, 16], n), 24.0)
        if w == "W11":
            h[180:185] = 0
            q = np.where(t >= 185, q * 1.6, q)
        q = q * h / 24 * np.exp(ar1(n, 0.5, 0.05, rng))
        true_h = h.copy()
        if w == "W09":
            true_h[220:236] = 0
            q[220:236] = 0
        true[w] = {"oil": q, "gas": q * rng.uniform(0.8, 2.5) * np.exp(ar1(n, 0.5, 0.05, rng)),
                   "water": q * rng.uniform(0.3, 3.0) * np.exp(ar1(n, 0.5, 0.05, rng))}
        hours[w] = h  # reported hours (W09's downtime missing)
        tp[w] = 150 + 0.4 * q + ar1(n, 0.8, 5, rng) + np.where(true_h == 0, 300, 0)
    tr.add("W11_workover", "operational", "workover", ["W11.oil_alloc"], at(180), at(185),
           "W11 workover: 5 days down, back at +60 % with a fresh well test.")
    tr.add("W09_downtime_missed", "data", "downtime_missed", ["W09.oil_alloc", "W09.tubing_p", "W09.hours_on"],
           at(220), at(235), "W09 shut in (tubing pressure built) but hours_on not entered; still allocated.")

    # well tests: monthly per well, staggered
    tests = []
    for i, w in enumerate(wells):
        for day in range(5 + 2 * i, n, 30):
            if w == "W05" and day > 150:
                continue
            if w == "W11" and 180 <= day < 186:
                continue
            if true[w]["oil"][day] <= 0:
                continue
            f = 2.0 if (w == "W03" and 295 <= day <= 320) else 1.0
            tests.append({"well": w, "date": idx[day], "oil": true[w]["oil"][day] * 24 / max(hours[w][day], 1) * f,
                          "gas": true[w]["gas"][day] * 24 / max(hours[w][day], 1),
                          "water": true[w]["water"][day] * 24 / max(hours[w][day], 1)})
        if w == "W11":
            tests.append({"well": w, "date": idx[186], "oil": true[w]["oil"][190] * 24 / 24,
                          "gas": true[w]["gas"][190], "water": true[w]["water"][190]})
    tests = pd.DataFrame(tests).sort_values(["well", "date"]).reset_index(drop=True)
    w03 = tests[(tests.well == "W03") & (tests.date >= at(295)) & (tests.date <= at(320))]
    tr.add("W03_bad_test", "data", "bad_test", ["W03.oil_alloc"], w03.date.min(), w03.date.min() + pd.Timedelta(days=29),
           "W03 well test keyed at 2x; W03 over-allocated until the next test.")
    tr.add("W05_stale_test", "data", "stale_test", ["W05.oil_alloc", "FAC.proration_oil"], at(180), at(n - 1),
           "W05 not re-tested after day 150 while declining fast; over-allocated, proration factor drifts.")

    # facility meters
    oil_true = sum(true[w]["oil"] for w in wells)
    gas_true = sum(true[w]["gas"] for w in wells)
    water_true = sum(true[w]["water"] for w in wells)
    drift = 1 + 0.06 * np.clip((t - 200) / 60, 0, 1) * (t <= 290)
    tr.add("oil_meter_drift", "data", "meter_drift", ["FAC.oil_meter", "FAC.proration_oil"], at(200), at(290),
           "Facility oil meter drifts high (+6 % by day 260), recalibrated day 290.")
    oil_meter = oil_true * drift * np.exp(rng.normal(0, 0.005, n))
    gas_meter = gas_true * np.exp(rng.normal(0, 0.008, n))
    water_meter = water_true * np.exp(rng.normal(0, 0.01, n))
    water_meter[310:316] = 0
    tr.add("water_meter_outage", "data", "meter_outage", ["FAC.water_meter"], at(310), at(315),
           "Facility water meter reads zero for 6 days.")

    # allocation with the last available test
    cols: dict[str, np.ndarray] = {}
    theo = {}
    for p in ("oil", "gas", "water"):
        theo[p] = {}
        for w in wells:
            tw = tests[tests.well == w].set_index("date")[p]
            last = tw.reindex(idx, method="ffill").bfill().to_numpy()
            theo[p][w] = last * hours[w] / 24
    meters = {"oil": oil_meter, "gas": gas_meter, "water": water_meter}
    for p in ("oil", "gas", "water"):
        tot = sum(theo[p].values())
        factor = meters[p] / np.where(tot > 0, tot, np.nan)
        for w in wells:
            cols[f"{w}.{p}_alloc"] = theo[p][w] * factor
        if p == "oil":
            cols["FAC.oil_theoretical"] = tot
            cols["FAC.proration_oil"] = factor
        cols[f"FAC.{p}_meter"] = meters[p]
    for w in wells:
        cols[f"{w}.hours_on"] = hours[w]
        cols[f"{w}.tubing_p"] = tp[w]
    df = pd.DataFrame(cols, index=idx).round(3)
    tags = {c: c for c in df.columns}
    truth_vol = pd.DataFrame({f"{w}.oil_true": true[w]["oil"] for w in wells}, index=idx)
    return Scenario("allocation", df, tr.frame(), tags,
                    {"train_end": at(120), "tests": tests, "wells": wells, "true_oil": truth_vol})
