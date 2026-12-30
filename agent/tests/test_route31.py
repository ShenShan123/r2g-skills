"""Payment boundaries and recovery for the adaptive, development-only R31 router."""
import pytest

from r2g_agent import (harness_forge as forge, harness_joint as joint,
                       harness_lab as lab, harness_proposal30 as proposal,
                       harness_route31 as route, rsi_evidence as ev)
from test_conditions30 import case, cases
from test_forge27 import lab_db
from test_joint30 import answer, never
from test_rescue29 import _metrics, _row, _seal


@pytest.fixture
def router(cases, lab_db):
    _, projects = cases
    p, ct, _ = case(projects[0])
    calls = []

    def buy(action, program, limit):
        assert limit == 60
        calls.append(action)
        metrics = _metrics(p["case"], action, -115 if len(calls) == 1 else -65)
        return _row(ct, action, program, metrics, seconds=20)

    def run(**kwargs):
        opts = dict(split=lab_db[0], execute=buy, limit=60, budget=140)
        return route.run(p, ct, **dict(opts, **kwargs))
    return p, ct, calls, run


def strong(payload):
    return answer(payload, "S01001E")


def test_easy_success_never_escalates_even_with_capacity(router, monkeypatch):
    p, ct, calls, run = router
    monkeypatch.setattr(route.roles, "specialists", never)
    def buy(action, program, limit):
        assert action == "light"
        assert program == forge.build([["setup",1,50]])
        return _row(ct, action, program, _metrics(p["case"], "first"))
    out = run(execute=buy, model="strong", provider=never)
    assert out["bill"] is None and out["specialists"] == []
    assert out["spent"] == out["total_s"] == 30 and not out["tokens"]
    assert out["selected"] != out["previous"] and out["stop"] == "improved"
    assert not out["promotion_authorized"]


def test_escalation_after_paid_attempt_only(router):
    p, ct, calls, run = router
    def provider(payload):
        assert calls == ["light"]
        assert payload == proposal.task(lab.baseline(p), ct["metrics"])
        return strong(payload)
    out = run(provider=provider, model="stub")
    assert calls == ["light", "model"]
    assert out["tokens"] == 47 and out["bill"]["decision"] == "dispatched"
    assert out["inference_s"] == .5 and out["spent"] == 40
    assert out["total_s"] == 40.5 and out["remaining"] == 99.5 and not out["overrun"]
    assert out["id"] == "model" and out["improvement"] == out["score"] > 0
    first, second = out["events"]
    assert out["selected"] == second["receipt"] and out["previous"] == p["receipt"]
    trace, = out["specialists"]
    assert trace["trigger"] == first["receipt"]
    assert trace["focus"] == trace["selected"]["role"] == "timing"
    assert trace["selected"]["program"] != first["program"]


@pytest.mark.parametrize("options,count", [
    (dict(budget=59),0), (dict(budget=79),1), (dict(budget=80),2),
    (dict(budget=139),2), (dict(token_cap=1035),2),
    (dict(max_jobs=1),1), (dict(max_jobs=0),0),
    (dict(skip=True),0), (dict(inference_limit=0),2)])
def test_reservations_precede_calls(router, options, count):
    _, _, calls, run = router
    out = run(model="stub", provider=never, **options)
    assert calls == ["light", "default"][:count]
    assert len(out["specialists"]) == (count == 2)
    assert out["total_s"] == out["spent"] == 20*count
    assert out["bill"] is None and not out["inference_s"]


def test_model_timeout_pays_without_another_attempt(router):
    p, _, calls, run = router
    out = run(provider=lambda task:dict(strong(task),seconds=120.25),model="stub")
    assert calls == ["light"] and out["selected"] == p["receipt"]
    assert out["bill"]["decision"] == "timeout"
    assert out["remaining"] == 0 and out["overrun"] == .25
    assert out["tokens"] == 47 and out["total_s"] == 140.25


def test_duplicate_script_is_billed_only_once_for_eda(router):
    _, _, calls, run = router
    out = run(provider=answer, model="stub")
    assert calls == ["light","default"]
    assert out["bill"]["decision"] == "excluded" and out["tokens"] == 47
    assert out["total_s"] == 40.5


def test_model_or_expert_cannot_bypass_memory_veto(cases,lab_db):
    memory, (a,b,*_) = cases
    forbidden = forge.build([["setup",1,1]])
    memory.observe(*case(a,kind=forbidden,score=-125))
    p,ct,_=case(b)
    calls=[]
    def execute(action,program,limit):
        calls.append(action)
        assert program != forbidden
        return _row(ct,action,program,_metrics(p["case"],action,-115))
    out=route.run(p,ct,split=lab_db[0],budget=540,provider=strong,model="stub",
                  memory=memory,execute=execute)
    assert calls == ["light","default"] and out["bill"]["decision"]=="excluded"
    assert out["selected"]==p["receipt"]


