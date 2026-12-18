"""Well scenarios: daily decline, ESP wells, gas-lift field with compression upset."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, lag, poll, ramp, stuck, window


# ====================================================================== decline
def arps(t_days: np.ndarray, qi: float, di_per_yr: float, b: float) -> np.ndarray:
    """Arps hyperbolic rate (b=0 exponential)."""
    di = di_per_yr / 365.0
    t_days = np.maximum(np.asarray(t_days, dtype=float), 0.0)
    if b == 0:
        return qi * np.exp(-di * t_days)
    return qi / (1 + b * di * t_days) ** (1 / b)


def well_decline(years: float = 4, seed: int = 2, start: str = "2023-01-01") -> Scenario:
    """Daily volumes and pressures for one oil well on hyperbolic decline.

    Tags: ``oil, gas, water`` (bbl/d, Mscf/d, bbl/d), ``hours_on``, ``tubing_p``, ``casing_p``,
    ``choke`` (64ths), ``gor``, ``water_cut``.

    Truth: a workover rate step-up (operational - a change point that should
    reset the decline model, not alarm); one-day allocation spikes (data);
    an allocation error (+20 % oil for 30 days with flat pressures; data);
    water breakthrough (fault, reservoir); liquid loading onset (fault).
    Training-safe period: the first year.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(365 * years), freq="D")
    n, t = len(idx), np.arange(len(idx), dtype=float)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    wo = int(365 * 1.6)
    oil_pot = arps(t, 820, 2.2, 0.9)
    # workover: rate restored to ~ 1.45 x and a fresh (shallower) decline
    post = arps(t - wo, oil_pot[wo] * 1.45, 1.1, 0.8)
    oil_pot = np.where(t >= wo, post, oil_pot)
    tr.add("workover", "operational", "workover", ["oil", "gas", "water"], at(wo - 6), at(wo),
           "Workover (6 days down); rate steps up ~45 % on a new decline.")
    down = rng.random(n) < 0.04
    down[wo - 6:wo] = True
    hours_on = np.where(down, rng.choice([0, 6, 12, 18], n), 24.0)
    hours_on[wo - 6:wo] = 0
    gor = 1400 * (1 + 0.35 * t / n) * np.exp(ar1(n, 0.9, 0.03, rng))
    wc = 0.18 + 0.1 * t / n
    wb0, wb1 = int(365 * 2.4), int(365 * 2.4) + 60
    wc = wc + 0.32 * ramp(t, wb0, wb1)
    tr.add("water_breakthrough", "fault", "water_breakthrough", ["water", "water_cut", "oil"], at(wb0), at(wb1 + 30),
           "Water breakthrough: water cut 0.40 -> 0.75 over 60 days, oil falls.")
    oil = oil_pot * hours_on / 24 * np.exp(ar1(n, 0.6, 0.04, rng))
    oil = oil * (1 - 0.35 * ramp(t, wb0, wb1))  # water displaces oil
    ll = int(365 * 3.35)
    loading = ramp(t, ll, ll + 45)
    gas = oil * gor / 1000 * (1 - 0.4 * loading) * np.exp(0.18 * loading * rng.normal(0, 1, n))
    oil = oil * (1 - 0.3 * loading)
    tr.add("liquid_loading", "fault", "liquid_loading", ["gas", "tubing_p", "casing_p", "oil"], at(ll), at(n - 1),
           "Liquid loading: gas erratic and falling faster, tubing pressure falls, casing pressure builds.")
    water = oil * wc / (1 - wc) * np.exp(ar1(n, 0.6, 0.03, rng))
    tubing_p = 120 + 0.25 * oil_pot * (1 - 0.6 * loading) + ar1(n, 0.8, 4, rng)
    casing_p = 380 + 0.2 * oil_pot + 220 * loading + ar1(n, 0.8, 6, rng)
    tubing_p[hours_on == 0] += 250  # shut-in build
    casing_p[hours_on == 0] += 150
    choke = np.where(t < wo, 24.0, 32.0)
    # allocation artefacts ------------------------------------------------
    ae0 = int(365 * 2.9)
    oil[ae0:ae0 + 30] *= 1.2
    tr.add("allocation_error", "data", "allocation", ["oil"], at(ae0), at(ae0 + 29),
           "Allocation error: oil +20 % for 30 days with no pressure or gas change.")
    for k, day in enumerate([int(365 * 1.2), int(365 * 2.15), int(365 * 3.1)]):
        oil[day] *= rng.choice([0.2, 2.6])
        tr.add(f"spike_{k}", "data", "spike", ["oil"], at(day), at(day), "One-day allocation spike / keying error.")
    df = pd.DataFrame({"oil": oil, "gas": gas, "water": water, "hours_on": hours_on, "tubing_p": tubing_p,
                       "casing_p": casing_p, "choke": choke}, index=idx)
    with np.errstate(divide="ignore", invalid="ignore"):
        df["gor"] = (df["gas"] * 1000 / df["oil"]).where(df["hours_on"] > 0)
        df["water_cut"] = (df["water"] / (df["oil"] + df["water"])).where(df["hours_on"] > 0)
    tags = {"oil": "oil rate, bbl/d", "gas": "gas rate, Mscf/d", "water": "water rate, bbl/d",
            "hours_on": "hours on production", "tubing_p": "tubing pressure, psig", "casing_p": "casing pressure, psig",
            "choke": "choke, 64ths", "gor": "gas-oil ratio, scf/bbl", "water_cut": "water cut, fraction"}
    return Scenario("well_decline", df.round(3), tr.frame(), tags, {"train_end": at(365), "workover_day": at(wo)})


