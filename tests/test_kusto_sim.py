"""The ADX simulator answering KustoSource's queries, in process and over HTTP (no Azure SDK, no network)."""

import pandas as pd
import pytest

from sigint.connectors.kusto import KustoSource
from sigint.connectors.kusto_sim import KustoSimClient, KustoSimulator
from sigint.runner import KustoTimeSeries

NOW = pd.Timestamp("2026-03-01 12:00", tz="UTC")


def _sim():
    idx = pd.date_range(NOW - pd.Timedelta("2h"), NOW + pd.Timedelta("1h"), freq="1min")
    d = pd.DataFrame({f"W{w}.{a}": range(len(idx)) for w in (1, 2) for a in ("p", "q")}, index=idx, dtype=float)
    d.iloc[3, 0] = float("nan")
    h = pd.DataFrame([{"element": f"W{w}", "template": "Well", "attribute": a, "tag": f"W{w}.{a}"}
                      for w in (1, 2) for a in ("p", "q")])
    return d, h, KustoSimulator(d, h, database="Demo", clock=lambda: NOW)


def test_raw_binned_latest_and_af_table_in_process():
    d, _, sim = _sim()
    src = KustoSource("https://sim", "Demo", client=sim)
    raw = src.raw(["W1.p", "W2.q", "nope"], NOW - pd.Timedelta("2h"), NOW + pd.Timedelta("1h"))
    assert list(raw.columns) == ["W1.p", "W2.q"] and raw.index.max() == NOW  # nothing from the future
    assert raw["W1.p"].isna().sum() == 1 and raw["W1.p"].iloc[-1] == d["W1.p"].loc[NOW]
    b = src.binned(["W1.q"], NOW - pd.Timedelta("1h"), NOW, interval="15min")
    assert len(b) == 5 and b["W1.q"].iloc[0] == pytest.approx(d["W1.q"].iloc[60:75].mean())
    assert src.latest(["W2.p"]).iloc[0]["Value"] == d["W2.p"].loc[NOW]
    h = src.hierarchy()
    assert set(h.columns) >= {"element", "attribute", "tag", "template"} and len(h) == 4
    assert set(src.hierarchy(root="W2")["element"]) == {"W2"}
    with pytest.raises(ValueError):
        sim.query_df("Other", "TimeSeries | take 1", {})


def test_over_http_through_the_adxsim_client():
    from fastapi.testclient import TestClient

    d, _, sim = _sim()
    client = KustoSimClient("http://testserver/kusto", session=TestClient(sim.app()))
    ts = KustoTimeSeries(source=KustoSource("adxsim://testserver", "Demo", client=client))
    w = ts.read(["W1.p", "W2.p"], NOW - pd.Timedelta("30min"), NOW)
    assert len(w) == 31 and str(w.index.tz) == "UTC"
    assert ts.hierarchy()["tag"].tolist() == ["W1.p", "W1.q", "W2.p", "W2.q"]


def test_onboarding_from_the_af_table(monkeypatch):
    from sigint.assets import AssetRegistry, onboard
    from sigint.runner import onboarding_history
    from sigint.state import MemoryStore

    _, _, sim = _sim()
    ts = KustoTimeSeries(source=KustoSource("https://sim", "Demo", client=sim))
    import sigint.runner as runner

    monkeypatch.setattr(runner, "source_from_url", lambda _u: ts)
    data, hier, ref = onboarding_history("adx://sim/Demo", None, since="2h")
    assert hier is not None and data.shape[1] == 4 and ref["ref"].startswith("adx:")
    reg = AssetRegistry(MemoryStore())
    rows = onboard(data, reg, MemoryStore(), hierarchy=hier)
    assert sorted(r["asset"] for r in rows) == ["W1", "W2"]
