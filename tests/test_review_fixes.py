"""Regression tests for the gaps found in the December 2026 review: late tags, ensembles, shadow mode,
store leases, training-history screening, label feedback and provisional monitors."""

import numpy as np
import pandas as pd
import pytest

import sigint as sg


def _two_tags(n=3000, fault=(2960, 2985), seed=0):
    idx = pd.date_range("2026-01-01", periods=n, freq="1min", tz="UTC")
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({"a": rng.normal(size=n), "b": rng.normal(size=n)}, index=idx)
    if fault:
        df.loc[idx[fault[0]]:idx[fault[1]], "b"] += 12
    return df


def _late_run(max_wait, lag=45):
    df = _two_tags()
    p = sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}},
                    resample={"freq": "1min", "method": "time_weighted"})
    m = sg.Monitor("x", p, store=sg.MemoryStore(), max_wait=max_wait)
    m.fit(df.iloc[:2800])
    first = df.iloc[2800:].copy()
    first.loc[df.index[len(df) - lag]:, "b"] = np.nan  # tag b's interface is buffering
    r1 = m.process(first)
    r2 = m.process(df.iloc[len(df) - lag - 60:])  # the next run re-reads an hour and b has caught up
    return r1, r2


def test_fault_on_a_late_tag_is_scored_once_the_tag_catches_up():
    r1, r2 = _late_run("1h")
    assert r1.details["waiting_on"] == ["b"]
    assert int(r2.any_flag.sum()) > 20


def test_without_waiting_a_late_tag_fault_is_lost():
    r1, r2 = _late_run(None)
    assert int(r1.any_flag.sum()) + int(r2.any_flag.sum()) == 0
    assert r2.details["late_points"] > 0


def test_slow_polled_tag_does_not_hold_back_fast_tags():
    idx = pd.date_range("2026-01-01", periods=2000, freq="1min", tz="UTC")
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"fast": rng.normal(size=2000), "hourly": np.nan}, index=idx)
    df.loc[idx[::60], "hourly"] = rng.normal(size=len(idx[::60]))
    m = sg.Monitor("y", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore())
    m.fit(df.iloc[:1500])
    r = m.process(df.iloc[1500:])
    assert r.details["waiting_on"] == []
    assert r.scores.index.max() == idx[-1]


def test_max_wait_bounds_the_hold_back():
    df = _two_tags(fault=None)
    m = sg.Monitor("z", sg.Pipeline({"name": "robust_z", "params": {"window": "2h"}}), store=sg.MemoryStore(),
                   max_wait="30min")
    m.fit(df.iloc[:2800])
    new = df.iloc[2800:].copy()
    new.loc[df.index[2900]:, "b"] = np.nan  # b dead for 100 minutes
    r = m.process(new)
    assert r.scores.index.max() == df.index[-1] - pd.Timedelta("30min")
