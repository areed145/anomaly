import numpy as np
import pandas as pd
import pytest
from rich.console import Console

from sigint import termplot as tp
from sigint.cli import main
from sigint.console import THEME
from sigint.view import ViewOptions, detect, render, select_tags, window


def _text(renderable, width=100) -> str:
    con = Console(theme=THEME, width=width, record=True, file=open("/dev/null", "w"), color_system=None)
    con.print(renderable)
    return con.export_text()


@pytest.fixture()
def frame():
    idx = pd.date_range("2026-01-01", periods=2000, freq="5min", tz="UTC")
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"flow": 10 + np.sin(np.arange(2000) / 288 * 2 * np.pi) + rng.normal(0, 0.05, 2000),
                       "temp_a": 50 + rng.normal(0, 0.5, 2000), "temp_b": 51 + rng.normal(0, 0.5, 2000)}, index=idx)
    df.iloc[1000:1010, 0] = 30.0  # a spike in flow
    df.iloc[1500:1600, 1] = np.nan  # a gap in temp_a
    return df


def test_bucket_keeps_spikes_and_breaks_at_gaps():
    x = np.arange(10_000, dtype=float)
    y = np.zeros(10_000)
    y[5_000] = 100.0
    b = tp.bucket(x, y, 0, 9_999, 50)
    assert b.hi.max() == 100.0 and (b.hi == 100.0).sum() == 1  # one-sample spike survives the reduction
    y[2_000:4_000] = np.nan
    b = tp.bucket(x, y, 0, 9_999, 50, max_gap=5)
    assert np.isnan(b.lo[12:19]).all() and np.isfinite(b.lo[:10]).all()
    b = tp.bucket(np.array([0.0, 10.0]), np.array([0.0, 10.0]), 0, 10, 11)  # sparse data is interpolated
    assert np.isfinite(b.lo).all()


def test_line_chart_draws_braille_axes_and_flags(frame):
    s = frame["flow"]
    flags = s > 20
    out = _text(tp.line_chart(tp.Trace(s, "flow", flags=flags),
                              tp.Chart(width=90, height=8, bands=[(s.index[1000], s.index[1010])],
                                       hlines=[(25.0, "thr")])), width=90)
    lines = out.splitlines()
    assert any(ch in out for ch in "⡇⣿⠉⣀")
    assert "┤" in out and "└" in out and "thr" in out
    assert "01-0" in out  # time labels
    assert "flagged" in out and "1 event" in out
    assert max(len(ln) for ln in lines) <= 90


def test_time_ticks_pick_round_steps():
    t0, t1 = pd.Timestamp("2026-01-01 00:00"), pd.Timestamp("2026-01-01 23:00")
    ticks, fmt = tp.time_ticks(t0, t1, 100)
    assert fmt == "%H:%M" and all(t.minute == 0 for t in ticks) and len(ticks) >= 3
    ticks, fmt = tp.time_ticks(t0, pd.Timestamp("2026-03-01"), 100)
    assert fmt == "%Y-%m-%d"


def test_sparkline_overview_heatmap_histogram(frame):
    flags = frame["flow"] > 20
    sp = tp.sparkline(frame["flow"], 30, flags)
    assert len(sp.plain) == 30 and set(sp.plain) <= set(tp.SPARK + " ")
    assert any(ANOM in str(span.style) for span in sp.spans for ANOM in [tp.ANOMALY])
    out = _text(tp.overview_table(frame, flags, {"flow": 1}))
    assert "flow" in out and "temp_b" in out and "flagged" in out
    out = _text(tp.heatmap(frame["flow"], flags, width=80))
    assert "00:00" in out and "▀" in out and "01-01" in out
    out = _text(tp.histogram(frame["temp_b"], bins=8, width=80))
    assert "median" in out and "█" in out


def test_select_tags_and_window(frame):
    assert select_tags(frame.columns, ["temp_*"]) == ["temp_a", "temp_b"]
    assert select_tags(frame.columns, ["flow,temp_b"]) == ["flow", "temp_b"]
    assert select_tags(frame.columns, None) == ["flow", "temp_a", "temp_b"]
    with pytest.raises(KeyError):
        select_tags(frame.columns, ["nope*"])
    w = window(frame, last="1D")
    assert w.index.max() - w.index.min() <= pd.Timedelta("1D")
    assert window(frame, start="2026-01-03", end="2026-01-04").index.min() >= pd.Timestamp("2026-01-03", tz="UTC")


@pytest.mark.parametrize("mode", ["charts", "overview", "overlay", "heatmap", "hist"])
def test_render_modes(frame, mode):
    res = detect(frame, "robust_z")
    out = _text(render(frame, res, ViewOptions(mode=mode, width=100, scores=True), title="t"), width=100)
    assert "3 tags" in out and "1 event" in out and "start" in out


def test_render_falls_back_to_overview_for_many_tags(frame):
    wide = pd.concat([frame.add_suffix(f"_{i}") for i in range(4)], axis=1)
    out = _text(render(wide, None, ViewOptions(max_charts=8)), width=120)
    assert "showing the overview" in out and "trend" in out


def test_cli_view(tmp_path, frame, capsys):
    path = tmp_path / "f.csv"
    d = frame.copy()
    d.index.name = "timestamp"
    d.to_csv(path)
    assert main(["view", str(path), "-t", "flow", "--scores", "--width", "100"]) == 0
    out = capsys.readouterr().out
    assert "flow" in out and "score" in out
    assert main(["view", str(path), "--overview", "--no-detect"]) == 0
    assert "trend" in capsys.readouterr().out
    assert main(["view", str(path), "-t", "temp_*", "--overlay", "--normalize", "--last", "2D"]) == 0
    capsys.readouterr()
    svg = tmp_path / "v.svg"
    assert main(["view", str(path), "-t", "flow", "--heatmap", "--save", str(svg)]) == 0
    assert svg.read_text().startswith("<svg")
    txt = tmp_path / "v.txt"
    assert main(["view", str(path), "-t", "flow", "--hist", "--save", str(txt)]) == 0
    assert "median" in txt.read_text()
    with pytest.raises(SystemExit):
        main(["view", str(path), "-t", "missing"])


def test_cli_view_follow_redraws(tmp_path, frame, capsys, monkeypatch):
    path = tmp_path / "f.csv"
    frame.rename_axis("timestamp").to_csv(path)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert main(["view", str(path), "-t", "flow", "--follow", "1", "--max-refreshes", "2", "--no-detect"]) == 0
    assert "flow" in capsys.readouterr().out
