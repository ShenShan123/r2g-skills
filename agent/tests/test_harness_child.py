"""Controller child export, using only synthetic GDS/SDC and STA fixtures."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from r2g_agent import harness_child as child
from r2g_agent import harness_workspace as workspace
from r2g_agent import rsi_evidence as ev
from test_rsi_evidence import hashed
from test_rsi_runs import fixture

ROOT, FIRST, SECOND = child.RUNS


@pytest.fixture
def replay(tmp_path, monkeypatch):
    bare = Path(__file__).resolve().parents[2]/"experiments/bare_agent"
    if not (bare/"run_bare.py").is_file():
        pytest.skip("requires optional development runner")
    monkeypatch.syspath_prepend(str(bare))
    import branch_policy
    import run_bare

    data = fixture(2, child=True)
    case = dict(id="asap7_C00001", unit="project", arch_gds=hashed(ROOT),
                platform="asap7", source_sha256={"rtl/private.v": hashed("source")}, top="private_top")
    signs, states = {}, {}
    cfg = "export PLATFORM = asap7\n"
    root = tmp_path/"backend"/ROOT
    writes = []
    for rid,row in data["ledger"].items():
        run = root.parent/rid
        (run/"results").mkdir(parents=True)
        (run/"results/6_final.gds").write_text(rid)
        (run/"6_final.sdc").write_text("create_clock -period 400 clk")
        m = states[rid] = dict(row["metrics"],run=rid)
        sta = {"finish__"+v: row["ppa"][k] for k,v in child.PPA.items()}
        for p in ("setup","hold"):
            sta["finish__timing__"+p+"__tns"] = m[p+"_tns"]
            sta["finish__timing__"+p+"__ws"] = m[p+"_wns"]
            sta["finish__timing__drv__"+p+"_violation_count"] = m[p+"_violating_endpoints"]
        (run/"6_report.json").write_text(json.dumps(sta))
        path = tmp_path/"signoff_runs"/rid/"signoff.json"
        path.parent.mkdir(parents=True)
        signs[rid] = dict(top=case["top"], lvs="CORRECT", wall_s=1,
            drc="violations" if m["drc_violations"] else "clean",
            drc_violations=m["drc_rules"], drc_results=m["drc_violations"],
            drc_group_a={"complete": True}, drc_group_b={"complete": True},
            deck_drc_sha256=hashed("drc"), deck_lvs_sha256=hashed("lvs"),
            inputs=dict(pex_library_sha256=hashed("pex"),original_gds_sha256=hashed(rid)))
        path.write_text(json.dumps(signs[rid]))
        if rid != ROOT:
            b = data["branches"][rid]
            for recipe in b["recipes"]:
                cfg += f"# >>> r2g recipe {recipe}\nexport TEST = 1\n# <<< r2g recipe {recipe}\n"
            b["config_hash"] = branch_policy.digest(cfg)
            writes.append(dict(path="constraints/config.mk",rtl=False,branch=deepcopy(b)))
        (run/"config.mk").write_text(cfg)
    data.update(case_id=case["id"], harness="v34_auto", arm="v34_auto", search_mode="branched",
                objective="reduce", stop_reason="flow_cap", leaf_bound=False, terminal_bound=False,
                compose_drc=False, disabled=[], policy_hash=None, cost_policy_hash=None, cost_policy_skips=[],
                skipped_signoffs=[], reduction=dict(valid=True, signed_layout_ok=True),
                semantic_review=dict(pending=[]), signoff=dict(lvs=dict(status="clean")),
                run=data["delivered_run"], gds_sha256=hashed(data["delivered_run"]), writes=writes,
                rsi_development=dict(shadow=True),
                delivery=dict(delivered=data["delivered_run"],scores=data["scores"]),
                harness_baseline=dict(id=case["id"],run=ROOT,gds_sha256=case["arch_gds"],
                                      core=20, die=30, pex=hashed("pex"), state=states[ROOT],
                                      applied=run_bare.applied_constraints(root)))
    data["caps"].update(run_flow=2, run_signoff=2)
    tools = SimpleNamespace(project=tmp_path, root=root, initial=states[ROOT],
                            branches=deepcopy(data["branches"]), eligible_run=lambda run: True,
                            run_metrics=lambda run: states[run.name], _signoff_json=lambda run: signs[run.name])
    return tools,case,data["harness_build"],data,data["offers"],tmp_path/"archive"


def test_dedicated_child_capture_and_replay(replay, monkeypatch, tmp_path):
    tools,case,build,result,menu,out = replay
    monkeypatch.setenv("R2G_RSI_WORKSPACE",str(tmp_path/"ws"))
    monkeypatch.setenv("R2G_RSI_SPLIT",str(tmp_path/"ignored"))
    monkeypatch.setattr(ev, "reserved_families", lambda *a, **kw: set())
    before = ev.digest(result)
    assert child.is_child(result)
    assert workspace.capture(*replay)["status"] == "observed"
    assert before == ev.digest(result)
    assert not (out/"SHA256SUMS").exists()
    assert "private" not in (out/"child.json").read_text()
    p = child.read_child(out)
    assert p["total_s"] == 22 and not p["promotion_authorized"]
    assert p["slots"][1]["parent"] == FIRST
    assert p["slots"][1]["effective_recipes"] == p["slots"][0]["recipes"] + p["slots"][1]["recipes"]
    row, = workspace.harvest(out)
    assert row["child"] and row["seconds"] == 11 and row["gain"] == 0
    assert workspace.capture(*replay[:-1],tmp_path/"retry")["status"] == "no_new_pair"
    assert len(workspace.load(tmp_path/"ws",audit=True)[0].rows) == 1
    with pytest.raises(ValueError,match="replace"):
        child.export_child(*replay)


@pytest.mark.parametrize("field", ["sta","signoff","sdc","gds","config","scores","cost","origin","apply",
                                   "model","control","baseline","tools","staged","parent","menu"])
def test_broken_evidence_keeps_cost_but_cannot_teach(replay,field):
    tools,case,build,r,menu,target = replay
    p = tools.root.parent/SECOND
    if field in ("sta","signoff","sdc","gds","config"):
        file = {"sta":p/"6_report.json", "sdc":p/"6_final.sdc", "gds":p/"results/6_final.gds",
                "config":p/"config.mk", "signoff":tools.project/"signoff_runs"/FIRST/"signoff.json"}[field]
        file.write_text("{}")
    elif field=="scores": r["delivery"]["scores"][SECOND]=1.
    elif field=="cost": r["agent_eda_seconds"]=10.
    elif field=="origin": case.pop("top")
    elif field=="apply": r["rsi_development"]["shadow"]=False
    elif field=="model": r["model_calls"]=1
    elif field=="control": r["caps"]["run_flow"]=3
    elif field=="baseline": r["harness_baseline"]["gds_sha256"]=hashed("bogus")
    elif field=="tools": tools.branches[SECOND]["flow_seconds"]=3
    elif field=="staged": r["writes"][1]["branch"]["key"]=hashed("other")
    elif field=="parent":
        r["branches"][SECOND]["parent"]=ROOT
        assert not child.is_child(r)
    elif field=="menu": menu.reverse()
    assert child.export_child(*replay)=="cost_only"
    assert json.loads((target/"child.json").read_bytes())["data"]["total_s"] == 22
    with pytest.raises(ValueError):
        workspace.harvest(target)


@pytest.mark.parametrize("field", ["digest","schema","score","cost","parent","changed_deck","alias","extra"])
def test_reader_rechecks_even_after_rehash(replay,field):
    assert child.export_child(*replay)=="recorded"
    target = replay[-1]
    path = target/"child.json"
    obj = json.loads(path.read_bytes())
    data = obj["data"]
    del obj["digest"]
    if field=="schema": obj["schema"]="other"
    elif field=="score": data["scores"][ROOT]=False
    elif field=="cost": data["agent_eda_seconds"]=500
    elif field=="parent": data["ledger"][SECOND]["parent_gds"]=hashed(ROOT)
    elif field=="changed_deck": data["ledger"][SECOND]["environment"]=hashed("wrong")
    elif field=="alias": data["ledger"][SECOND]["report"]=data["ledger"][FIRST]["report"]
    elif field=="extra": (target/"SHA256SUMS").touch()
    obj["digest"] = ev.digest(obj) if field!="digest" else hashed("wrong")
    path.write_text(json.dumps(obj,sort_keys=True,indent=2)+"\n")
    with pytest.raises(ValueError):
        child.read_child(target)
