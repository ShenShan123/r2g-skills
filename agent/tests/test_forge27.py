"""Synthetic controller tests. No EDA subprocess or system model is needed here."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from r2g_agent import (harness_architecture as ha, harness_evolution as he,
                       harness_forge as f, harness_lab as lab, rsi_evidence as ev)
from tools import rsi_eco_cycle as cyc, rsi_eco_model as lm
from test_harness_evolution import project

HELP = """repair_timing [-setup] [-setup_margin value]
    [-repair_tns N] [-recover_power percent]
repair_design [-slew_margin value]
estimate_parasitics -placement
detailed_placement
check_placement -verbose
"""


def sample():
    return dict(project(1)["slots"][0]["metrics"],time_unit="ps")


@pytest.mark.parametrize("op", (["exec",1],["setup",1],["setup",2,0],["setup",True,2],
                           ["setup",1.0,33],["buffer",31],["power","1; exit"],["power",21],
                           ["estimate"],["setup",81,100],["setup",1,101],[]))
def test_reject_injected_or_unsupported_command(op):
    with pytest.raises(ValueError):
        f.build([op])


def test_guards_for_shape_and_tool_version():
    for job in [[],[["power",1]]*4]:
        with pytest.raises(ValueError):
            f.build(job)
    prog = f.build([["buffer",30]])
    for bad in [dict(prog, code="shell"),dict(prog,steps=prog["steps"][::-1]),dict(schema=f.SCHEMA)]:
        with pytest.raises(ValueError):
            f.tcl(bad)
    for flag in ["repair_design","-setup]","-placement","-verbose"]:
        with pytest.raises(ValueError):
            f.docs(HELP.replace(flag,""))
    assert f.docs(HELP)["commands"]["repair_design"] == ["-slew_margin"]


def test_induction_counterexample_and_runtime_analyzer(tmp_path):
    m = sample()
    initial = f.synthesize(m)
    record = dict(program=initial, control=m, candidate=dict(m,setup_tns=-40,setup_violating_endpoints=16))
    d = lab.analyze(record)
    assert d["revisit"] == ["setup_violating_endpoints"]
    prior = [dict(program=initial,reason="setup",**d)]
    assert f.synthesize(m,prior)["steps"][0] == ["setup",1,100]
    prior.append(dict(program=f.synthesize(m,prior),reason="setup"))
    assert f.synthesize(m,prior)["steps"][0] == ["setup",1,1]
    task = f.packet(m,dict(context="check"),HELP,prior)
    path = f.materialize(tmp_path,initial,task,"induced")
    assert (path/"eco.tcl").read_text() == f.tcl(initial)
    assert all(k not in str(task) for k in ("family_hash","source_path",".v","6_final"))
    (path/"diagnose.py").write_text("raise AssertionError()")
    assert lab.analyze(record) == d
    with pytest.raises(FileExistsError):
        f.materialize(tmp_path,initial,task,"induced")
    assert lab.analyze(dict(record,candidate=None)) == {"result":"missing"}


@pytest.mark.parametrize("seconds,support,left,mode,n",[
    (0,10,6,"light",0),(239,3,6,"light",0),(500,9,0,"light",0),
    (1500,1,5,"local",1),(959,3,6,"local",1),(960,2,4,"deep",4),
    (3000,8,30,"deep",6)])
def test_gate(seconds,support,left,mode,n):
    g = f.trigger(sample(),budget=seconds,support=support,remaining=left,limit=240)
    assert (g["mode"],g["attempts"]) == (mode,n)
    assert g["reserve_s"] <= seconds


def test_hold_or_closed_never_auto_writes():
    for m in [dict(sample(),hold_tns=-1,hold_wns=-1,hold_violating_endpoints=1),
              dict(sample(),setup_wns=1,setup_tns=0,setup_violating_endpoints=0),
              dict(sample(),drc_violations=1,drc_rules={"M5":1})]:
        assert f.trigger(m,support=3,budget=1000,limit=120,remaining=4)["mode"] == "light"


def test_model_is_a_composer_not_a_shell():
    tokens = iter("B30S80100P20")
    def pick(chars):
        value = next(tokens)
        assert value in chars
        return value
    v = lm.decode(pick)
    assert v == f.build([["buffer",30],["setup",80,100],["power",20]])
    task = f.packet(sample(),dict(context=""),HELP)
    answer = dict(request=task["request"],tokens=660,model="local/xx",program=v)
    assert f.accept(task,answer) == v
    for delta in (dict(model="\n"),dict(request="stale"),dict(tokens=True),
                  dict(tokens=4097),dict(tokens=0),dict(script="exit"),dict(program=[])):
        with pytest.raises(ValueError):
            f.accept(task,dict(answer,**delta))
    with pytest.raises(ValueError):
        f.accept(dict(task,diagnostic="tampered"),answer)


@pytest.fixture
def lab_db(tmp_path,monkeypatch):
    split = tmp_path/"split.json"
    split.write_text(json.dumps(dict(train=[],protected=[],validation=[])))
    monkeypatch.setattr(ev,"ASAP7_SPLIT",cyc.ph._sha(split.read_bytes()))
    obj = he.Evolution()
    for i in range(6):
        obj.observe(he.episode(project(i)))
    policy = ha.learn(obj)
    def create(i):
        p = project(i)
        p["baseline"].update(ppa=dict(area=1,power=1,leakage=1),gds=ev.digest([i,0]),report=ev.digest([i,1]))
        p["slots"][0]["config_hash"] = ev.digest(i)
        return p,Path("/work")
    return split,policy,[create(i) for i in range(7,12)]


def test_leakage_and_policy_immutability(lab_db,tmp_path):
    split,policy,panel = lab_db
    p = panel[0][0]
    result = lab.dispatch(policy,[p],split)
    p["slots"][1].clear()
    assert result == lab.dispatch(policy,[p],split)
    with pytest.raises(ValueError):
        cyc.select(policy,[p],[project(1)],split)
    with pytest.raises(ValueError):
        cyc.select(policy,[p],[p],split)
    lab.policy_snapshot(tmp_path/"pol",policy)
    with pytest.raises(ValueError):
        lab.policy_snapshot(tmp_path/"pol",dict(policy,scheduler="tampered"))


def test_cycle_rejection_freeze_challenge_and_rollback(tmp_path,lab_db,monkeypatch):
    split,policy,panel = lab_db
    calls = []
    def executor(root,req):
        path = root/req["case"]/req["id"]
        path.mkdir(parents=True)
        cyc.write(path/"request.json",req)
        calls.append(req)
        return path
    def verify(path,p,control):
        q = json.loads((path/"request.json").read_bytes())
        m = sample()
        if control:
            # One failed exploration, then a win, three challenges, one late regression.
            m.update(setup_tns=-60 if (q["case"]=="C00011" or
                     (q["case"]=="C00007" and q["id"]=="eco1")) else -40)
        m.update(area=1,power=1,leakage=1,gds=ev.digest([q,1]),report=ev.digest([q,2]))
        row = dict(ok=True,project=p["receipt"],program=q["program"],case=q["case"],
                   metrics=m,control=control["receipt"] if control else None,
                   binding={},seconds=2)
        return dict(row,receipt=ev.digest(row))
    monkeypatch.setattr(cyc.ph,"verify",verify)
    worker = cyc.Cycle(tmp_path,policy,split,seconds=1000,limit=100,executor=executor,
                       adapter=lambda task: {"request":"bad"},clock=lambda:0)
    result = worker.run(panel[:1],panel[1:],HELP)
    assert [r["decision"] for r in result["memory"]["events"]] == [
        "reject","discover","challenge","challenge","activate_dev","rollback"]
    assert not result["memory"]["active"] and result["paid"] == 22
    assert result["tokens"] == 8192
    assert len({ev.digest(r["program"]) for r in calls if r["program"]}) == 2


def test_no_overbuy_or_untracked_failures(tmp_path,lab_db):
    split,policy,panel = lab_db
    def stop(*args):
        raise RuntimeError("missing receipt")
    w = cyc.Cycle(tmp_path,policy,split,seconds=200,limit=100,executor=stop,clock=lambda:0)
    with pytest.raises(RuntimeError):
        w.run(panel[:1],[],HELP)
    assert w.paid==100 and w.events[-1]["kind"]=="unverified"
    assert w.run(panel[:1],[],HELP)["paid"] == 100
    assert w.events[-1]["kind"]=="budget"
