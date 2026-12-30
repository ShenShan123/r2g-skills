"""Short checkpoint preflight, spending and independently tested reordering."""
from copy import deepcopy

import pytest

from r2g_agent import (harness_guard31 as gate, harness_physical as ph,
                       harness_forge as forge, rsi_evidence as ev)
from test_conditions30 import cases, case
from test_forge27 import lab_db
from test_rescue29 import _metrics, _row, _seal
from tools import rsi_eco_guard31 as site

OP=forge.build([["power",10],["setup",10,1]])
NEW=forge.build([["setup",10,1],["power",10]])


def never(*args):
    pytest.fail("should not be called")


def proof(ctl,op,*,status="complete",**patch):
    script=forge.tcl(op).splitlines()
    reached=len(script) if status=="complete" else 3
    data=dict(kit=gate.KIT,binary=ph.TOOLS["binary"],checkpoint=ctl["binding"]["checkpoint"],
              status=status,completed=status=="complete",reached=reached,last=script[reached-1],
              program=ev.digest(op),limit=5,code=0 if status=="complete" else 1,
              startup_s=.2,seconds=2 if status=="complete" else 5.3,stdout_sha256=ev.digest("log"),
              promotion_authorized=False)
    data.update(patch)
    return dict(data,receipt=ev.digest(data))


@pytest.fixture
def session(cases,lab_db):
    p,ct,_=case(cases[1][0])
    ct=_seal(ct,binding=dict(binary=ph.TOOLS["binary"],checkpoint=ev.digest("checkpoint")))
    def dispatch(**kw):
        opts=dict(split=lab_db[0],preflight=never,execute=never,budget=260)
        return gate.run(p,ct,OP,**dict(opts,**kw))
    return p,ct,dispatch


def test_verify_no_duplicate_purchase_and_second_probe_is_required(session):
    p,ct,dispatch=session
    seen=[]
    def probe(op,limit):
        seen.append(op)
        return proof(ct,op,status="timeout" if op==OP else "complete")
    def execute(action,op,limit):
        assert seen==[OP,NEW] and op==NEW and limit==240
        return _row(ct,"second",op,_metrics(p["case"],"candidate"))
    result=dispatch(preflight=probe,execute=execute,retry=True)
    assert result["gain"]>0 and result["total_s"]==37.3 and result["probe_s"]==7.3
    assert result["selected"]!=p["receipt"]


@pytest.mark.parametrize("status",["error","timeout"])
def test_bad_probe_is_charged_without_gain(session,status):
    p,ct,dispatch=session
    r=dispatch(preflight=lambda op,_:proof(ct,op,status=status))
    assert r["stop"]==status and r["total_s"]==5.3 and r["selected"]==p["receipt"]
    assert not r["events"] and not r["promotion_authorized"]


@pytest.mark.parametrize("patch",[dict(binary="other"),dict(program=ev.digest("changed")),
             dict(checkpoint=ev.digest("changed")),dict(kit="x"),dict(limit=6),
             dict(code=1),dict(completed=False),dict(seconds=0),dict(seconds=float("-inf")),
             dict(reached=2),dict(last="other"),dict(stdout_sha256=""),
             dict(promotion_authorized=True)])
def test_mismatched_probe_does_not_authorize_execution(session,patch):
    _,ct,dispatch=session
    with pytest.raises(ValueError):
        dispatch(preflight=lambda op,_:proof(ct,op,**patch))


@pytest.mark.parametrize("budget",[-1,True,244.9])
def test_reserve_before_probe(session,budget):
    p,ct,dispatch=session
    if budget==244.9:
        assert dispatch(budget=budget)["total_s"]==0
    else:
        with pytest.raises(ValueError):
            dispatch(budget=budget)


def test_late_probe_cancels_full_run(session):
    p,ct,dispatch=session
    result=dispatch(budget=245,preflight=lambda op,_:proof(ct,op,seconds=5.1))
    assert result["stop"]=="budget" and result["total_s"]==5.1


def test_preserve_prior_after_failed_probe_and_successful_no_gain(session):
    p,ct,dispatch=session
    prior=_row(ct,"earlier",NEW,_metrics(p["case"],"safe"))
    assert dispatch(prior=[prior])["selected"]==prior["receipt"]
    def execute(name,op,limit):
        return _row(ct,"probe",op,_metrics(p["case"],"risk",-115))
    result=dispatch(preflight=lambda op,_:proof(ct,op),execute=execute)
    assert result["selected"]==p["receipt"] and not result["gain"]


