"""Three-stage reciprocating gas compressor with gas-engine driver (~45 tags)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, lag, ramp, stuck, window

K = 1.27  # ratio of specific heats, natural gas


def _dt(ts_f: np.ndarray, ratio: np.ndarray, eff: float | np.ndarray = 0.92) -> np.ndarray:
    """Adiabatic discharge temperature (F) with a poly-efficiency fudge."""
    return (ts_f + 460) * ratio ** ((K - 1) / K / eff) - 460


def three_stage_compressor(days_: float = 10, freq: str = "30s", seed: int = 1,
                           start: str = "2026-03-01") -> Scenario:
    """Gas-engine driven 3-stage recip compressor (gathering -> sales) with ~45 PI tags.

    Training-safe period: the first 5 days (includes a planned shutdown on day 3.6
    and a planned load increase on day 2.2). Faults start on day 5.3.

    Truth events
    ------------
    * ``stuck_scrubber_lt``    (data)  stage-1 scrubber level transmitter frozen (dump valve keeps cycling)
    * ``s2_valve_leak``        (fault) stage-2 discharge valve leak, progressive: valve cover temp, stage-2
      discharge temp, interstage pressure and throughput all shift
    * ``main_bearing_wear``    (fault) main-bearing vibration growing toward its 0.6 ips trip (forecastable)
    * ``cooler2_fan_trip``     (fault) stage-2 aftercooler fan trips: fan vibration drops to zero, cooler
      outlet / stage-3 suction / stage-3 discharge temperatures rise
    * ``misfire_right_bank``   (fault) right-bank misfire: one exhaust bank drops, engine vibration rises
    * ``planned_load_change`` / ``planned_shutdown`` (operational)
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    spd = 1 / (pd.Timedelta(days=1) / pd.Timedelta(freq))  # days per sample
    tr = _Truth()
    t0 = idx[0]

    def at(day: float) -> pd.Timestamp:
        return t0 + pd.Timedelta(days=day)

    hod = (d % 1) * 24
    ambient = 75 + 12 * np.sin(2 * np.pi * (hod - 9) / 24) + ar1(n, 0.999, 1.5, rng)

    # ------------------------------------------------------------------ operation
    run = 1 - window(d, 3.6, 3.6 + 6 / 24)  # planned shutdown, 6 h
    run_l = lag(run, 0.3 / spd / 24 * 4)  # ~ 20 min coast down/up
    tr.add("planned_shutdown", "operational", "shutdown", ["engine_speed"], at(3.6), at(3.6 + 6 / 24),
           "Planned 6 h shutdown for a valve PM.")
    speed_sp = 960 + 80 * ramp(d, 2.2, 2.25)  # planned load step
    tr.add("planned_load_change", "operational", "setpoint", ["engine_speed", "flow"], at(2.2), at(2.25),
           "Operator raises speed setpoint 960 -> 1040 rpm for more gathering volume.")
    speed = lag(speed_sp, 60) * run_l + ar1(n, 0.9, 3, rng)
    speed = np.clip(speed, 0, None)
    load_frac = speed / 1040

    suction_p = 55 + 4 * np.sin(2 * np.pi * d / 1.7) + ar1(n, 0.995, 1.2, rng)  # field pressure wander
    suction_p += (1 - run_l) * 25  # field packs up while down
    discharge_p = 1050 + ar1(n, 0.999, 8, rng) + 5 * np.sin(2 * np.pi * (hod - 15) / 24)  # sales line
    suction_t = 80 + 0.3 * (ambient - 75) + ar1(n, 0.99, 0.8, rng)

    # faults --------------------------------------------------------------
    leak = ramp(d, 6.0, 7.6)  # s2 discharge valve leak severity 0..1
    tr.add("s2_valve_leak", "fault", "valve_leak", ["s2_dvc_t", "s2_discharge_t", "s2_suction_p", "flow"],
           at(6.0), at(days_), "Stage-2 discharge valve leaking (progressive); recirculation heats the cylinder.",
           cause="s2_dvc_t")
    fan = window(d, 8.2, 8.2 + 6 / 24)
    tr.add("cooler2_fan_trip", "fault", "cooler_fan", ["cooler2_fan_vib", "cooler2_out_t", "s3_suction_t",
                                                       "s3_discharge_t"], at(8.2), at(8.2 + 6 / 24),
           "Stage-2 aftercooler fan tripped for 6 h.", cause="cooler2_fan_vib")
    bearing = ramp(d, 7.0, days_) ** 1.6
    tr.add("main_bearing_wear", "fault", "bearing_wear", ["frame_vib_1", "frame_vib_2"], at(7.0), at(days_),
           "Main bearing wear: frame vibration trending up toward the 0.6 ips trip.")
    misfire = window(d, 9.1, 9.1 + 2 / 24)
    tr.add("misfire_right_bank", "fault", "misfire", ["exh_t_right", "engine_vib", "exh_spread"], at(9.1),
           at(9.1 + 2 / 24), "Right-bank misfire (ignition) for 2 h.")
    lt_stuck = window(d, 5.3, 5.8) > 0
    tr.add("stuck_scrubber_lt", "data", "stuck_sensor", ["s1_scrubber_lvl"], at(5.3), at(5.8),
           "Stage-1 scrubber level transmitter frozen for 12 h; dump valve still cycling.")

    # ------------------------------------------------------------------ thermodynamics
    pa = 14.7
    r_total = (discharge_p + pa) / (suction_p + pa)
    r = r_total ** (1 / 3)
    s1_dp = (suction_p + pa) * r - pa
    # valve leak: stage 2 loses capacity -> its suction (= s1 discharge) rises, ratio redistributes
    s2_sp = s1_dp * (1 + 0.10 * leak) + ar1(n, 0.95, 1.0, rng)
    s2_r = (r * (1 - 0.06 * leak))
    s2_dp = (s2_sp + pa) * s2_r - pa + ar1(n, 0.95, 2, rng)
    s3_sp = s2_dp
    s3_dp = discharge_p
    s3_r = (s3_dp + pa) / (s3_sp + pa)

    cooler_approach = 18 + 4 * (1 - load_frac)
    s1_dt = _dt(suction_t, (s2_sp + 3 + pa) / (suction_p + pa))
    cooler1_out = ambient + cooler_approach + ar1(n, 0.98, 0.7, rng)
    s2_st = cooler1_out
    s2_dt = _dt(s2_st, s2_r) + 28 * leak + ar1(n, 0.98, 0.8, rng)
    cooler2_out = ambient + cooler_approach + 45 * lag(fan, 40) + ar1(n, 0.98, 0.7, rng)
    s3_st = cooler2_out
    s3_dt = _dt(s3_st, s3_r) + ar1(n, 0.98, 0.8, rng)
    cooler3_out = ambient + cooler_approach + 2 + ar1(n, 0.98, 0.7, rng)

    # when down everything cools toward ambient
    def cool(x: np.ndarray) -> np.ndarray:
        return run_l * x + (1 - run_l) * (ambient + 15)

    s1_dt, s2_dt, s3_dt = cool(s1_dt), cool(s2_dt), cool(s3_dt)
    cooler1_out, cooler2_out, cooler3_out = cool(cooler1_out), cool(cooler2_out), cool(cooler3_out)
    s2_st, s3_st = cooler1_out, cooler2_out

    flow = (suction_p + pa) / 70 * speed / 1040 * 18.0 * (1 - 0.07 * leak) + ar1(n, 0.95, 0.15, rng)  # MMscfd
    flow = np.clip(flow, 0, None) * (run_l > 0.02)

    # valve cover temps (suction & discharge per stage)
    vc = {}
    for s, (st, dt) in {1: (suction_t, s1_dt), 2: (s2_st, s2_dt), 3: (s3_st, s3_dt)}.items():
        vc[f"s{s}_svc_t"] = cool(st + 12 + ar1(n, 0.98, 1.0, rng))
        vc[f"s{s}_dvc_t"] = cool(dt - 8 + ar1(n, 0.98, 1.0, rng))
    vc["s2_dvc_t"] += 55 * leak * run_l  # the leaking valve runs hot
    vc["s2_svc_t"] += 10 * leak * run_l

    rod = {f"s{s}_rod_load": run_l * ((pd_ - ps) * area / 1000) + ar1(n, 0.9, 0.4, rng)
           for s, ps, pd_, area in [(1, suction_p, s2_sp, 180), (2, s2_sp, s2_dp, 60), (3, s3_sp, s3_dp, 22)]}

    # scrubbers: level sawtooth with dump cycles; separate dump valve position
    lvl = {}
    for s, rate in [(1, 1.0), (2, 0.6), (3, 0.3)]:
        phase = np.cumsum(np.full(n, rate * 0.02) * run_l + rng.normal(0, 0.002, n))
        saw = 20 + 40 * (phase % 1.0)
        dump = ((phase % 1.0) > 0.92).astype(float) * 100
        lvl[f"s{s}_scrubber_lvl"] = saw + rng.normal(0, 0.6, n)
        lvl[f"s{s}_dump_pos"] = dump
    lvl["s1_scrubber_lvl"] = stuck(lvl["s1_scrubber_lvl"], lt_stuck)

    # engine ---------------------------------------------------------------
    power = run_l * flow * np.log(r_total) * 27 + ar1(n, 0.9, 8, rng)  # BHP-ish
    load_pct = np.clip(power / 1350 * 100, 0, 110)
    exh_l = cool(650 + 2.2 * load_pct + ar1(n, 0.98, 6, rng))
    exh_r = cool(655 + 2.2 * load_pct + ar1(n, 0.98, 6, rng) - 120 * misfire)
    jw_t = 170 + 15 * run_l + 0.05 * (ambient - 75) + ar1(n, 0.995, 0.6, rng)
    lube_p = run_l * (58 + ar1(n, 0.95, 0.6, rng)) + (1 - run_l) * 2
    lube_t = 160 + 25 * run_l + 0.1 * (ambient - 75) + ar1(n, 0.995, 0.5, rng)
    crank_p = run_l * (0.6 + ar1(n, 0.9, 0.05, rng))
    fuel = run_l * (power * 7.6 / 1000 + ar1(n, 0.9, 0.05, rng))  # Mscfh
    engine_vib = run_l * (0.18 + 0.08 * misfire + np.abs(ar1(n, 0.7, 0.015, rng)))
    frame_vib_1 = run_l * (0.21 + 0.33 * bearing + np.abs(ar1(n, 0.7, 0.012, rng)))
    frame_vib_2 = run_l * (0.19 + 0.12 * bearing + np.abs(ar1(n, 0.7, 0.012, rng)))
    fan_vib = {f"cooler{i}_fan_vib": run_l * (0.12 + np.abs(ar1(n, 0.7, 0.01, rng))) for i in (1, 2, 3)}
    fan_vib["cooler2_fan_vib"] *= 1 - lag(fan, 4)
    recycle = np.clip(30 * (1 - run_l) + 5 * (suction_p < 50) + ar1(n, 0.99, 1.0, rng), 0, 100)

    data = {
        "engine_speed": speed, "engine_load": load_pct, "fuel_gas": fuel,
        "exh_t_left": exh_l, "exh_t_right": exh_r, "exh_spread": exh_l - exh_r,
        "jacket_water_t": jw_t, "lube_oil_p": lube_p, "lube_oil_t": lube_t, "crankcase_p": crank_p,
        "engine_vib": engine_vib, "frame_vib_1": frame_vib_1, "frame_vib_2": frame_vib_2,
        "suction_p": suction_p + rng.normal(0, 0.3, n), "suction_t": suction_t,
        "s1_discharge_p": s2_sp + 3 + rng.normal(0, 0.8, n), "s1_discharge_t": s1_dt,
        "s2_suction_p": s2_sp, "s2_suction_t": s2_st, "s2_discharge_p": s2_dp, "s2_discharge_t": s2_dt,
        "s3_suction_p": s3_sp + rng.normal(0, 1.5, n), "s3_suction_t": s3_st,
        "discharge_p": discharge_p + rng.normal(0, 1.5, n), "s3_discharge_t": s3_dt,
        "cooler1_out_t": cooler1_out, "cooler2_out_t": cooler2_out, "cooler3_out_t": cooler3_out,
        "flow": flow, "recycle_pos": recycle, "ambient_t": ambient, **vc, **rod, **lvl, **fan_vib,
    }
    df = pd.DataFrame(data, index=idx).round(3)
    tags = {c: c.replace("_", " ") for c in df.columns}
    tags.update({"engine_speed": "engine speed, rpm", "flow": "throughput, MMscfd", "suction_p": "stage-1 suction, psig",
                 "discharge_p": "final discharge, psig", "s2_dvc_t": "stage-2 discharge valve cover temp, F",
                 "frame_vib_1": "main bearing frame vibration, ips"})
    meta = {
        "train_end": at(5.0),
        "setpoints": {"frame_vib_1": {"high": 0.5, "high_high": 0.6}, "s3_discharge_t": {"high": 300, "high_high": 320},
                      "s2_discharge_t": {"high": 300, "high_high": 320}, "lube_oil_p": {"low": 45, "low_low": 35}},
        "stages": {s: {"suction_p": f"s{s}_suction_p" if s > 1 else "suction_p",
                       "discharge_p": f"s{s}_discharge_p" if s < 3 else "discharge_p",
                       "suction_t": f"s{s}_suction_t" if s > 1 else "suction_t",
                       "discharge_t": f"s{s}_discharge_t"} for s in (1, 2, 3)},
    }
    return Scenario("three_stage_compressor", df, tr.frame(), tags, meta)
