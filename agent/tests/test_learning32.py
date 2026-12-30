"""Synthetic paid-prefix and budget invariants. No EDA, model or archived data."""
from copy import deepcopy
import json

import pytest

from r2g_agent import harness_learning32 as learn, rsi_evidence as ev
from test_harness_evolution import project, prefix, LVT


def paid(i, **kw):
    p=project(i,**kw)
    for j,r in enumerate([p["baseline"],*p["slots"]]):
        r.update(gds=ev.digest(["gds",i,j]),report=ev.digest(["report",i,j]))
    return p


def observe(memory,p):
    memory.observe(learn._observe_pair(p))


def trained(n=6):
    return learn._learn([paid(0,rules=1,endpoints=4,win=True),*[paid(i) for i in range(1,n+1)]])


def test_positive_exception_anchor_and_disjoint_confirmations():
    blank=learn._learn([paid(i) for i in range(12)])
    assert not blank.advice(prefix(paid(21)))
    m=trained(5)
    assert not m.advice(prefix(paid(21)))
    assert len([e for e in m.events if e["action"]=="propose"])==2
    observe(m,paid(6))
    assert m.advice(prefix(paid(21)))==list(learn.FEATURES)
    assert m.advice(prefix(paid(21,rules=1,endpoints=4)))==[]
    assert m.advice(prefix(paid(21,rules=1,endpoints=5)))==["setup_endpoints"]
    assert m.advice(prefix(paid(21,rules=2,endpoints=4)))==["markers_before"]
    assert len(m.seen)==7


@pytest.mark.parametrize("intent",[None,"child/"+LVT,"root/"+learn.UM])
def test_never_uses_unannounced_or_different_action(intent):
    p=paid(20)
    p["intent"]=intent
    assert not trained().advice(prefix(p))


def test_not_reusable_in_other_scope_or_if_a_violation_remains():
    m=trained()
    v=prefix(paid(20))
    assert not m.advice(dict(v,scope=ev.digest("other")))
    a=v["first"]
    a["metrics"].update(drc_violations=1,drc_rules={"M6.S":1})
    a["score"]=ev.grade(v["baseline"]["metrics"],a["metrics"])
    assert not m.advice(v)


def test_must_clear_and_requalify_after_counterexample():
    m=trained()
    observe(m,paid(20,win=True))
    assert [e["action"] for e in m.events[-2:]]==["withdraw","withdraw"]
    high=prefix(paid(21,rules=5,endpoints=50))
    assert not m.advice(high)
    for i in range(5):
        observe(m,paid(22+i,rules=5))
    assert not m.advice(high)
    observe(m,paid(27,rules=5))
    assert m.advice(high)==["markers_before"]


def test_monitor_is_billed_sparse_feedback_and_revokes_on_reversal():
    m=trained()
    initial=deepcopy(m.events)
    ps=[paid(i,win=(i==22)) for i in range(20,24)]
    out=learn.stream(ps,"monitor",memory=m)
    assert out["summary"]["seconds"]==60
    assert out["summary"]["monitors"]==1
    assert out["summary"]["skipped"]==["C00020","C00021"]
    assert out["results"]["C00022"]["run"]=="RUN_003"
    assert out["trace"][-1]["status"]=="executed" and not out["trace"][-1]["monitor"]
    assert {e["case"] for e in out["updates"]}=={"C00022"}
    assert m.events==initial


def test_unpurchased_second_can_be_a_sentinel_and_does_not_teach():
    p=paid(20)
    p["control"]=p["receipt"]=p["identities"]=p["slots"][1]=object()
    out=learn.stream([p],"monitor",memory=trained())
    assert not out["updates"] and out["summary"]["seconds"]==10
    assert out["trace"][-1]["status"]=="skipped"


def test_skip_can_miss_a_real_win_and_comparison_must_expose_it():
    ps=[paid(20,win=True)]
    skipped=learn.stream(ps,"monitor",memory=trained())
    assert not skipped["updates"]
    full=learn.stream(ps,"fixed_all")
    assert learn._comparison(skipped,full)["behind"]==["C00020"]


