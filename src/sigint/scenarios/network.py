"""Gas gathering network: ten wells on chokes, two manifolds, a trunk line and a plant inlet with slug catcher.
Built for flow-assurance, leak-detection and deferment examples."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._base import Scenario, _Truth, ar1, days, ramp, window
from .wells import arps

C_CHOKE = 4.0e-6  # Gilbert-type critical-flow coefficient: q (MMscfd) = C * S^1.89 * p_up (psia)


def gathering_network(days_: float = 24, freq: str = "1min", seed: int = 33, start: str = "2026-01-06") -> Scenario:
    """Ten gas wells ``G01``-``G10`` -> manifolds ``M1`` (G01-G05) and ``M2`` (G06-G10) -> junction ``J`` ->
    ``PLANT``.

    Per well: ``Gxx.rate`` (MMscfd, wellhead meter), ``Gxx.p_tubing`` (psig, upstream of the choke),
    ``Gxx.p_flowline`` (psig, downstream), ``Gxx.t_flowline`` (F, downstream of the choke), ``Gxx.choke`` (64ths).
    Network: ``M1.p``, ``M2.p``, ``J.p``, ``PLANT.p`` (psig), ``PLANT.gas`` (MMscfd inlet meter),
    ``SC.level`` (%, slug catcher), ``PLANT.running`` (0/1), ``AMB.t`` (F). Trunk M1 -> J is 8 miles.
    Tubing ID 2.441 in for the Turner check.

    Truth
    -----
    * ``g01_bean_up`` (operational) G01 choke opened 4/64 on day 4: rate and pressures change, choke
      *coefficient* does not (size is known).
    * ``g03_choke_erosion`` (fault) G03 effective bean grows (erosion / washed trim) from day 6: choke coefficient
      +30 % by day 18.
    * ``g05_flowline_restriction`` (fault) G05 flowline dP/q^2 rises 60 % from day 5 (wax / scale).
    * ``g04_planned_shutin`` (operational) G04 shut in 12 h on day 8 for maintenance.
    * ``g07_hydrate`` (fault) cold night on day 11: G07 flowline drops into the hydrate region, restriction
      builds over ~5 h, rate falls 60 %, cleared by methanol after 8 h.
    * ``plant_trip`` (fault) plant inlet compressor trips day 13.4 for 5 h: wells back out and shut in.
    * ``m2_slugging`` (fault) days 15-16.5 at turndown: severe slugging in the M2 line (25-min cycles in J.p and
      slug-catcher level).
    * ``g09_liquid_loading`` (fault) G09 declines below its Turner critical rate from ~day 10 and starts heading.
    * ``trunk_leak`` (fault) 1.2 MMscfd leak on the M1 -> J trunk, 5 miles from M1, from day 19.
    Training-safe: first 3 days.
    """
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=int(pd.Timedelta(days=days_) / pd.Timedelta(freq)), freq=freq)
    n, d = len(idx), days(idx)
    tr = _Truth()

    def at(x: float) -> pd.Timestamp:
        return idx[0] + pd.Timedelta(days=x)

    hod = (d % 1) * 24
    cold = window(d, 10.6, 11.6, rise=0.15)
    amb = 30 + 9 * np.sin(2 * np.pi * (hod - 15) / 24) - 25 * cold + ar1(n, 0.998, 2, rng)
    wells = [f"G{i:02d}" for i in range(1, 11)]
    plant_down = window(d, 13.4, 13.4 + 5 / 24)
    tr.add("plant_trip", "fault", "plant_trip", ["PLANT.running", "PLANT.p", "PLANT.gas"], at(13.4),
           at(13.4 + 5 / 24), "Plant inlet compressor trips for 5 h: field backs out; wells shut in on high pressure.",
           cause="PLANT.running")
    p_plant = 780 + ar1(n, 0.995, 5, rng) + 380 * ramp(d - 13.4, 0, 0.06) * plant_down
    slug = window(d, 15.0, 16.5)
    turndown = 1 - 0.25 * window(d, 14.8, 16.7, rise=0.1)  # M2 wells choked back
    tr.add("m2_slugging", "fault", "slugging", ["J.p", "SC.level", "M2.p"], at(15.0), at(16.5),
           "Severe slugging in the M2 line at turndown: ~25-minute pressure and slug-catcher cycles.")
    leak = 1.2 * (d >= 19.0)
    tr.add("trunk_leak", "fault", "leak", ["J.p", "M1.p", "PLANT.gas"], at(19.0), at(days_),
           "1.2 MMscfd leak on the M1 -> J trunk, 5 miles downstream of M1.")
    # well rates (exogenous): decline + noise + events
    q = {}
    on = {}
    chokes = {}
    for i, w in enumerate(wells):
        qi = rng.uniform(3.2, 6.0)
        base = arps(d + rng.uniform(30, 300), qi, 0.6, 0.6) if w != "G09" else 3.0 * np.exp(-0.035 * d)
        q[w] = base * (1 + ar1(n, 0.995, 0.02, rng)) * (turndown if i >= 5 else 1)
        on[w] = 1 - plant_down
        size = (qi / (C_CHOKE * rng.uniform(1900, 2400))) ** (1 / 1.89)
        chokes[w] = np.full(n, float(2 * round(size / 2))) * ((turndown ** (1 / 1.89)) if i >= 5 else 1)
    chokes["G01"] = np.where(d >= 4.0, chokes["G01"][0] + 4, chokes["G01"][0])
    q["G01"] = q["G01"] * np.where(d >= 4.0, ((chokes["G01"][0] + 4) / chokes["G01"][0]) ** 1.89, 1.0)
    tr.add("g01_bean_up", "operational", "choke_change", ["G01.choke", "G01.rate"], at(4.0), at(4.05),
           "G01 choke opened 4/64 to increase rate.")
    shut4 = window(d, 8.0, 8.5)
    on["G04"] = on["G04"] * (1 - shut4)
    tr.add("g04_planned_shutin", "operational", "planned_shutin", ["G04.rate"], at(8.0), at(8.5),
           "G04 shut in 12 h for planned wellhead maintenance.")
    hyd = window(d, 11.0, 11.0 + 8 / 24)
    hyd_build = np.clip((d - 11.0) * 24 / 5, 0, 1) * hyd
    q["G07"] = q["G07"] * (1 - 0.6 * hyd_build)
    tr.add("g07_hydrate", "fault", "hydrate", ["G07.p_flowline", "G07.rate", "G07.t_flowline"], at(11.0),
           at(11.0 + 8 / 24), "Hydrate forming in G07 flowline on a cold night: restriction builds, rate falls 60 %.")
    load = ramp(d, 9.5, 12.0)
    q["G09"] = q["G09"] * (1 - 0.25 * load) * (1 + load * 0.25 * np.sin(2 * np.pi * d * 24 / 3.0)
                                                + load * ar1(n, 0.9, 0.12, rng))
    tr.add("g09_liquid_loading", "fault", "liquid_loading", ["G09.rate", "G09.p_tubing"], at(11.0), at(days_),
           "G09 below its Turner critical rate: liquid loading, heading rate and rising tubing pressure.")
    for w in wells:
        q[w] = np.clip(q[w], 0, None) * on[w]
    q1 = sum(q[w] for w in wells[:5])
    q2 = sum(q[w] for w in wells[5:])
    # hydraulics (gas: P^2 drop proportional to k q^2)
    pa = p_plant + 14.7
    k_jp, k_1, k_2 = 0.9, 1.6, 2.0  # (psia^2 / MMscfd^2) per segment (k_1 per 8 miles)
    pj = np.sqrt(pa**2 + k_jp * (q1 + q2 - leak) ** 2 * 60)
    slug_osc = slug * (0.5 + 0.5 * np.sin(2 * np.pi * d * 24 * 60 / 25)) ** 3
    pj = pj + 18 * slug_osc
    x_leak = 5 / 8
    q1_down = q1 - leak
    pm1 = np.sqrt(pj**2 + k_1 * 60 * (q1**2 * x_leak + q1_down**2 * (1 - x_leak)))
    pm2 = np.sqrt(pj**2 + k_2 * 60 * q2**2) + 25 * slug_osc
    out: dict[str, np.ndarray] = {}
    restr5 = 1 + 0.6 * ramp(d, 5.0, days_)
    tr.add("g05_flowline_restriction", "fault", "restriction", ["G05.p_flowline"], at(9.0), at(days_),
           "G05 flowline restriction (wax / scale): flow-normalised dP up 60 % over two weeks.")
    erosion = 1 + 0.2 * ramp(d, 6.0, 18.0)
    tr.add("g03_choke_erosion", "fault", "choke_erosion", ["G03.p_tubing", "G03.rate"], at(10.0), at(days_),
           "G03 choke trim eroding: effective bean grows, choke coefficient +20 %.")
    for i, w in enumerate(wells):
        pm = pm1 if i < 5 else pm2
        kf = rng.uniform(150, 400) * (restr5 if w == "G05" else 1)
        if w == "G07":
            kf = kf * (1 + 9 * hyd_build ** 1.5)
        pfl = np.sqrt(pm**2 + kf * q[w] ** 2)
        c_eff = C_CHOKE * (erosion if w == "G03" else 1)
        p_up_flow = q[w] / (c_eff * chokes[w] ** 1.89) - 14.7  # critical flow: q = C S^1.89 p_up
        sitp = 2400 + i * 40
        p_up = np.where(on[w] > 0, np.maximum(p_up_flow, pfl * 1.9), sitp - 900 * np.exp(
            -np.clip(d - 13.4, 0, None) * 24 * 2) * plant_down)
        if w == "G04":
            p_up = np.where(shut4 > 0, sitp - 600 * np.exp(-np.clip(d - 8.0, 0, None) * 24), p_up)
        if w == "G09":
            p_up = p_up + 140 * load
        # flowing temperature downstream of the choke: Joule-Thomson cooling, approaching ambient along flowline
        wamb = 0.5 if w == "G07" else 0.4  # G07 has the longest flowline
        t_fl = np.where(q[w] > 0.05, (1 - wamb) * (112 + 2 * q[w]) + wamb * amb - 0.007 * (p_up - pfl), amb + 5)
        out[f"{w}.rate"] = q[w] + rng.normal(0, 0.01, n) * (q[w] > 0)
        out[f"{w}.p_tubing"] = p_up + rng.normal(0, 3, n)
        out[f"{w}.p_flowline"] = pfl - 14.7 + rng.normal(0, 1.5, n)
        out[f"{w}.t_flowline"] = t_fl + rng.normal(0, 0.4, n)
        out[f"{w}.choke"] = chokes[w]
    sc = 45 + 30 * slug_osc + ar1(n, 0.99, 1.5, rng) - 10 * plant_down
    data = {"AMB.t": amb, "PLANT.p": p_plant + rng.normal(0, 1, n), "PLANT.gas": q1 + q2 - leak + rng.normal(0, 0.05, n),
            "PLANT.running": 1 - plant_down, "J.p": pj - 14.7 + rng.normal(0, 1, n),
            "M1.p": pm1 - 14.7 + rng.normal(0, 1, n), "M2.p": pm2 - 14.7 + rng.normal(0, 1, n), "SC.level": sc,
            **out}
    df = pd.DataFrame(data, index=idx).round(4)
    meta = {"train_end": at(3.0), "wells": wells, "manifolds": {"M1": wells[:5], "M2": wells[5:]},
            "trunk_length_mi": 8.0, "leak_at_mi": 5.0, "tubing_id_in": 2.441, "planned": ["g04_planned_shutin"]}
    return Scenario("gathering_network", df, tr.frame(), {c: c for c in df.columns}, meta)
