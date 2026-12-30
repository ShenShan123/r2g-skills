"""Synthetic validation tests for R31. No EDA or model calls."""
from copy import deepcopy
import json

import pytest
from r2g_agent import harness_growth31 as g, rsi_evidence as ev
from test_ledger31 import complete, panel
from test_editor31 import WEIGHTS, MODEL, reply, seal
from test_forge27 import lab_db
from test_harness_evolution import project
from test_conditions30 import case
from test_rescue29 import _metrics, _row, _seal


def sample(i, *, success=False, matching=False):
    p=project(i)
    p["baseline"].update(ppa=dict(area=1,power=1,leakage=1),gds=ev.digest([i,0]),report=ev.digest([i,1]))
    p["slots"][0]["config_hash"]=ev.digest(i)
    return case(p,kind="light",score=-70 if success else -150,extra={"setup_tns":-170 if matching else -110})


def batch(tasks,code="WLS10001E"):
    a={k:reply(v,code=code) for k,v in tasks.items()}
    return seal(dict(request=ev.digest(tasks),hashes=WEIGHTS,model=MODEL,setup_s=1.,
                     torch="2",transformers="4",device="cpu",precision="fp32",
                     calls=len(a),tokens=sum(x["tokens"] for x in a.values()),answers=a))


def program(ctrl,tns=-50):
    return _row(ctrl,"test",g.forge.build([["setup",10,1]]),
                _metrics(ctrl["case"],"second",tns) if tns is not None else None)


def never(*a):
    pytest.fail("unauthorized work")


@pytest.fixture
def policy(panel):
    ledger=complete(panel)
    return g.Revision(ledger,[(MODEL,batch(ledger.tasks()),WEIGHTS)])


def test_protected_script_use_and_rollback(policy):
    assert not json.loads(policy.render()["Recipes.json"])
    for i in [20,21]:
        p,ct,light=sample(i,success=True)
        assert policy.plan(p,ct)["action"]=="light"
        policy.validate(p,ct,light,[program(ct)])
    files=policy.render()
    assert len(json.loads(files["Recipes.json"]))==1
    assert len([k for k in files if k.endswith(".tcl")])==1
    p,ct,light=sample(22,success=True)
    row=program(ct,-145)
    assert policy.plan(p,ct)["action"]=="learned"
    assert policy.plan(p,ct,monitor=True)["action"]=="light"
    assert policy.run(p,ct,execute=lambda *_:row)["selected"]==p["receipt"]
    evnt=policy.validate(p,ct,light,[row])
    assert len(evnt["rollback"])==1
    assert not json.loads(policy.render()["Recipes.json"])
    assert not any(k.endswith(".tcl") for k in policy.render())
    p,ct,_=sample(23)
    assert policy.plan(p,ct)["action"]=="light"
    assert files!=policy.render()


def test_skip_only_after_independent_confirmation_and_monitor_can_reverse(policy):
    for i in [20,21]:
        p,ct,ref=sample(i,matching=True)
        assert policy.plan(p,ct)["action"]=="light"
        policy.validate(p,ct,ref,[])
        with pytest.raises(ValueError):
            policy.validate(p,ct,ref,[])
    p,ct,ref=sample(22,matching=True,success=True)
    assert policy.plan(p,ct)["action"]=="skip"
    assert policy.run(p,ct,execute=never)["spent"]==0
    check=policy.run(p,ct,monitor=True,execute=lambda *_:ref)
    assert check["selected"]==ref["receipt"]
    assert policy.validate(p,ct,ref,[])["rollback"]==["skip"]
    assert policy.plan(*sample(23,matching=True)[:2])["action"]=="light"


