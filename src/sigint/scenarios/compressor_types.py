"""A small compressor fleet with one of each common type, built to show the type-specific templates:
a reciprocating gas compressor, an oil-flooded screw booster and a centrifugal compressor with anti-surge."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, lag, ramp, window

SURGE_A, SURGE_B = 20.0, 22.0  # centrifugal surge line: flow = A + B * (ratio - 1), MMscfd


def compressor_fleet(days_: float = 21, freq: str = "1min", seed: int = 8, start: str = "2026-04-06") -> Scenario:
    """Three compressors at one site, 1-minute data.

    **Reciprocating** (``R.*``): ``speed``, ``suction_p``, ``discharge_p`` (psig), ``suction_t``,
    ``discharge_t`` (F), ``cyl1_dvc_t``, ``cyl2_dvc_t`` (discharge valve cap temperatures), ``cyl1_svc_t``,
    ``cyl2_svc_t`` (suction valve caps), ``rod_load`` (% of rating), ``packing_vent`` (scfm), ``frame_vib``.

    **Oil-flooded screw** (``S.*``): ``load`` (slide valve %), ``motor_amps``, ``suction_p``, ``discharge_p``,
    ``discharge_t``, ``oil_t``, ``oil_p``, ``separator_dp``, ``oil_filter_dp``.

    **Centrifugal** (``C.*``): ``speed``, ``flow`` (MMscfd through the machine, incl. recycle), ``suction_p``,
    ``discharge_p``, ``suction_t``, ``discharge_t``, ``recycle`` (anti-surge valve %), ``vib_radial``,
    ``seal_vent`` (scfm). Surge line ``flow = 20 + 22 (ratio - 1)``; the anti-surge controller holds 10 % margin.

    Truth
    -----
    * ``r_pocket_change`` (operational) day 3: unloader pocket opened, capacity and rod load step down.
    * ``r_cyl2_valve_leak`` (fault) days 6-12: cylinder 2 discharge valve leaking; ``r_valve_job`` day 12 fixes it.
    * ``r_rod_load_rising`` (fault) day 14 on: discharge pressure climbs with downstream line pack; rod load heads
      for 100 %.
    * ``c_speed_up`` (operational) day 5: planned speed increase.
    * ``c_toward_surge`` (fault) days 8-14: upstream supply falls, suction pressure drops, the machine runs back
      to its surge control line and the recycle valve opens.
    * ``c_seal_degrading`` (fault) day 15 on: primary seal vent flow climbs.
    * ``s_separator_plugging`` (fault) day 9 on: oil separator element dP rises, motor amps follow.
    * ``s_thermal_valve`` (fault) days 16.5-18: oil thermal valve sticks bypassing the cooler; oil and
      discharge temperatures climb toward the 230 F trip.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(f"{days_}D") / pd.Timedelta(freq)), freq=freq)
    n = len(idx)
    d = np.asarray((idx - idx[0]) / pd.Timedelta("1D"), float)
    hod = np.asarray(idx.hour + idx.minute / 60, float)
    at = lambda x: idx[0] + pd.Timedelta(days=x)  # noqa: E731
    tr = _Truth()
    amb = 68 + 13 * np.sin(2 * np.pi * (hod - 9) / 24) + ar1(n, 0.999, 3, rng)
    out: dict[str, np.ndarray] = {"AMB.t": amb}

    # ---------------------------------------------------------------- reciprocating
    pocket = d >= 3.0
    tr.add("r_pocket_change", "operational", "setpoint", ["R.rod_load"], at(3.0), at(3.05),
           "Unloader pocket opened: capacity and rod load step down.")
    r_ps = 180 + ar1(n, 0.998, 3, rng)
    r_pd_base = 1000 + 260 * ramp(d, 14.0, days_)
    tr.add("r_rod_load_rising", "fault", "rod_load", ["R.rod_load", "R.discharge_p"], at(14.0), at(days_),
           "Discharge pressure climbs with downstream line pack; combined rod load heads for its 100 % rating.")
    r_pd = r_pd_base + ar1(n, 0.995, 6, rng)
    r_ratio = (r_pd + 14.7) / (r_ps + 14.7)
    r_speed = 1000 + ar1(n, 0.99, 3, rng)
    r_ts = 85 + 0.3 * (amb - 68) + ar1(n, 0.99, 0.8, rng)
    k = 1.26
    r_td_ideal = (r_ts + 459.67) * r_ratio ** ((k - 1) / k) - 459.67
    leak = ramp(d, 6.0, 11.0) * (d < 12.0)
    tr.add("r_cyl2_valve_leak", "fault", "valve_leak", ["R.cyl2_dvc_t", "R.discharge_t"], at(6.0), at(12.0),
           "Cylinder 2 discharge valve leaking: its valve cap runs hot and stage discharge temperature rises.")
    tr.add("r_valve_job", "operational", "maintenance", ["R.cyl2_dvc_t"], at(12.0), at(12.1),
           "Valve changed on cylinder 2.")
    r_td = r_td_ideal + 25 + 14 * leak + ar1(n, 0.99, 1.0, rng)
    out.update({
        "R.speed": r_speed, "R.suction_p": r_ps, "R.discharge_p": r_pd, "R.suction_t": r_ts, "R.discharge_t": r_td,
        "R.cyl1_dvc_t": r_td + 8 + ar1(n, 0.99, 1.2, rng), "R.cyl2_dvc_t": r_td + 6 + 40 * leak + ar1(n, 0.99, 1.2, rng),
        "R.cyl1_svc_t": r_ts + 22 + ar1(n, 0.99, 1.0, rng), "R.cyl2_svc_t": r_ts + 21 + ar1(n, 0.99, 1.0, rng),
        "R.rod_load": (r_pd - r_ps) / 1000 * 100 * np.where(pocket, 0.93, 1.0) + ar1(n, 0.99, 0.6, rng),
        "R.packing_vent": 1.2 + np.abs(ar1(n, 0.99, 0.15, rng)),
        "R.frame_vib": 0.22 + ar1(n, 0.95, 0.015, rng),
    })

    # ---------------------------------------------------------------- oil-flooded screw
    s_load = np.clip(70 + 25 * np.sin(2 * np.pi * (hod - 13) / 24) + ar1(n, 0.995, 6, rng), 30, 100)
    s_ps, s_pd = 5 + ar1(n, 0.99, 0.4, rng), 60 + ar1(n, 0.99, 1.0, rng)
    sep = 4.0 * np.exp(np.log(3.2) * ramp(d, 9.0, days_) ** 1.4)
    tr.add("s_separator_plugging", "fault", "plugging", ["S.separator_dp", "S.motor_amps"], at(9.0), at(days_),
           "Oil separator element plugging: separator dP rises from 4 toward the 15 psi change-out; amps follow.")
    s_amps = 40 + 1.1 * s_load + 0.9 * (sep - 4) + 0.4 * (s_pd - 60) + ar1(n, 0.98, 1.2, rng)
    stuck = window(d, 16.5, 18.0, rise=0.15)
    tr.add("s_thermal_valve", "fault", "thermal_valve", ["S.oil_t", "S.discharge_t"], at(16.5), at(18.0),
           "Oil thermal valve stuck bypassing the cooler: oil and discharge temperatures climb toward the trip.", cause="S.oil_t")
    s_oil = lag(140 + 0.25 * (amb - 68) + 0.06 * s_load + 32 * stuck, 20) + ar1(n, 0.99, 0.6, rng)
    out.update({
        "S.load": s_load, "S.motor_amps": s_amps, "S.suction_p": s_ps, "S.discharge_p": s_pd + 0.5 * (sep - 4),
        "S.discharge_t": s_oil + 38 + 0.08 * s_load + ar1(n, 0.99, 0.8, rng), "S.oil_t": s_oil,
        "S.oil_p": s_pd + 0.5 * (sep - 4) + 18 - 0.03 * (s_oil - 140) + ar1(n, 0.99, 0.5, rng),
        "S.separator_dp": sep + ar1(n, 0.95, 0.12, rng), "S.oil_filter_dp": 9 + ar1(n, 0.995, 0.3, rng),
    })

    # ---------------------------------------------------------------- centrifugal
    speed = 9000 + 600 * (d >= 5.0) + ar1(n, 0.99, 8, rng)
    tr.add("c_speed_up", "operational", "setpoint", ["C.speed", "C.flow"], at(5.0), at(5.05),
           "Planned speed increase for more throughput.")
    c_ps = 420 - 115 * ramp(d, 8.0, 13.0) + 115 * ramp(d, 13.5, 14.0) + ar1(n, 0.998, 3, rng)
    tr.add("c_toward_surge", "fault", "surge_approach", ["C.flow", "C.recycle", "C.suction_p"], at(8.0), at(14.0),
           "Upstream supply falls; suction pressure drops, the unit runs back to its surge control line and the "
           "anti-surge valve opens (recycle wastes power).", cause="C.suction_p")
    c_pd = 900 + ar1(n, 0.998, 4, rng)
    ratio = (c_pd + 14.7) / (c_ps + 14.7)
    supply = 60 * (speed / 9000) ** 1.2 * (c_ps / 420) ** 1.5 + ar1(n, 0.99, 0.6, rng)
    surge = SURGE_A + SURGE_B * (ratio - 1)
    control = 1.10 * surge
    rec_flow = np.clip(control - supply, 0, None)
    rec_flow = lag(rec_flow, 3)
    flow = supply + rec_flow
    recycle = np.clip(rec_flow / 25 * 100 + np.where(rec_flow > 0.3, 3, 0), 0, 100) + np.abs(ar1(n, 0.9, 0.3, rng))
    c_ts = 75 + 0.2 * (amb - 68) + 0.5 * (recycle / 10) + ar1(n, 0.99, 0.6, rng)
    c_td = (c_ts + 459.67) * ratio ** (0.28 / 0.78) - 459.67 + ar1(n, 0.99, 0.8, rng)
    seal = 2.0 * np.exp(np.log(4.0) * ramp(d, 15.0, days_) ** 1.2) + np.abs(ar1(n, 0.98, 0.15, rng))
    tr.add("c_seal_degrading", "fault", "seal", ["C.seal_vent"], at(15.0), at(days_),
           "Primary dry gas seal degrading: vent flow climbs from 2 toward the 10 scfm alarm.")
    out.update({
        "C.speed": speed, "C.flow": flow, "C.suction_p": c_ps, "C.discharge_p": c_pd, "C.suction_t": c_ts,
        "C.discharge_t": c_td, "C.recycle": recycle, "C.vib_radial": 0.6 + 0.3 * (recycle / 100) +
        ar1(n, 0.95, 0.03, rng), "C.seal_vent": seal,
    })

    df = pd.DataFrame(out, index=idx).round(3)
    tags = {c: c for c in df.columns}
    meta = {"train_end": at(4.5), "surge": {"surge_flow_at_ratio1": SURGE_A, "surge_slope": SURGE_B},
            "rod_load_limit": 100.0, "separator_dp_limit": 15.0, "screw_trip_t": 230.0, "seal_vent_alarm": 10.0}
    return Scenario("compressor_fleet", df, tr.frame(), tags, meta)
