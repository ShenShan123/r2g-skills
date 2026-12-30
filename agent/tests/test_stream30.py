"""End-to-end sequential RSI, including cases excluded from the learning stream."""
import json

import pytest

from r2g_agent import (harness_joint as joint, harness_study30 as study,
                       rsi_evidence as ev)
from test_conditions30 import case, cases
from test_forge27 import lab_db
from test_joint30 import answer, never, trial
from test_rescue29 import _metrics, _row, _seal


def test_online_path_trains_only_on_purchased_candidates(cases,lab_db):
    _,(a,b,c,d,_) = cases
    session=joint.Session(lab_db[0])
    p,ct,light=case(a,kind="light")
    session.seed(p,ct,[light])
    assert not json.loads(session.memory.render()["Recipes.json"])
    for target,success in [(b,True),(c,False)]:
        q,ctrl,row=case(target,kind="light",score=-60 if success else -120)
        before=session.memory.revision
        result=session.visit(q,ctrl,execute=lambda *_:row,budget=240)
        assert result["revision"]==before!=result["after"]
        assert [e["support"] for e in result["events"]]==["challenge" if success else "supported"]
        assert bool(json.loads(session.memory.render()["Recipes.json"]))==success
        assert result["selected"]==(row if success else q)["receipt"]
    exported=session.memory.render()
    events=json.loads(exported["audit.json"])["events"]
    assert len(events)==3 and events[-1]["rollback"]==[events[0]["recipe"]]
    assert not [k for k in exported if k.endswith(".tcl")]
    assert not session.memory.recommend(*case(d)[:2])
    with pytest.raises(ValueError,match="already visited"):
        session.visit(q,ctrl,execute=never,budget=480)


def test_seed_atomic_and_rejects_duplicate(cases,lab_db):
    p,ct,row=case(cases[1][0])
    session=joint.Session(lab_db[0])
    rev=session.memory.revision
    with pytest.raises(ValueError):
        session.seed(p,ct,[row,row])
    assert not session.journal and not session.sources and session.memory.revision==rev
    session.seed(p,ct,[row])
    assert len(session.journal)==1


def test_never_count_unseen_sibling(cases,lab_db):
    p,ct,row=case(cases[1][0])
    session=joint.Session(lab_db[0])
    x=session.visit(p,ct,execute=lambda *_:row,budget=480)
    assert x["spent"]==30 and session.journal[-1]["receipts"]==[row["receipt"]]
    assert len(json.loads(session.memory.render()["audit.json"])["rules"])==1


def test_authenticated_previous_deadline_is_independent(trial):
    p,ct,run=trial
    paid=_seal(case(p)[2],seconds=115)
    assert run(prior=[paid],prior_limit=120,limit=60)["selected"]==paid["receipt"]


def test_unconfirmed_program_after_two_vetoes_only_in_development(cases,lab_db):
    memory,(donor,target,*_)=cases
    for op in ("default","light"):
        memory.observe(*case(donor,kind=op,score=None))
    p,ctrl,_=case(target)
    def execute(action,program,limit):
        assert action=="model"
        return _row(ctrl,"new",program,_metrics(p["case"],"generated"))
    opts=dict(budget=240,split=lab_db[0],execute=execute,model="stub",memory=memory)
    assert not joint.run(p,ctrl,provider=never,**opts)["events"]
    result=joint.run(p,ctrl,provider=lambda payload:answer(payload,"S05017E"),validation=True,**opts)
    assert result["spent"]==30 and result["id"]=="new" and result["bill"]["tokens"]


def test_no_root_purchase_before_deadline_validation(cases,lab_db):
    mem,ps=cases
    with pytest.raises(ValueError,match="deadline"):
        joint.run_flow(ps[0],split=lab_db[0],purchase=never,execute=never,budget=500,limit=100,memory=mem)


def test_study_never_imputes_missing_or_ambiguous_receipts(cases):
    p,ct,row=case(cases[1][0])
    for table in ({}, {"a":row,"b":row}):
        _,buy=study._callbacks(p,ct,table)
        with pytest.raises(ValueError,match="unmeasured"):
            buy("default",row["program"],240)
    _,buy=study._callbacks(p,ct,{"a":row})
    assert buy("default",row["program"],240)==row
    with pytest.raises(ValueError):
        buy("default",row["program"],60)