@pytest.mark.parametrize("bad",["no_reference","wrong_project","repeated","unexpected","binding","proof"])
def test_validation_atomic(policy,bad):
    p,ct,light=sample(20)
    row=program(ct)
    trials=[row]
    if bad=="no_reference":light=row
    if bad=="wrong_project":trials=[program(sample(21)[1])]
    if bad=="repeated":trials.append(row)
    if bad=="unexpected":trials=[_seal(row,program=g.forge.build([["setup",11,60]]))]
    if bad=="binding":trials=[_seal(row,binding={})]
    if bad=="proof":trials=[dict(row,seconds=1)]
    before=policy.render()
    with pytest.raises(ValueError):
        policy.validate(p,ct,light,trials)
    assert before==policy.render()


def test_failed_reference_never_counts_as_an_independent_win(policy):
    for i in [20,21]:
        p,ct,light=sample(i,matching=True)
        late=_seal(light,seconds=241)
        policy.validate(p,ct,late,[program(ct)])
    assert not json.loads(policy.render()["schedule.json"])


def test_new_evidence_is_recorded_after_purchase_only(panel):
    ledger=complete(panel)
    policy=g.Revision(ledger,[])
    fresh=g.Ledger(ledger.split)
    p,ct,light=sample(21,success=True)
    result=policy.run(p,ct,execute=never,budget=239,collect=fresh)
    assert not fresh.rows and not result["spent"]
    result=policy.run(p,ct,execute=lambda *_:light,collect=fresh)
    assert result["selected"]==light["receipt"] and len(fresh.rows)==1
    assert policy.run(p,ct,execute=never,prior=[light])["selected"]==light["receipt"]
    assert policy.revision==result["revision"]


def options(ledger,**kw):
    args=dict(model=MODEL,weights=WEIGHTS,remaining=100,budget=5000,token_cap=2200,
              setup_s=4,inference_s=50,provider=never)
    return g.request_updates(ledger,**dict(args,**kw))


@pytest.mark.parametrize("limits",[dict(remaining=0),dict(remaining=4),dict(token_cap=1037),
                                   dict(budget=533)])
def test_unprofitable_updates_do_not_call_provider(panel,limits):
    assert not options(complete(panel),**limits)["tickets"]


def test_filtered_billing_and_reuse(panel):
    ledger=complete(panel)
    r=options(ledger,provider=batch,token_cap=1038)
    assert len(r["tickets"])==1 and len(r["proposals"])==1 and r["tokens"]<1038
    assert r["reserved_s"]==534 and r["spent_s"]>0
    policy=g.Revision(ledger,[(MODEL,r["measured"],WEIGHTS)])
    assert len(json.loads(policy.render()["audit.json"])["rules"])==2
    again=options(ledger,provider=batch,previous=r["tickets"])
    assert not set(r["tickets"]).intersection(again["tickets"])
    timed=options(ledger,provider=batch,inference_s=0)
    assert timed["spent_s"] and timed["tokens"] and not timed["proposals"] and timed["overrun"]


@pytest.mark.parametrize("limits",[dict(remaining=True),dict(budget=-1),dict(model="name"),
                                   dict(token_cap=-1),dict(inference_s=float("inf"))])
def test_bad_update_config_never_reaches_model(panel,limits):
    with pytest.raises(ValueError):
        options(complete(panel),**limits)


def test_training_not_reused_for_challenge(panel):
    ledger=complete(panel)
    with pytest.raises(ValueError):
        g.Revision(ledger,[]).plan(*panel[1][0][:2])


def test_previous_attempt_disables_only_matching_proposal(policy):
    for i in [20,21]:
        p,ct,ref=sample(i,success=True)
        policy.validate(p,ct,ref,[program(ct)])
    p,ct,light=sample(22,success=True)
    prior=[program(ct,-145)]
    assert policy.plan(p,ct,prior=prior)["action"]=="light"
    assert policy.run(p,ct,prior=prior,execute=lambda *_:light)["selected"]==light["receipt"]


def test_gate_cannot_substitute_lower_limit(panel):
    ledger=complete(panel)
    with pytest.raises(ValueError):
        g.gate(next(iter(ledger.tasks().values())),remaining=50,budget=300,setup_s=5,
               inference_s=5,trial_limit=1)
