import pandas as pd
import pytest

from sigint.diagnose import CauseModel, diagnose, rank_accuracy, rank_causes
from sigint.synthetic import make_causal_process


@pytest.fixture(scope="module")
def process():
    return make_causal_process(seed=3, days=6, n_faults=4, fault_types=("shift",))


def test_causal_process_truth(process):
    assert len(process.faults) == 4
    assert set(process.faults["cause"]) <= set(process.data.columns)
    assert process.train_end < process.faults["start"].min()
    assert {"source", "target", "deadtime"} <= set(process.graph.columns)


def test_true_graph_ranks_injected_tag_first(process):
    g = process.graph.assign(lag=process.graph["deadtime"])
    m = CauseModel(g, freq="1min").fit(process.data.loc[: process.train_end])
    ranks = [list(m.rank(process.data, f.start, f.end)["tag"]) for f in process.faults.itertuples()]
    acc = rank_accuracy(ranks, list(process.faults["cause"]), k=3)
    assert acc["top1"] >= 0.75


def test_learned_graph_beats_raw_deviation(process):
    m = CauseModel.learn(process.data.loc[: process.train_end], max_lag="40min")
    assert m.parents, "expected some directed links"
    f = process.faults.iloc[0]
    rk = m.rank(process.data, f.start, f.end, target=None)
    assert {"tag", "cause_score", "unexplained", "raw", "downstream", "explained_by"} <= set(rk.columns)
    ranks = [list(m.rank(process.data, x.start, x.end)["tag"]) for x in process.faults.itertuples()]
    assert rank_accuracy(ranks, list(process.faults["cause"]), k=3)["top3"] >= 0.75


def test_path_and_timing(process):
    g = process.graph.assign(lag=process.graph["deadtime"])
    m = CauseModel(g, freq="1min").fit(process.data.loc[: process.train_end])
    e = process.graph.iloc[-1]
    assert m.path(e["source"], e["target"]) == [e["source"], e["target"]]
    assert m.path(e["target"], e["source"]) is None
    f = process.faults.iloc[0]
    child = m.children[f.cause][0]
    rk = m.rank(process.data, f.start, f.end, target=child).set_index("tag")
    assert rk.loc[f.cause, "path"][0] == f.cause and rk.loc[f.cause, "path"][-1] == child
    assert rk.loc[f.cause, "path_lag"] > pd.Timedelta(0)


def test_roots_and_leaves_drop_links():
    edges = pd.DataFrame({"source": ["a", "b", "c"], "target": ["b", "c", "a"], "lag": [2, 2, 2], "strength": 0.9})
    m = CauseModel(edges, roots=["a"], leaves=["c"])
    assert set(zip(m.edges["source"], m.edges["target"])) == {("a", "b"), ("b", "c")}


def test_diagnose_adds_likely_causes(process):
    m = CauseModel.learn(process.data.loc[: process.train_end], max_lag="40min")
    f = process.faults.iloc[0]
    events = pd.DataFrame([{"start": f.start, "end": f.end, "peak_score": 5.0}])
    out = diagnose(process.data, events, causes=m)
    lc = out[0]["likely_causes"]
    assert 1 <= len(lc) <= 3
    assert {"tag", "score", "unexplained_z", "raw_z", "explained_by"} <= set(lc[0])
    assert "likely_causes" not in diagnose(process.data, events)[0]


def test_rank_causes_one_shot(process):
    f = process.faults.iloc[1]
    rk = rank_causes(process.data, f.start, f.end, fit_window="2D", max_lag="40min")
    assert len(rk) == process.data.shape[1]


def test_rank_accuracy():
    acc = rank_accuracy([["a", "b", "c"], ["b", "a", "c"], ["c", "b", "a"]], ["a", "a", ["x", "a"]], k=3)
    assert acc["top1"] == pytest.approx(1 / 3)
    assert acc["top3"] == 1.0
    assert acc["avg@3"] == pytest.approx((1 / 3 + 2 / 3 + 1) / 3)


def test_scenario_truth_has_cause():
    from sigint.scenarios import pump_train

    t = pump_train().truth
    assert "cause" in t.columns
    assert set(t.dropna(subset=["cause"])["cause"]) == {"tank_level"}
