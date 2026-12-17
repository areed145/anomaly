import warnings

import numpy as np
import pandas as pd
import pytest

warnings.simplefilter("ignore", RuntimeWarning)


@pytest.fixture(scope="session")
def compressor():
    from anomaly.synthetic import make_compressor

    return make_compressor(hours=48, seed=0)


@pytest.fixture
def spiky():
    rng = np.random.default_rng(1)
    idx = pd.date_range("2026-01-01", periods=3000, freq="1min")
    x = pd.Series(10 + rng.normal(0, 1, len(idx)), index=idx, name="x")
    x.iloc[[500, 1500, 2500]] += 15
    return x
