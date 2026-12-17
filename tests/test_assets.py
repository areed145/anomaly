import json

import numpy as np
import pandas as pd
import pytest

from sigint.assets import AssetRegistry, match_template, onboard, run_assets, split_assets
from sigint.cli import main
from sigint.fleet import Fleet
from sigint.state import make_store


@pytest.fixture(scope="module")
def esp():
    from sigint.scenarios import esp_wells

    sc = esp_wells(n_wells=4, days_=30)
    return sc.data, sc.hierarchy()


def test_split_assets_by_name_and_hierarchy(esp):
    data, hier = esp
    by_name = split_assets(list(data.columns))
    assert list(by_name) == ["ESP-01", "ESP-02", "ESP-03", "ESP-04"]
    assert by_name["ESP-01"]["tags"]["intake_p"] == "ESP-01.intake_p"
    by_af = split_assets(list(data.columns), hier)
    assert by_af["ESP-02"]["template_hint"] == "esp"
    # small groups are pooled, and no separator means one asset
    odd = split_assets(["A.x", "A.y", "B.z", "C.w"])
    assert set(odd) == {"A", "shared"} and set(odd["shared"]["tags"]) == {"b_z", "c_w"}
    assert list(split_assets(["speed", "flow", "temp"])) == ["asset"]


def test_match_template():
    assert match_template(["frequency", "motor_amps", "intake_p", "discharge_p", "motor_t"])[0] == "esp"
    assert match_template(["oil", "water"]) == (None, 0.0)  # too few roles to trust a template
    assert match_template(["a", "b", "c"]) == (None, 0.0)


def test_onboard_registers_fits_and_runs(esp):
    data, _ = esp
    reg, store = AssetRegistry(make_store("memory://")), make_store("memory://")
    hist, new = data.loc[:"2026-01-20"], data.loc["2026-01-20":]
    rows = onboard(hist, reg, store)
    assert {r["action"] for r in rows} == {"added"} and len(rows) == 4
    a = reg.get("ESP-01")
    assert a.template == "esp" and a.status == "active"
    assert all(m.status == "fitted" for m in a.monitors)
    assert {m.monitor_id for m in a.monitors} <= set(store.keys())
    assert any(m["method"] == "equipment.pump_performance" and m["ready"] for m in a.methods)
    assert a.discovery["freq"] == "15min" and a.qc["n_issues"] == 0
    # a re-scan skips registered assets
    again = onboard(data, reg, store)
    assert {r["action"] for r in again} == {"skipped (registered)"}
    out = run_assets(new, reg, store)
    assert all(r["ran"] == len(reg.get(r["asset"]).monitors) and r["errors"] == 0 for r in out)
    assert reg.get("ESP-01").last_run["through"].startswith("2026-01-30")


def test_generic_asset_and_review(esp):
    data, _ = esp
    reg, store = AssetRegistry(make_store("memory://")), make_store("memory://")
    rng = np.random.default_rng(0)
    idx = data.index[:2000]
    df = pd.DataFrame({"SKID.a": rng.normal(10, 1, len(idx)), "SKID.b": rng.normal(5, 1, len(idx))}, index=idx)
    rows = onboard(df, reg, store)
    a = reg.get("SKID")
    assert rows[0]["template"] is None and a.template is None
    assert {m.source for m in a.monitors} == {"discovered"}
    assert any(m.detector == "robust_z" for m in a.monitors)  # still watched without relationships
    reg.set_status("SKID", "paused")
    assert run_assets(df, reg, store)[0]["note"] == "skipped"
    reg.delete("SKID", monitor_store=store)
    assert "SKID" not in reg and not store.keys()


def test_dry_run_saves_nothing(esp):
    data, _ = esp
    reg, store = AssetRegistry(make_store("memory://")), make_store("memory://")
    rows = onboard(data.iloc[:1500], reg, store, dry_run=True)
    assert {r["action"] for r in rows} == {"planned"} and not reg.ids() and not store.keys()


def test_registry_is_separate_from_monitor_state(tmp_path, esp):
    data, _ = esp
    url = f"sqlite:///{tmp_path / 'st.db'}"
    reg, store = AssetRegistry.from_url(url), make_store(url)
    onboard(data.iloc[:1500], reg, store, asset_id="ESP-01", template="esp")
    assert reg.ids() == ["ESP-01"]
    assert all(k.startswith("ESP-01:") for k in Fleet(url, n_jobs=1).series_ids())
    fs = tmp_path / "files"
    onboard(data.iloc[:1500], AssetRegistry.from_url(str(fs)), make_store(str(fs)), asset_id="X")
    assert "X" not in make_store(str(fs)).keys()


def test_cli_onboard_list_show_run(tmp_path, capsys, esp):
    data, hier = esp
    data = data.copy()
    data.index.name = "timestamp"
    hist, new = tmp_path / "hist.csv", tmp_path / "new.csv"
    data.loc[:"2026-01-20"].to_csv(hist)
    data.loc["2026-01-20":].to_csv(new)
    h = tmp_path / "af.csv"
    hier.to_csv(h, index=False)
    st = f"sqlite:///{tmp_path / 's.db'}"
    assert main(["onboard", str(hist), "--hierarchy", str(h), "--state", st, "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 4 and rows[0]["template"] == "esp"
    assert main(["assets", "--state", st, "list"]) == 0
    assert "ESP-03" in capsys.readouterr().out
    assert main(["assets", "--state", st, "show", "ESP-01"]) == 0
    assert "Monitors" in capsys.readouterr().out
    assert main(["assets", "--state", st, "show", "ESP-01", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert "amps_model" in {m["name"] for m in shown["monitors"]}
    assert "equipment.pump_performance" in {m["method"] for m in shown["methods"]}
    assert main(["assets", "--state", st, "run", str(new), "--json"]) == 0
    assert all(r["errors"] == 0 for r in json.loads(capsys.readouterr().out))
    assert main(["assets", "--state", st, "pause", "ESP-02"]) == 0
    assert main(["assets", "--state", st, "show", "nope"]) == 1
    assert main(["assets", "--state", st, "remove", "ESP-04"]) == 0
    capsys.readouterr()
    assert main(["assets", "--state", st, "list", "--json"]) == 0
    listed = {r["asset"]: r["status"] for r in json.loads(capsys.readouterr().out)}
    assert listed == {"ESP-01": "active", "ESP-02": "paused", "ESP-03": "active"}
