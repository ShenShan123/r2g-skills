"""Host billing for paid area previews. No physical tools or live data."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
import json
import time

import pytest
from r2g_agent import (harness_control70 as control, harness_shadow92 as host,
                       harness_structural55 as structural, rsi_evidence as ev)
import test_harness_area86 as fx
import test_harness_control70 as j


def setup(root, monkeypatch, stop):
    data=fx.history()
    history=root/"history.json"
    history.write_text(json.dumps(data))
    opts=structural.operator(j.env(root,STRATEGY="fixed",AREA_HISTORY=str(history),
                                   AREA_DIGEST=data["proof"]))
    ctl=control.Controller(opts)
    ticket=j.begin(ctl)
    if stop:
        r={}
        ticket.bind(r)
        r.update(status="forecast_stop",key=j.A,source=ev.digest(ticket.parent),period=125.,pins="both")
    else:
        r,_=j.completion(ticket)
    p=root/"project"
    f=p/"backend"/ticket.parent["run"]/"flow.log"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"parent")
    monkeypatch.setattr(host.area,"_prefix",lambda *a,**kw:{"cts":"100","ifp":"100"})
    inner=SimpleNamespace(jid="0",name="top")
    proxy,kw=host.prepare(ticket,inner,p,r)
    assert kw["preview86"].version["enabled"] and isinstance(proxy,host.Worker)
    token=ctl._ticket.set(ticket.request["id"])
    try:
        for run in (["RUN_preview"] if stop else ["RUN_preview","RUN_new"]):
            def invoke(*args,**kwargs):
                dest=p/"backend"/run/"flow.log"
                dest.parent.mkdir()
                dest.write_bytes(b"child")
                ctl.charge("0","top","flow",uuid4().hex,.00001,.28,0,True)
                return 0
            inner._sh=invoke
            assert proxy._sh("0","top","flow",[],p)==0 and ctl._preview92.get() is None
            if run=="RUN_preview":
                stamp=time.time()
        if not stop:
            for stage in ("equivalence56","signoff","recheck52"):
                ctl.charge("0","top",stage,uuid4().hex,.2,.05,0,True)
    finally:
        ctl._ticket.reset(token)
    calls=proxy.row["calls"]
    trial=kw["preview86"]
    stages={k:dict(run_tag="RUN_preview",artifact=v,sha256=ev.digest(k))
            for k,v in host.area.ARTIFACTS.items()}
    report=host.guards.seal(version=trial.expected,rule=ev.digest(host.area.RULE),
        parent=trial.parent,parent_log=trial.source,charge=ev.digest(calls[0]),child_log=calls[0]["sha256"],
        run="RUN_preview",stages=stages,mapped=ev.digest("candidate"),top="top",variant="case",
        measured=fx.signal(stop),stop=stop,decision_time=stamp)
    r.update(split86=trial.expected,area86=report)
    if not stop:
        r["route86"]=host.guards.seal(run="RUN_new",lineage=fx.lineage(stages),preview=report["proof"])
    return ctl,ticket,r,calls


def finish(ticket,r,calls):
    return ticket.finish(r,calls=calls,cpu_s=sum(c["cpu"] for c in calls),restored=True,receipt=ev.digest(r))


@pytest.mark.parametrize("stop",[True,False])
def test_reopen_meter(tmp_path,monkeypatch,stop):
    ctl,t,r,calls=setup(tmp_path,monkeypatch,stop)
    paid=finish(t,r,calls)
    assert paid["usable"] is not stop
    assert paid["status"]==("forecast_stop" if stop else "accepted")
    reopened=control.Controller(ctl.opts)
    assert reopened.audit()["commands"]==(1 if stop else 5)
    assert reopened.audit()["usable"]==int(not stop)
    with reopened._db() as db:
        db.execute("DELETE FROM commands WHERE id=?",(calls[0]["command_id"],))
    with pytest.raises(ValueError):reopened.audit()


@pytest.mark.parametrize("bad",["drop","sha256","ticket","family","parent","command","time","price","other_run","spoof","restore"])
def test_no_substitution(tmp_path,monkeypatch,bad):
    ctl,t,r,calls=setup(tmp_path,monkeypatch,True)
    if bad=="drop":del r["host92"]
    if bad=="sha256":calls[0]["sha256"]=ev.digest("different")
    if bad=="ticket":calls[0]["ticket92"]="1"*64
    if bad=="family":r["host92"]["family"]="wrong"
    if bad=="parent":r["area86"]["parent_log"]=ev.digest("wrong")
    if bad=="command":calls[0]["command_id"]=uuid4().hex
    if bad=="time":calls[0]["begin"]=calls[0]["end"]+1
    if bad=="price":calls[0]["cpu"]=0
    if bad=="other_run":calls[0]["log"]="/tmp/backend/RUN_other/flow.log"
    if bad=="spoof":calls[0]["reaped"]=1
    if bad=="restore":r["applied"]=True
    fx.reseal(r["host92"]) if "host92" in r else None
    r["area86"]["charge"]=ev.digest(calls[0])
    r["area86"]["child_log"]=calls[0]["sha256"]
    fx.reseal(r["area86"])
    with pytest.raises((ValueError,KeyError)):finish(t,r,calls)
    assert ctl.audit()["pending"]==1


def test_failed_log_is_still_charged():
    data=j.call("flow")
    def lost():raise OSError()
    host.charge(data,("ticket","x",time.time(),lost),"ticket")
    assert data["cpu"]>0 and not data["complete"] and data["issues"]
