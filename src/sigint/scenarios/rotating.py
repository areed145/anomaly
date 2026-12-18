"""Rotating equipment: centrifugal pump with vibration bands, rotor/impeller wear and a bearing defect."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, lag, ramp, steps, window


def pump_train(days_: float = 60, freq: str = "1min", seed: int = 6, start: str = "2026-04-01") -> Scenario:
    """VSD-driven centrifugal pipeline/injection pump with condition-monitoring bands.

    Tags: ``speed, suction_p, discharge_p, flow, motor_amps, motor_kw, head`` (ft), ``vib_de_overall,
    vib_nde_overall`` (ips), ``vib_1x, vib_2x, vib_vane_pass`` (ips bands), ``vib_bearing_hf`` (g, high-
    frequency envelope), ``bearing_de_t, bearing_nde_t, motor_winding_t, seal_pot_p, tank_level``.

    Truth
    -----
    * ``impeller_wear``   (fault) rotor/impeller wear from day 22: head at a given flow & speed falls 9 %,
      efficiency falls (more kW per hydraulic kW), 1x vibration rises (imbalance) - slow, forecastable.
    * ``misalignment``    (fault) after a coupling job on day 30 the pump restarts with 2x vibration up.
    * ``nde_bearing``     (fault) outboard bearing defect from day 44: HF envelope grows, then NDE temp rises.
    * ``cavitation_*``    (fault, process-caused) suction-tank level dips -> low NPSH -> flow noise,
      vane-pass / broadband vibration up for 1-2 h.
    * ``coupling_job``    (operational) 8 h maintenance outage on day 30.
    VSD speed moves every ~6 h with pipeline demand (normal operation - anything that alarms on them
    counts as a false detection).
    Training-safe: first 20 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    run = 1 - window(d, 30, 30 + 8 / 24)
    tr.add("coupling_job", "operational", "shutdown", ["speed"], at(30), at(30 + 8 / 24),
           "8 h outage: coupling replaced.")
    speed = steps(n, 360, 3000, 3550, rng, smooth=10) * lag(run, 3) + ar1(n, 0.8, 4, rng)
    level = 18 + 3 * np.sin(2 * np.pi * d / 2.3) + ar1(n, 0.999, 0.6, rng)
    cav = np.zeros(n)
    for k, (s0, dur) in enumerate([(12.3, 1.5), (33.6, 2.0), (50.2, 1.2)]):
        w = window(d, s0, s0 + dur / 24, rise=0.3 / 24)
        level -= 13 * w
        cav = np.maximum(cav, w)
        tr.add(f"cavitation_{k + 1}", "fault", "cavitation", ["vib_vane_pass", "flow", "suction_p"], at(s0),
               at(s0 + dur / 24), "Tank level dip -> low suction head -> cavitation.", cause="tank_level")
    suction_p = 5 + 0.43 * level + ar1(n, 0.95, 0.3, rng)
    wear = ramp(d, 22, days_) ** 1.3
    tr.add("impeller_wear", "fault", "impeller_wear", ["head", "motor_kw", "vib_1x"], at(22), at(days_),
           "Impeller / wear-ring wear: head -9 % at duty point, efficiency down, 1x vibration rising.")
    s = speed / 3550
    # system curve: head = static + k Q^2, pump: H = H0 s^2 (1-wear) - a Q^2
    h0, a, static, ksys = 2600, 0.0009, 900, 0.0016
    hp = h0 * s ** 2 * (1 - 0.09 * wear)
    q = np.sqrt(np.clip((hp - static) / (a + ksys), 0, None))  # gpm
    q = q * (1 - 0.06 * cav * np.abs(rng.normal(1, 0.5, n)))
    head = static + ksys * q ** 2 + ar1(n, 0.9, 6, rng)
    flow = q * run + ar1(n, 0.7, 8, rng) * (1 + 6 * cav)
    discharge_p = suction_p + head * 0.433 * 0.85 * run
    eff = 0.78 * (1 - 0.1 * wear) * (1 - 0.15 * cav)
    hyd_kw = q * head * 0.85 / 3960 * 0.746
    motor_kw = hyd_kw / np.maximum(eff, 0.3) / 0.95 * run + ar1(n, 0.8, 3, rng)
    motor_amps = motor_kw / (4.16 * 1.732 * 0.88) * run + ar1(n, 0.8, 0.5, rng)
    mis = (d > 30 + 8 / 24).astype(float)
    tr.add("misalignment", "fault", "misalignment", ["vib_2x", "vib_de_overall"], at(30 + 8 / 24), at(days_),
           "Coupling re-installed with angular misalignment: 2x vibration steps up after restart.")
    brg = ramp(d, 44, days_) ** 2
    tr.add("nde_bearing", "fault", "bearing_defect", ["vib_bearing_hf", "bearing_nde_t", "vib_nde_overall"],
           at(44), at(days_), "Outboard (NDE) bearing outer-race defect: HF envelope first, temperature later.")
    v1 = (0.06 + 0.10 * wear) * s ** 2 * run + np.abs(ar1(n, 0.8, 0.005, rng))
    v2 = (0.03 + 0.07 * mis) * s ** 2 * run + np.abs(ar1(n, 0.8, 0.004, rng))
    vp = (0.04 + 0.12 * cav * np.abs(rng.normal(1, 0.4, n))) * s * run + np.abs(ar1(n, 0.8, 0.004, rng))
    hf = (0.15 + 1.6 * brg + 0.4 * cav) * run + np.abs(ar1(n, 0.8, 0.03, rng))
    de = np.sqrt(v1 ** 2 + v2 ** 2 + vp ** 2) * 1.1 + np.abs(ar1(n, 0.7, 0.004, rng))
    nde = np.sqrt((0.8 * v1) ** 2 + (0.6 * v2) ** 2 + vp ** 2 + (0.05 * brg) ** 2) * 1.1 + np.abs(ar1(n, 0.7, 0.004, rng))
    amb = 70 + 10 * np.sin(2 * np.pi * (d % 1 - 0.4)) + ar1(n, 0.999, 1, rng)
    bde = lag(amb + 70 * run * s ** 2, 30) + ar1(n, 0.95, 0.4, rng)
    bnde = lag(amb + 65 * run * s ** 2 + 22 * ramp(d, 52, days_), 30) + ar1(n, 0.95, 0.4, rng)
    wind = lag(amb + 80 * run * (motor_kw / 900) ** 2 + 20 * run, 60) + ar1(n, 0.95, 0.5, rng)
    seal = 40 + 0.15 * suction_p + ar1(n, 0.99, 0.3, rng)
    df = pd.DataFrame({
        "speed": speed, "suction_p": suction_p, "discharge_p": discharge_p, "flow": flow, "head": head,
        "motor_amps": motor_amps, "motor_kw": motor_kw, "vib_de_overall": de, "vib_nde_overall": nde, "vib_1x": v1,
        "vib_2x": v2, "vib_vane_pass": vp, "vib_bearing_hf": hf, "bearing_de_t": bde, "bearing_nde_t": bnde,
        "motor_winding_t": wind, "seal_pot_p": seal, "tank_level": level, "ambient_t": amb}, index=idx).round(4)
    tags = {c: c for c in df.columns}
    return Scenario("pump_train", df, tr.frame(), tags,
                    {"train_end": at(20), "setpoints": {"vib_de_overall": {"high": 0.3, "high_high": 0.45},
                                                        "vib_1x": {"high": 0.15},
                                                        "bearing_nde_t": {"high": 185, "high_high": 200}}})
