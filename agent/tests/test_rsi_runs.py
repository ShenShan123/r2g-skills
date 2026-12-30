"""Synthetic serial evidence only. No access to archived designs or EDA tools."""
from hashlib import sha256
import json

import pytest

from r2g_agent import rsi_runs as runs
from r2g_agent.rsi_evidence import grade
from test_rsi_evidence import hashed, reading, LVT, MAP, UM

ROOT, FIRST, SECOND, EXTRA = ("RUN_%03d" % i for i in range(1, 5))


def _score(d):
    baseline = d["ledger"][ROOT]["metrics"]
    scores = {rid: grade(baseline, r["metrics"]) for rid,r in d["ledger"].items() if not r["abnormal"]}
    d["scores"] = {k:v for k,v in scores.items() if v is not None}
    d["delivered_run"] = max(d["scores"], key=d["scores"].get)
    d["delivered_gds"] = d["ledger"][d["delivered_run"]]["gds"]


def fixture(n=3, child=False):
    d = reading()
    d.update(case="C00001", family="test", cells=100, tag="UM", abnormal=[], worker_status="done",
             platform="asap7", platform_unchanged=True, sdc_unchanged=True, bound_to_layout=True,
             rtl_changed=[], rtl_added=[], signoff_incident=None, timing_weight=.55,
             transcript=hashed("log"), baseline_signoff_s=1., stop_reason="exhausted",
             source=dict(case="C00001", family="test", top="core", files={"rtl.v":hashed("code")}),
             tool_counts=dict(run_flow=n, run_signoff=n), agent_eda_seconds=11*n)
    d["caps"].update(model_calls=0, wall_seconds=1200)
    d["branches"][EXTRA].update(recipes=[UM, LVT, MAP], route="joint", key=hashed("extra"))
    for i,rid in enumerate(list(d["ledger"])):
        if i > n:
            del d["ledger"][rid], d["branches"][rid]
            continue
        r = d["ledger"][rid]
        p = d["physical"][rid]
        p.setdefault("abc","area")
        r.update(ppa=p, a_complete=True, signoff_wall_s=1, signed_gds=r["gds"], abnormal=[])
        r["metrics"]["time_unit"] = "ps"
        if i:
            b = d["branches"][rid]
            if child and rid == SECOND:
                b.update(parent=FIRST, recipes=[MAP])
                p["abc"] = "speed"
            parent = d["ledger"][b["parent"]]
            r.update(key=b["key"], config_hash=b["config_hash"], parent_config=parent["config_hash"],
                     parent_gds=parent["gds"])
        else:
            r.update(key=hashed("initial"), config_hash=hashed("base"))
    _score(d)
    return d


def test_control_never_becomes_an_ordinary_dispatch_even_when_it_won():
    d = fixture()
    d["ledger"][EXTRA]["metrics"].update(setup_tns=0, setup_wns=2, setup_violating_endpoints=0,
                                         drc_rules={}, drc_violations=0)
    _score(d)
    p = runs.validate_run(d)
    assert p["delivered_run"] == EXTRA and p["control"]["closed"] and p["control"]["score"] == 1
    assert [a["run"] for a in p["slots"]] == [FIRST, SECOND]
    assert p["total_s"] == 33 and p["control"]["seconds"] == 11
    assert p["baseline"]["seconds"] == 0 and p["baseline_signoff_s"] == 1


@pytest.mark.parametrize("count", [0, 1, 2])
def test_short_runs_are_not_padded_or_excluded(count):
    p = runs.validate_run(fixture(count))
    assert len(p["slots"]) == count and p["control"] is None
    assert p["total_s"] == count*11 and not p["abnormal"]


def test_incremental_recipe_retains_parent_and_root_scoring():
    d = fixture(2, True)
    p = runs.validate_run(d)
    a = p["slots"][1]
    assert a["effective_recipes"] == [UM, LVT, MAP] and a["recipes"] == [MAP]
    assert a["parent"] == FIRST and a["score"] == .5275 and not a["control"]
    assert a["ns"]["setup_tns"] == -.045 and a["metrics"]["time_unit"] == "ps"
    d["ledger"][SECOND]["parent_gds"] = d["ledger"][ROOT]["gds"]
    with pytest.raises(ValueError, match="child"):
        runs.validate_run(d)


def test_hold_regression_and_missing_signoff_have_distinct_status_and_cost():
    d = fixture(2)
    d["ledger"][SECOND]["metrics"].update(hold_wns=-1, hold_tns=-2, hold_violating_endpoints=2)
    _score(d)
    a = runs.validate_run(d)["slots"][1]
    assert a["score"] is None and a["passed"] and not a["valid"]
    assert "hold_tns" in a["regressions"]
    d["ledger"][SECOND] = dict(abnormal=["failed flow"])
    d["branches"][SECOND].pop("signoff_seconds")
    d["tool_counts"]["run_signoff"] = 1
    d["agent_eda_seconds"] = 21
    p = runs.validate_run(d)
    assert p["total_s"] == 21 and p["abnormal"] and not p["slots"][1]["passed"]
    assert p["slots"][1]["seconds"] == 10 and p["slots"][1]["score"] is None


@pytest.mark.parametrize("path,bad", [
    ("delivered_gds", hashed("other")), ("scores.RUN_001", False), ("scores.RUN_004", .7),
    ("agent_eda_seconds", 22), ("model_calls", 1), ("sdc_unchanged", False),
    ("abnormal", ["measurement: protocol or semantics"]), ("baseline_signoff_s", True),
    ("ledger.RUN_003.b_complete", False), ("ledger.RUN_004.ppa.abc", "area"),
    ("ledger.RUN_002.metrics.time_unit", "ns"), ("ledger.RUN_004.ppa.power", 0),
    ("ledger.RUN_002.report", hashed("drcRUN_003")), ("ledger.RUN_003.parent_config", hashed("other")),
    ("ledger.RUN_002.sta", hashed("staRUN_003")), ("ledger.RUN_003.environment", hashed("other")),
    ("branches.RUN_004.recipes", [UM,LVT]), ("branches.RUN_002.key", hashed("other")),
    ("branches.RUN_003.signoff_seconds", None), ("source.family", "other"),
])
def test_broken_chain_or_score_is_rejected(path,bad):
    d = fixture()
    target = d
    *parts, name = path.split(".")
    for k in parts:
        target=target[k]
    target[name]=bad
    with pytest.raises(ValueError):
        runs.validate_run(d)


def test_sealed_enrollment_includes_aliases_and_reports_missing_members(tmp_path):
    data = fixture(1)
    src = data["source"]
    files = {"artifacts/C00001/readings.json":data, "inputs/origins.json": {
             "old":[dict(src,case="C00002",family="older")], "fresh":[src]},
             "data/fresh.json":[[100,"C00001","test",["UM"],"first"],[110,"C00003","later",["UM"],"next"]]}
    lines = []
    for name,obj in files.items():
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj))
        lines.append(sha256(path.read_bytes()).hexdigest()+"  "+name+"\n")
    (tmp_path/"artifacts/SHA256SUMS").write_text("".join(lines))
    with pytest.raises(ValueError, match="C00003"):
        runs.load_runs(tmp_path)
    p, = runs.load_runs(tmp_path, allow_partial=True)
    assert p["aliases"] == ["shared_file/C00002", "shared_top/C00002"]
    (tmp_path/"artifacts/C00001/readings.json").write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        runs.load_runs(tmp_path, allow_partial=True)