@pytest.mark.parametrize("change", [dict(tokens=0),dict(request=ev.digest(1)),
                                     dict(prompt=ev.digest(2)),dict(model="drift"),
                                     dict(program=forge.build([["setup",5,12]]))])
def test_provider_drift_rejected_before_model_eda(router,change):
    _,_,calls,run=router
    with pytest.raises(ValueError):
        run(provider=lambda task:dict(strong(task),**change),model="stub")
    assert calls==["light"]


@pytest.mark.parametrize("change", [dict(id="control"),dict(id="original"),dict(receipt="bad"),
                                     dict(project=ev.digest(1)),dict(seconds=-4),
                                     dict(binding={"bad":"state"}),
                                     dict(program=forge.build([["setup",2,30]]))])
def test_wrong_intervention_is_rejected(router,change):
    p,ct,_,run=router
    def execute(action,program,limit):
        row=_row(ct,action,program,_metrics(p["case"],action))
        return dict(row,**change) if "receipt" in change else _seal(row,**change)
    with pytest.raises(ValueError):
        run(execute=execute,provider=never,model="stub")


@pytest.mark.parametrize("seconds,failed,reason",[(30,True,"failed"),(61,False,"timeout")])
def test_unmeasured_or_late_does_not_act_as_diagnosis(router,seconds,failed,reason):
    p,ct,_,run=router
    def execute(action,program,limit):
        metrics=None if failed else _metrics(p["case"],action)
        return _row(ct,action,program,metrics,seconds=seconds)
    out=run(execute=execute,model="stub",provider=never)
    assert out["selected"]==p["receipt"] and out["stop"]==reason
    assert out["spent"]==seconds and out["specialists"]==[]


@pytest.mark.parametrize("role,changes",[
    ("physical",dict(hold_tns=-1,hold_wns=-1,hold_violating_endpoints=1)),
    ("physical",dict(drc_violations=1,drc_rules={"M5":1})),
    ("ppa",dict(leakage=1.10)), ("ppa",dict(power=1.10))])
def test_setup_retry_cannot_mask_other_safety_losses(router,role,changes):
    p,ct,_,run=router
    def execute(action,program,limit):
        return _row(ct,action,program,_metrics(p["case"],action,**changes))
    result=run(execute=execute,model="stub",provider=never)
    assert result["stop"]=="different_mechanism" and result["selected"]==p["receipt"]
    trace,=result["specialists"]
    assert trace["selected"]["role"]==role


def test_optional_expert_branch_requires_real_payment(router):
    _,_,calls,run=router
    result=run(expert_trials=True)
    assert calls==["light","expert_timing"]
    assert result["events"][1]["program"]==result["specialists"][0]["selected"]["program"]
    assert result["total_s"]==result["spent"]==40 and result["id"]=="expert_timing"


def test_disable_specialist_and_model_returns_staged_fixed_order(router):
    _,_,calls,run=router
    result=run(order="default",specialists=False)
    assert calls==["default","light"] and not result["specialists"]
    assert result["id"]=="light" and result["bill"] is None


def test_history_ranking_costs_only_unrelated_prior_sources(cases,lab_db):
    _, (a,b,*_)=cases
    hist=joint.History()
    hist.add(a,"light",gain=.3,seconds=500)
    hist.add(a,"default",gain=.3,seconds=50)
    p,ct,_=case(b)
    def execute(action, program,limit):
        assert action=="default"
        return _row(ct,action,program,_metrics(p["case"],action))
    result=route.run(p,ct,split=lab_db[0],history=hist,budget=240,execute=execute)
    assert result["estimates"]["default"]>result["estimates"]["light"]


def test_prior_retention_and_no_repeat_purchase(router):
    p,ct,calls,run=router
    prior=_seal(case(p,kind="light")[2],seconds=120)
    with pytest.raises(ValueError,match="prior deadline"):
        run(prior=[prior],execute=never)
    out=run(prior=[prior],prior_limit=180,execute=never,model="stub",provider=never)
    assert out["previous"]==out["selected"]==prior["receipt"]
    assert out["score"]==out["protected_score"]>0 and not out["improvement"]
    out=run(prior=[case(p,kind="light",score=-115)[2]],max_jobs=1)
    assert calls==["default"]


def test_changed_control_never_reaches_worker(router):
    _,ct,_,run=router
    ct["metrics"]["area"]=1.1
    with pytest.raises(ValueError):
        run(execute=never)


@pytest.mark.parametrize("kwargs",[
    dict(max_jobs=3),dict(limit=True),dict(prior_limit=-1),dict(token_cap=-1),
    dict(skip=1),dict(specialists="yes"),dict(inference_limit=-1),dict(provider=strong),
    dict(specialists=False,expert_trials=True),dict(budget=float("nan"))])
def test_invalid_settings_block_dispatch(router,kwargs):
    _,_,_,run=router
    with pytest.raises(ValueError):
        run(execute=never,**kwargs)
