"""Synthetic single-branch probe and matched four-way recipe diagnostic."""
from copy import deepcopy
from pathlib import Path
import pytest

from r2g_agent import rsi_interaction as probe
from test_rsi_develop import A, B, C, h, measured


@pytest.mark.parametrize("fault", ["normal", "policy", "stale", "coverage", "not_root", "scope", "geometry"])
def test_joint_diagnostic_does_not_expand_regular_planner(fault, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "experiments/bare_agent"))
    bp = pytest.importorskip("branch_policy")
    cfg = dict(SC_LEF=bp.SIDE_R, TECH_LEF="before", ABC_AREA="1")
    offers = {
        bp.UM: dict(target="drc", config_edits={"TECH_LEF": "after"}),
        bp.LVT: dict(target="timing", config_edits={"ADDITIONAL_LEFS": bp.SIDE_L, "ASAP7_USE_VT": "RVT LVT"}),
        bp.MAP: dict(target="timing", config_edits={"ABC_AREA": "0", "SYNTH_HIERARCHICAL": "0"}),
    }
    m = measured(1)["ledger"]["RUN_001"]["metrics"]
    before = deepcopy((cfg, offers, m))
    args = [cfg, offers, m, "RUN_001", set(), .55, None]
    regular, _ = bp.rank_plans(*args)
    assert all(len(p["recipes"]) <= 2 for p in regular)
    plan, = probe.missing_control(*args)[0]
    assert plan["candidate"] and plan["recipes"] == [bp.UM, bp.LVT, bp.MAP]
    assert (cfg, offers, m) == before and regular == bp.rank_plans(*args)[0]
    if fault == "normal":
        return
    if fault == "policy":
        args[-1] = object()
    if fault == "stale":
        args[4].add(plan["key"])
        assert probe.missing_control(*args) == ([], [])
        return
    if fault == "coverage":
        m["drc_rules"] = {"M1.S.2": 1}
    if fault == "not_root":
        args[3] = "RUN_002"
    if fault == "scope":
        offers[bp.MAP]["config_edits"]["CLOCK_PERIOD"] = "0.7"
    if fault == "geometry":
        cfg["SC_LEF"] = "unknown"
    with pytest.raises(ValueError):
        probe.missing_control(*args)


def test_four_way_contrast_keeps_real_costs_and_checks_same_root():
    d = dict(measured(1), intervention=h("frozen"))
    x = deepcopy(d)
    ids = A.split("+") + [C.split("+")[-1]]
    item = dict(x["offers"][0], recipes=ids, key=h("joint"))
    x.update(offers=[item], receipt=h("second"), agent_eda_seconds=11,
             delivered_run="RUN_002", default_action=None)
    x["branches"] = {"RUN_002": dict(x["branches"]["RUN_002"], **item, config_hash=h("new"))}
    x["caps"].update(run_flow=1, run_signoff=1)
    x["ledger"] = {k: x["ledger"][k] for k in ("RUN_001", "RUN_002")}
    x["ledger"]["RUN_002"].update(gds=h("g"), report=h("r"))
    x["ledger"]["RUN_002"]["metrics"].update(setup_tns=-10, setup_wns=-5)
    result = probe.contrast(d, x)
    assert result["comparison"]["base"] == B
    assert result["extra_seconds"] == 11 and result["score_change"] > 0 and not result["votes"]
    for key in ("sdc", "gds", "report", "environment"):
        changed = deepcopy(x)
        for row in changed["ledger"].values():
            row[key] = h("other" + key)
        with pytest.raises(ValueError):
            probe.contrast(d, changed)


def test_only_dedicated_collection_requests_complete_drc(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "experiments/bare_agent"))
    runner = pytest.importorskip("bare_tools_asap7")
    commands = []
    fixture = SimpleNamespace(project=tmp_path, counts={"run_signoff": 0},
                              _sh=lambda label, cmd, *a, **kw: commands.append(cmd[-1]) or 0,
                              _write_reports=lambda *a: None, signoff_summary=lambda: {})
    run = tmp_path/"RUN_002"
    run.mkdir()
    (run/"6_final.gds").touch()
    for mode in (None, C):
        fixture.development_probe = mode
        runner.BareToolsASAP7.run_signoff(fixture, run)
    assert "--keep-going" not in commands[0]
    assert commands[1] == commands[0]+" --keep-going"
