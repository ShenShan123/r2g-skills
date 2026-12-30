"""Cost and evidence invariants. All measurements here are synthetic."""
from copy import deepcopy
from pathlib import Path
import runpy
import socket

import pytest

from r2g_agent import harness_prompt32 as prompt, harness_timing32 as policy, harness_study32 as lab


def row(c="X",*,nets=1,drc=0,place=-20,cts=-19):
    metrics=dict(lvs="CORRECT",setup_tns=-20,setup_wns=-10,setup_violating_endpoints=3,
                 period=100,hold_wns=1,drc_violations=drc,drc_rules={"M5.S.5":drc} if drc else {})
    stages={s:{"tns":n} for s,n in zip(("place","cts","grt","finish"),(place,cts,-19,-20))}
    return dict(item=dict(id=c,synth_cells=200,baseline_metrics=metrics),
                nets=nets,stages=stages,config="original",clock="real")


def pair(c="X",**updates):
    a=dict(case=c,arm="area",abc="1",ok=True,seconds=7.,tns=-20.,wns=-10.,hold=0.,
           area=100,core=110,die=150,config="config",canonical="canonical",
           sdc="s",synth_sdc="s",src="original")
    s=dict(a,arm="speed",abc="0",tns=-15.)
    s.update(updates)
    return a,s


def measured(i,n=-20):
    return dict(lvs="clean",gds=str(i)*64,report="abcdef"[i]*64,time_unit="ps",
                drc_rules={},drc_violations=0,area=1,power=1,leakage=.2,setup_tns=n,
                setup_wns=n/2,setup_violating_endpoints=2,hold_wns=1,hold_tns=0,hold_violating_endpoints=0)


@pytest.mark.parametrize("key",["case","config","canonical","src","sdc","synth_sdc","abc","arm","die","core"])
def test_drift(key):
    with pytest.raises(ValueError):
        policy.early_pair(*pair(**{key:"changed"}))


@pytest.mark.parametrize("patch,risk",[
    ({"area":105.01},"area"),({"hold":-.1},"hold"),({"tns":-20},"no_tns_gain"),
    ({"wns":-12},"wns"),({"seconds":91},"failed_or_late"),({"ok":False},"failed_or_late")])
def test_one_loss_blocks(patch,risk):
    result=policy.early_pair(*pair(**patch))
    assert not result["eligible"] and result["risks"]==[risk] and result["seconds"]>=14


def test_early_pass_never_replaces_signoff():
    result=policy.early_pair(*pair(tns=0,wns=1,area=105))
    assert result["eligible"] and not result["signed"] and not result["promotion_authorized"]
    assert not policy.retain(measured(0),measured(0),measured=None,seconds=4)["accepted"]


def test_choice_and_budget():
    r=row(drc=1)
    assert policy.propose(r,budget=240,light_ready=True)["action"]=="light"
    assert policy.propose(r,budget=419,attempted=["light"])["reason"]=="budget"
    q=policy.propose(r,budget=420,attempted=["light"])
    assert q["action"]=="speed" and q["retain_upper_metal"] and q["reserve_s"]==420
    assert not q["max_model_calls"] and not q["automatic_fanout"]
    q["recipe"]["flags"].clear()
    assert policy.propose(r,budget=420)["recipe"]["flags"]==["ABC_AREA=0"]
    assert not policy.propose(r,budget=1000,protected=True)["action"]
    assert not policy.propose(r,budget=1000,attempted=["cts"],light_ready=True)["action"]
    r["item"]["baseline_metrics"]["drc_rules"]={"GATE.S.3":1}
    assert not policy.propose(r,budget=2000)["action"]


def test_clock_and_placement():
    assert policy.propose(row(place=-2),budget=240)["action"]=="cts"
    assert policy.propose(row(nets=0,place=-2),budget=420)["action"]=="speed"
    assert policy.propose(row(place=-2,cts=-5),budget=240)["action"]=="place"


def test_preflight():
    screen=dict(zip(("area","speed"),pair()))
    assert policy.propose(row(),budget=240,screen=screen)["action"]=="speed"
    screen["speed"]["tns"]=-21
    assert policy.propose(row(),budget=240,screen=screen)["reason"]=="early_rejection"
    screen["area"]["case"]="Y"
    with pytest.raises(ValueError):
        policy.propose(row(),budget=240,screen=screen)


@pytest.mark.parametrize("budget",[-1,True,float("inf"),float("nan")])
def test_invalid_budget(budget):
    with pytest.raises(ValueError):
        policy.propose(row(),budget=budget)


