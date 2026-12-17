import numpy as np
import pandas as pd
import pytest

import anomaly as ad


@pytest.mark.parametrize("det", [ad.RollingRobustZ(window="2h"), ad.RollingRobustZ(window=120),
                                 ad.EWMAControl(halflife="30min"), ad.KalmanDetector(), ad.StreamingEWMA(halflife=50),
                                 ad.StreamingRobustZ(window=200)])
def test_spikes_found(det, spiky):
    s = det.score(spiky)
    assert s.index.equals(spiky.index)
    top = set(s.fillna(0).nlargest(3).index)
    assert top == set(spiky.index[[500, 1500, 2500]])


def test_flatline(compressor):
    d, lab, _ = compressor
    s = ad.Flatline(min_duration="1h").score(d["suction_t"])
    assert (s[lab["suction_t"]] >= 1).all()
    assert (s[~lab["suction_t"]] < 1).mean() > 0.99


def test_range_and_rate():
    s = pd.Series([1, 2, 3, 50, 3, -5], index=pd.date_range("2026", periods=6, freq="s"), dtype=float)
    sc = ad.RangeCheck(low=0, high=10).score(s)
    assert list(sc > 0.5) == [False, False, False, True, False, True]


def test_cusum_detects_small_shift():
    rng = np.random.default_rng(0)
    x = pd.Series(np.r_[rng.normal(0, 1, 500), rng.normal(0.8, 1, 500)])
    s = ad.CUSUM().fit(x.iloc[:400]).score(x)
    assert s.iloc[:450].max() < 8 < s.iloc[500:].max()


def test_seasonal_profile():
    idx = pd.date_range("2026-01-01", periods=24 * 60, freq="h")
    base = 10 * np.sin(2 * np.pi * idx.hour / 24)
    x = pd.Series(base + np.random.default_rng(0).normal(0, 0.5, len(idx)), index=idx)
    x.iloc[1000] += 5  # normal for the day overall, abnormal for that hour
    s = ad.SeasonalProfile(period="1D", bucket="1h").fit(x.iloc[:800]).score(x)
    assert s.idxmax() == idx[1000]


def test_matrix_profile_discord():
    t = np.arange(3000)
    x = np.sin(2 * np.pi * t / 50)
    x[2000:2050] = np.sin(2 * np.pi * t[2000:2050] / 25)  # wrong shape, same amplitude
    s = ad.MatrixProfileDiscord(m=50).score(pd.Series(x))
    assert 1950 <= s.idxmax() <= 2100


def test_irregular_time_windows():
    rng = np.random.default_rng(0)
    t = np.sort(rng.uniform(0, 86400, 2000))
    idx = pd.to_datetime(t, unit="s")
    x = pd.Series(rng.normal(0, 1, 2000), index=idx)
    x.iloc[1000] = 12
    assert ad.RollingRobustZ(window="1h").score(x).idxmax() == idx[1000]
    assert ad.KalmanDetector().score(x).idxmax() == idx[1000]
