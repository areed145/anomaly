"""Process-plant scenarios: a controlled column with coordinated setpoint changes, and a
multi-facility balance of plant with an APC (MPC) layer."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, lag, ramp, window


# ====================================================================== controlled column
class _PI:
    def __init__(self, kc: float, ti: float, op0: float, lo: float = 0.0, hi: float = 100.0, direct: bool = False):
        self.kc, self.ti, self.op, self.lo, self.hi = kc, ti, op0, lo, hi
        self.sign = -1.0 if direct else 1.0
        self.e_prev = 0.0

    def step(self, sp: float, pv: float, auto: bool = True) -> float:
        e = self.sign * (sp - pv)
        if auto:
            self.op += self.kc * (e - self.e_prev + e / self.ti)
            self.op = min(max(self.op, self.lo), self.hi)
        self.e_prev = e
        return self.op


def column_unit(days_: float = 8, seed: int = 7, start: str = "2026-05-01") -> Scenario:
    """A stabiliser / distillation column under basic PID control, at 1-min resolution.

    Loops (each with ``.pv``, ``.sp``, ``.op``, ``.mode`` 1=auto 0=manual):
    ``FC_feed``, ``TC_tray`` (steam), ``FC_reflux``, ``PC_col`` (overhead valve),
    ``LC_bot`` (bottoms valve), ``LC_drum`` (distillate valve). Plus ``T_tray1..T_tray6``,
    ``dp_col``, ``steam_flow``, ``bottoms_flow``, ``distillate_flow``, ``rvp`` (lab, ~every 4 h).

    Truth
    -----
    * ``rate_increase`` (operational) operators raise feed 15 % and *coordinate* steam/temperature and
      reflux setpoints within 20 min - everything moves, nothing is wrong.
    * ``spec_change``  (operational) TC setpoint +4 F with reflux +5 % for a product spec change.
    * ``tc_manual``    (operational) TC in manual for 2 h.
    * ``lc_bot_stiction`` (fault) bottoms level valve develops stiction: level/OP limit cycle.
    * ``feed_composition`` (fault) unannounced lighter feed: steam OP and tray profile shift with no SP move.
    * ``reflux_meter_drift`` (fault) reflux flow meter reads high; the loop holds PV=SP so real reflux
      falls - only visible through relationships (top temperatures, drum level, column dP).
    Training-safe: first 1.9 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(days_ * 1440), freq="1min")
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    # setpoints (operator actions)
    feed_sp = 100 * (1 + 0.15 * ramp(d, 2.0, 2.003))
    tc_sp = 240 + 3 * ramp(d, 2.006, 2.01) + 4 * ramp(d, 3.5, 3.502)
    reflux_sp = 45 * (1 + 0.10 * ramp(d, 2.01, 2.014)) * (1 + 0.05 * ramp(d, 3.505, 3.507))
    pc_sp = np.full(n, 120.0)
    lcb_sp = np.full(n, 50.0)
    lcd_sp = np.full(n, 50.0)
    tr.add("rate_increase", "operational", "coordinated_setpoints",
           ["FC_feed.sp", "TC_tray.sp", "FC_reflux.sp"], at(2.0), at(2.014),
           "Planned 15 % rate increase with coordinated temperature and reflux setpoint moves.")
    tr.add("spec_change", "operational", "coordinated_setpoints", ["TC_tray.sp", "FC_reflux.sp"], at(3.5), at(3.507),
           "Product spec change: tray temperature +4 F and reflux +5 %.")
    tc_auto = 1 - window(d, 1.2, 1.2 + 2 / 24)
    tr.add("tc_manual", "operational", "manual_mode", ["TC_tray.mode"], at(1.2), at(1.2 + 2 / 24),
           "Tray temperature controller in manual for 2 h (instrument tech check).")
    comp = ramp(d, 5.5, 5.55) * (1 - ramp(d, 6.0, 6.05))
    tr.add("feed_composition", "fault", "disturbance", ["TC_tray.op", "T_tray5", "T_tray6", "steam_flow"],
           at(5.5), at(6.05), "Unannounced lighter feed for 12 h.")
    drift = 0.14 * ramp(d, 6.3, 7.0)
    tr.add("reflux_meter_drift", "fault", "meter_drift", ["FC_reflux.pv", "T_tray1", "T_tray2", "LC_drum.op", "dp_col"],
           at(6.3), at(days_), "Reflux meter drifts to read 14 % high; real reflux falls while PV = SP.")
    stic_on = d >= 4.2
    tr.add("lc_bot_stiction", "fault", "valve_stiction", ["LC_bot.pv", "LC_bot.op"], at(4.2), at(5.4),
           "Bottoms level valve stiction (packing tightened) until the valve is stroked/lubricated on day 5.4.")
    stic_on &= d < 5.4

    feed_d = ar1(n, 0.98, 1.0, rng)
    amb = 2 * np.sin(2 * np.pi * (d % 1 - 0.3))
    c_feed, c_tc, c_ref = _PI(0.4, 2, 50), _PI(0.25, 20, 50), _PI(0.5, 2, 50)
    c_pc, c_lcb, c_lcd = _PI(1.0, 10, 50, direct=True), _PI(1.2, 30, 50, direct=True), _PI(1.0, 30, 50, direct=True)
    feed = steam = reflux = 0.0
    t_bot, p, lb, ld, valve_b = 240.0, 120.0, 50.0, 50.0, 50.0
    out = {k: np.zeros(n) for k in ["feed", "steam", "reflux", "reflux_meas", "t_bot", "p", "lb", "ld", "op_feed",
                                    "op_tc", "op_ref", "op_pc", "op_lcb", "op_lcd", "valve_b", "bott", "dist", "t_top"]}
    feed = 100.0
    steam, reflux = 60.0, 45.0
    for i in range(n):
        # measurements
        reflux_meas = reflux * (1 + drift[i]) + rng.normal(0, 0.3)
        feed_meas = feed + rng.normal(0, 0.5)
        t_meas = t_bot + rng.normal(0, 0.15)
        p_meas = p + rng.normal(0, 0.2)
        # controllers
        op_f = c_feed.step(feed_sp[i], feed_meas)
        op_t = c_tc.step(tc_sp[i], t_meas, auto=bool(tc_auto[i]))
        op_r = c_ref.step(reflux_sp[i], reflux_meas)
        op_p = c_pc.step(pc_sp[i], p_meas)
        op_b = c_lcb.step(lcb_sp[i], lb + rng.normal(0, 0.3))
        op_d = c_lcd.step(lcd_sp[i], ld + rng.normal(0, 0.3))
        # valves / process (1-min Euler)
        if stic_on[i]:
            if abs(op_b - valve_b) > 4.0:  # stick band 4 %, then slip
                valve_b = op_b + np.sign(valve_b - op_b) * 0.5
        else:
            valve_b += (op_b - valve_b) * 0.6
        feed += (2.0 * op_f + feed_d[i] - feed) / 2.0
        steam += (1.2 * op_t - steam) / 3.0
        reflux += (0.9 * op_r - reflux) / 1.5
        t_ss = 152 + 1.6 * steam - 0.38 * feed - 14 * comp[i] + 0.2 * (p - 120) - 0.06 * reflux
        t_bot += (t_ss - t_bot) / 12.0
        vapor = 0.45 * feed + 0.35 * steam + 6 * comp[i]
        p += (120 + 0.25 * (vapor - 66) - 0.5 * (op_p - 50) + amb[i] - p) / 4.0
        bott = 1.6 * valve_b
        lb += (0.8 * feed - bott) / 40.0
        dist = 1.1 * op_d
        ld += (vapor + 0.2 * reflux - reflux - dist) / 30.0
        for k, v in zip(["feed", "steam", "reflux", "reflux_meas", "t_bot", "p", "lb", "ld", "op_feed", "op_tc", "op_ref",
                         "op_pc", "op_lcb", "op_lcd", "valve_b", "bott", "dist"],
                        [feed_meas, steam, reflux, reflux_meas, t_meas, p_meas, lb, ld, op_f, op_t, op_r, op_p, op_b, op_d,
                         valve_b, bott, dist], strict=True):
            out[k][i] = v
    t_top = 128 + 0.3 * (out["p"] - 120) - 0.45 * (out["reflux"] - 45) + 0.08 * (out["steam"] - 60) + 4 * comp
    t_top = lag(t_top, 5) + ar1(n, 0.9, 0.2, rng)
    trays = {f"T_tray{k}": t_top + (out["t_bot"] - t_top) * f + ar1(n, 0.9, 0.25, rng)
             for k, f in enumerate([0.0, 0.15, 0.35, 0.55, 0.78, 1.0], start=1)}
    dp = 2.0 + 0.012 * (0.45 * out["feed"] + 0.35 * out["steam"]) + 0.015 * out["reflux"] + ar1(n, 0.9, 0.02, rng)
    rvp = 9.0 - 0.06 * (out["t_bot"] - 240) + 0.8 * comp + rng.normal(0, 0.1, n)
    rvp_lab = np.full(n, np.nan)
    j = 0
    while j < n:
        rvp_lab[j] = rvp[j]
        j += int(240 * rng.uniform(0.7, 1.3))
    df = pd.DataFrame({
        "FC_feed.pv": out["feed"], "FC_feed.sp": feed_sp, "FC_feed.op": out["op_feed"], "FC_feed.mode": 1.0,
        "TC_tray.pv": out["t_bot"], "TC_tray.sp": tc_sp, "TC_tray.op": out["op_tc"], "TC_tray.mode": tc_auto,
        "FC_reflux.pv": out["reflux_meas"], "FC_reflux.sp": reflux_sp, "FC_reflux.op": out["op_ref"], "FC_reflux.mode": 1.0,
        "PC_col.pv": out["p"], "PC_col.sp": pc_sp, "PC_col.op": out["op_pc"], "PC_col.mode": 1.0,
        "LC_bot.pv": out["lb"], "LC_bot.sp": lcb_sp, "LC_bot.op": out["op_lcb"], "LC_bot.mode": 1.0,
        "LC_drum.pv": out["ld"], "LC_drum.sp": lcd_sp, "LC_drum.op": out["op_lcd"], "LC_drum.mode": 1.0,
        **trays, "dp_col": dp, "steam_flow": out["steam"], "bottoms_flow": out["bott"], "distillate_flow": out["dist"],
        "rvp": rvp_lab}, index=idx).round(3)
    loops = {name: {"pv": f"{name}.pv", "sp": f"{name}.sp", "op": f"{name}.op", "mode": f"{name}.mode"}
             for name in ["FC_feed", "TC_tray", "FC_reflux", "PC_col", "LC_bot", "LC_drum"]}
    return Scenario("column_unit", df, tr.frame(), {c: c for c in df.columns}, {"train_end": at(1.9), "loops": loops})