def test_training_and_check_separate():
    cases=[row(str(i),drc=i%2) for i in range(8)]
    train=[(t,policy.early_pair(*pair(str(i),tns=-25 if i%2 else -15))) for i,t in enumerate(cases)]
    assert policy.fit(train[:4]) is None
    rule=policy.fit(train)
    assert policy.skip(row("new",drc=1),rule) and not policy.skip(row("clean"),rule)
    with pytest.raises(ValueError):
        policy.fit(train+train)
    for t in cases:
        with pytest.raises(ValueError):
            policy.skip(t,rule)
    with pytest.raises(ValueError):
        prompt.keyed(cases,{i:True for i in range(8)})
    request=prompt.keyed(cases,{i:True for i in (0,1,4,5)})
    assert "r04 " in request and "r05 " not in request
    assert "original" in request and "M5.S.5" not in request


def test_one_miss_or_expense_blocks_promotion():
    rows=[row("a"),row("b")]
    data={m["case"]+"/"+m["arm"]:m for c in ("a","b") for m in pair(c,tns=-21 if c=="a" else -14)}
    safe=policy.challenge(rows,data,[False,True],inference_s=1)
    assert safe["further_evaluation"] and safe["net_s"]==6 and not safe["promotion_authorized"]
    assert policy.challenge(rows,data,[True,False])["risks"]==["missed_improvement"]
    assert policy.challenge(rows,data,[False,True],training_s=7)["risks"]==["no_net_savings"]
    wrong=deepcopy(data)
    for arm in ("area","speed"):
        wrong["a/"+arm]=data["b/"+arm]
    with pytest.raises(ValueError):
        policy.compare(rows,wrong,[True,True])


def test_retain_best_and_charge_regressions():
    a,b,c=measured(0),measured(1,-10),measured(2,-16)
    end=policy.select(a,a,[("light",b,20),("speed",c,21),("timeout",measured(3,-4),241)])
    assert end["metrics"]==b and end["selected"]=="light" and end["seconds"]==282
    assert not end["decisions"]["speed"]["accepted"]
    assert end["decisions"]["timeout"]["risks"]==["timeout"]
    with pytest.raises(ValueError):
        policy.select(a,a,[("light",b,20),("light",c,20)])


def test_stratum_selection_cannot_read_final_result():
    p=[row("a"),row("b",drc=1),row("c"),row("d",drc=1)]
    p[0]["item"]["synth_cells"]=601
    candidates={k:{"eligible":True} for k in "abcd"}
    assert lab.shortlist(p,candidates)=={"timing":"c","mixed":"b"}


@pytest.mark.parametrize("name",["rsi_screen32","rsi_finish32","rsi_stages32"])
def test_execution_requires_site(monkeypatch,name):
    monkeypatch.setattr(socket,"gethostname",lambda:"memlab-gpu2")
    worker = Path(__file__).resolve().parents[2]/"tools"/(name+".py")
    if not worker.is_file():
        pytest.skip("requires the private R32 physical experiment worker")
    module=runpy.run_path(str(worker))
    with pytest.raises(ValueError,match="203"):
        module["main"](*(["x"] if name=="rsi_stages32" else []))


def test_virtual_clock_even_with_stale_net_count():
    assert policy.propose(dict(row(place=-2),clock="virtual"),budget=420)["action"]=="speed"


def test_plan_cli(tmp_path,capsys):
    import argparse
    import json
    parser=argparse.ArgumentParser()
    lab.add_cli(parser.add_subparsers(),lambda args:args.operation(args))
    data=tmp_path/"data"
    data.write_text(json.dumps(row()))
    argv=["timing-plan","--baseline",str(data),"--seconds","240"]
    args=parser.parse_args(argv)
    assert args.fn(args)==0
    assert json.loads(capsys.readouterr().out)["reason"]=="budget"
    receipts=tmp_path/"pair"
    receipts.write_text(json.dumps(dict(zip(("area","speed"),pair()))))
    args=parser.parse_args(argv+["--screen",str(receipts)])
    assert args.fn(args)==0
    assert json.loads(capsys.readouterr().out)["action"]=="speed"


def test_supplement_is_disjoint_and_requires_a_real_clock_net():
    inputs=[row("a"),row("b",drc=1),row("c",nets=0),dict(row("d",drc=1),clock="virtual"),
            row("e"),row("f",drc=1)]
    candidates={k:{"eligible":True} for k in "abcdef"}
    assert lab.shortlist(inputs,candidates,real_after={"a","b"})=={"timing":"e","mixed":"f"}
