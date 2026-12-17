import json

import pytest

from sigint import __version__
from sigint.cli import main


def test_no_args_prints_banner_and_help(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "Anomaly detection for industrial historian data" in out
    assert "detect" in out and "benchmark" in out
    assert "███" in out  # the figlet title


def test_help_flag_shows_banner(capsys):
    assert main(["--help"]) == 0
    assert "◄ anomaly" in capsys.readouterr().out


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_list_table_and_json(capsys):
    assert main(["list"]) == 0
    assert "robust_z" in capsys.readouterr().out
    assert main(["list", "--json"]) == 0
    dets = json.loads(capsys.readouterr().out)
    assert {"name", "kind", "multivariate"} <= set(dets[0])


def test_stability_json(capsys):
    assert main(["stability", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["tier"] for r in rows} <= {"stable", "beta", "experimental"}


@pytest.fixture()
def csv_file(tmp_path, compressor):
    d = compressor[0].iloc[:, :6].resample("5min").mean()
    d.index.name = "timestamp"
    path = tmp_path / "c.csv"
    d.to_csv(path)
    return path


def test_profile_and_detect(capsys, csv_file, tmp_path):
    assert main(["profile", str(csv_file)]) == 0
    out = capsys.readouterr().out
    assert "tags" in out and "rows" in out
    assert main(["profile", str(csv_file), "--json"]) == 0
    assert "tags" in json.loads(capsys.readouterr().out)
    scores = tmp_path / "s.csv"
    assert main(["detect", str(csv_file), "--detector", "robust_z", "--out", str(scores)]) == 0
    out = capsys.readouterr().out
    assert "anomalous point" in out and "threshold" in out
    assert scores.exists()


def test_mcp_help_has_no_banner(capsys):
    with pytest.raises(SystemExit):
        main(["mcp", "--help"])
    out = capsys.readouterr().out
    assert "--transport" in out and "◄ anomaly" not in out
