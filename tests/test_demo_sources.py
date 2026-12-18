"""The examples' --source switch: a scenario read back through the simulated PI Web API and ADX is the same data."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
from _util import connect  # noqa: E402

from sigint.scenarios import batch_reactor, esp_wells  # noqa: E402


@pytest.mark.parametrize("source", ["pi", "adx"])
def test_scenario_round_trips_through_a_simulated_historian(source):
    scn = esp_wells(n_wells=2, days_=2)
    got = connect(scn, source)
    d, g = scn.data, got.data
    assert list(g.columns) == list(d.columns) and g.index.dtype == d.index.dtype
    both = d.reindex(g.index)  # rows where nothing was archived are absent, as from a historian
    assert np.allclose(g.to_numpy(), both.to_numpy(), equal_nan=True)
    pd.testing.assert_frame_equal(got.hierarchy().sort_values("tag").reset_index(drop=True),
                                  scn.hierarchy().sort_values("tag").reset_index(drop=True), check_dtype=False)


@pytest.mark.parametrize("source", ["pi", "adx"])
def test_integer_and_text_columns_survive(source):
    scn = batch_reactor()
    got = connect(scn, source)
    assert got.data["B.phase"].dtype == scn.data["B.phase"].dtype  # an integer point reads back whole
    assert got.data["B.batch_id"].equals(scn.data["B.batch_id"].reindex(got.data.index))  # text kept from the frame
