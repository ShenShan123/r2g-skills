"""Synthetic end-to-end switch, acquisition and evidence checks. No site or LLM."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from r2g_agent import harness_ablation as ab, harness_forge as forge, harness_lab as lab
from r2g_agent import rsi_evidence as ev
from test_forge27 import HELP, lab_db, sample
from test_scheduler28 import observed, receipt


def prepare(s):
    return ab.curriculum(s.panel,s.projects,s.controls,s.teaching,split=s.split,help_text=HELP)


@pytest.fixture
def study(lab_db):
    split,_,items=lab_db
    projects={p["case"]:p for p,_ in items[:4]}
    dev,targets=list(projects)[:2],list(projects)[2:]
    teaching,requests,controls,rows,probes=[],[],{},{},{}
    operations=[["setup",10,5],["setup",1,5],["buffer",10],["power",10]]
    for c,p in projects.items():
        def metrics(i,tns):
            return dict(sample(),setup_tns=tns,setup_wns=tns/3,area=1,power=1,leakage=1,
                        gds=ev.digest([c,i,"g"]),report=ev.digest([c,i,"r"]))
        ctrl=receipt(dict(id="control",case=c,program=None),seconds=40,metrics=metrics("ctrl",-50),
                     project=p["receipt"],family_hash=p["family_hash"],
                     binding=dict(checkpoint={"4_cts.odb":"4"*64,"4_cts.sdc":"5"*64}))
        if c in targets:
            controls[c]=ctrl
        for i,op in enumerate(operations):
            req=lab.request(p,"/work",str(i),forge.build([op]),100,split=split)
            row=receipt(req,seconds=30,metrics=metrics(i,-40 if i==0 else -60),
                        control=ctrl["receipt"],project=p["receipt"],binding=ctrl["binding"])
            if c in dev:
                teaching.append(lab.observation(p,ctrl,row,phase="discovery",development=[lab.source(p)]))
                break
            key=c+"/"+req["id"]
            requests.append(req)
            rows[key]=row
            probes[key]=observed(req)
    panel=dict(targets=targets,discovery=dev,seed=dev[:1],score_weight=.55,probe_limit=45,
               limit=100,budgets=[130,400],context_chars=780,requests=requests,
               controls={c:r["receipt"] for c,r in controls.items()})
    s=SimpleNamespace(panel=panel,projects=projects,controls=controls,teaching=teaching,split=split,
                      evidence=dict(panel=ev.digest(panel),outcomes=rows,probes=probes))
    s.prepared=prepare(s)
    # Each position receives the same preference for program 1 across rotations.
    s.bank={q["key"]:dict(logits=[int(i==1) for i in q["order"]],tokens=30)
            for group in s.prepared[1].values() for entry in group.values() for q in entry["prompts"]}
    s.args=(panel,projects,controls,s.prepared,s.bank)
    return s


def test_all_arms_and_paired_effects(study):
    assert [a.code for a in ab.ARMS]==[f"{n:03b}" for n in range(8)]
    with pytest.raises(ValueError):
        ab.Switches(1,True,True)
    r=ab.evaluate(*study.args,study.evidence,preflight=False)
    assert not r["promotion_authorized"] and r["paid"]["historical_branches"]==60
    for code,plans in r["plans"].items():
        assert plans==r["plans"][code[:2]+"0"]
        for item in plans.values():
            assert item["raw"][0]=="1" and item["order"][0]==("0" if code[0]=="1" else "1")
            assert sorted(item["order"])==list("0123")
    groups=r["summary"]["130"]
    assert all(v["spent"]==60 and v["tokens"]==240 for v in groups.values())
    assert groups["111"]["safe_cases"]==2 and groups["110"]["cases"]==1
    assert groups["011"]["gain"]==0
    assert r["contrasts"]["130"]["schedule"]["leave_one_out"]["safe_cases"]==1
    assert r["contrasts"]["130"]["context"]["leave_one_out"]["gain"]==0
    assert len({v["gain"] for v in r["summary"]["400"].values()})==1
    # Same evidence and bill per purchase. Stopping cannot claim an unrun branch.
    early=ab.evaluate(*study.args,study.evidence,preflight=False,stop_on_gain=True)
    fast=early["summary"]["400"]["111"]
    assert fast["branches"]==2 and len(fast["stopped"])==6 and fast["offline_missed_gain"]==0
    assert early["summary"]["400"]["110"]==r["summary"]["400"]["110"]


def test_online_acquisition_uses_paid_prefix_only(study):
    bought=[]
    def execute(req,p,ctrl):
        assert study.controls[p["case"]]==ctrl
        key=req["case"]+"/"+req["id"]
        bought.append((key,req["limit"]))
        return study.evidence["outcomes"][key]
    args=(*study.args,ab.ARMS[-1])
    empty=ab.run_online(*args,budget=99,execute=execute)
    assert not bought and empty["trace"]["spent"]==0
    result=ab.run_online(*args,budget=99,execute=execute,fit_tail=True,stop_on_gain=True)
    assert [cap for _,cap in bought]==[99,69]
    assert list(result["receipts"])==[k for k,_ in bought]
    assert result["trace"]["spent"]==60 and not result["promotion_authorized"]
    # Match the simulated scheduler on the same windows and measurements.
    panel=dict(study.panel,budgets=[99,28])
    replay=ab.evaluate(panel,*study.args[1:],dict(study.evidence,panel=ev.digest(panel)),
                       preflight=False,tail="scheduled",stop_on_gain=True)
    assert replay["trace"]["99"]["111"]==result["trace"]
    assert replay["trace"]["28"]["111"]["spent"]==28
    bought.clear()
    late=ab.run_online(*args,budget=28,execute=execute,fit_tail=True)
    assert late["trace"]["spent"]==30 and late["trace"]["gain"]==0
    assert late["trace"]["overrun"]==2 and late["trace"]["remaining"]==0
    assert late["trace"]["events"][0]["timeout"]
    with pytest.raises(ValueError):
        ab.run_online(*args,budget=100,execute=lambda *a:dict(execute(*a),control="stale"))


@pytest.mark.parametrize("drift",["seed","overlap","prefix","program","receipt","probe","panel"])
def test_drift_rejected(study,drift):
    s=study
    c=s.panel["targets"][0]
    key=c+"/0"
    with pytest.raises(ValueError):
        if drift in ("seed","overlap","prefix"):
            if drift=="seed":
                s.teaching.reverse()
            elif drift=="overlap":
                s.panel["targets"].append(s.panel["seed"][0])
            else:
                s.controls[c]["metrics"]["setup_tns"]=-49
            prepare(s)
        elif drift=="program":
            policies,questions,_,actions=s.prepared
            ab.rank(questions["11"][c],s.bank,actions[c][::-1],s.projects[c],policies[True])
        else:
            if drift=="receipt":
                s.evidence["outcomes"][key]["seconds"]=1
            elif drift=="probe":
                s.evidence["probes"][key]["signoff"]=True
            else:
                s.panel["score_weight"]=.99
            ab.evaluate(*s.args,s.evidence)


def test_verified_model_batch_and_prompt_drift(study):
    matrix=study.prepared[2]
    hashes={"weights":"a"*64}
    response=dict(model="local",request=ev.digest(matrix),hashes=hashes,answers=study.bank,
                  precision="fp32",device="cpu",torch="x",transformers="y",setup_s=1,inference_s=2,
                  calls=len(study.bank),tokens=30*len(study.bank))
    assert ab.validated_bank([matrix],[response],"local",hashes)==study.bank
    for bad in (dict(response,model="other"),dict(response,hashes={}),dict(response,tokens=0)):
        with pytest.raises(ValueError):
            ab.validated_bank([matrix],[bad],"local",hashes)
    with pytest.raises(ValueError):
        ab.validated_bank([matrix]*2,[response]*2,"local",hashes)
    edited=deepcopy(matrix)
    edited["prompts"][next(iter(study.bank))]+="extra"
    with pytest.raises(ValueError):
        ab.validated_bank([edited],[dict(response,request=ev.digest(edited))],"local",hashes)

def test_live_cleanup_counts_against_remaining_budget(study):
    def fail(req,p,ctrl):
        assert req["limit"]==100
        return receipt(req,seconds=107,ok=False,metrics=None,control=ctrl["receipt"],
                       project=p["receipt"])
    result=ab.run_online(*study.args,ab.ARMS[-1],budget=200,execute=fail)
    trace=result["trace"]
    assert trace["spent"]==107 and trace["remaining"]==93 and trace["gain"]==0
    assert len(trace["events"])==len(result["receipts"])==1
    assert trace["events"][0]["timeout"] and not trace["events"][0]["ok"]


@pytest.mark.parametrize("drift",["relabel","incomplete"])
def test_malformed_rotation_even_with_valid_text_digest(study,drift):
    c=study.panel["targets"][0]
    policies,questions,_,actions=study.prepared
    item=deepcopy(questions["11"][c])
    if drift=="relabel":
        item["prompts"][0]["order"]=[1,0,2,3]
    else:
        item["prompts"].pop()
    with pytest.raises(ValueError):
        ab.rank(item,study.bank,actions[c],study.projects[c],policies[True])


def test_single_uses_no_model_or_history_and_cannot_substitute_action(study):
    cases=study.panel["targets"]
    requests=[]
    for case in cases:
        p=study.projects[case]
        op=forge.synthesize(study.controls[case]["metrics"])
        requests.append(lab.request(p,"/work","eco1",op,100,split=study.split))
    panel=dict(study.panel,requests=requests)
    paid=[]
    def buy(q,p,ct):
        paid.append(q)
        return receipt(q,seconds=30,ok=False,control=ct["receipt"],project=p["receipt"])
    def run():
        return ab.run_online(panel,study.projects,study.controls,None,None,None,
                             budget=400,execute=buy)
    result=run()
    assert paid==requests and not result["trace"]["gain"] and result["arm"]=="single"
    assert all(v["tokens"]==v["calls"]==0 for v in result["plan"].values())
    requests[0]["program"]=forge.build([["power",10]])
    with pytest.raises(ValueError,match="default changed"):
        run()
    assert len(paid)==len(cases)


def test_balanced_selects_safe_win_even_if_later_branch_failed(study):
    rec=study.teaching[0]
    failed=dict(rec,candidate=dict(rec["candidate"],setup_tns=-150,setup_wns=-60),
                receipt=ev.digest("later"))
    frozen=ab.transfer.Policy([rec,failed],enabled=False,split=study.split)
    meta=ab.target(study.projects[study.panel["targets"][0]])
    assert frozen.cards(meta)[0]["reason"]=="setup"
    assert frozen.cards(meta,preserve_wins=True)[0]["reason"]=="improved"
    assert frozen.seen==2
