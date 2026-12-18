"""Instrument-air system: two load/unload rotary screw compressors (lead/lag), receiver, heatless desiccant
dryer and the plant header. Built for the instrument-air example."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, ramp


def instrument_air(days_: float = 14, freq: str = "10s", seed: int = 5, start: str = "2026-03-02") -> Scenario:
    """Two 400 scfm oil-flooded screw compressors on load/unload control feeding a 400 ft3 receiver.

    Tags: ``Cx.load`` (0/1 loaded), ``Cx.running`` (0/1 motor), ``Cx.amps`` (A), ``Cx.disch_t`` (F, air-end
    discharge) for ``C1`` (lead: loads at 105, unloads at 120 psig) and ``C2`` (lag: loads at 98, unloads at
    112, motor stops after 10 min unloaded). ``RCV.p`` (psig receiver), ``DRY.tower`` (0/1, switches every
    5 min), ``DRY.dew_point`` (F, pressure dew point), ``DRY.dp`` (psi), ``HDR.p`` (psig, plant header after
    the dryer), ``HDR.flow`` (scfm, thermal meter), ``AMB.t`` (F). Low-air alarm 90 psig, shutdown 80 psig.

    Truth
    -----
    * ``leak_growth`` (fault) leak load grows from 25 to 115 scfm from day 4 to day 11 (a failed tubing fitting and
      drains left cracked open).
    * ``lag_maintenance`` (operational) C2 isolated for service, day 5.5 for 8 h.
    * ``plant_shutdown`` (operational) process trip, day 7.0 for 12 h: only leaks and purges use air.
    * ``dryer_switch_fail`` (fault) switching valve sticks on tower A, day 8.5 to 9.3: the tower saturates
      and the dew point climbs; purge stops.
    * ``c1_capacity_loss`` (fault) C1 inlet valve stops opening fully from day 10: delivery falls from 300 to
      200 scfm, loaded amps fall, duty rises, the lag runs more.
    * ``hdr_p_frozen`` (data) header pressure transmitter frozen, day 12.2 for 5 h.
    * ``c2_trip`` (fault) C2 trips on high temperature at day 13.3 for 90 min with C1 already weak: the
      header falls through the 90 psig low-air alarm and the plant trips on low air at 82 psig, shedding
      process demand until C2 is back.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(f"{days_}D") / pd.Timedelta(freq)), freq=freq)
    n, dt = len(idx), pd.Timedelta(freq).total_seconds()
    d = (idx - idx[0]) / pd.Timedelta("1D")
    d = np.asarray(d, float)
    hod = np.asarray(idx.hour + idx.minute / 60, float)
    at = lambda x: idx[0] + pd.Timedelta(days=x)  # noqa: E731
    tr = _Truth()

    amb = 58 + 14 * np.sin(2 * np.pi * (hod - 9) / 24) + ar1(n, 0.9995, 3, rng)
    # process demand: day shift users, random pneumatic valve activity, plant shutdown
    proc = 215 + 30 * np.sin(2 * np.pi * (hod - 8) / 24) + ar1(n, 0.995, 9, rng) + np.abs(ar1(n, 0.6, 12, rng))
    shut = (d >= 7.0) & (d < 7.5)
    proc = np.where(shut, 35 + ar1(n, 0.99, 3, rng), proc)
    tr.add("plant_shutdown", "operational", "shutdown", ["HDR.flow"], at(7.0), at(7.5),
           "Process trip: only leaks, purges and continuous users use air for 12 h.")
    leak = 25 + 90 * ramp(d, 4.0, 11.0)
    tr.add("leak_growth", "fault", "leak", ["HDR.flow", "C1.load", "C2.load"], at(4.0), at(days_),
           "Leak load grows from 25 to 115 scfm (failed tubing fitting, drains cracked open).")
    # dryer: heatless twin tower, 5 min half-cycle, purge ~14 % of throughput while switching normally
    stuck = (d >= 8.5) & (d < 9.3)
    tr.add("dryer_switch_fail", "fault", "dryer", ["DRY.tower", "DRY.dew_point"], at(8.5), at(9.3),
           "Dryer switching valve stuck on tower A: no regeneration, dew point climbs as the bed saturates.")
    cap1 = 400 - 130 * ramp(d, 10.0, 12.5)
    tr.add("c1_capacity_loss", "fault", "capacity", ["C1.amps", "C1.load"], at(10.0), at(days_),
           "C1 inlet valve not opening fully: delivery falls from 400 to 270 scfm, loaded amps fall.")
    c2_avail = ~(((d >= 5.5) & (d < 5.5 + 8 / 24)) | ((d >= 13.3) & (d < 13.3 + 1.5 / 24)))
    tr.add("lag_maintenance", "operational", "maintenance", ["C2.running"], at(5.5), at(5.5 + 8 / 24),
           "C2 isolated for planned service.")
    tr.add("c2_trip", "fault", "trip", ["C2.running", "HDR.p", "RCV.p"], at(13.3), at(13.3 + 1.5 / 24),
           "C2 trips on high discharge temperature; C1 alone (already weak) can't hold the header.",
           cause="C2.running")

    V, P_ATM = 400.0, 14.7
    p = 112.0
    l1 = 0
    l2 = 0
    r2 = 0
    idle2 = 0.0
    tower = 0
    t_sw = 0.0
    sat = 0.0
    esd = False
    P = np.empty(n)
    L1 = np.empty(n)
    L2 = np.empty(n)
    R2 = np.empty(n)
    TW = np.empty(n)
    SAT = np.empty(n)
    FLOW = np.empty(n)
    for i in range(n):
        # controls
        if p <= 105:
            l1 = 1
        elif p >= 120:
            l1 = 0
        if c2_avail[i]:
            if p <= 98:
                l2, r2, idle2 = 1, 1, 0.0
            elif p >= 112:
                l2 = 0
            if r2 and not l2:
                idle2 += dt
                if idle2 > 600:
                    r2 = 0
        else:
            l2 = r2 = 0
        # dryer
        if not stuck[i]:
            t_sw += dt
            if t_sw >= 300:
                tower, t_sw = 1 - tower, 0.0
            sat = max(sat - dt / 3600 * 2.0, 0.0)
        else:
            sat = min(sat + dt / 3600 / 9.0, 1.0)
        if p < 82 and not esd:
            esd = True
        if esd and p > 100 and c2_avail[i]:
            esd = False
        use = ((35.0 if esd else proc[i]) + leak[i]) * (p + P_ATM) / (110 + P_ATM)
        purge = 0.0 if stuck[i] else 0.14 * use
        supply = l1 * cap1[i] + l2 * 400.0
        p += (supply - use - purge) * P_ATM / (V * 60) * dt
        p = min(max(p, 0.0), 130.0)
        P[i], L1[i], L2[i], R2[i], TW[i], SAT[i], FLOW[i] = p, l1, l2, r2, tower, sat, use

    dp_dry = 3.0 * ((FLOW + 0.14 * FLOW) / 400) ** 2 + 0.4 * SAT + rng.normal(0, 0.05, n)
    hdr = P - dp_dry + rng.normal(0, 0.25, n)
    frozen = (d >= 12.2) & (d < 12.2 + 5 / 24)
    i0 = np.argmax(frozen)
    hdr = np.where(frozen, hdr[i0], hdr)
    tr.add("hdr_p_frozen", "data", "frozen", ["HDR.p"], at(12.2), at(12.2 + 5 / 24),
           "Header pressure transmitter frozen (impulse line ice / interface).")
    dew = -46 + 3 * np.sin(2 * np.pi * TW / 2) + ar1(n, 0.999, 1.5, rng)
    # switching blips and saturation: sigmoid toward +25 F
    dew = dew + 70 * SAT ** 1.6
    amps1 = np.where(L1 > 0, 96 * (cap1 / 400) ** 0.6 * (1 + (P - 110) / 600), 38) + rng.normal(0, 1.2, n)
    amps2 = np.where(L2 > 0, 95 * (1 + (P - 105) / 600), np.where(R2 > 0, 37, 0.0)) + rng.normal(0, 1.2, n) * R2
    t1 = np.where(L1 > 0, 182, 168) + 0.35 * (amb - 60) + ar1(n, 0.99, 1.0, rng)
    from ._base import lag as _lag

    t1 = _lag(t1, 30)
    t2_target = np.where(L2 > 0, 185, np.where(R2 > 0, 170, amb + 10)) + 0.35 * (amb - 60)
    trip_heat = (d >= 13.2) & (d < 13.3)
    t2_target = t2_target + 40 * trip_heat * (d - 13.2) / 0.1
    t2 = _lag(t2_target, 60) + ar1(n, 0.99, 1.0, rng)
    flow_meter = FLOW + rng.normal(0, 4, n)

    data = {"C1.load": L1, "C1.running": np.ones(n), "C1.amps": amps1, "C1.disch_t": t1,
            "C2.load": L2, "C2.running": R2, "C2.amps": np.maximum(amps2, 0), "C2.disch_t": t2,
            "RCV.p": P + rng.normal(0, 0.2, n), "DRY.tower": TW, "DRY.dew_point": dew, "DRY.dp": dp_dry,
            "HDR.p": hdr, "HDR.flow": flow_meter, "AMB.t": amb}
    df = pd.DataFrame(data, index=idx).round(3)
    tags = {"C1.load": "C1 loaded (0/1)", "C1.running": "C1 motor running (0/1)", "C1.amps": "C1 motor current, A",
            "C1.disch_t": "C1 air-end discharge temperature, F", "C2.load": "C2 loaded (0/1)",
            "C2.running": "C2 motor running (0/1)", "C2.amps": "C2 motor current, A",
            "C2.disch_t": "C2 air-end discharge temperature, F", "RCV.p": "receiver pressure, psig",
            "DRY.tower": "dryer tower on line (0=A, 1=B)", "DRY.dew_point": "pressure dew point, F",
            "DRY.dp": "dryer and filter dP, psi", "HDR.p": "plant header pressure, psig",
            "HDR.flow": "header flow, scfm", "AMB.t": "ambient temperature, F"}
    meta = {"train_end": at(3.5), "capacity": {"C1": 400.0, "C2": 400.0}, "low_alarm": 90.0, "low_low": 80.0,
            "dew_limit": -40.0, "switch_every": "5min", "price_per_kwh": 0.08, "kw_per_100cfm": 20.0,
            "shutdown": (at(7.0), at(7.5))}
    return Scenario("instrument_air", df, tr.frame(), tags, meta)
