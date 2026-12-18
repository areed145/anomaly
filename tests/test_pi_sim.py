"""AF browsing in the PI Web API connector, against the PI Web API simulator (in process, no network)."""

import pandas as pd
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from sigint.connectors.pi_sim import PISimulator, parse_time  # noqa: E402
from sigint.connectors.pi_webapi import PIWebAPIClient, PIWebAPIError  # noqa: E402
from sigint.runner import PISource, onboarding_history  # noqa: E402

NOW = pd.Timestamp("2026-03-01 12:00", tz="UTC")


def _site():
    idx = pd.date_range(NOW - pd.Timedelta("2h"), NOW + pd.Timedelta("1h"), freq="1min")
    cols = {f"W{w}.{a}": range(len(idx)) for w in (1, 2) for a in ("p", "t", "q")}
    d = pd.DataFrame(cols, index=idx, dtype=float)
    d.iloc[5, 0] = float("nan")  # not archived
    h = pd.DataFrame([{"element": f"W{w}", "template": "Well", "attribute": a, "tag": f"W{w}.{a}"}
                      for w in (1, 2) for a in ("p", "t", "q")])
    sim = PISimulator(d, h, parents={"W1": "Field\\Pad A", "W2": "Field\\Pad B"}, clock=lambda: NOW)
    client = PIWebAPIClient("http://testserver/piwebapi", session=TestClient(sim.app()))
    return d, h, sim, client


def test_af_tree_resolves_pi_points_and_roots():
    _, _, _, c = _site()
    assert [db["Path"] for db in c.asset_databases()] == ["\\\\SIGINT-AF\\Demo"]
    h = c.af_hierarchy()
    assert len(h) == 6 and set(h["element"]) == {"W1", "W2"} and set(h["template"]) == {"Well"}
    assert h["tag"].str.startswith("\\\\SIGINT-DA\\").all()
    assert h.loc[h.element == "W1", "path"].iloc[0] == "\\\\SIGINT-AF\\Demo\\Field\\Pad A\\W1"
    under = c.af_hierarchy("\\\\SIGINT-AF\\Demo\\Field\\Pad B")
    assert set(under["element"]) == {"W2"}
    with pytest.raises(PIWebAPIError):
        c.af_hierarchy("\\\\SIGINT-AF")  # a server is not a database


def test_archive_releases_values_up_to_the_clock_and_skips_gaps():
    d, _, _, c = _site()
    f = c.recorded_frame(["\\\\SIGINT-DA\\W1.p", "\\\\SIGINT-DA\\W2.q"], start=NOW - pd.Timedelta("1h"),
                         end=NOW + pd.Timedelta("1h"))
    assert f.index.max() == NOW  # nothing from the future
    assert len(f) == 61
    s = c.recorded("\\\\SIGINT-DA\\W1.p", start="*-2h", end="*")
    assert len(s) == 120 and d.index[5] not in s.index  # 121 minutes, one missing value not archived
    assert c.current(["\\\\SIGINT-DA\\W2.t"])["\\\\SIGINT-DA\\W2.t"][0] == NOW


def test_onboarding_history_reads_af_and_history_through_a_pi_source():
    _, _, _, c = _site()
    src = PISource(client=c)
    import sigint.runner as runner

    orig = runner.source_from_url
    runner.source_from_url = lambda _url: src
    try:
        data, hier, ref = onboarding_history("pi+http://testserver/piwebapi", "\\\\SIGINT-AF\\Demo", since="1h")
    finally:
        runner.source_from_url = orig
    assert hier is not None and len(hier) == 6 and data.shape[1] == 6 and ref["ref"].startswith("pi:")


def test_parse_time():
    assert parse_time("*-1d", NOW) == NOW - pd.Timedelta("1D")
    assert parse_time("t+6h", NOW) == pd.Timestamp("2026-03-01 06:00", tz="UTC")
    assert parse_time("2026-03-01T00:00:00Z", NOW) == pd.Timestamp("2026-03-01", tz="UTC")
