"""Authenticated synthetic receipt tests. No model, EDA or network required."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import (harness_conditions30 as conditions, harness_forge as forge,
                       harness_lab as lab, rsi_evidence as ev)
from test_forge27 import lab_db
from test_rescue29 import _metrics, _row, _seal, _control


@pytest.fixture
def cases(lab_db):
    split,_,items=lab_db
    return conditions.Memory(split),[p for p,_ in items]


def case(p, symptom="tns_only", *, kind="default", score=-40, measure=None, extra=None):
    ctrl=_control(p)
    cfg={"setup_tns":-110,"setup_wns":-32}
    changes={
        "tns_only":{},
        "safe":{"setup_tns":-90},
        "wns_only":{"setup_tns":-90,"setup_wns":-37},
        "both":{"setup_wns":-37},
        "endpoints":{"setup_violating_endpoints":16},
        "hold":{"hold_tns":-3,"hold_wns":-2,"hold_violating_endpoints":1},
        "drc":{"drc_rules":{"M5.1":1},"drc_violations":1},
        "leakage":{"setup_tns":-90,"leakage":1.06},
    }
    m=dict(ctrl["metrics"],**dict(cfg,**changes[symptom]))
    m.update(extra or {})
    ctrl=_seal(ctrl,metrics=m)
    if kind=="default":
        op=forge.synthesize(m)
    elif kind=="light":
        op=forge.build([["setup",1,50]])
    else:
        op=kind
    after=_metrics(p["case"],"after",score,**(measure or {})) if score is not None else None
    return p,ctrl,_row(ctrl,"trial",op,after)


def audit(mem):
    return json.loads(mem.render()["audit.json"])


@pytest.mark.parametrize("symptom",["safe","tns_only","wns_only","both","endpoints","hold","drc","leakage"])
def test_condition_requires_no_hidden_slots(cases,symptom):
    mem,projects=cases
    p,ct,_=case(projects[0],symptom,kind="light")
    del p["slots"]
    assert conditions.symptom(p,ct)==symptom
    assert mem.propose(p,ct)==[]


def test_repair_unsafe_controls_without_rewarding_rebound(cases):
    _,ps=cases
    p=ps[0]
    a=case(p,score=-105,measure={"setup_wns":-31})
    assert conditions.decision(*a)==("setup",0.)
    b=case(p)
    assert conditions.decision(*b)==("improved",ev.grade(lab.baseline(p),b[2]["metrics"]))
    c=case(p,"safe",score=-95,measure={"setup_wns":-31})
    assert conditions.decision(*c)==("setup",0.)
    d=case(p,"safe",score=-80)
    base=lab.baseline(p)
    assert conditions.decision(*d)==("improved",round(ev.grade(base,d[2]["metrics"])-
                                                    ev.grade(base,d[1]["metrics"]),6))


@pytest.mark.parametrize("metrics,reason",[
    (dict(drc_violations=1,drc_rules={"M5.S":1}),"drc"),
    (dict(hold_tns=-10,hold_wns=-2,hold_violating_endpoints=2),"hold"),
    (dict(setup_violating_endpoints=18),"setup"),
    (dict(setup_wns=-39),"setup"),
    (dict(area=1.06),"area"),
    (dict(power=1.06),"power"),
    (dict(leakage=1.06),"leakage"),
])
def test_every_physical_guard_applies_to_failed_intermediates(cases,metrics,reason):
    _,ps=cases
    assert conditions.decision(*case(ps[0],measure=metrics))==(reason,0.)


def test_partial_drc_cleanup_is_not_a_joint_repair(cases):
    _,ps=cases
    residual=dict(drc_violations=1,drc_rules={"M5.S":1})
    assert conditions.decision(*case(ps[0],"drc",kind="light",measure=residual))==("drc",0.)


def test_independent_challenge_recomputes_program_from_target(cases,lab_db):
    mem,ps=cases
    first=case(ps[0])
    second=case(ps[1],extra={"setup_wns":-17})
    target=case(ps[2],extra={"setup_tns":-105,"setup_wns":-20})
    assert len({ev.digest(t[2]["program"]) for t in (first,second,target)})==3
    assert mem.observe(*first)
    before=mem.revision
    assert not mem.observe(*deepcopy(first)) and mem.revision==before
    program,=mem.propose(*second[:2])
    assert program==second[2]["program"] and mem.recommend(*second[:2])==[]
    assert mem.lineage(*second[:2],program)==[lab.source(ps[0])]
    assert mem.observe(*second,phase="challenge")
    assert not mem.observe(*second,phase="challenge")
    assert mem.recommend(*target[:2])==[target[2]["program"]]
    assert not mem.propose(*target[:2])
    assert {r["case"] for r in mem.lineage(*target[:2],target[2]["program"])}=={ps[0]["case"],ps[1]["case"]}
    rendered=mem.render()
    assert audit(mem)["seconds"]==60 and audit(mem)["seen"]==2
    rule,=json.loads(rendered["Recipes.json"])
    assert rule["template"]=="default" and rule["condition"]=="tns_only"
    assert rule["example_only"] and not rule["promotion_authorized"]
    assert forge.tcl(first[2]["program"])==rendered[rule["script"]]
    assert sha256(rendered[rule["script"]].encode()).hexdigest()==rule["proposal_sha256"]
    clone=conditions.Memory(lab_db[0])
    clone.observe(*first)
    clone.observe(*second,phase="challenge")
    assert rendered==clone.render()
    first[2]["program"]["steps"].clear()
    mem.recommend(*target[:2])[0]["steps"].clear()
    assert mem.render()==rendered


@pytest.mark.parametrize("kind",["light",forge.build([["buffer",3],["setup",7,36]])])
def test_exception_retracts_only_the_same_condition_and_action(cases,kind):
    mem,ps=cases
    for i in (0,1):
        mem.observe(*case(ps[i],kind=kind),phase="discovery" if not i else "challenge")
    mem.observe(*case(ps[2],"wns_only",kind=kind))
    mem.observe(*case(ps[3]))
    target=case(ps[4],kind=kind)
    assert mem.recommend(*target[:2])==[target[2]["program"]]
    filename=json.loads(mem.render()["Recipes.json"])[0]["script"]
    reject=case(ps[0],kind=kind,score=-60,measure={"power":1.1})
    mem.observe(*reject,phase="monitor")
    assert not mem.recommend(*target[:2]) and filename not in mem.render()
    assert "已停用" in mem.render()["SKILL.md"]
    assert mem.propose(*target[:2])==[forge.synthesize(target[1]["metrics"])]
    assert mem.propose(*case(ps[4],"wns_only")[:2])==[target[2]["program"]]
    last=audit(mem)["events"][-1]
    assert last["rollback"]==[last["recipe"]] and last["reason"]=="power"


@pytest.mark.parametrize("reason",["family","top","file","folder","project","proof","dev_first",
                                    "dev_second","discovery","monitor"])
def test_related_or_unconfirmed_results_do_not_promote(cases,reason):
    mem,ps=cases
    a,b=ps[:2]
    first_dev,second_dev=[lab.source(a)],[lab.source(a)]
    if reason=="family":
        b["family_hash"]=a["family_hash"]
    if reason=="top":
        b["origin"]["top"]=a["origin"]["top"]
    if reason=="file":
        b["origin"]["files"]+=a["origin"]["files"]
    if reason=="folder":
        a["origin"]["folders"].append(b["family_hash"])
    if reason=="project":
        b["receipt"]=a["receipt"]
    if reason=="proof":
        b["baseline"]["report"]=a["baseline"]["gds"]
    if reason=="dev_first":
        first_dev.append(lab.source(b))
    if reason=="dev_second":
        second_dev.append(lab.source(b))
    mem.observe(*case(a),development=first_dev)
    phase=reason if reason in ("discovery","monitor") else "challenge"
    mem.observe(*case(b),phase=phase,development=second_dev)
    target=case(ps[2])
    assert not mem.recommend(*target[:2])
    assert mem.propose(*target[:2])==[target[2]["program"]]


def test_later_alias_retracts_challenge_vote(cases):
    mem,ps=cases
    mem.observe(*case(ps[0]))
    mem.observe(*case(ps[1]),phase="challenge")
    other=case(ps[3])
    assert mem.recommend(*other[:2])
    ps[2]["origin"]["top"]=ps[1]["origin"]["top"]
    ps[2]["origin"]["files"]+=ps[0]["origin"]["files"]
    mem.observe(*case(ps[2],kind="light"))
    assert not mem.recommend(*other[:2])
    assert audit(mem)["events"][-1]["rollback"]


@pytest.mark.parametrize("why",["source","development","control","scope","context","seal"])
def test_target_overlap_and_scope_before_selection(cases,why):
    mem,ps=cases
    first=case(ps[0])
    mem.observe(*first,development=[lab.source(ps[0]),lab.source(ps[1])])
    p=ps[2]
    if why=="source":
        p["origin"]["files"]+=ps[0]["origin"]["files"]
    if why=="scope":
        p["scope"]=ev.digest("another environment")
    if why=="seal":
        p["baseline"]["gds"]=first[2]["metrics"]["report"]
    if why=="development":
        p=ps[1]
    target=case(p,"safe" if why=="context" else "tns_only")
    if why=="control":
        m=dict(target[1]["metrics"],report=first[2]["metrics"]["report"])
        target=p,_seal(target[1],metrics=m),target[2]
    assert not mem.propose(*target[:2])
    with pytest.raises(ValueError):
        mem.lineage(*target[:2],target[2]["program"])


def test_concrete_program_veto_cannot_be_evaded_by_instantiation(cases):
    mem,ps=cases
    target=case(ps[3],extra={"setup_wns":-18})
    mem.observe(*case(ps[0]))
    assert mem.propose(*target[:2])
    mem.observe(*case(ps[1],kind=target[2]["program"],score=None))
    assert not mem.propose(*target[:2])
    assert mem.propose(*case(ps[4])[:2])


@pytest.mark.parametrize("failed", [False,True])
def test_failure_and_timeout_never_vote_and_keep_cost(cases,failed):
    mem,ps=cases
    p,c,t=case(ps[0],score=None if failed else -40)
    if not failed:
        t=_seal(t,seconds=242)
    mem.observe(p,c,t)
    assert not mem.propose(*case(ps[1])[:2])
    e=audit(mem)["events"][-1]
    assert e["reason"]==("failed" if failed else "timeout") and not e["gain"]
    assert audit(mem)["seconds"]==t["seconds"]


def test_unbound_receipts_protected_and_conflicting_data_fail_atomically(lab_db,monkeypatch):
    path,_,items=lab_db
    ps=[p for p,_ in items]
    path.write_text(json.dumps(dict(train=[],validation=[],protected=["reserved"])))
    monkeypatch.setattr(ev,"ASAP7_SPLIT",sha256(path.read_bytes()).hexdigest())
    mem=conditions.Memory(path)
    p,c,t=case(ps[0])
    mem.observe(p,c,t)
    initial=mem.render()
    protected=sha256(b"reserved").hexdigest()
    for args in ((p,c,dict(t,seconds=2)),(p,c,_seal(t,control="9"*64)),
                 (p,c,_seal(t,binding={})),(p,c,_seal(t,ok=False)),(p,c,_seal(t,seconds=-1)),
                 (p,c,_seal(t,program={"exec":"tcl"})),(p,_seal(c,family_hash="0"*64),t),
                 case(dict(ps[1],family_hash=protected)),(p,dict(c,case="C00001"),t)):
        with pytest.raises(ValueError):
            mem.observe(*args)
    with pytest.raises(ValueError):
        mem.observe(p,c,t,phase="challenge")
    with pytest.raises(ValueError):
        mem.observe(*case(ps[1]),development=[dict(lab.source(ps[1]),family=protected)])
    with pytest.raises(ValueError):
        mem.propose(*case(dict(ps[1],family_hash=protected))[:2])
    assert initial==mem.render()
