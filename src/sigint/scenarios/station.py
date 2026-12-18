"""Gas compressor station: three parallel motor-driven centrifugal units, inlet filter, aftercooler, flare and
condensate tank. Built for equipment-health, energy and emissions examples."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, ramp, window

K_GAS, MW, Z = 1.28, 19.0, 0.95


def _eta(load: np.ndarray, bep: float, peak: float, curv: float) -> np.ndarray:
    """Unit efficiency vs flow: parabola around the best-efficiency point."""
    return np.maximum(peak - curv * (load / bep - 1) ** 2, 0.6)


def compressor_station(days_: float = 30, freq: str = "5min", seed: int = 21, start: str = "2026-06-01") -> Scenario:
    """Three parallel centrifugal compressors (``U1``-``U3``) on common headers.

    Per unit: ``Ux.flow`` (MMscfd through the unit, incl. recycle), ``Ux.recycle`` (MMscfd), ``Ux.speed`` (rpm),
    ``Ux.power`` (kW, motor), ``Ux.discharge_t`` (F), ``Ux.running`` (0/1). Station: ``STN.suction_p``,
    ``STN.discharge_p`` (psig), ``STN.suction_t`` (F), ``STN.flow`` (MMscfd export), ``AMB.t`` (F),
    ``FLT.dp`` (psi, inlet filter-separator), ``AC.t_in`` / ``AC.t_out`` (F, aftercooler gas side),
    ``FLR.flow`` (Mscf/d), ``FLR.pilot_t`` (F), ``TANK.p`` (oz/in2, condensate tank; hatch set 16),
    ``TANK.vru_running`` (0/1).

    The units differ: U1 is the most efficient (peak eta 0.80), U2 0.78, U3 0.74 - operators share load
    equally, so there is a load-sharing saving to find (``meta["eta_curves"]``).

    Truth
    -----
    * ``filter_plugging`` (fault) filter K rises from day 6; ``filter_change`` (operational) at day 17.5 resets it.
    * ``u3_recycle_passing`` (fault) U3 recycle valve passes 18 % of unit flow, days 8-13: energy wasted.
    * ``u1_trip`` (fault) U1 trips at day 10.2 for 3 h; the station blows down to flare (emission event).
    * ``u2_degradation`` (fault) U2 polytropic efficiency falls 7 points from day 14 to the end (fouling / wear).
    * ``aftercooler_fouling`` (fault) aftercooler UA falls 35 % from day 19: outlet approach temperature rises.
    * ``unlit_flare`` (fault) pilot out for 6 h on day 22 with routine flow going to the flare (venting).
    * ``vru_down_tank_venting`` (fault) vapour recovery unit down day 25.3 for 14 h: tank sits at hatch pressure.
    Training-safe: first 5 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(x: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=x)

    hod = (d % 1) * 24
    amb = 82 + 12 * np.sin(2 * np.pi * (hod - 9) / 24) + ar1(n, 0.995, 3, rng)
    demand = 150 + 18 * np.sin(2 * np.pi * d / 9) + np.repeat(rng.normal(0, 6, n // 288 + 2), 288)[:n] \
        + ar1(n, 0.99, 2.5, rng)
    ps = 400 + ar1(n, 0.99, 4, rng) + 0.3 * (demand - 150)
    pdis = 1100 + ar1(n, 0.99, 6, rng)
    ts = 85 + 0.35 * (amb - 82) + ar1(n, 0.99, 1, rng)
    ratio = (pdis + 14.7) / (ps + 14.7)

    eta_cfg = {"U1": (60.0, 0.80, 0.25), "U2": (55.0, 0.78, 0.25), "U3": (50.0, 0.74, 0.30)}
    running = {u: np.ones(n) for u in eta_cfg}
    trip = window(d, 10.2, 10.2 + 3 / 24)
    running["U1"] = 1 - trip
    tr.add("u1_trip", "fault", "unit_trip", ["U1.running", "U1.power", "FLR.flow"], at(10.2), at(10.2 + 3 / 24),
           "U1 trips on high vibration for 3 h; station blows down to flare, remaining units take the load.",
           cause="U1.running")
    n_run = sum(running.values())
    out: dict[str, np.ndarray] = {}
    station_power = np.zeros(n)
    mix_t = np.zeros(n)
    rec_pass = window(d, 8.0, 13.0)
    tr.add("u3_recycle_passing", "fault", "recycle_passing", ["U3.recycle", "U3.power", "U3.flow"], at(8.0),
           at(13.0), "U3 anti-surge recycle valve passing (18 % of unit flow): power wasted recompressing gas.")
    degr = 0.07 * ramp(d, 14.0, days_)
    tr.add("u2_degradation", "fault", "efficiency_loss", ["U2.discharge_t", "U2.power"], at(15.5), at(days_),
           "U2 polytropic efficiency falls 7 points (impeller fouling / labyrinth wear).")
    for u, (bep, peak, curv) in eta_cfg.items():
        share = running[u] / np.maximum(n_run, 1)
        q_net = demand * share
        rec = (0.18 * q_net * rec_pass if u == "U3" else 0 * q_net) + np.abs(ar1(n, 0.95, 0.3, rng)) * running[u]
        q = q_net + rec
        eta = _eta(q, bep, peak, curv) - (degr if u == "U2" else 0) + ar1(n, 0.99, 0.003, rng)
        m = (K_GAS - 1) / K_GAS / eta
        ts_r = ts + 459.67
        td = ts_r * ratio ** m - 459.67
        head = Z * 8.314 * (ts_r * 5 / 9) / (MW / 1000) / m * (ratio ** m - 1) / 1000  # kJ/kg
        kg_s = q * 1e6 / 379.5 * MW * 0.45359237 / 86400
        p_kw = kg_s * head / eta / 0.96 * running[u]
        speed = (8200 + 900 * (q / bep - 1) + 60 * (ratio - 2.7)) * running[u]
        out[f"{u}.flow"] = q * running[u] + rng.normal(0, 0.4, n) * running[u]
        out[f"{u}.recycle"] = rec * running[u]
        out[f"{u}.speed"] = speed + rng.normal(0, 8, n) * running[u]
        out[f"{u}.power"] = p_kw + rng.normal(0, 15, n) * running[u]
        out[f"{u}.discharge_t"] = np.where(running[u] > 0, td + rng.normal(0, 0.8, n), ts + 10 * trip)
        out[f"{u}.running"] = running[u]
        station_power += p_kw
        mix_t += td * q * running[u]
    flow_tot = sum(out[f"{u}.flow"] for u in eta_cfg) - sum(out[f"{u}.recycle"] for u in eta_cfg)
    t_in = mix_t / np.maximum(sum(out[f"{u}.flow"] for u in eta_cfg), 1)
    # aftercooler: effectiveness from NTU; fouling cuts UA
    ua = 1 - 0.35 * ramp(d, 19.0, days_)
    tr.add("aftercooler_fouling", "fault", "fouling", ["AC.t_out"], at(21.0), at(days_),
           "Aftercooler air-side fouling: UA falls 35 %, outlet temperature approach to ambient rises.")
    ntu = 2.2 * ua * (150 / np.maximum(flow_tot, 30)) ** 0.2
    eps = 1 - np.exp(-ntu)
    t_out = t_in - eps * (t_in - amb)
    # filter: K grows exponentially from day 6, changed at 17.5
    age = np.where(d < 17.5, np.clip(d - 6, 0, None), np.clip(d - 17.5 - 3, 0, None))
    kf = 1.0 * np.exp(0.11 * age)
    fdp = 3.2 * kf * (demand / 150) ** 2 + rng.normal(0, 0.08, n)
    tr.add("filter_plugging", "fault", "plugging", ["FLT.dp"], at(11.0), at(17.5),
           "Inlet filter-separator elements plugging: flow-normalised dP rising toward the 15 psi change-out.")
    tr.add("filter_change", "operational", "maintenance", ["FLT.dp"], at(17.5), at(17.6),
           "Filter elements changed (dP resets).")
    tr.add("filter_plugging_2", "fault", "plugging", ["FLT.dp"], at(24.0), at(days_),
           "New elements loading up again (faster than design: upstream solids carry-over).")
    # flare: purge + small routine; blowdown at the trip
    flare = 35 + np.abs(ar1(n, 0.97, 6, rng))
    bd = (d >= 10.2) & (d < 10.2 + 1 / 24)
    flare = flare + np.where(bd, 2600 * np.exp(-np.clip(d - 10.2, 0, 1) * 24 * 3), 0.0) + trip * 180
    pilot = 820 + ar1(n, 0.99, 15, rng)
    unlit = window(d, 22.0, 22.25)
    pilot = np.where(unlit > 0, 140 + 0.3 * (amb - 82) + rng.normal(0, 3, n), pilot)
    tr.add("unlit_flare", "fault", "unlit_flare", ["FLR.pilot_t", "FLR.flow"], at(22.0), at(22.25),
           "Flare pilot out for 6 h; routine flare gas is vented unburnt.")
    vru_down = window(d, 25.3, 25.3 + 14 / 24)
    tank = 6 + 2 * np.sin(2 * np.pi * (hod - 15) / 24) + ar1(n, 0.98, 0.5, rng)
    tank = np.where(vru_down > 0, np.minimum(16.2, 6 + 30 * np.clip(d - 25.3, 0, None)) + rng.normal(0, 0.1, n),
                    tank)
    tr.add("vru_down_tank_venting", "fault", "tank_venting", ["TANK.p", "TANK.vru_running"], at(25.3),
           at(25.3 + 14 / 24), "Vapour recovery unit down: condensate tank pressure at the 16 oz hatch set - venting.")
    data = {"STN.suction_p": ps, "STN.discharge_p": pdis, "STN.suction_t": ts, "STN.flow": flow_tot,
            "AMB.t": amb, "FLT.dp": fdp, "AC.t_in": t_in + rng.normal(0, 0.6, n),
            "AC.t_out": t_out + rng.normal(0, 0.5, n), "FLR.flow": flare, "FLR.pilot_t": pilot,
            "TANK.p": tank, "TANK.vru_running": 1 - vru_down, **out}
    df = pd.DataFrame(data, index=idx).round(3)
    tags = {c: c for c in df.columns}
    meta = {"train_end": at(5.0), "eta_curves": eta_cfg, "filter_change": at(17.5), "filter_dp_limit": 15.0,
            "eta_limit": 0.70, "hatch_set": 16.0, "power_price": 0.08, "k": K_GAS, "mw": MW}
    return Scenario("compressor_station", df, tr.frame(), tags, meta)