# ====================================================================== ESP wells
ESP_SCHEDULE = {"esp01_hz_increase": (20, 20.05), "esp03_shutin": (50, 51.5), "esp04_pump_wear": (30, 90),
                "esp02_gas_interference": (40, 48), "esp06_tubing_leak": (60, 60.3), "esp07_motor_cooling": (70, 71),
                "esp08_frozen_gauge": (55, 63)}


def esp_wells(n_wells: int = 8, days_: float = 90, freq: str = "15min", seed: int = 3,
              start: str = "2026-01-01", schedule: dict[str, tuple[float, float]] | None = None) -> Scenario:
    """A pad of ESP wells (VSD frequency, amps, intake/discharge pressure, motor/intake temperature,
    vibration, tubing pressure, rate) at 15-min SCADA resolution with gaps.

    Truth: ESP-02 gas interference (fault), ESP-04 pump wear (fault, slow),
    ESP-06 tubing leak (fault), ESP-07 motor cooling loss (fault), ESP-08 frozen
    intake gauge (data), ESP-01 frequency increase and ESP-03 shut-in/restart
    (operational). Training-safe period: the first 25 days.

    ``schedule`` moves events: ``{name: (start_day, end_day)}`` with names from ``ESP_SCHEDULE`` (the defaults).
    For a ramp (wear, leak, cooling, the frequency change) the pair is the ramp; the fault then persists.
    """
    sch = {**ESP_SCHEDULE, "esp04_pump_wear": (30, days_), **(schedule or {})}
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    cols: dict[str, np.ndarray] = {}
    for w in range(1, n_wells + 1):
        name = f"ESP-{w:02d}"
        hz = np.full(n, rng.uniform(52, 58))
        on = np.ones(n)
        if w == 1:
            a_, b_ = sch["esp01_hz_increase"]
            hz = hz + 4 * ramp(d, a_, b_)
            tr.add("esp01_hz_increase", "operational", "setpoint", [f"{name}.frequency"], at(a_), at(b_),
                   "ESP-01 VSD frequency raised 4 Hz (optimisation).")
        if w == 3:
            a_, b_ = sch["esp03_shutin"]
            on = 1 - window(d, a_, b_)
            tr.add("esp03_shutin", "operational", "shutdown", [f"{name}.frequency"], at(a_), at(b_),
                   "ESP-03 shut in (flowline work) and restarted.")
        hz = hz * on + ar1(n, 0.5, 0.05, rng) * on
        res_p = 1800 - 2.2 * d + ar1(n, 0.999, 8, rng)  # reservoir depletion
        pi = rng.uniform(1.4, 2.2)  # bbl/d/psi
        wear = ramp(d, *sch["esp04_pump_wear"]) if w == 4 else 0 * d
        if w == 4:
            tr.add("esp04_pump_wear", "fault", "pump_wear", [f"{name}.rate", f"{name}.motor_amps", f"{name}.intake_p"],
                   at(sch["esp04_pump_wear"][0]), at(days_),
                   "ESP-04 stage wear: less head per Hz, rate falls, intake pressure rises.")
        head_factor = (hz / 60) ** 2 * (1 - 0.25 * wear)
        rate = np.clip(pi * (res_p - 450 / np.maximum(head_factor, 0.1)) * 0.6, 0, None) * on
        intake_p = (res_p - rate / pi) * on + (1 - on) * res_p * 0.95
        gas = window(d, *sch["esp02_gas_interference"]) if w == 2 else 0 * d
        if w == 2:
            tr.add("esp02_gas_interference", "fault", "gas_interference",
                   [f"{name}.motor_amps", f"{name}.intake_p", f"{name}.rate"],
                   at(sch["esp02_gas_interference"][0]), at(sch["esp02_gas_interference"][1]),
                   "ESP-02 gas interference: erratic low amps, intake pressure dips, rate drops.")
        leak = ramp(d, *sch["esp06_tubing_leak"]) if w == 6 else 0 * d
        if w == 6:
            tr.add("esp06_tubing_leak", "fault", "tubing_leak", [f"{name}.discharge_p", f"{name}.rate",
                                                                f"{name}.tubing_p"], at(sch["esp06_tubing_leak"][0]), at(days_),
                   "ESP-06 tubing leak: discharge and tubing pressure fall, surface rate drops; amps fall slightly.")
        cyc = np.sin(2 * np.pi * d * 24 / 1.3) * rng.normal(1, 0.3, n)  # gas slugging, ~1.3 h period
        amps = (32 + 0.9 * (hz - 50) + 0.012 * rate * (1 + 0.15 * wear) - 4 * leak) * on
        amps = amps - gas * (5 + 4 * cyc) + ar1(n, 0.8, 0.4, rng) * on
        intake_p = intake_p - gas * (60 + 40 * np.abs(cyc)) + ar1(n, 0.9, 4, rng)
        rate = rate * (1 - 0.35 * gas) * (1 - 0.45 * leak)
        discharge_p = (intake_p + 3000 * head_factor) * on * (1 - 0.18 * leak) + ar1(n, 0.9, 10, rng)
        tubing_p = (180 + 0.05 * rate) * (1 - 0.4 * leak) + ar1(n, 0.9, 3, rng)
        cooling = ramp(d, *sch["esp07_motor_cooling"]) if w == 7 else 0 * d
        if w == 7:
            tr.add("esp07_motor_cooling", "fault", "motor_cooling", [f"{name}.motor_t"],
                   at(sch["esp07_motor_cooling"][0]), at(days_),
                   "ESP-07 motor cooling loss (scale / low fluid velocity past motor): motor temperature climbs.")
        intake_t = 175 + ar1(n, 0.99, 0.5, rng)
        motor_t = (intake_t + 35 + 0.4 * (amps - 30) + 45 * cooling) * on + (1 - on) * intake_t + ar1(n, 0.95, 0.7, rng)
        vib = (0.6 + 0.08 * wear + 0.15 * gas * np.abs(cyc)) * on + np.abs(ar1(n, 0.6, 0.04, rng))
        if w == 8:
            a_, b_ = sch["esp08_frozen_gauge"]
            m = window(d, a_, b_) > 0
            intake_p = stuck(intake_p, m)
            tr.add("esp08_frozen_gauge", "data", "stuck_sensor", [f"{name}.intake_p"], at(a_), at(b_),
                   "ESP-08 downhole intake gauge frozen (communication fault).")
        rate_meas = rate * np.exp(ar1(n, 0.5, 0.03, rng))
        for tag, v in {"frequency": hz, "motor_amps": amps, "intake_p": intake_p, "discharge_p": discharge_p,
                       "motor_t": motor_t, "intake_t": intake_t, "vibration": vib, "tubing_p": tubing_p,
                       "rate": rate_meas}.items():
            v = v.copy()
            v[rng.random(n) < 0.01] = np.nan  # SCADA dropouts
            cols[f"{name}.{tag}"] = v
    df = pd.DataFrame(cols, index=idx).round(3)
    tags = {c: c for c in df.columns}
    hier = pd.DataFrame([{"element": c.split(".")[0], "template": "esp", "attribute": c.split(".")[1], "tag": c}
                         for c in df.columns])
    return Scenario("esp_wells", df, tr.frame(), tags,
                    {"train_end": at(25), "hierarchy": hier, "wells": [f"ESP-{w:02d}" for w in range(1, n_wells + 1)],
                     "setpoints": {"motor_t": {"high": 270, "high_high": 290}}})


