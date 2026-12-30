"""Synthetic admission and ordinary-entry regression tests for the optional R92 preview.

All command execution is stubbed. The host profile, JobStore, transaction
claim, evidence journal and restart checks use their ordinary Python paths.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4

import pytest

from r2g_agent import (harness_area86 as area, harness_control70 as control,
                       harness_structural55 as structural, pipeline, rsi_evidence as ev)
import test_harness_area86 as preview
import test_harness_control70 as journal
from test_harness_structure55_58 import design


HISTORY = "R2G_STRUCTURAL_AREA_HISTORY"
DIGEST = "R2G_STRUCTURAL_AREA_DIGEST"
ALIAS = "top_2"


@pytest.fixture(autouse=True)
def forbid_processes(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("the software-only test reached a process launch")
    monkeypatch.setattr(control.Controller, "process", staticmethod(unexpected))
    monkeypatch.setattr(pipeline.Pipeline, "_sh", unexpected)


def env(tmp_path, parent=None, *, history=None, enabled=True):
    result = journal.env(tmp_path, [parent] if parent else None, STRATEGY="fixed", BASELINE=journal.A)
    if enabled:
        history = preview.history() if history is None else history
        file = tmp_path/"area-history.json"
        file.write_text(json.dumps(history))
        result.update({HISTORY:str(file), DIGEST:history["proof"]})
    return result


def parent_log():
    timer = b"Elapsed time: 0:01.00[h:]min:sec. CPU time: user 0.2 sys 0.01 (23%). Peak memory: 500KB."
    lines = [timer,timer]
    for i,stage in enumerate(area.PREFIX):
        lines.append(b"Running "+stage)
        if i==1:
            lines.append(b"[INFO IFP-0103] Total instances area: 100 um^2")
        if i==len(area.PREFIX)-1:
            lines.append(b"Design area 100 um^2 20% utilization.")
        lines.append(timer)
    return b"\n".join(lines)+b"\n"


def test_explicit_opt_in_binds_two_distinct_digests_without_initializing_state(tmp_path):
    raw = env(tmp_path)
    opts = structural.operator(raw)
    history = preview.history()
    version = area.learn(history,history["proof"])
    assert opts["area92"]==dict(history=raw[HISTORY], digest=history["proof"], version=version["proof"])
    assert history["proof"]!=version["proof"]
    plain = {k:v for k,v in raw.items() if k not in (HISTORY,DIGEST)}
    assert structural.operator(plain)=={k:v for k,v in opts.items() if k!="area92"}
    assert structural.operator({}) is None
    assert structural.operator(dict(raw,R2G_STRUCTURAL_MODE="off")) is None
    assert not Path(opts["state"]).exists()


@pytest.mark.parametrize("fault",["missing_history","missing_digest","relative_path","symlink",
                                  "stale_pin","changed_data","different_rule","mixed_strategy",
                                  "apply","pins","other_baseline","other_key"])
def test_incomplete_or_expanded_authority_cannot_enable_preview(tmp_path, fault):
    values = env(tmp_path)
    path = Path(values[HISTORY])
    if fault=="missing_history":
        values.pop(HISTORY)
    elif fault=="missing_digest":
        values.pop(DIGEST)
    elif fault=="relative_path":
        values[HISTORY]=path.name
    elif fault=="symlink":
        link=tmp_path/"alias"
        link.symlink_to(path)
        values[HISTORY]=str(link)
    elif fault=="stale_pin":
        values[DIGEST]=ev.digest("foreign")
    elif fault=="changed_data":
        h=preview.history()
        h["rows"][0]["accepted"]=True
        path.write_text(json.dumps(h))
    elif fault=="different_rule":
        h=preview.history()
        h["rule"]["threshold"]="1.06"
        preview.reseal(h)
        path.write_text(json.dumps(h))
        values[DIGEST]=h["proof"]
    else:
        fields = {"mixed_strategy":("STRATEGY","adaptive"),"apply":("MODE","apply"),
                  "pins":("PINS","auto"),"other_baseline":("BASELINE",journal.B),
                  "other_key":("KEY",journal.A)}
        name,value=fields[fault]
        values["R2G_STRUCTURAL_"+name]=value
    with pytest.raises(ValueError):
        structural.operator(values)
    assert not (tmp_path/"state.db").exists()


@pytest.mark.parametrize("mutation",[dict(strategy="observe"),dict(strategy="adaptive"),
                                     dict(apply=True),dict(pins="xor"),dict(baseline=journal.B)])
def test_controller_revalidates_even_if_operator_settings_are_changed(tmp_path,mutation):
    opts=structural.operator(env(tmp_path))
    with pytest.raises(ValueError):
        control.Controller(dict(opts,**mutation))


@pytest.mark.parametrize("phase",["startup","after_start","version"])
def test_revalidate_history_before_the_first_reservation(tmp_path, phase):
    raw=env(tmp_path)
    cfg=structural.operator(raw)
    if phase=="version":
        cfg["area92"]["version"]=ev.digest("unverified policy")
    else:
        if phase=="after_start":
            host=control.Controller(cfg)
        rows=[preview.row(i) for i in range(5)]
        Path(raw[HISTORY]).write_text(json.dumps(preview.history(rows)))
    with pytest.raises(ValueError):
        if phase=="after_start":
            journal.begin(host)
        else:
            control.Controller(cfg)
    if phase=="after_start":
        assert host.receipts()==[]


@contextmanager
def ordinary(design, tmp_path, monkeypatch, *, history=None, enabled=True, log=None, name=ALIAS):
    config = env(tmp_path,design.parent,history=history,enabled=enabled)
    for k,v in config.items():
        monkeypatch.setenv(k,v)
    (design.base/"flow.log").write_bytes(parent_log() if log is None else log)
    store = pipeline.JobStore(tmp_path/"jobs.sqlite")
    jid = store.create_job("area",{},[dict(name=name,project=str(design.path),
                                     detail=dict(owner=pipeline.OWNER,top="top"))])
    store.set_design(jid,name,status="running")
    pipe = pipeline.Pipeline(store,ingest=False)
    try:
        yield pipe,jid
    finally:
        pipe.pool.shutdown(wait=True)


def run(pipe,jid,design,name=ALIAS):
    verdict = dict(dual_clean=True)
    with pipe._control70.window(jid,name):
        result = structural.after_signoff(pipe,jid,name,design.path,verdict,pipe._structural55)
    assert result is verdict and design.pointer.read_text()=="RUN_old"


@pytest.mark.parametrize("case",["disabled","insufficient","counterexample","overlap","invalid_log",
                                 "missing_log","symlink_log"])
def test_ineligible_jobs_use_the_original_execute_signature(design,tmp_path,monkeypatch,case):
    rows = [preview.row(i) for i in range(4)]
    if case=="overlap":
        rows[0]["family"]="FAMilY-0"
    elif case=="insufficient":
        rows.pop()
    elif case=="counterexample":
        rows.append(dict(preview.row(4),accepted=True))
    log = b"incomplete parent" if case=="invalid_log" else None
    calls=[]
    # No preview86 keyword here. Any new requirement on the legacy path
    # would break callers which never opted in.
    def execute(worker,job,top,path,*,deadline,record,key,pins,apply):
        assert isinstance(worker,structural._DesignWorker)
        assert (job,top,path,key,pins,apply)==(jid,"top",design.path,journal.A,"both",False)
        calls.append(key)
        for stage in ("flow","equivalence56","signoff","recheck52"):
            pipe._control70.charge(jid,ALIAS,stage,uuid4().hex,1.,.25,0,True)
        record.update(journal.signed(design.parent,design.candidate,key))
    monkeypatch.setattr(structural,"execute",execute)
    with ordinary(design,tmp_path,monkeypatch,history=preview.history(rows),enabled=case!="disabled",log=log) as (pipe,jid):
        flow=design.base/"flow.log"
        if case=="missing_log":
            flow.unlink()
        if case=="symlink_log":
            other=flow.rename(tmp_path/"other.log")
            flow.symlink_to(other)
        run(pipe,jid,design)
        run(pipe,jid,design)
        assert calls==[journal.A]
        record=pipe.store.design(jid,ALIAS)["detail"]["structural55"]
        assert "area86" not in record and "split86" not in record
        assert record["control70"]["status"]=="accepted" and not record["applied"]
        assert pipe._control70.audit()["commands"]==4
        assert not pipe._control70.commands(jid,"top")



@pytest.mark.parametrize("name",["top",ALIAS])
def test_ordinary_dispatch_binds_family_actual_parent_and_design_row(design,tmp_path,monkeypatch,name):
    from r2g_agent import harness_shadow92 as shadow
    # The normal ORFS label includes dashes, unlike the short RUN_old fixture.
    tag = "RUN_2025-04-12_15-04-03_12345_0abc"
    design.base=design.base.rename(design.base.with_name(tag))
    design.parent["run"]=tag
    design.pointer.write_text(tag)
    monkeypatch.setattr(structural.port.native,"observe",lambda path:design.parent)
    visits=[]
    def capture(worker,job,top,path,*,deadline,record,key,pins,apply,preview86):
        visits.append(top)
        assert isinstance(worker,shadow.Worker)
        assert isinstance(worker.inner,structural._DesignWorker)
        assert (worker.inner.name,worker.inner.top,job,top,path)==(name,"top",jid,"top",design.path)
        assert worker.row=={"calls":[]} and worker.out.is_dir()
        assert (key,pins,apply)==(journal.A,"both",False)
        assert time.monotonic()<deadline<=time.monotonic()+600
        assert isinstance(preview86,area.Trial)
        preview86.validate(design.parent)
        assert preview86.family=="family0" and preview86.log==parent_log()
        assert preview86.version==preview.learn()
        assert preview86.source==sha256(parent_log()).hexdigest()==record["host92"]["source"]
        assert record["host92"]["parent"]==ev.digest(design.parent)
        raise pipeline.Cancelled()
    monkeypatch.setattr(structural,"execute",capture)
    with ordinary(design,tmp_path,monkeypatch,name=name) as (pipe,jid):
        ctl=pipe._control70
        with ctl.window(jid,name), pytest.raises(pipeline.Cancelled):
            structural.after_signoff(pipe,jid,name,design.path,{},pipe._structural55)
        assert visits==["top"] and design.pointer.read_text()==tag
        _,settled=ctl.receipts()[0]
        assert not settled["usable"] and settled["paid"]["status"]=="interrupted"
        assert settled["paid"]["cpu_s"] is None
        assert ctl.audit()["unknown_costs"]==1


@pytest.mark.parametrize("job_name",["top",ALIAS])
def test_early_stop_is_final_for_the_claim_and_never_replayed_as_a_vote(design,tmp_path,monkeypatch,job_name):
    # Use the real structural operation and restore guard. The only command
    # is a synthetic CTS writer. No equivalence/STA/signoff call is allowed.
    visits=[]
    def fake_shell(job,name,stage,cmd,path,*,env,timeout):
        assert (job,name,stage,path)==(jid,job_name,"flow",design.path)
        assert env=={"ORFS_STAGES":"synth floorplan place cts"} and 0<timeout<=600
        visits.append(stage)
        step,_=preview.preview_tree(path)
        data=parent_log().splitlines()
        data.insert(1,area.MARKER)
        log=b"\n".join(data).replace(b"100 um^2",b"110 um^2")+b"\n"
        (step/"flow.log").write_bytes(log)
        pipe._control70.charge(job,name,stage,uuid4().hex,.00001,1.25,0,True)
        return 0
    def forbidden(*args,**kwargs):
        pytest.fail("an early stop reached candidate evaluation")
    monkeypatch.setattr(structural,"prove",forbidden)
    monkeypatch.setattr(structural,"checked_signoff",forbidden)
    monkeypatch.setattr(structural.port.native,"_screen_timing",forbidden)
    with ordinary(design,tmp_path,monkeypatch,name=job_name) as (pipe,jid):
        monkeypatch.setattr(pipe,"_sh",fake_shell)
        run(pipe,jid,design,job_name)
        record=pipe.store.design(jid,job_name)["detail"]["structural55"]
        assert record["status"]=="forecast_stop" and not record["applied"]
        assert "candidate" not in record and not record["control70"]["usable"]
        assert record["control70"]["closed"] is record["control70"]["gain"] is None
        assert design.cfg.read_bytes()==design.original
        assert set((design.path/"backend").glob("RUN_*"))=={design.base}
        report=pipe._control70.audit()
        assert report==dict(trials=1,usable=0,pending=0,unknown_costs=0,commands=1,cpu_s=1.25)
        # A restored process sees both the JobStore claim and the settled
        # controller record. Neither a second command nor a second vote fits.
        pipe._control70=control.Controller(pipe._structural55)
        run(pipe,jid,design,job_name)
        assert visits==["flow"] and pipe._control70.audit()==report
        later=control.Controller(dict(pipe._structural55,batch=2))
        assert later.history()==[] and later.audit()==report
        with pytest.raises(ValueError, match="duplicate"):
            later.begin(jid,job_name,design.parent,125.,time.monotonic()+300,top="top")


def test_interrupted_dispatch_is_charged_without_becoming_eligible_on_restart(design,tmp_path,monkeypatch):
    visited=[]
    def stop(worker,job,top,path,*,record,preview86,**kwargs):
        preview86.validate(design.parent)
        visited.append(record["host92"]["ticket"])
        record.update(split86=preview86.expected,status="running")
        pipe._control70.charge(job,ALIAS,"flow",uuid4().hex,1.,.875,0,True)
        raise pipeline.Cancelled()
    monkeypatch.setattr(structural,"execute",stop)
    with ordinary(design,tmp_path,monkeypatch) as (pipe,jid):
        with pytest.raises(pipeline.Cancelled):
            run(pipe,jid,design)
        pipe._control70=control.Controller(pipe._structural55)
        run(pipe,jid,design)
        req,settled=pipe._control70.receipts()[0]
        assert visited==[ev.digest(req)]
        assert not settled["usable"] and settled["paid"]["status"]=="interrupted"
        assert settled["paid"]["cpu_s"]==.875 and pipe._control70.audit()["usable"]==0
        assert pipe._control70._ticket.get() is None
        assert pipe._control70._preview92.get() is None
        assert control.Controller(dict(pipe._structural55,batch=2)).history()==[]



def test_replaced_history_after_claim_cannot_dispatch_an_action(design,tmp_path,monkeypatch):
    original=control.Ticket.bind
    def swap(ticket,record):
        original(ticket,record)
        other=preview.history([preview.row(i) for i in range(5)])
        Path(ticket.controller.opts["area92"]["history"]).write_text(json.dumps(other))
    monkeypatch.setattr(control.Ticket,"bind",swap)
    monkeypatch.setattr(structural,"execute",lambda *args,**kwargs:pytest.fail("changed history was used"))
    with ordinary(design,tmp_path,monkeypatch) as (pipe,jid):
        run(pipe,jid,design)
        req,settled=pipe._control70.receipts()[0]
        assert req["context"]["family"]=="family0"
        assert settled["paid"]["status"]=="interrupted" and not settled["usable"]
        assert not pipe._control70.commands(jid,ALIAS) and pipe._control70._ticket.get() is None


def test_no_timing_deficit_does_not_buy_an_area_trial(design,tmp_path,monkeypatch):
    design.parent["metrics"].update(setup_tns=0.,setup_wns=1.,setup_violating_endpoints=0)
    monkeypatch.setattr(structural,"execute",lambda *args,**kwargs:pytest.fail("unexpected trial"))
    with ordinary(design,tmp_path,monkeypatch) as (pipe,jid):
        run(pipe,jid,design)
        assert not pipe._control70.receipts() and not pipe._control70.commands(jid,ALIAS)
        assert not Path(pipe._structural55["state"]+".area92").exists()
