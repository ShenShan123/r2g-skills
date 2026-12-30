"""Controller-only tests for learning from paired R38 worker receipts."""
from copy import deepcopy
import json
import pytest
from test_harness_review38 import arm, assess, card, experiment, pair, signed
from test_harness_model38 import batch, model, provider, receipts, row
from r2g_agent import (harness_cycle38 as c, harness_counterexample38 as memory,
                       harness_delivery38 as delivery, harness_review38 as review,
                       harness_rsi38 as rsi, harness_timing36 as timing, rsi_evidence as ev)


def train(n=3):
    return [arm(ev.digest(i), None) for i in range(n)]


def propose():
    return rsi.propose(train(),remaining=8,budget_s=200)[0]


def version(card, **changes):
    revised = dict(card,**changes)
    revised.pop("version")
    return dict(revised, version=ev.digest(revised))


def test_value_removal_uses_real_choices_not_text_length():
    seed,diag = rsi.propose(train(),remaining=10,budget_s=200)
    assert seed["retire"] == ["adaptive","pin_first"]
    assert seed["schedule"]=="explore" and diag["marginal"]["pin_first"]["seconds"]==1.5
    assert "fixed-period" in rsi.describe(seed).lower()
    assert not rsi.propose(train(),remaining=0,budget_s=200)[0]
    assert not rsi.propose(train(),remaining=2,budget_s=30)[0]
    assert not rsi.propose(train(2),remaining=4,budget_s=90)[0]["retire"]


@pytest.mark.parametrize("k,bad",[("parent","x"),("scope","0"*64),("retire",["light"]),
                                 ("scripts",["exec"]),("schedule","unlimited"),
                                 ("training",["a"*64]*2),("Tcl","exit")])
def test_new_policies_cannot_touch_host_controls(k,bad):
    draft=version(propose(),**{k:bad})
    with pytest.raises(ValueError):
        rsi.verify(draft,draft["version"])


def test_mutation_or_stale_pin_cannot_serve(tmp_path):
    x=propose()
    file=tmp_path/"card.json"
    file.write_text(json.dumps(x))
    assert rsi.load(file, x["version"])==x
    with pytest.raises(ValueError):
        rsi.load(file,rsi.BASE)
    file.write_text(json.dumps(dict(x,retire=[])))
    with pytest.raises(ValueError):
        rsi.load(file,x["version"])


def test_next_version_early_stop_and_charge_measurements(card):
    d=propose()
    base=train()
    after=[arm(x["family"], d) for x in base]
    child,diag=c.next_version(base,after,d,remaining=5,budget_s=120)
    assert child["schedule"]=="on_miss" and child["parent"]==d["version"]
    assert all(not p["paired"] for p in diag["feedback"])
    r=after[0]["record"]
    trials=r["cts_trials"]["trials"]
    assert rsi.stop_exploring(r["physical"],trials,{},child,None)
    assert not rsi.stop_exploring(r["physical"],trials,{},d,None)
    trials["light"]["after"]=trials["light"]["before"]
    assert not rsi.stop_exploring(r["physical"],trials,{},child,None)
    with pytest.raises(ValueError):
        c.next_version(base,after*2,d,remaining=5,budget_s=120)


def test_development_does_not_learn_from_holdout(card):
    seed=train()
    fake={str(i):dict(family=str(i),split="holdout",hashes=["x"]) for i in range(3)}
    with pytest.raises((ValueError,KeyError)):
        c.freeze_next(fake,seed,[],card,remaining=5,budget_s=150,demand=8)


def test_prepare_binding_and_digest(monkeypatch,tmp_path):
    from r2g_agent import harness_closure37 as old, harness_variants38 as new
    monkeypatch.setattr(timing,"incumbent",lambda p:None)
    monkeypatch.setattr(old,"targeted",lambda *x:{})
    monkeypatch.setattr(new,"targeted",lambda *x:{"path_v38_arc":"test","foo":"x"})
    card=propose()
    parent=signed("sample")
    options,targets,audit=rsi.prepare(tmp_path,parent,card)
    assert set(options)=={"light","path_v38_arc"} and set(targets)=={"path_v38_arc"}
    t=dict(trials={"light":dict(program=timing.digest(options["light"]))},evolution=audit)
    assert rsi.recheck(tmp_path,parent,t,card)==targets
    t["trials"]["light"]["program"]="wrong"
    with pytest.raises(ValueError):
        rsi.recheck(tmp_path,parent,t,card)


def test_rollback_keeps_audit_not_the_unsafe_choice(card):
    plan,pairs=experiment(card,tns=-5)
    result=assess(card,plan,pairs)
    options=c.worker_options(card,result,expected=ev.digest(result))
    assert options["physical"]==card and options["guidance"] is None
    result=assess(card,plan,pairs,observed=[pair(ev.digest("new"),card,tns=-15)],previously_active=True)
    assert c.worker_options(card,result,expected=ev.digest(result))["physical"] is None
    with pytest.raises(ValueError):
        c.worker_options(card,result,expected="0"*64)