def test_rewrite_requires_precise_evidence(session):
    p,ct,dispatch=session
    assert gate.alternative(OP,proof(ct,OP)) is None
    assert gate.alternative(OP,proof(ct,OP,status="timeout",last=None)) is None
    assert gate.alternative(NEW,proof(ct,NEW,status="timeout")) is None
    assert gate.alternative(OP,proof(ct,OP,status="error"))==NEW


@pytest.mark.parametrize("op",["raw tcl",dict(schema="r2g-eco-1",steps=[["exit"]]),{}])
def test_no_unrecognized_program_or_path(tmp_path,op):
    assert site.KIT==gate.KIT
    with pytest.raises(ValueError):
        site.prepare(tmp_path,tmp_path,tmp_path,{},op)


@pytest.mark.parametrize("retry",[False,True])
def test_preflight_summary_charges_only_the_selected_path(session,lab_db,monkeypatch,retry):
    from r2g_agent import harness_study31 as study, harness_growth31 as growth
    p,ct,_=session
    c=p["case"]
    monkeypatch.setattr(study,"cohort",lambda root:({c:p},lab_db[0]))
    probes={c+"-small":proof(ct,OP,status="timeout"),c+"-retrysmall":proof(ct,NEW),
            c+"-light":proof(ct,growth.LIGHT)}
    monkeypatch.setattr(study,"guards",lambda root:probes)
    rows={c+"/control":ct,c+"/small":_row(ct,"small",OP,None,240),
          c+"/retrysmall":_row(ct,"retrysmall",NEW,_metrics(c,"candidate")),
          c+"/light":_row(ct,"light",growth.LIGHT,_metrics(c,"candidate"))}
    r=study.guard_comparison(None,rows,retry=retry)
    assert r["all"]["calls"]==2 and r["models"]["calls"]==1
    assert r["all"]["direct_s"]==270 and r["models"]["direct_s"]==240
    assert r["models"]["probe_s"]==(7.3 if retry else 5.3)
    assert r["all"]["guarded_s"]==pytest.approx(32+(37.3 if retry else 5.3))
    assert r["all"]["saved_s"]==pytest.approx(270-r["all"]["guarded_s"])
    assert r["models"]["held"]==([] if retry else [c+"-small"])
    assert r["light"]["saved_s"]==-2 and r["leave_one_out"][c]["calls"]==0


@pytest.mark.parametrize("wns,accepted",[(-18,False),(-12,True)])
def test_score_advantage_cannot_override_previous_worst_path(session,wns,accepted):
    from r2g_agent import harness_study31 as study, harness_growth31 as growth
    p,ct,_=session
    ref=_row(ct,"light",growth.LIGHT,_metrics(p["case"],"light",-50))
    trial=_row(ct,"large",OP,_metrics(p["case"],"large",-45,setup_wns=wns))
    comparison=study._vs_light(p,ct,ref,trial)
    assert comparison["score"]>comparison["protected_score"]
    assert comparison["accepted"] is accepted
    assert ("setup_wns" in comparison["risks"]) is (not accepted)
    assert study._vs_light(p,ct,None,trial) is None
    assert not study._vs_light(p,ct,_row(ct,"light",growth.LIGHT,None,241),trial)["accepted"]


@pytest.mark.parametrize("host",["memlab-gpu2","memlab-gpu2.local","192.0.2.208"])
def test_controller_rejected_before_checkpoint_io(monkeypatch,host):
    monkeypatch.setattr(site.socket,"gethostname",lambda:host)
    monkeypatch.setattr(site,"prepare",never)
    with pytest.raises(ValueError,match="controller 208"):
        site.probe(None,None,None,None,None)


def test_guide_and_route_do_not_borrow_script_score(session):
    from r2g_agent import harness_study31 as study, harness_growth31 as growth
    p,ct,_=session
    paid={"light":_row(ct,"light",growth.LIGHT,_metrics(p["case"],"light",-50)),
          "large":_row(ct,"large",OP,_metrics(p["case"],"large",-45))}
    edit=dict(focus="tns",route="light",program=OP)
    r=study.review_advice(p,ct,edit,paid)
    assert r["detected"]==["setup_tns"] and r["outcome"]["attempt"]==paid["light"]["receipt"]
    r=study.review_advice(p,ct,dict(edit,focus="wns",route="specialist"),paid)
    assert r["detected"]==[] and r["status"]=="unmeasured" and r["outcome"] is None
    assert study.review_advice(p,ct,dict(edit,route="skip"),paid)["status"]=="would_miss_gain"
