"""Exact, isolated ASAP7 composition. No physical tools are invoked."""
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/reports"))
import diagnose_signoff_fix as plan


def candidate(tmp_path, monkeypatch, *, gap=True, xor=True, register=True,
              exclude=(), broken=False, **config):
    cfg = dict(PLATFORM="asap7", SC_LEF=plan.ASAP7_SIDE_SAFE_SC_LEF,
               TECH_LEF=str(plan.ASAP7_ASSETS / "asap7_tech_asym.lef"))
    cfg.update(config)
    rules = ["M5.S.5", "V1.S.1"] + ["GATE.S.3"] * gap + ["M1.S.2"] * xor
    drc = dict(status="fail", categories={k: {"count": 1} for k in rules}, total_violations=len(rules))
    result = plan.build_plan(drc, {}, cfg, exclude=set(exclude))
    name = "asap7_mixed_um_v1" + "_xor" * xor + "_gap" * gap
    effects = {"TECH_LEF": plan.ASAP7_UM_TECH_LEF,
               "SC_LEF": plan.ASAP7_V1_XOR_SIDE_SAFE_SC_LEF if xor else plan.ASAP7_V1_SIDE_SAFE_SC_LEF}
    if gap:
        effects.update(POST_GLOBAL_ROUTE_TCL=plan.ASAP7_GAP_CLOSE_HOOK, R2G_GAP_MODE="even")
    policy = dict(schema_version="r2g-repair-action-policy-1.0",
                  allowed_string_knobs={k:[v] for k,v in effects.items()},
                  candidate_attempt_policy=dict(mode="single_preregistered_attempt", entries=[
                      dict(check="drc", platform="asap7", strategy=name,
                           effect_fingerprint=dict(effects, SC_LEF="wrong") if broken else effects)]))
    monkeypatch.delenv(plan._REPAIR_POLICY_ENV, raising=False)
    if register:
        path=tmp_path/"policy.json"
        path.write_text(json.dumps(policy))
        monkeypatch.setenv(plan._REPAIR_POLICY_ENV, str(path))
    plan._asap7_mixed_candidate(result,cfg,set(exclude),drc)
    plan._apply_repair_action_policy(result)
    plan._annotate_live_gates(result, tmp_path, check="drc", platform="asap7", db_path=tmp_path/"test.db")
    return result, name, effects


@pytest.mark.parametrize("gap,xor", [(True,True), (True,False), (False,True), (False,False)])
def test_explicit_mixed_attempt(tmp_path, monkeypatch, gap, xor):
    p, name, edits = candidate(tmp_path,monkeypatch,gap=gap,xor=xor)
    plan._guard_mixed_components(p)
    chosen = plan._live_auto_strategy(p)
    assert chosen["id"] == name and chosen["config_edits"] == edits
    assert chosen["rerun_from"] == "synth" and chosen["override_keys"] == ["TECH_LEF"]
    assert chosen["candidate_attempt_authorized"] and chosen["requires_ab_promotion"]
    assert "CELL_PAD_IN_SITES_DETAIL_PLACEMENT" not in edits


@pytest.mark.parametrize("options", [
    {"register": False}, {"broken": True}, {"SC_LEF": "/custom/" + Path(plan.ASAP7_SIDE_SAFE_SC_LEF).name},
    {"TECH_LEF": "custom"}, {"PRE_GLOBAL_ROUTE_TCL":"owned"}, {"POST_GLOBAL_ROUTE_TCL":"owned"},
    {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT":"0.4"}, {"CELL_PAD_IN_SITES_DETAIL_PLACEMENT":"1"},
    {"R2G_GAP_MODE":"one"}, {"ASAP7_USE_VT":"LVT"}, {"ADDITIONAL_LEFS":"foreign"},
    *[{"exclude":[sid]} for sid in ["asap7_mixed_um_v1_xor_gap","asap7_v1_obs_bloat",
      "asap7_m1_xor_pinwin","asap7_gate_gap_close","asap7_upper_metal_skip"]]])
def test_no_mixed_attempt(tmp_path, monkeypatch, options):
    p, name, _ = candidate(tmp_path, monkeypatch, **options)
    plan._guard_mixed_components(p)
    assert all(s["id"] != name for s in p["strategies"])


@pytest.mark.parametrize("reason", ["dead_here","shadow","parked","missing","store","policy"])
def test_post_filter_veto(tmp_path, monkeypatch, reason):
    p,name,_=candidate(tmp_path,monkeypatch)
    assert p["strategies"][0]["id"] == name
    part = next(s for s in p["strategies"] if s["id"] == "asap7_gate_gap_close")
    if reason == "missing":
        p["strategies"].remove(part)
    elif reason in ("shadow","parked"):
        part["lifecycle_status"] = reason
    elif reason=="store":
        p["lifecycle_gate_ok"]=False
    elif reason=="policy":
        p["action_policy_gate_ok"]=False
    else:
        part["dead_here"]=2
    plan._guard_mixed_components(p)
    assert not any(s["id"] == name for s in p["strategies"])


def test_zero_count_cannot_trigger_additional_edits():
    assert plan._asap7_families({"M5.S.4":{"count":3},"GATE.S.3":{"count":0},
                                 "M1.S.2":{"count":0},"V1.S.1":{"count":2}})=={"UM","V1"}


@pytest.mark.parametrize("key", ["CELL_PAD_IN_SITES_DETAIL_PLACEMENT","ADDITIONAL_LEFS","SC_LEF",
                                  "TECH_LEF","POST_GLOBAL_ROUTE_TCL","ASAP7_USE_VT"])
def test_inherited_conflicts_cannot_enter_mix(tmp_path,monkeypatch,key):
    monkeypatch.setenv(key,"unexpected")
    p,name,_=candidate(tmp_path,monkeypatch)
    assert not any(s["id"] == name for s in p["strategies"])