# ====================================================================== gas lift field
def gas_lift_field(n_wells: int = 24, days_: float = 14, seed: int = 4, start: str = "2026-02-01") -> Scenario:
    """A gas-lift field: dozens of wells with *infrequently, irregularly polled* surface
    pressures, fed by a 3-unit gas-lift compression station.

    Per well (polled every ~15 min with jitter and missed polls): ``casing_p``,
    ``tubing_p``, ``flowline_p``, ``inj_rate`` (Mscf/d), ``inj_sp``. Station (1 min):
    ``GLC.suction_p``, ``GLC.header_p``, ``GLC.unit_A/B/C_speed``, ``GLC.total_inj``. Facility
    meters (1 min): ``FAC.liquid``, ``FAC.oil`` (bbl/d) - the only production measurement.

    Each well has a gas-lift performance curve (liquid vs injection) and some wells are shut in for a
    few hours at random (natural step tests). ``meta["well_tests"]`` holds *stale* tests (20-150 days
    old), some taken at non-standard conditions (high back-pressure, different injection rate), and
    two wells (GL-11, GL-17) have lost ~35 % since their test. ``meta["true_performance"]`` has the true
    current rates and marginal oil per Mscf of lift gas, for scoring virtual well tests and gas
    reallocation.

    Truth
    -----
    * ``compression_upset`` (fault) unit B trips for 4 h: header pressure falls, injection falls
      on *every* well, tubing pressures sag and many wells start heading - one root cause, dozens of symptoms.
    * ``GL-07_valve_failure`` (fault) unloading valve stuck open: casing down, injection up, tubing up.
    * ``GL-13_heading`` (fault) slug/heading onset: tubing-pressure oscillation (~70 min period) grows -
      visible as a spectral change even though polling is ~15 min.
    * ``GL-02_choke_freeze`` (fault) hydrate in injection choke: injection decays to ~0, casing falls.
    * ``GL-19_frozen_casing`` (data) casing pressure transmitter frozen.
    * ``optimisation_setpoints`` (operational) injection setpoints raised on wells 1-6 together.
    Training-safe: first 4 days.
    """
    rng = np.random.default_rng(seed)
    freq = "1min"
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    # station -------------------------------------------------------------
    trip = window(d, 9.3, 9.3 + 4 / 24)
    tr.add("compression_upset", "fault", "compression_upset", ["GLC.unit_B_speed", "GLC.header_p"],
           at(9.3), at(9.3 + 4 / 24 + 2 / 24), "Gas-lift compressor unit B trips for 4 h; header pressure collapses "
           "and injection falls field-wide (2 h recovery).", cause="GLC.unit_B_speed")
    units = {}
    for u in "ABC":
        sp = 1150 + ar1(n, 0.995, 6, rng)
        if u == "B":
            sp = sp * (1 - lag(trip, 5))
        units[u] = sp
    capacity = sum(units.values()) / 3450
    header_p = 1180 * lag(0.78 + 0.22 * capacity, 25) + ar1(n, 0.99, 4, rng)
    suction_p = 95 + 25 * (1 - capacity) + ar1(n, 0.99, 1.5, rng)
    cols: dict[str, np.ndarray] = {"GLC.suction_p": suction_p, "GLC.header_p": header_p,
                                   **{f"GLC.unit_{u}_speed": v for u, v in units.items()}}
    hdr_frac = header_p / 1180
    total_inj = np.zeros(n)
    opt = ramp(d, 4.5, 4.52)
    tr.add("optimisation_setpoints", "operational", "setpoint",
           [f"GL-{w:02d}.inj_sp" for w in range(1, 7)], at(4.5), at(4.52),
           "Injection setpoints on GL-01..06 raised together after a field optimisation run.")
    hier = []
    fac_liq = np.zeros(n)
    fac_oil = np.zeros(n)
    tests, true_rows, shutins = [], [], []
    on_all: dict[str, np.ndarray] = {}
    oil_all: dict[str, np.ndarray] = {}
    for w in range(1, n_wells + 1):
        name = f"GL-{w:02d}"
        sp = np.full(n, rng.uniform(500, 900))
        # well performance: liquid = q0 + (qmax - q0)(1 - exp(-inj/kq)) - c inj  (gas-lift performance curve)
        qmax, kq = rng.uniform(400, 1600), rng.uniform(250, 900)
        q0, cq, wc = 0.15 * qmax, rng.uniform(0.0, 0.25), rng.uniform(0.3, 0.9)
        # occasional shut-ins (natural "tests": the facility total drops by this well's rate)
        on = np.ones(n)
        for _ in range(rng.integers(0, 3)):
            s0 = rng.uniform(0.5, days_ - 1)
            on *= 1 - window(d, s0, s0 + rng.uniform(2, 8) / 24)
        if (on < 1).any():
            shutins.append(name)
        on_all[name] = on
        if w <= 6:
            sp = sp * (1 + 0.2 * opt)
        inj = sp * np.clip((hdr_frac - 0.55) / 0.45, 0, 1.1) ** 0.8  # choke-limited when header falls
        inj = lag(inj, 8) * np.exp(ar1(n, 0.9, 0.02, rng))
        valve = ramp(d, 6.0, 6.05) if w == 7 else 0 * d
        if w == 7:
            tr.add("GL-07_valve_failure", "fault", "valve_failure", [f"{name}.casing_p", f"{name}.inj_rate",
                                                                    f"{name}.tubing_p"], at(6.0), at(days_),
                   "GL-07 unloading valve stuck open: casing pressure drops ~90 psi, injection up 25 %, tubing up.")
        freeze = ramp(d, 10.6, 11.2) if w == 2 else 0 * d
        if w == 2:
            tr.add("GL-02_choke_freeze", "fault", "hydrate", [f"{name}.inj_rate", f"{name}.casing_p"],
                   at(10.6), at(11.8), "GL-02 hydrate in the injection choke: injection decays, casing pressure falls.")
            freeze = freeze * (1 - ramp(d, 11.6, 11.8))  # cleared by methanol
        inj = inj * (1 + 0.25 * valve) * (1 - 0.95 * freeze) * on
        casing = header_p * 0.82 - 0.04 * (sp - inj) - 90 * valve + ar1(n, 0.98, 3, rng) + (1 - on) * 0.13 * header_p
        casing = casing - 160 * freeze
        # tubing: depends on lift efficiency; heading oscillation for unstable wells
        unstable = (inj / sp) < 0.75  # under-injected wells head
        head_amp = 25 * lag(unstable.astype(float), 30)
        heading = ramp(d, 7.5, 8.0) if w == 13 else 0 * d
        if w == 13:
            tr.add("GL-13_heading", "fault", "heading", [f"{name}.tubing_p"], at(7.5), at(days_),
                   "GL-13 starts heading: ~70 min tubing-pressure oscillation, 60 psi amplitude.")
        phase = rng.uniform(0, 2 * np.pi)
        osc = (head_amp + 60 * heading) * np.sin(2 * np.pi * d * 24 * 60 / 70 + phase)
        liq = (q0 + (qmax - q0) * (1 - np.exp(-inj / kq)) - cq * inj) * (1 - 0.15 * valve) * (1 - 0.1 * heading)
        liq = liq * on * np.exp(ar1(n, 0.95, 0.03, rng))
        fac_liq += liq
        fac_oil += liq * (1 - wc)
        oil_all[name] = liq * (1 - wc)
        flp = 110 + ar1(n, 0.99, 3, rng)
        tubing = flp + 40 + 0.03 * inj + 0.04 * liq + 45 * valve + osc * on + ar1(n, 0.9, 3, rng) + (1 - on) * 260
        base = slice(0, int(n * 4 / days_))
        i_now = float(np.median(sp))
        true_rows.append({"well": name, "liquid": float(liq[base][on[base] > 0].mean()),
                          "oil": float((liq * (1 - wc))[base][on[base] > 0].mean()), "inj": i_now, "water_cut": wc,
                          "marginal_bbl_per_mscf": float(((qmax - q0) / kq * np.exp(-i_now / kq) - cq) * (1 - wc)),
                          "qmax": qmax, "kq": kq, "q0": q0, "c": cq})
        # well tests: stale (20-150 days old), some into non-standard conditions
        age = rng.uniform(20, 150)
        cond = rng.choice(["standard", "standard", "high_backpressure", "different_injection"])
        decline = np.exp(-0.35 * age / 365)  # the well has declined since the test
        f = {"standard": 1.0, "high_backpressure": 0.8, "different_injection": rng.choice([0.75, 1.2])}[cond]
        if w in (11, 17):  # damaged since the test
            decline *= 0.65
        inj_at_test = i_now * (0.6 if cond == "different_injection" else 1)
        tests.append({"well": name, "date": idx[0] - pd.Timedelta(days=age),
                      "liquid": true_rows[-1]["liquid"] / decline * f, "oil": true_rows[-1]["oil"] / decline * f,
                      "inj_at_test": inj_at_test, "condition": cond})
        if w == 19:
            casing = stuck(casing, window(d, 5.0, 7.0) > 0)
            tr.add("GL-19_frozen_casing", "data", "stuck_sensor", [f"{name}.casing_p"], at(5.0), at(7.0),
                   "GL-19 casing pressure transmitter frozen (RTU comms).")
        total_inj += inj
        for tag, v in {"casing_p": casing, "tubing_p": tubing, "flowline_p": flp, "inj_rate": inj, "inj_sp": sp}.items():
            cols[f"{name}.{tag}"] = poll(v, idx, "15min", 0.4, rng, drop=0.05)
            hier.append({"element": name, "template": "gas_lift_well", "attribute": tag, "tag": f"{name}.{tag}"})
    cols["GLC.total_inj"] = total_inj + ar1(n, 0.9, 30, rng)
    cols["FAC.liquid"] = fac_liq * np.exp(rng.normal(0, 0.01, n))
    cols["FAC.oil"] = fac_oil * np.exp(rng.normal(0, 0.012, n))
    for tag in ["suction_p", "header_p", "unit_A_speed", "unit_B_speed", "unit_C_speed", "total_inj"]:
        hier.append({"element": "GLC", "template": "gas_lift_compression", "attribute": tag, "tag": f"GLC.{tag}"})
    df = pd.DataFrame(cols, index=idx).round(2)
    tags = {c: c for c in df.columns}
    return Scenario("gas_lift_field", df, tr.frame(), tags,
                    {"train_end": at(4.4), "hierarchy": pd.DataFrame(hier),
                     "wells": [f"GL-{w:02d}" for w in range(1, n_wells + 1)],
                     "well_tests": pd.DataFrame(tests), "true_performance": pd.DataFrame(true_rows).set_index("well"),
                     "wells_with_shutins": shutins, "true_on": pd.DataFrame(on_all, index=idx),
                     "true_oil": pd.DataFrame(oil_all, index=idx).resample("1h").mean()})
