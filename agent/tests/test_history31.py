"""Development-only guard, cost and causal-order tests for R31."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_history31 as history, harness_evolution as he, rsi_evidence as ev
from test_harness_evolution import project


def trained():
    m = he.Evolution()
    for i in range(6):
        m.observe(he.episode(project(i)))
    return m


@pytest.mark.parametrize("budget",[-1,True,float("inf"),float("nan")])
def test_budget_rejected_before_spending(budget):
    with pytest.raises(ValueError):
        history.stream([project(42)],"no_second",budget)


def test_disallow_missing_memory_or_arbitrary_policy():
    for mode in ("monitor","learned_skip","rewritten"):
        with pytest.raises(ValueError):
            history.stream([project(18)],mode)


def test_no_unpurchased_feedback_and_counterexample_monitor():
    memory = trained()
    panel = [project(i,win=i==12) for i in range(10,14)]
    frozen = history.stream(panel,"learned_skip",memory=memory)
    assert frozen["summary"]["slots"]==4 and frozen["summary"]["seconds"]==40
    # Self-confirming skips would turn four misses into four new votes.
    assert all("update" not in item for item in frozen["purchases"])
    watched = history.stream(panel,"monitor",memory=memory)
    log = watched["purchases"]
    assert log[5]["monitor"] and log[5]["update"]=="rollback"
    assert log[7]["status"]=="executed" and not log[7].get("monitor")
    assert watched["summary"]["seconds"]==60
    assert watched["results"][panel[2]["case"]]["run"]=="RUN_003"
    assert len(memory.events)==6 and next(iter(memory.rules.values()))["status"]=="active"


@pytest.mark.parametrize("mode",["learned_skip","no_second","no_um_second"])
def test_never_reads_unpurchased_second(mode):
    p = project(10)
    p["slots"][1] = object()
    record = history.stream([p],mode,memory=trained())
    assert record["purchases"][-1]["status"]=="stopped"
    assert record["summary"]["slots"]==1


def test_no_inspection_of_truncated_result():
    p = project(8)
    p["slots"][1] = dict(seconds=10,control=False)
    q = project(9)
    q["slots"][0] = object()
    result = history.stream([p,q],"monitor",15,memory=he.Evolution())
    assert result["purchases"][-1]==dict(case=p["case"],slot=2,status="truncated",charged=5)
    assert result["summary"]["seconds"]==15 and result["summary"]["covered"]==1
    assert result["results"][q["case"]]["score"]==0


def test_unpurchased_missing_not_measured_as_failure():
    p = project(18)
    p["slots"].pop()
    result = history.stream([p],"monitor",memory=he.Evolution())
    assert result["purchases"][-1]["status"]=="unavailable"
    assert result["summary"]["slots"]==1


def test_invalid_first_still_costs_money_and_invalid_second_also_billed():
    p = project(9)
    p.update(baseline_signoff_s=12,recheck_s=2,control=dict(seconds=7))
    for r in p["slots"]:
        r.update(valid=False,score=None)
        r["metrics"]["setup_tns"] = -120
    cost = history.cost([p])
    assert cost["all_measured_s"]==41 and cost["after_invalid_first_s"]==10
    assert cost["probe_s"]==7 and cost["ordinary_s"]==20
    result = history.stream([p],"monitor",memory=he.Evolution())
    assert result["summary"]["seconds"]==20 and result["summary"]["score"]==0


def test_fixed_baselines_never_see_supplemental_control():
    p = project(100,win=True)
    p["control"] = object()
    first = history.stream([p],"no_second")
    um = history.stream([p],"no_um_second")
    assert first==um
    assert first["summary"]["slots"]==1
    p["tag"]="timing"
    all_paid = history.stream([p],"no_um_second")
    assert all_paid["summary"]["slots"]==2
    assert all_paid["summary"]["score"]>first["summary"]["score"]


def test_unannounced_action_never_skipped_by_learned_rule():
    p = project(12,win=True)
    p["intent"] = None
    result = history.stream([p],"learned_skip",memory=trained())
    assert result["summary"]["slots"]==2


def test_no_related_vote_and_duplicate_case_rejected():
    p = project(20)
    p["origin"]=project(0)["origin"]
    assert history.stream([p],"learned_skip",memory=trained())["summary"]["slots"]==2
    with pytest.raises(ValueError,match="duplicate replay"):
        history.stream([p,p],"no_second")


def test_prefix_contains_no_future_metadata():
    p = project(15)
    before = history._prefix(p,p["slots"][0])
    p["receipt"]=ev.digest(["future"])
    p["slots"][1]=object()
    p["control"]=object()
    p["identities"]=object()
    assert before==history._prefix(p,p["slots"][0])
    assert not {"receipt","identities","slots","control","total_s"}.intersection(before)
    assert not {"receipt","gds","report"}.intersection(before["first"])


def test_ppa_missing_excluded_and_leakage_rejected_even_if_old_score_improved():
    p = project(22,win=True)
    for i,arm in enumerate([p["baseline"],*p["slots"]]):
        arm.update(gds=ev.digest(["gds",i]),report=ev.digest(["signoff",i]),
                   ppa=dict(area=1,power=1,leakage=1 if i==0 else 2))
    other = deepcopy(p)
    other.update(case="C00127")
    other["baseline"]["ppa"]={}
    result = history.physical([p,other])
    assert result["unverified"]==["C00127"]
    assert result["all"]["cases"]==1 and result["all"]["slots"]==2
    assert result["all"]["leakage_rejections"]==2
    assert not result["all"]["accepted_cases"]
    assert all(row["score"]>0 for row in result["rows"])


def test_compact_extraction_does_not_open_undeclared_or_excluded_cases(tmp_path,monkeypatch):
    seed = [{"case":"C12345"}]
    data = {"C12345":{"receipt":"fixture"}}
    monkeypatch.setattr(history,"SEED",ev.digest(seed))
    monkeypatch.setattr(history,"READINGS",ev.digest(data))
    (tmp_path/"seed20.json").write_text(json.dumps(seed))
    for group in ("r21","r22","larger","moderate"):
        folder = tmp_path/group
        folder.mkdir()
        # This path must never be dereferenced.
        (folder/"SHA256SUMS").write_text("0"*64+"  ./artifacts/C00000/readings.json\n")
    selected = tmp_path/"larger/artifacts/C12345/readings.json"
    selected.parent.mkdir(parents=True)
    selected.write_text(json.dumps(data["C12345"]))
    with (tmp_path/"larger/SHA256SUMS").open("a") as out:
        out.write(sha256(selected.read_bytes()).hexdigest()+"  artifacts/C12345/readings.json\n")
    assert history.extract(tmp_path,tmp_path)==data
    selected.write_text("{}")
    with pytest.raises(ValueError,match="unverified old"):
        history.extract(tmp_path,tmp_path)
    (tmp_path/"seed20.json").write_text("[]")
    with pytest.raises(ValueError,match="enrollment"):
        history.extract(tmp_path,tmp_path)


def test_compact_hash_guard(tmp_path,monkeypatch):
    monkeypatch.setattr(history,"SEED",ev.digest([]))
    (tmp_path/"seed20.json").write_text("[]")
    with pytest.raises(ValueError,match="changed older physical exports"):
        history.cohort(tmp_path,{})
