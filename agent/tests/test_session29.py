"""Integration tests for an isolated stream of verified observations."""
import json

import pytest

from r2g_agent import harness_rescue as r, harness_lab as lab, harness_forge as forge
from test_rescue29 import lab29, lab_db, _control, _metrics, _row, MODEL, _seal


def _session(s):
    prior = forge.build([["setup",8,100]])
    rows=[]
    for index,p in enumerate(s.dev):
        c=_control(p)
        result=_row(c,"prior",prior,_metrics(p["case"],"prior",-35))
        rows.append(lab.observation(p,c,result,phase="challenge" if index else "discovery",
                                    development=[lab.source(s.dev[0])]))
    return r.Session(s.split,seed=rows),prior


def test_session_before_after_and_rollback(lab29):
    s=lab29
    stream,prior=_session(s)
    assert stream.memory.recommend(s.p)==[prior]
    revision=stream.memory.revision
    def bad(level,program,cap):
        assert stream.memory.revision==revision
        return _row(s.ctrl,level,program,_metrics(s.p["case"],level,-60))
    out=stream.run(s.p,s.ctrl,execute=bad,model=MODEL,limit=100,budget=200,
                   development=[lab.source(p) for p in s.dev])
    assert [a["level"] for a in out["events"]]==["L0","L1"]
    assert stream.updates[-1]["before"]==revision!=stream.updates[-1]["after"]
    files=stream.memory.render()
    assert not json.loads(files["Recipes.json"])
    assert json.loads(files["audit.json"])["events"][-1]["rollback"]
    assert out["selected"]=="control" and not out["gain"]


def test_late_success_never_enters_session(lab29):
    s=lab29
    stream=r.Session(s.split)
    before=stream.memory.revision
    def late(level,program,cap):
        return _row(s.ctrl,"late",program,s.win,seconds=cap+9)
    out=stream.run(s.p,s.ctrl,execute=late,model=MODEL,budget=100,limit=100)
    assert out["spent"]==109 and out["overrun"]==9 and not out["gain"]
    assert stream.memory.revision==before and stream.updates[0]["spent"]==109


def test_no_half_update_on_tampering(lab29):
    s=lab29
    stream=r.Session(s.split)
    before=stream.memory.revision
    def corrupt(level,program,cap):
        v=s.execute(level,program,cap)
        return v if level=="L0" else _seal(v,control="0"*64)
    with pytest.raises(ValueError):
        stream.run(s.p,s.ctrl,execute=corrupt,model=MODEL,budget=200,limit=100)
    assert stream.memory.revision==before and not stream.updates and not stream.calibration.events


def test_rule_baseline_is_cheapest_menu_item_without_provider(lab29):
    s=lab29
    out=s.run(mode="light")
    assert not s.prompts and not out["model"]
    assert out["events"][-1]["level"]=="light"
    payload=r.task(s.ctrl["metrics"],[_row(s.ctrl,"default",out["events"][0]["program"],s.bad)])
    _,pool,_=r.options(payload,"T")
    assert out["events"][-1]["program"]==pool[min(pool)]


def test_late_trial_not_counted_in_summary():
    from r2g_agent.harness_study29 import _decision
    assert _decision(dict(seconds=241),240)==("timeout","control",None)


def test_manual_replay_without_new_repair_has_no_gain():
    from r2g_agent.harness_study29 import aggregate
    base={"baseline":dict(spent=20, gain=.01, model=None, closed=False),
          "failed":dict(spent=10, gain=0, model=None, closed=False)}
    assert aggregate(base,base)["gain_per_1000_extra_s"] is None
    newer=dict(base,failed=dict(base["failed"],spent=110,gain=.02))
    agg=aggregate(newer,base)
    assert agg["gain_per_1000_extra_s"]==.2 and agg["eligible_failures"]==1
    assert agg["lost"]==[] and agg["rescued"]==["failed"]


def test_isolated_challenge_establishes_second_witness(lab29):
    s=lab29
    p=s.dev[0]
    c=_control(p)
    program=forge.build([["setup",8,100]])
    row=_row(c,"prior",program,_metrics(p["case"],"prior",-35))
    seed=lab.observation(p,c,row,phase="discovery",development=[lab.source(p)])
    stream=r.Session(s.split,seed=[seed])
    assert not stream.memory.recommend(s.dev[1])
    record=stream.challenge(s.p,s.ctrl,execute=s.execute,budget=200,limit=100)
    assert record["gain"]>0 and record["events"][-1]["level"]=="L1"
    assert stream.memory.recommend(s.dev[1])==[program]
    assert not stream.memory.recommend(s.p)
    lineage=stream.memory.lineage(s.dev[1],program)
    assert {r["case"] for r in lineage}=={p["case"],s.p["case"]}