def test_rejection_is_spent_and_restores_only_lost_probe():
    seed=propose()
    plan,pairs=experiment(seed,tns=-12)
    used={k:v for k,v in pairs.items() if k in plan["selection"]}
    for control,_ in used.values():
        r=control["record"]
        t=r["cts_trials"]
        t["trials"]["pin_first"]["after"]=dict(t["trials"]["light"]["after"],setup_tns=-7)
        t["plan"]=timing.choose(r["physical"]["metrics"], t["trials"])
        r["refinement"]="pin_first"
    pins={k:ev.digest(v) for k,v in used.items()}
    child,report=c.repair_rejected(seed,plan,used,expected=plan["digest"],receipts=pins)
    assert report["status"]=="reject" and child["retire"]==["adaptive"] and not child["scripts"]
    assert child["parent"]==seed["version"] and set(plan["selection"])<=set(child["training"])
    with pytest.raises(ValueError,match="holdout"):
        c.repair_rejected(seed,plan,pairs,expected=plan["digest"],receipts=pins)


def test_counterexample_requires_repeated_measured_endpoint_loss(monkeypatch):
    family=ev.digest("f")
    first=arm(family,None)
    other=deepcopy(first)
    # Focus this unit test on recurrence after separately tested receipt verification.
    monkeypatch.setattr(review,"_audit",lambda *a:None)
    for i,t in enumerate((first,other)):
        r=t["record"]
        trial=r["cts_trials"]["trials"]["light"]
        r["cts_trials"]["trials"]["path_gate_0"]=dict(trial,source=str(i))
        r.update(refinement="path_gate_0",seconds=12,timing_outcome="screened",
                 timing_screen=dict(observed=dict(r["physical"]["metrics"],setup_violating_endpoints=4),
                                    run="RUN_"+str(i),sta=ev.digest(i),risks=["setup_violating_endpoints"]))
    assert not memory.mine([first,first])["items"]
    assert len(memory.mine([first,other])["items"])==1
    other["record"]["physical"]["sdc"]=ev.digest("different")
    assert not memory.mine([first,other])["items"]


def test_model_tournament_never_reuses_a_changed_profile(batch):
    training=[row(i) for i in range(6)]
    policy=delivery.tournament(training, receipts(training,1),batch["splits"],batch["receipts"],
                               batch["records"],profile=model(),pinned=True,historical=False)
    assert policy["active"]=="revised" and "current" in policy["retired"]
    rows=[row(i) for i in range(17,21)]
    args=dict(rows=rows,options=[dict(budget=3000)]*4,policy=policy,expected=ev.digest(policy),
              profile=model(),inference_budget_s=10,invoke=provider())
    r=delivery.route(**args)
    assert r["reason"]=="revised" and r["record"]
    r=delivery.route(**dict(args,profile=model("v2"),invoke=lambda *_:pytest.fail("stale")))
    assert not r["record"] and r["reason"]=="reassess_model"


def test_refresh_on_upgrade_isolated_and_no_paid_repeats(batch):
    train = [row(i) for i in range(6)]
    args = dict(train=train,training=receipts(train,1),splits=batch["splits"],tests=batch["receipts"],
                pinned=True,historical=False,profile=model(),call_budget=6)
    def transport(rev):
        choices = iter(("SSSS","KKKK","SKKK")*2)
        return lambda text:provider(next(choices), profile=model(rev))(text)
    def fail(_):
        pytest.fail("no budget or already measured")
    cold = delivery.refresh(**dict(args,call_budget=5),invoke=fail)
    assert cold["calls"]==0 and cold["policy"] is None
    a = delivery.refresh(**args,invoke=transport("v1"),previous=cold,expected=ev.digest(cold))
    assert a["calls"]==6 and a["active"]=="revised"
    pinned = dict(args,previous=a,expected=ev.digest(a))
    b = delivery.refresh(**pinned,invoke=fail)
    assert b["calls"]==0 and b["policy"]==a["policy"]
    with pytest.raises(ValueError):
        delivery.refresh(**dict(pinned,expected="x"),invoke=fail)
    changed = dict(pinned,profile=model("v2"))
    assert delivery.refresh(**changed)["policy"] is None
    v2 = delivery.refresh(**changed,invoke=transport("v2"))
    assert v2["calls"]==6 and v2["task"]!=a["task"]
    assert v2["policy"]["profile"] == model("v2")
    bad = delivery.refresh(**changed,invoke=provider())
    assert bad["calls"]==1 and bad["active"]=="always_try"
    assert bad["policy"]["assessment"]["costs"]["calls"]==1
    assert not delivery.refresh(**dict(changed,previous=bad,expected=ev.digest(bad)),invoke=fail)["calls"]


