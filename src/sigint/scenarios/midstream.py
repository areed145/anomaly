"""Gas transmission pipeline: line pack, nominations and offtake constraints."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, lag, window


def pipeline_linepack(days_: float = 21, freq: str = "5min", seed: int = 9, start: str = "2026-01-05") -> Scenario:
    """A 60-mile gas transmission segment with two receipts and three deliveries.

    Receipts: ``R1`` (inlet compressor station), ``R2`` (mid-line). Deliveries: ``D1`` (industrial,
    flat), ``D2`` (power plant, dispatch-driven), ``D3`` (city gate, temperature-driven). Each has
    ``.flow`` and ``.nom`` (hourly nomination, MMscfd). Pressures ``P.inlet, P.mlv1, P.mlv2, P.outlet``
    (psig), ``T.ambient``, ``LP.linepack`` (MMscf, SCADA calc), ``STN.units_running``, ``STN.recycle``.
    MAOP 1000 psig; minimum delivery pressure at the city gate 500 psig.

    Truth
    -----
    * ``station_trip``        (fault) one inlet unit trips for 2 h: receipts drop, line pack draws down.
    * ``D2_offtake_constraint`` (fault) power-plant delivery valve restricted: D2 at 40 % of nomination for
      10 h - line pack builds, pressures climb toward MAOP, the station is forced into recycle.
    * ``cold_snap_drawdown``  (fault) city-gate demand 45 % above nomination for 36 h: line pack and
      outlet pressure fall toward the minimum delivery pressure.
    * ``leak_mlv1_mlv2``      (fault) 2.5 MMscfd leak between MLV1 and MLV2 from day 15.5: persistent
      imbalance after line-pack correction and a pressure-profile shift.
    * ``R2_meter_drift``      (data) R2 meter reads high, +3 % ramp from day 17: imbalance with *no*
      pressure-profile change (distinguishes it from a leak).
    Training-safe: first 4 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    dt_days = (idx[1] - idx[0]) / pd.Timedelta(days=1)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    hod = (d % 1) * 24
    cold = window(d, 12.0, 13.5, rise=0.2)
    amb = 35 + 10 * np.sin(2 * np.pi * (hod - 15) / 24) - 22 * cold + ar1(n, 0.995, 2, rng)
    # nominations (hourly)
    hourly = np.floor(d * 24)
    d1_nom = np.full(n, 90.0)
    dispatch = np.repeat(rng.choice([40, 80, 120, 150], int(days_ * 24 / 4) + 2), 48)[:n] * ((hod > 6) & (hod < 23))
    d2_nom = np.where(dispatch > 0, dispatch, 15.0)
    d3_nom = 95 + 2.0 * np.clip(55 - (35 + 10 * np.sin(2 * np.pi * (hourly % 24 - 15) / 24)), 0, None)
    r2_nom = np.full(n, 80.0)
    r1_nom = d1_nom + d2_nom + d3_nom - r2_nom
    tr.add("station_trip", "fault", "station_trip", ["R1.flow", "STN.units_running", "LP.linepack"], at(4.5),
           at(4.5 + 2 / 24), "One of three inlet compressor units trips for 2 h.",
           cause="STN.units_running")
    con = window(d, 8.0, 8.0 + 10 / 24)
    tr.add("D2_offtake_constraint", "fault", "offtake_constraint", ["D2.flow", "LP.linepack", "P.inlet", "STN.recycle"],
           at(8.0), at(8.0 + 12 / 24), "Power-plant delivery restricted to 40 % of nomination for 10 h.")
    tr.add("cold_snap_drawdown", "fault", "linepack_drawdown", ["D3.flow", "LP.linepack", "P.outlet"], at(12.0),
           at(13.6), "Cold snap: city-gate demand 45 % above nomination; line pack draws down.")
    leak = (d >= 15.5) * 2.5
    tr.add("leak_mlv1_mlv2", "fault", "leak", ["P.mlv2", "P.outlet", "LP.linepack"], at(15.5), at(days_),
           "2.5 MMscfd leak between MLV1 and MLV2.")
    r2_drift = 1 + 0.03 * np.clip((d - 17) / 3, 0, 1)
    tr.add("R2_meter_drift", "data", "meter_drift", ["R2.flow"], at(17), at(days_), "R2 receipt meter drifts +3 % high.")

    units = 3 - window(d, 4.5, 4.5 + 2 / 24)
    d1 = d1_nom + ar1(n, 0.95, 1.5, rng)
    d2 = lag(d2_nom, 4) * (1 - 0.6 * con) + ar1(n, 0.9, 2, rng)
    d3 = lag(d3_nom * (1 + 0.45 * cold), 3) + ar1(n, 0.95, 2, rng)
    r2 = r2_nom + ar1(n, 0.95, 1.5, rng)
    k_lp = 0.42  # MMscf per psi of average pressure
    lp = np.empty(n)
    r1 = np.empty(n)
    recycle = np.empty(n)
    lp_prev = k_lp * 800
    for i in range(n):
        pavg = lp_prev / k_lp
        # station: deliver nomination, limited by units and by MAOP back-off near 1000 psig inlet
        cap = 130 * units[i]
        backoff = np.clip((pavg + 70 - 960) / 40, 0, 1)
        want = r1_nom[i] + 0.15 * (k_lp * 800 - lp_prev)  # gas control packs back toward target
        r1[i] = max(min(want, cap) * (1 - backoff), 0)
        recycle[i] = 100 * backoff + (20 if units[i] < 3 else 0)
        lp_prev = lp_prev + (r1[i] + r2[i] - d1[i] - d2[i] - d3[i] - leak[i]) * dt_days
        lp[i] = lp_prev
    pavg = lp / k_lp
    q_up = r1
    q_mid = r1 + r2 - d1 - leak * 0.5
    q_dn = q_mid - d2
    dp1 = 1.6e-3 * q_up ** 2
    dp2 = 1.8e-3 * q_mid ** 2
    dp3 = 1.5e-3 * np.clip(q_dn, 0, None) ** 2
    p_mlv1 = pavg + (dp1 - dp3) / 3 + 10
    p_in = p_mlv1 + dp1
    p_mlv2 = p_mlv1 - dp2 - 6 * (leak > 0)
    p_out = p_mlv2 - dp3
    noise = {k: ar1(n, 0.9, s, rng) for k, s in [("pi", 1.5), ("p1", 1.5), ("p2", 1.5), ("po", 1.5)]}
    df = pd.DataFrame({
        "R1.flow": r1 + ar1(n, 0.8, 0.8, rng), "R1.nom": r1_nom, "R2.flow": r2 * r2_drift, "R2.nom": r2_nom,
        "D1.flow": d1, "D1.nom": d1_nom, "D2.flow": d2, "D2.nom": d2_nom, "D3.flow": d3, "D3.nom": d3_nom,
        "P.inlet": p_in + noise["pi"], "P.mlv1": p_mlv1 + noise["p1"], "P.mlv2": p_mlv2 + noise["p2"],
        "P.outlet": p_out + noise["po"], "T.ambient": amb, "LP.linepack": lp + ar1(n, 0.9, 0.3, rng),
        "STN.units_running": units, "STN.recycle": recycle}, index=idx).round(3)
    return Scenario("pipeline_linepack", df, tr.frame(), {c: c for c in df.columns},
                    {"train_end": at(4.0), "maop": 1000.0, "min_delivery_p": 500.0, "k_linepack": k_lp,
                     "setpoints": {"P.inlet": {"high": 975, "high_high": 1000}, "P.outlet": {"low": 520, "low_low": 500}}})
