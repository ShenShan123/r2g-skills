"""Real and adversarial receipts for the optional R91 development suggestion."""
import json
import os
from pathlib import Path
import pytest
from r2g_agent import harness_reinvest91 as decision, harness_area86 as area, rsi_evidence as ev


@pytest.fixture
def evidence():
    if not os.getenv("R2G_TEST_R70_PORTABLE"):
        pytest.skip("needs development export")
    c=Path(os.environ["R2G_TEST_R70_PORTABLE"])
    if not (c/"trials86/Q00137/H/result.json").exists():
        pytest.skip("no matched prefix")
    b,x,a=[json.loads((c/p/"result.json").read_bytes()) for p in
           ("readings/Q00137/base","readings/Q00137/area86H","trials86/Q00137/H")]
    history=json.loads((c.parent/"locked86/area84.json").read_bytes())
    h=area.learn(history,history["proof"])
    return b,x,a,h


def pick(e,delay=0):
    return decision.propose(*e,expected=e[-1]["proof"],now=e[2]["end"]+delay)


def test_offer(evidence):
    d=pick(evidence)
    assert d["reason"]=="trial" and set(d["action"]["edits"])=={"TECH_LEF","SC_LEF"}
    assert d["reserve"]==pytest.approx(504.777141608)
    assert d["allow_delivery"] is False and d["shadow_cpu_s"]==pytest.approx(123.500072)
    assert pick(evidence,6800)["reason"]=="insufficient_headroom"
    assert pick(evidence,8000)["reason"]=="insufficient_headroom"


def seal(r):
    r["proof"]=ev.digest({k:v for k,v in r.items() if k!="proof"})


@pytest.mark.parametrize("k,v",[("side","G"),("restored",False),("group","area86G"),("previous","a"),
    ("policy","b"*64),("worker","x"),("tag","Q00138"),("limit",7201),("late",True),
    ("parent","x"),("status","screened"),("cpu",0),("begin",1)])
def test_repeat_evidence(evidence,k,v):
    a=evidence[2]
    a[k]=v
    seal(a)
    with pytest.raises(ValueError):
        pick(evidence)


@pytest.mark.parametrize("k,v",[("on_time",False),("receipt","3"*64),("usable",True),("cpu_s",0)])
def test_bill(evidence,k,v):
    _,x,a,_=evidence
    x["structural"]["control70"][k]=v
    seal(x)
    a["worker"]=x["proof"]
    seal(a)
    with pytest.raises(ValueError):pick(evidence)


@pytest.mark.parametrize("rule",["GATE.S.3","VIA2.S.1","M3.S.2","M5.W.2","M1.S.1"])
def test_uncovered(evidence,rule):
    m=evidence[0]["parent"]["metrics"]
    m["drc_rules"]={rule:m["drc_violations"]}
    assert decision.fallback(m) is None