def test_pre_arm_retry_pinned_and_charged(tmp_path):
    k="case"
    original=tmp_path/(k+"_V")
    alt=tmp_path/(k+"_R")
    original.mkdir()
    alt.mkdir()
    req = dict(origin="o",top="t",platform="asap7",rtl={},period_ps=123,minutes=6,
               cores=4,stage_cap=120,filters={})
    for f in (original,alt):
        (f/"request.json").write_text(json.dumps(req))
    d=dict(status="failed",stage="signoff",detail=dict(signoff=dict(dual_clean=True)))
    seed=propose()
    old=dict(job=dict(designs=[d],spec=dict(worker_policy="rsi-timing-38-"+seed["version"])),wall=12.2)
    (original/"result.json").write_text(json.dumps(old))
    source=dict(retry_of=ev.digest(old),family="f")
    assert c._attempt(tmp_path,k,source,seed)==alt
    assert c._retry_cost(tmp_path,{k:source},dict(selection=[ev.digest("f")],holdout=[]))==12.2
    (alt/"request.json").write_text(json.dumps(dict(req,period_ps=456)))
    with pytest.raises(ValueError,match="different retry"):
        c._attempt(tmp_path,k,source,seed)
    (original/"arm_E.json").write_text("{}")
    with pytest.raises(ValueError,match="cannot replace"):
        c._attempt(tmp_path,k,source,seed)


def test_marginal_effects_distinguish_lost_gains_from_savings(batch):
    training=[row(i) for i in range(6)]
    policy=delivery.tournament(training, receipts(training,1),batch["splits"],batch["receipts"],
                               batch["records"],profile=model())
    data=delivery.effects(policy,ev.digest(policy))
    assert data["signoff_credit"] is False
    rows={(x["before"],x["after"]): x for x in data["totals"] if x["split"]=="selection"}
    assert rows["bare","current"]["missed"]==1 and rows["bare","current"]["speed_saved_s"]>0
    assert rows["current","revised"]["gained"]==1 and rows["current","revised"]["changed"]==1
    with pytest.raises(ValueError):
        delivery.effects(policy,"bad")


def test_observed_loss_persists_in_history_and_cannot_be_relabelled(card,tmp_path,monkeypatch):
    plan,pairs=experiment(card,tns=-5)
    monkeypatch.setattr(c,"evidence",lambda *args:(pairs,{}))
    kw=dict(workspace=tmp_path,root=None,sources={},plan=plan,card=card,expected=plan["digest"],
            receipts={k:ev.digest(v) for k,v in pairs.items()})
    first=c.advance(**kw,head="")
    assert first["entry"]["decision"]["status"]=="development_only"
    loss=pair(ev.digest("monitor"),card,tns=-15)
    withdrawn=c.advance(**kw,head=first["head"],observed=[loss])
    assert withdrawn["entry"]["decision"]["status"]=="rollback"
    with pytest.raises(ValueError,match="lost negative history"):
        c.advance(**kw,head=withdrawn["head"])
    with pytest.raises(ValueError,match="stale development"):
        c.advance(**kw,head=first["head"])
    with pytest.raises(ValueError,match="frozen enrollment"):
        c.advance(**dict(kw,sources={"renamed":{}}),head=withdrawn["head"],observed=[loss])
    child=version(card,training=sorted(card["training"]+list(pairs)),parent=card["version"],
                  rejections=withdrawn["entry"]["decision"]["blocked"])
    with pytest.raises(ValueError,match="reopening validation"):
        c.advance(**dict(kw,card=child),head=withdrawn["head"])
    assert c.current(tmp_path,withdrawn["head"])==withdrawn["entry"]


def test_failed_initialization_debits_confirmatory_costs(card):
    plan,pairs=experiment(card,seconds=8,future=30)
    assert assess(card,plan,pairs)["status"]=="development_only"
    result=assess(card,plan,pairs,retry_s=50)
    assert result["status"]=="defer" and result["minimum_payback_jobs"]==55
    with pytest.raises(ValueError):
        assess(card,plan,pairs,retry_s=-8)


def test_negative_memory_survives_when_holdout_also_completed(tmp_path,monkeypatch):
    seed=propose()
    plan,pairs=experiment(seed,tns=-12)
    for k,(control,_) in pairs.items():
        r=control["record"]
        t=r["cts_trials"]
        key="adaptive" if k in plan["selection"] else "pin_first"
        t["trials"][key]["after"]=dict(t["trials"]["light"]["after"],setup_tns=-7)
        t["plan"]=timing.choose(r["physical"]["metrics"],t["trials"])
        r["refinement"]=key
    pins={k:ev.digest(v) for k,v in pairs.items()}
    monkeypatch.setattr(c,"evidence",lambda *args:(pairs,{}))
    kw=dict(workspace=tmp_path,root=None,sources={},plan=plan,card=seed,expected=plan["digest"],receipts=pins)
    old=c.advance(**kw,head="")
    entry=old["entry"]
    assert entry["decision"]["status"]=="reject" and entry["proposal"] is None
    assert set(entry["protected_probes"])=={"adaptive"}
    assert entry["protected_probes"]["adaptive"] in {pins[x] for x in plan["selection"]}
    child=version(seed,parent=seed["version"],training=sorted(seed["training"]+list(pairs)),
                  retire=["adaptive"],rejections=entry["decision"]["blocked"])
    with pytest.raises(ValueError,match="disproved"):
        c.advance(**dict(kw,card=child),head=old["head"])
    assert c.current(tmp_path,old["head"])==entry