def test_failed_unverified_missing_and_truncated_rows_are_not_exceptions():
    m=trained(5)
    p=paid(20)
    p["slots"][1].pop("gds")
    observe(m,p)
    p=paid(21)
    p["slots"][1]["abnormal"]=["clock"]
    observe(m,p)
    p=paid(22)
    p["slots"][1]["passed"]=False
    observe(m,p)
    assert not m.advice(prefix(paid(23)))
    p["slots"].pop()
    assert learn.stream([p],"monitor",memory=m)["trace"][-1]["status"]=="missing"
    p["slots"].append(dict(seconds=10))
    out=learn.stream([p],"monitor",memory=m,budget=13)
    assert out["summary"]["seconds"]==13 and not out["updates"]
    assert out["trace"][-1]["status"]=="truncated"


@pytest.mark.parametrize("collision",["case","family_hash","origin","gds","report"])
def test_repeated_source_or_layout_never_votes_twice(collision):
    m=trained(5)
    p=paid(20)
    src=paid(1)
    if collision in ("gds","report"):
        p["slots"][1][collision]=src["slots"][0][collision]
    else:
        p[collision]=src[collision]
    with pytest.raises(ValueError):
        observe(m,p)
    assert not m.advice(prefix(paid(21)))


def test_defer_updates_after_reversal_and_full_budget_does_not_skip():
    ps=[paid(20,win=True),paid(21),paid(22,rules=1,endpoints=1)]
    d=learn.stream(ps,"defer",memory=trained())
    assert d["trace"][3]["case"]=="C00022"
    assert d["trace"][-1]["features"]==[]
    assert d["results"]==learn.stream(ps,"fixed_all")["results"]


def model(ps):
    return dict(setup_s=5,answers={p["case"]:dict(seconds=2,tokens=9,action="R") for p in ps})


def test_filtering_redundant_model_calls_still_costs_more_than_simple_rule():
    ps=[paid(20),paid(21),paid(22),paid(23,rules=1,endpoints=1)]
    batch=model(ps)
    direct=learn.stream(ps,"direct",batch=batch)
    ask=learn.stream(ps,"ask",memory=trained(),batch=batch)
    fixed=learn.stream(ps,"fixed_all")
    assert direct["results"]==ask["results"]==fixed["results"]
    assert direct["summary"]["seconds"]==93
    assert ask["summary"]["seconds"]==89
    assert ask["summary"]["tokens"]==18 and ask["summary"]["calls"]==2
    assert fixed["summary"]["seconds"]==80


@pytest.mark.parametrize("budget,kind",[(13,"setup"),(16,"model"),(19,"second")])
def test_truncation_must_charge_remaining_budget_and_hide_unobserved_action(budget,kind):
    p=paid(20)
    p["slots"][1]=dict(seconds=10)
    batch=model([p])
    if kind!="second":
        batch["answers"][p["case"]]=dict(seconds=2)
    out=learn.stream([p],"ask",memory=trained(),batch=batch,budget=budget)
    assert out["summary"]["seconds"]==budget and out["trace"][-1]["kind"]==kind
    assert not out["updates"] and out["trace"][-1]["status"]=="truncated"


@pytest.mark.parametrize("budget",[-1,True,float("inf"),float("nan")])
def test_invalid_budget(budget):
    with pytest.raises(ValueError):
        learn.stream([paid(1)],"monitor",budget=budget)


def test_sealed_model_inputs_and_exact_answer_vector(tmp_path,monkeypatch):
    p=paid(20)
    tasks={p["case"]:"question"}
    monkeypatch.setattr(learn,"PROMPTS",ev.digest(tasks))
    batch=dict(model([p]),input=ev.digest(tasks))
    monkeypatch.setattr(learn,"MODELS",{"X":ev.digest(batch)})
    root=tmp_path/"branch"
    root.mkdir()
    (root/"input.json").write_text(json.dumps(tasks))
    (root/"qX.json").write_text(json.dumps(batch))
    assert learn._models(tmp_path,[p])=={"X":batch}
    batch["answers"][p["case"]]["seconds"]=.1
    (root/"qX.json").write_text(json.dumps(batch))
    with pytest.raises(ValueError):
        learn._models(tmp_path,[p])


def test_order_audit_is_reproducible():
    history=[paid(i,win=i==0,rules=1 if i==0 else 3) for i in range(12)]
    check=[paid(i) for i in range(13,20)]
    reference=learn.stream(check,"fixed_all")
    a=learn._stress(history,check,reference,count=4)
    b=learn._stress(history,check,reference,count=4)
    assert a==b and a["with_loss"]==0 and a["permutations"]==4
