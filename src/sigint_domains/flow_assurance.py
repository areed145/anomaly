"""Flow assurance: chokes, hydrates, slugging, liquid loading and restrictions.

These turn raw wellhead / flowline tags into physically meaningful indices that are easy to monitor with any
detector (or :func:`~sigint.equipment.remaining_life`):

* :func:`choke_coefficient` - rate normalised by choke flow equation; drifts up with erosion / a washed bean,
  down with plugging, scale, sand or hydrate in the choke.
* :func:`hydrate_margin` - flowing temperature minus hydrate-formation temperature at that pressure.
* :func:`hydrate_signature` - margin small *and* dP rising / rate falling: hydrate likely forming.
* :func:`slugging` - rolling spectral detection of slug flow (dominant period, amplitude, severity).
* :func:`turner_critical_rate` / :func:`liquid_loading` - gas well below its critical unloading rate.
* :func:`~sigint.equipment.resistance` (re-exported) - dP / q^2 for wax, scale, sand restriction.

Correlations are standard screening forms (Gilbert, Turner / Coleman, a log-fit hydrate curve for ~0.6 SG gas).
Pass your own curve or coefficients when you have them; the monitoring logic does not change.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sigint.equipment import resistance
from sigint.utils import to_events

__all__ = ["choke_coefficient", "hydrate_curve", "hydrate_margin", "hydrate_signature", "slugging",
           "turner_critical_rate", "liquid_loading", "resistance"]


def choke_coefficient(rate: pd.Series, p_up: pd.Series, p_down: pd.Series | None = None,
                      size: pd.Series | float | None = None, glr: pd.Series | float | None = None,
                      critical_ratio: float = 0.55, p_atm: float = 14.7, baseline: Any = None) -> pd.DataFrame:
    """Choke performance index from a Gilbert-type equation.

    Critical flow (``p_down / p_up < critical_ratio``): ``q = C * p_up * S^1.89 / GLR^0.546``.
    Sub-critical: ``q = C * S^1.89 * sqrt(p_up * (p_up - p_down)) / GLR^0.546`` (a simple continuous extension).
    ``size`` in 64ths (default: 1, i.e. fixed choke); ``glr`` in scf/bbl (default: 1). Pressures gauge (psig)
    unless ``p_atm=0``.

    Returns ``C`` and ``C_ratio`` (C / its median over ``baseline``, a slice or (start, end); default the first
    20 %), plus ``regime`` (critical / subcritical). ``C_ratio`` rising = bigger effective bean (erosion, washed
    trim, choke actually opened); falling = restriction (plugging, sand, scale, hydrate, ice).
    """
    pu = p_up + p_atm
    pdn = (p_down + p_atm) if p_down is not None else None
    s = 1.0 if size is None else size
    g = 1.0 if glr is None else glr
    geom = (s ** 1.89) / (g ** 0.546) if size is not None or glr is not None else 1.0
    if pdn is None:
        crit = pd.Series(True, index=rate.index)
        drive = pu
    else:
        r = pdn / pu
        crit = r < critical_ratio
        drive = pu.where(crit, np.sqrt((pu * (pu - pdn)).clip(lower=0) / (1 - critical_ratio)))
    c = (rate / (drive * geom)).where((rate > 0) & (drive > 0))
    if baseline is None:
        n = max(int(len(c) * 0.2), 1)
        ref = c.iloc[:n]
    elif isinstance(baseline, tuple):
        ref = c.loc[slice(*baseline)]
    else:
        ref = c.loc[baseline]
    med = float(ref.median()) if ref.notna().any() else float(c.median())
    return pd.DataFrame({"C": c, "C_ratio": c / med, "regime": np.where(crit, "critical", "subcritical")},
                        index=rate.index)


def hydrate_curve(p_psia: Any, a: float = -24.4, b: float = 12.16) -> Any:
    """Hydrate-formation temperature (F) vs pressure (psia): ``T = a + b ln P``.

    The default is a log fit to the usual ~0.6 SG natural-gas curve (about 40 F at 200 psia, 52 F at 500, 60 F at
    1000, 68 F at 2000) with no inhibitor. Replace ``a, b`` from your PVT / hydrate software for your gas, or
    pass a callable to :func:`hydrate_margin`. Inhibitor (MeOH/MEG) shifts the curve down by its depression.
    """
    return a + b * np.log(np.maximum(p_psia, 1.0))


def hydrate_margin(pressure: pd.Series, temperature: pd.Series, curve: Any = None, p_atm: float = 14.7,
                   inhibitor_depression: pd.Series | float = 0.0, t_unit: str = "F") -> pd.Series:
    """Subcooling margin: flowing temperature minus hydrate temperature (degrees, same unit as ``t_unit``).

    ``pressure`` gauge psig (``p_atm`` added). ``curve`` is a callable ``p_psia -> T_hydrate (F)``; default
    :func:`hydrate_curve`. Negative = inside the hydrate region.
    """
    t_f = temperature if t_unit == "F" else temperature * 9 / 5 + 32
    th = (curve or hydrate_curve)(pressure + p_atm) - inhibitor_depression
    m = t_f - th
    return m if t_unit == "F" else m * 5 / 9


def hydrate_signature(margin: pd.Series, dp: pd.Series, rate: pd.Series | None = None, margin_limit: float = 5.0,
                      window: str = "2h", min_duration: str = "30min", baseline: Any = None) -> pd.DataFrame:
    """Events where a hydrate is likely *forming*: small margin while restriction builds.

    Restriction is ``dp`` (across a choke, flowline or segment) normalised by rate^2 when ``rate`` is given (so a
    rate change alone doesn't trigger), rising over ``window``. Returns events with ``score`` = z of the
    restriction rise vs ``baseline`` (default: first 20 %).
    """
    k = resistance(dp, rate) if rate is not None else dp
    k = k.rolling(window).median()
    ref = k.iloc[: max(int(len(k) * 0.2), 5)] if baseline is None else k.loc[slice(*baseline) if isinstance(
        baseline, tuple) else baseline]
    mad = float((ref - ref.median()).abs().median() * 1.4826) or float(ref.std()) or 1.0
    z = (k - ref.median()) / mad
    rising = k.diff(int(max(pd.Timedelta(window) / (k.index[1] - k.index[0]), 1))) > 0 if len(k) > 2 else z > 0
    flag = (margin.rolling(window).median() < margin_limit) & (z > 4) & rising
    return to_events(flag, z, merge_gap=window, min_duration=min_duration)


def slugging(x: pd.Series, freq: str = "1min", window: str = "6h", step: str = "30min",
             min_period: str = "5min", max_period: str = "2h", min_share: float = 0.25,
             min_amplitude: float | None = None) -> pd.DataFrame:
    """Rolling spectral slug detection on an arrival pressure, slug-catcher level or riser dP.

    For each ``window`` (every ``step``) the detrended signal's power spectrum is computed; the dominant period
    in ``[min_period, max_period]``, its share of the band power, and the peak-to-peak amplitude are reported.
    ``slugging`` is true when the peak share >= ``min_share`` (a regular cycle, not noise) and the amplitude is at
    least ``min_amplitude`` (default 4 x the lower-quartile amplitude of all windows - i.e. relative to normal
    noise, robust to slugging in most of the record). Pass ``min_amplitude`` in engineering units when known.
    """
    s = x.resample(freq).mean().interpolate(limit=10)
    dt = pd.Timedelta(freq).total_seconds()
    n = int(pd.Timedelta(window) / pd.Timedelta(freq))
    st = max(int(pd.Timedelta(step) / pd.Timedelta(freq)), 1)
    f = np.fft.rfftfreq(n, dt)
    with np.errstate(divide="ignore"):
        per = np.where(f > 0, 1 / f, np.inf)
    band = (per >= pd.Timedelta(min_period).total_seconds()) & (per <= pd.Timedelta(max_period).total_seconds())
    rows = []
    v = s.to_numpy(float)
    for i in range(0, len(v) - n + 1, st):
        w = v[i:i + n]
        if np.isnan(w).mean() > 0.2:
            continue
        w = np.nan_to_num(w - np.nanmean(w))
        w = w - np.polyval(np.polyfit(np.arange(n), w, 1), np.arange(n))
        p = np.abs(np.fft.rfft(w * np.hanning(n))) ** 2
        bp = p[band]
        if bp.sum() <= 0:
            continue
        j = int(np.argmax(bp))
        lo, hi = max(j - 1, 0), min(j + 2, len(bp))
        rows.append({"time": s.index[i + n - 1], "period_s": float(per[band][j]),
                     "share": float(bp[lo:hi].sum() / bp.sum()),
                     "amplitude": float(np.percentile(w, 95) - np.percentile(w, 5))})
    out = pd.DataFrame(rows)
    if out.empty:
        return pd.DataFrame(columns=["time", "period_s", "share", "amplitude", "slugging"])
    amp_lim = min_amplitude if min_amplitude is not None else 4 * float(out["amplitude"].quantile(0.25))
    out["slugging"] = (out["share"] >= min_share) & (out["amplitude"] >= amp_lim)
    return out.set_index("time")


def turner_critical_rate(p_wh: Any, t_wh: Any, tubing_id_in: float, liquid: str = "water", z: float = 0.9,
                         method: str = "turner", gas_sg: float = 0.65) -> Any:
    """Critical gas rate (MMscfd) to lift liquids (Turner 1969, or Coleman 1991 = Turner without the 20 % uplift).

    ``p_wh`` psia, ``t_wh`` F, tubing ID inches. Uses the field-unit forms
    ``v_c = c (sigma (rho_l - rho_g))^0.25 / rho_g^0.5`` with ``rho_g = 2.7 SG p / (z T)`` lb/ft3,
    water sigma 60 dyn/cm / 67 lb/ft3, condensate 20 dyn/cm / 45 lb/ft3; ``q_c = 3.06 p v A / (T z)``.
    """
    sigma, rho_l = (60.0, 67.0) if liquid == "water" else (20.0, 45.0)
    t_r = np.asarray(t_wh, float) + 459.67 if not isinstance(t_wh, pd.Series) else t_wh + 459.67
    rho_g = 2.7 * gas_sg * p_wh / (z * t_r)
    c = 1.912 if method == "turner" else 1.593  # Turner includes the 20 % uplift; Coleman does not
    v = c * (sigma * (rho_l - rho_g)) ** 0.25 / rho_g ** 0.5
    area = np.pi * (tubing_id_in / 12) ** 2 / 4
    return 3.06 * p_wh * v * area / (t_r * z)


def liquid_loading(gas_rate: pd.Series, p_wh: pd.Series, t_wh: pd.Series | float, tubing_id_in: float,
                   p_atm: float = 14.7, margin: float = 1.0, smooth: str = "1D", min_duration: str = "2D",
                   **kw: Any) -> dict[str, Any]:
    """Flag a gas well whose rate has fallen below ``margin`` x its Turner critical rate.

    ``p_wh`` psig, ``t_wh`` F, ``gas_rate`` MMscfd. Returns ``{"ratio": rate / critical, "events": ...}``; ratio < 1
    sustained means the well is (or soon will be) loading up - plan a velocity string, plunger, foamer or
    compression before it dies.
    """
    qc = turner_critical_rate(p_wh + p_atm, t_wh, tubing_id_in, **kw)
    ratio = (gas_rate.rolling(smooth).median() / qc.rolling(smooth).median()).where(gas_rate > 0)
    ev = to_events(ratio < margin, 1 / ratio, merge_gap=smooth, min_duration=min_duration)
    return {"critical_rate": qc, "ratio": ratio, "events": ev}