# ====================================================================== multi-facility BoP + APC
def multi_facility(days_: float = 14, freq: str = "5min", seed: int = 8, start: str = "2026-07-01") -> Scenario:
    """Three central processing facilities (CPF-A/B/C) sharing a sales-gas header and a fuel/power
    system - the balance of plant - with an MPC (APC) layer on CPF-B.

    Per facility ``X``: ``X.inlet_gas, X.inlet_sep_p, X.comp_suction_p, X.comp_discharge_p, X.comp_discharge_t,
    X.comp_load, X.comp_speed, X.export_gas, X.fuel_gas, X.flare, X.power_mw, X.oil, X.water,
    X.water_inj_p, X.water_inj_pump, X.water_tank_lvl``. Shared: ``SALES.header_p``, ``AMBIENT.t``.
    APC on B: ``B.apc_on``, ``B.apc_export_target``, ``B.apc_speed_mv`` (+ ``_hi`` limit),
    ``B.apc_dt_limit``, ``B.apc_n_active``.

    Truth
    -----
    * ``apc_off``                (operational) APC switched off 1 day - throughput down, variance up.
    * ``B_power_meter_frozen``   (data)
    * ``apc_constraint_limited`` (fault) hot afternoon: discharge-temperature limit binds, speed MV pinned,
      export target missed for hours (APC can't deliver - should be surfaced, not hidden).
    * ``A_psv_passing``          (fault) relief valve passing to flare at A: flare up, export down.
    * ``sales_header_constraint``(fault) downstream offtake restricts the shared header: discharge pressure up
      and throughput down at *all three* facilities - one cause, three plants.
    * ``B_unmetered_loss``       (fault) B export below inlet - fuel - flare: mass-balance gap.
    * ``C_water_inj_trip``       (fault) C water injection pump trips: tank level rises, oil curtailed.
    Training-safe: first 2.5 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(day: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=day)

    hod = (d % 1) * 24
    hot = window(d, 6.45, 6.85, rise=0.08)
    amb = 88 + 14 * np.sin(2 * np.pi * (hod - 9) / 24) + 12 * hot + ar1(n, 0.995, 1.5, rng)
    hdr_c = window(d, 10.0, 10.75, rise=0.05)
    header = 1000 + 85 * hdr_c + ar1(n, 0.99, 5, rng)
    tr.add("sales_header_constraint", "fault", "offtake_constraint", ["SALES.header_p"], at(10.0), at(10.75),
           "Downstream offtake restricts the sales line: header +85 psi for 18 h; all three CPFs back out.")
    apc_on = 1 - window(d, 3.0, 4.0)
    tr.add("apc_off", "operational", "apc_off", ["B.apc_on"], at(3.0), at(4.0), "APC on CPF-B switched off for a model update.")
    tr.add("apc_constraint_limited", "fault", "apc_limited", ["B.apc_n_active", "B.comp_discharge_t", "B.export_gas"],
           at(6.5), at(6.85), "Discharge-temperature limit binds on a hot afternoon: APC pins speed, misses export target.")
    psv = window(d, 8.0, 10.0)
    tr.add("A_psv_passing", "fault", "psv_passing", ["A.flare", "A.export_gas"], at(8.0), at(10.0),
           "Relief valve passing to flare at CPF-A (2 days).")
    loss = window(d, 11.0, 12.5)
    tr.add("B_unmetered_loss", "fault", "mass_balance", ["B.export_gas", "B.inlet_gas"], at(11.0), at(12.5),
           "CPF-B export 3 % below inlet - fuel - flare (unmetered loss or meter error).")
    wtrip = window(d, 12.3, 12.3 + 10 / 24)
    tr.add("C_water_inj_trip", "fault", "pump_trip", ["C.water_inj_pump", "C.water_inj_p", "C.water_tank_lvl", "C.oil"],
           at(12.3), at(12.3 + 14 / 24), "Water injection pump trips at CPF-C for 10 h; oil curtailed to protect the tank.",
           cause="C.water_inj_pump")
    cols: dict[str, np.ndarray] = {"SALES.header_p": header, "AMBIENT.t": amb}
    for f, cap, supply in [("A", 160, 150), ("B", 220, 205), ("C", 120, 105)]:
        field = supply * (1 + 0.02 * np.sin(2 * np.pi * d / 3.1)) + ar1(n, 0.995, 2.5, rng)
        dis_p = header + {"A": 35, "B": 25, "C": 45}[f] + ar1(n, 0.95, 2, rng)
        if f == "B":
            # APC pushes load toward 95 % and lowers inlet pressure; off -> conservative operation
            push = apc_on
            ratio_lim = 1.0
            dt_raw = 230 + 0.9 * (amb - 88) + 25 * push
            limited = np.clip((dt_raw - 278) / 8, 0, 1) * apc_on
            speed_mv = 1000 + 60 * push * (1 - 0.55 * limited) + ar1(n, 0.9, 2 + 8 * (1 - push), rng)
            ratio_lim = speed_mv / 1060
            inlet = np.minimum(field * (0.97 + 0.07 * push), cap * ratio_lim) * (1 - 0.06 * hdr_c)
            dt = np.minimum(dt_raw, 280 + rng.normal(0, 0.6, n)) * apc_on + dt_raw * (1 - apc_on) - 25 * (1 - apc_on) * 0
            cols.update({"B.apc_on": apc_on, "B.apc_export_target": np.where(apc_on > 0, 205.0, np.nan),
                         "B.apc_speed_mv": speed_mv, "B.apc_speed_mv_hi": np.full(n, 1065.0),
                         "B.apc_dt_limit": np.full(n, 280.0),
                         "B.apc_n_active": apc_on * (1 + (limited > 0.05) + (limited > 0.4))})
            speed = speed_mv
        else:
            inlet = np.minimum(field, cap) * (1 - 0.08 * hdr_c) + ar1(n, 0.9, 1.0, rng)
            speed = 950 + 0.4 * (inlet - supply) + ar1(n, 0.9, 6, rng)
            dt = 225 + 0.9 * (amb - 88) + ar1(n, 0.95, 1.5, rng)
        inlet = inlet + ar1(n, 0.8, 0.6, rng)
        sep_p = 85 + 30 * (1 - inlet / cap) + 15 * hdr_c + (8 * (1 - apc_on) - 6 * apc_on if f == "B" else 0) \
            + ar1(n, 0.95, 1.0, rng)
        load = 100 * inlet / cap * np.log((dis_p + 14.7) / (sep_p + 14.7)) / np.log(1050 / 90) + ar1(n, 0.8, 0.5, rng)
        fuel = 0.028 * inlet * (0.6 + 0.4 * load / 100) + ar1(n, 0.9, 0.05, rng)
        flare = np.abs(0.3 + ar1(n, 0.9, 0.08, rng)) + (6.0 * lag(psv, 3) if f == "A" else 0) + 1.5 * hdr_c * (f == "A")
        shrink = 0.035 * inlet
        export = inlet - fuel - flare - shrink + ar1(n, 0.8, 0.4, rng)
        if f == "B":
            export = export - 0.03 * inlet * loss
        oil_pot = {"A": 22, "B": 31, "C": 15}[f] * inlet / supply
        curtail = 1 - 0.3 * lag(wtrip, 6) if f == "C" else 1.0
        oil = oil_pot * curtail * np.exp(ar1(n, 0.9, 0.01, rng))  # kbbl/d
        water = oil * {"A": 2.0, "B": 1.4, "C": 3.0}[f] * np.exp(ar1(n, 0.9, 0.01, rng))
        pump = 1 - wtrip if f == "C" else np.ones(n)
        inj_p = 1450 * lag(pump, 2) + ar1(n, 0.9, 8, rng)
        tank = 40 + ar1(n, 0.995, 2, rng) + (np.cumsum(wtrip) * 0.35 - np.cumsum(window(d, 12.72, 13.4)) * 0.3
                                             if f == "C" else 0)
        power = 4 + 0.06 * load + 2.5 * pump + ar1(n, 0.9, 0.08, rng)
        if f == "B":
            fz = window(d, 5.0, 6.0) > 0
            power = power.copy()
            power[fz] = power[np.argmax(fz) - 1]
        cols.update({f"{f}.inlet_gas": inlet, f"{f}.inlet_sep_p": sep_p, f"{f}.comp_suction_p": sep_p - 4,
                     f"{f}.comp_discharge_p": dis_p, f"{f}.comp_discharge_t": dt, f"{f}.comp_load": load,
                     f"{f}.comp_speed": speed, f"{f}.export_gas": export, f"{f}.fuel_gas": fuel, f"{f}.flare": flare,
                     f"{f}.power_mw": power, f"{f}.oil": oil, f"{f}.water": water, f"{f}.water_inj_p": inj_p,
                     f"{f}.water_inj_pump": pump, f"{f}.water_tank_lvl": tank})
    tr.add("B_power_meter_frozen", "data", "stuck_sensor", ["B.power_mw"], at(5.0), at(6.0), "CPF-B power meter frozen.")
    df = pd.DataFrame(cols, index=idx).round(3)
    hier = pd.DataFrame([{"element": f"CPF-{c.split('.')[0]}" if c[0] in "ABC" and c[1] == "." else c.split(".")[0],
                          "template": "cpf" if c[1] == "." else "shared", "attribute": c.split(".", 1)[1], "tag": c}
                         for c in df.columns])
    return Scenario("multi_facility", df, tr.frame(), {c: c for c in df.columns},
                    {"train_end": at(2.5), "hierarchy": hier, "facilities": ["A", "B", "C"]})