def test_no_self_training_with_related_origin(cases,lab_db):
    _,(a,b,*_)=cases
    session=joint.Session(lab_db[0])
    p,ct,row=case(a)
    session.seed(p,ct,[row])
    twin=dict(b,origin=p["origin"])
    with pytest.raises(ValueError, match="already visited"):
        session.visit(twin,case(twin)[1],execute=never,budget=480)


def test_restore_matches_live_feedback_and_rejection(cases,lab_db):
    _,(donor,b,c,*_)=cases
    live=joint.Session(lab_db[0])
    restored=joint.Session(lab_db[0])
    p,ct,row=case(donor,kind="light")
    for session in (live,restored):
        session.seed(p,ct,[row])
    for source,score in [(b,-40),(c,-140)]:
        p,ct,row=case(source,kind="light",score=score)
        live.visit(p,ct,execute=lambda *_:row,budget=240)
        restored.restore(p,ct,[row])
        assert live.memory.render()==restored.memory.render()
        assert live.journal==restored.journal


def test_preflight_excludes_case_from_its_own_experience(cases,lab_db,tmp_path,monkeypatch):
    from tools import rsi_joint_plan as planner
    _,(a,b,*_)=cases
    p,ct,row=case(a,kind="light")
    monkeypatch.setattr(planner,"_project",lambda *_:p)
    monkeypatch.setattr(planner,"_verify",lambda *_:ct)
    request=tmp_path/"request.json"
    request.write_text(json.dumps(dict(limit=240)))
    row=_seal(row,request=planner.ph._sha(request.read_bytes()))
    monkeypatch.setattr(planner.ph,"verify",lambda *a,**k:row)
    manifest=tmp_path/"experience.json"
    obj=dict(case=p["case"],archive=str(tmp_path),control=str(tmp_path),trials=[str(tmp_path)],phase="discovery")
    manifest.write_text(json.dumps([obj]))
    with pytest.raises(ValueError,match="ineligible donor"):
        planner.restore(manifest,lab_db[0],p,240)
    session=planner.restore(manifest,lab_db[0],b,240)
    assert session.memory.propose(*case(b)[:2])==[row["program"]]
    with pytest.raises(ValueError,match="deadline"):
        planner.restore(manifest,lab_db[0],b,60)
    manifest.write_text(json.dumps([dict(obj,recipe="unsafe")]))
    with pytest.raises(ValueError,match="invalid experience"):
        planner.restore(manifest,lab_db[0],b,240)


@pytest.mark.parametrize("outcomes,skip", [((-120,-120),True),((-120,None),False),
                                          ((-120,-50),False),((-120,-120,-55),False)])
def test_reference_requires_corroborated_failures_without_any_win(cases,lab_db,outcomes,skip):
    _,projects=cases
    session=joint.Session(lab_db[0])
    for src,score in zip(projects,outcomes):
        p,ctrl,row=case(src,kind="light",score=score)
        session.seed(p,ctrl,[row])
    p,ctrl,row=case(projects[-1],kind="light")
    paid=[]
    def execute(action, program, limit):
        assert action=="light" and program==row["program"]
        paid.append(action)
        return row
    before=session.memory.revision
    r=session.reference(p,ctrl,execute=execute,budget=480)
    assert r["reference_evidence"]["skip"] is skip and bool(paid)!=skip
    assert (r["revision"]==r["after"]==before)==skip
    assert r["spent"]==(0 if skip else 30)
    assert r["selected"]==(p if skip else row)["receipt"]
    assert not json.loads(session.memory.render()["Recipes.json"])


def test_reference_does_not_count_one_family_twice_or_use_target(cases):
    mem,(a,b,c,*_)=cases
    p,ct,row=case(a,kind="light",score=-115)
    mem.observe(p,ct,row)
    mem.observe(p,ct,_seal(row,id="again"))
    assert mem.reference_evidence(*case(c)[:2],"light")["independent_losses"]==1
    mem.observe(*case(b,kind="light",score=-140))
    assert not mem.reference_evidence(p,ct,"light")["skip"]
    assert mem.reference_evidence(*case(c)[:2],"light")["skip"]
    assert not mem.reference_evidence(*case(c,"both")[:2],"light")["skip"]
