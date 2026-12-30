"""R70 controller tests. No physical tools. A Python child tests per-PID metering."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4
import json
import os
import sqlite3
import sys
import time

import pytest

from r2g_agent import (harness_control70 as c, harness_signoff64 as policy,
                       harness_structural55 as h, pipeline, rsi_evidence as ev)
import test_harness_structure55_58 as f
from test_harness_structure55_58 import design

A, B = policy.KEYS


def snap(i):
    return dict(f.snapshot("RUN_old", ev.digest("sdc")), rtl={"a.v": ev.digest("rtl"+str(i))})


def env(tmp_path, parents=None, history=None, **extra):
    parents = parents or [snap(i) for i in range(4)]
    profile = dict(schema=policy.SCHEMA, history=history or [],
                   targets={ev.digest(sorted(set(row["rtl"].values()))): "family"+str(i)
                            for i, row in enumerate(parents)})
    path = tmp_path/"profile.json"
    path.write_text(json.dumps(profile))
    values = dict(KEY="control70", PINS="both", MODE="shadow", SECONDS="600", BATCH="1",
                  PROFILE=str(path), DIGEST=ev.digest(profile), STATE=str(tmp_path/"state.db"),
                  STRATEGY="adaptive")
    values.update(extra)
    return {"R2G_STRUCTURAL_"+k: v for k, v in values.items()}


def begin(controller, i=0, **kw):
    return controller.begin(str(i), "top", kw.get("parent", snap(i)), 125.,
                            kw.get("deadline", time.monotonic()+600))


def call(stage):
    return dict(stage=stage, command_id=uuid4().hex, cpu=.25, seconds=1.,
                rc=0, complete=True, issues=[])


def signed(parent, candidate, key, applied=False):
    m = candidate["metrics"]
    existing = parent["metrics"]
    expected = {k: m[k] for k in h.port.sta.FIELDS}
    obs = {k: m[k] for k in m if k.startswith(("hold_", "setup_")) or k in ("area","power","leakage")}
    audit = dict(ok=True, rc=0, error=None, risks=[], run=candidate["run"],
                 source=ev.digest(candidate), inputs=dict(sdc=candidate["applied"], spef=candidate["spef"]),
                 expected=expected, observed=expected, delta={k: 0. for k in expected})
    screen = dict(run=candidate["run"], sta=candidate["sta"], observed=obs, risks=[])
    mapped = [ev.digest("old"), ev.digest("candidate")]
    proof = dict(kit=h.probe.timing.digest(h.probe.KIT), mapped=mapped, top="top",
                 method="yosys-dff-cut-sat56", status="equivalent", yosys=h.lec.YOSYS)
    clock = dict(clock_port="clk", paths=1, period_ps=125.)
    def witness(s, metrics):
        return dict(run=s["run"], report=metrics["report"], gds=metrics["gds"],
                    lvs="CORRECT", edges_ps=[0., 125.], drc=metrics["drc_violations"], rules=334)
    d = h.port.compare(parent, parent, candidate)
    return dict(status="eligible" if d["accepted"] else "rejected", applied=applied, pins="both",
                key=key, source=ev.digest(parent), period=125., screen=screen, mapped=mapped,
                equivalence=proof, candidate=candidate, decision=d, original_clock=dict(clock, run=parent["run"]),
                candidate_clock=dict(clock, run=candidate["run"]), audit=audit, before=witness(parent, existing),
                signed=witness(candidate, m), verdict=dict(lvs="clean", lvs_mismatches=0,
                drc_violations=m["drc_violations"], dual_clean=(m["drc_violations"] == 0)))


def completion(ticket):
    r = {}
    ticket.bind(r)
    candidate = f.snapshot("RUN_new", ticket.parent["sdc"])
    candidate["rtl"] = ticket.parent["rtl"]
    candidate["metrics"].update(setup_tns=-50., setup_wns=-15.)
    r.update(signed(ticket.parent, candidate, ticket.key))
    return r, dict(cpu_s=2., restored=True, calls=[call(k) for k in
                   ("flow", "equivalence56", "signoff", "recheck52")], receipt=ev.digest(r))


@pytest.mark.parametrize("strategy,initial,second",
                         [("fixed", A, A), ("adaptive", A, B), ("adaptive", B, A), ("frozen", A, A)])
def test_previous_batch_only_and_host_restart(tmp_path, strategy, initial, second):
    cfg = h.operator(env(tmp_path, STRATEGY=strategy, BASELINE=initial))
    first = c.Controller(cfg)
    t = begin(first)
    assert t.key == initial
    r, kw = completion(t)
    paid = t.finish(r, **kw)
    assert paid["status"] == "accepted" and paid["usable"] and first.history() == []
    assert paid == t.finish(r, **kw)
    with pytest.raises(ValueError, match="conflicting"):
        t.finish(r, **dict(kw, cpu_s=100.))
    restart = c.Controller(cfg)
    assert len(restart.receipts()) == 1
    with pytest.raises(ValueError, match="duplicate"):
        begin(restart)
    assert begin(restart, 1).key == initial
    later = c.Controller(dict(cfg, batch=2))
    assert begin(later, 2).key == second
    assert len(later.history()) == int(strategy == "adaptive")
    with pytest.raises(ValueError, match="stale"):
        begin(restart, 3)


@pytest.mark.parametrize("reason", ["late", "superseded", "interrupted"])
def test_ineligible_receipts_charged_and_never_train(tmp_path, reason, monkeypatch):
    opts = h.operator(env(tmp_path))
    old = c.Controller(opts)
    t = begin(old)
    r, kw = completion(t)
    new = c.Controller(dict(opts, batch=2))
    if reason == "late":
        monkeypatch.setattr(c, "time", SimpleNamespace(monotonic=lambda: t.deadline+1))
    elif reason == "superseded":
        begin(new, 1)
    if reason == "interrupted":
        paid = t.interrupt(r, kw["calls"])
    else:
        paid = t.finish(r, **kw)
    assert paid["cpu_s"] > 0 and not paid["usable"]
    assert new.history() == []
    assert new.receipts()[0][1]["paid"]["cpu_s"] == paid["cpu_s"]


def test_one_reservation_under_race(tmp_path):
    opts = h.operator(env(tmp_path))
    barrier = Barrier(2)
    def reserve(ctl):
        barrier.wait()
        try:
            return begin(ctl).key
        except ValueError as e:
            assert "duplicate" in str(e)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(reserve, [c.Controller(opts), c.Controller(opts)])) == {A, None}
    assert len(c.Controller(opts).receipts()) == 1


def test_no_double_billing_across_jobs(tmp_path):
    host = c.Controller(h.operator(env(tmp_path)))
    first, second = begin(host), begin(host, 1)
    r1, bill = completion(first)
    first.finish(r1, **bill)
    r2, other = completion(second)
    with pytest.raises(ValueError, match="duplicate charge"):
        second.finish(r2, **dict(other, calls=bill["calls"]))


def test_same_sources_and_previous_profile_never_train_on_themselves(tmp_path):
    a, b = snap(0), snap(1)
    b["rtl"]["shared.v"] = a["rtl"]["a.v"]
    ctl = c.Controller(h.operator(env(tmp_path, [a,b])))
    begin(ctl, 0)
    with pytest.raises(ValueError, match="duplicate"):
        begin(ctl, 1, parent=b)
    with pytest.raises(ValueError, match="unregistered"):
        begin(ctl, 3)


def test_refuses_changed_authority_or_journal(tmp_path):
    cfg = h.operator(env(tmp_path))
    host = c.Controller(cfg)
    t = begin(host)
    r, kw = completion(t)
    t.finish(r, **kw)
    with pytest.raises(ValueError, match="operator"):
        c.Controller(dict(cfg, apply=True))
    with sqlite3.connect(cfg["state"]) as db:
        db.execute("UPDATE trials SET result='{}'")
    with pytest.raises(ValueError, match="checksum"):
        c.Controller(dict(cfg,batch=2)).history()
    (tmp_path/"profile.json").write_text("{}")
    with pytest.raises(ValueError):
        begin(host, 2)


@pytest.mark.parametrize("fault",["source","key","gain","clock","audit","calls","cpu","receipt",
                                  "applied","reused_id","skip","equivalence","unconfirmed"])
def test_rederive_result_cannot_blindly_accept_payload(tmp_path, fault):
    host = c.Controller(h.operator(env(tmp_path)))
    t = begin(host)
    r, kw = completion(t)
    if fault == "source": r["source"] = ev.digest("other")
    if fault == "key": r["key"] = B
    if fault == "gain": r["decision"]["gain"] = 1.
    if fault == "clock": r["candidate_clock"]["period_ps"] = 124.
    if fault == "audit": r["audit"]["ok"] = False
    if fault == "calls": kw["calls"].pop()
    if fault == "cpu": kw["cpu_s"] = .1
    if fault == "applied": r["applied"] = True
    if fault == "reused_id": kw["calls"][1]["command_id"] = kw["calls"][0]["command_id"]
    if fault == "skip": r["status"] = "skipped"
    if fault == "equivalence": r["equivalence"]["status"] = "failed"
    if fault == "unconfirmed": kw["calls"][-1]["complete"] = False
    kw["receipt"] = ev.digest("changed") if fault == "receipt" else ev.digest(r)
    with pytest.raises(ValueError):
        t.finish(r, **kw)
    assert host.receipts()[0][1] is None


@pytest.mark.parametrize("field,value",[
    ("STRATEGY","hindsight"), ("PINS","auto"), ("BASELINE","unknown"),
    ("STATE","relative"), ("BATCH","0"), ("BATCH","1.5"), ("SCOPE","registered_mixed")])
def test_controller_opt_in_and_input_fences(tmp_path, field, value):
    config = env(tmp_path)
    assert h.operator({}) is None
    assert h.operator(dict(config, R2G_STRUCTURAL_MODE="off")) is None
    with pytest.raises(ValueError):
        h.operator(dict(config, **{"R2G_STRUCTURAL_"+field: value}))
    assert not (tmp_path/"state.db").exists()


def test_combined_control_requires_registered_mixed(tmp_path):
    config = dict(env(tmp_path),R2G_RSI_MODE="auto")
    with pytest.raises(ValueError, match="overlapping"):
        h.operator(config)
    opts = h.operator(dict(config,R2G_STRUCTURAL_SCOPE="registered_mixed"))
    assert opts["scope"] == "registered_mixed"
    with pytest.raises(ValueError):
        h.operator(dict(config,R2G_STRUCTURAL_SCOPE="registered_mixed",R2G_STRUCTURAL_KEY="signoff64"))


def test_window_uses_earliest_deadline_across_workers_and_restart(tmp_path):
    cfg = h.operator(env(tmp_path))
    host = c.Controller(cfg)
    with host.window("job", "name"):
        a = host.cutoff("job", "name", None)
        assert host.cutoff("job", "name", a-15) == a-15
        with pytest.raises(ValueError):
            host.cutoff("job", "wrong", None)
    assert host.cutoff("job", "name", None) is None
    other = c.Controller(cfg)
    with other.window("job", "name"):
        assert other.cutoff("job", "name", None) == a


def setup(design, monkeypatch, tmp_path, *, apply=False):
    config = env(tmp_path, [design.parent], MODE="apply" if apply else "shadow")
    for k,v in config.items(): monkeypatch.setenv(k,v)
    store = pipeline.JobStore(tmp_path/"jobs.sqlite")
    jid = store.create_job("trial",{},[dict(name="top",detail={"owner":pipeline.OWNER})])
    store.set_design(jid,"top",status="running")
    return pipeline.Pipeline(store, ingest=False), jid


def test_python_child_only_per_process_cpu_and_env_filter(tmp_path, design, monkeypatch):
    pipe, jid = setup(design,monkeypatch,tmp_path)
    try:
        rc = pipe._sh(jid, "top", "fake", [sys.executable,"-c",
            "import os; assert not any(k.startswith('R2G_STRUCTURAL_') for k in os.environ);sum(range(500000))"],
            design.path, timeout=20)
        assert rc == 0
        charge, = pipe._control70.commands(jid, "top")
        assert charge["complete"] and charge["cpu"] > 0 and charge["stage"] == "fake"
    finally:
        pipe.pool.shutdown(wait=True)


@pytest.mark.parametrize("mode", ["shadow", "apply", "late", "interrupt", "unmetered"])
def test_ordinary_entry_commits_only_a_current_metered_approval(tmp_path, design, monkeypatch, mode):
    pipe, jid = setup(design,monkeypatch,tmp_path,apply=mode!="shadow")
    base = {"dual_clean": True}
    def fake_execute(worker, jobid, name, path, *,deadline,record,key,pins,apply):
        for stage in ("flow", "equivalence56", "signoff", "recheck52"):
            pipe._control70.charge(jid,"top",stage,uuid4().hex,1.,
                                   None if mode=="unmetered" else .25,0,True)
        if mode == "interrupt":
            raise pipeline.Cancelled()
        record.update(signed(design.parent, design.candidate, key, applied=apply))
        if apply:
            design.pointer.write_text("RUN_new")
        if mode == "late":
            monkeypatch.setattr(c,"time",SimpleNamespace(monotonic=lambda:deadline+1))
    monkeypatch.setattr(h,"execute",fake_execute)
    try:
        with pipe._control70.window(jid, "top"):
            if mode == "interrupt":
                with pytest.raises(pipeline.Cancelled):
                    h.after_signoff(pipe,jid,"top",design.path,base,pipe._structural55)
            else:
                v = h.after_signoff(pipe,jid,"top",design.path,base,pipe._structural55)
                assert (v is base) == (mode != "apply")
        assert design.pointer.read_text() == ("RUN_new" if mode == "apply" else "RUN_old")
        assert len(pipe._control70.commands(jid, "top")) == 4
        req, result = pipe._control70.receipts()[0]
        assert result["usable"] == (mode in ("shadow","apply"))
        assert bool(req["choice"]["key"])
        h.after_signoff(pipe,jid,"top",design.path,base,pipe._structural55)
        assert len(pipe._control70.commands(jid, "top")) == 4
    finally:
        pipe.pool.shutdown(wait=True)


def test_observe_reads_previous_advice_but_preserves_b(tmp_path):
    cfg = h.operator(env(tmp_path, STRATEGY="observe", BASELINE=B))
    host = c.Controller(cfg)
    t = begin(host)
    r, kw = completion(t)
    paid = t.finish(r, **kw)
    assert paid["usable"] and t.key == B
    other = c.Controller(dict(cfg, batch=2))
    trial = begin(other, 1)
    evidence = {}
    trial.bind(evidence)
    assert trial.key == B and evidence["signoff64"]["history"] == 1
    assert evidence["signoff64"]["advice"]["key"] == A
    assert other.audit() == dict(trials=2, usable=1, pending=1, commands=4, unknown_costs=1, cpu_s=2.)


def test_ticket_is_single_dispatch_even_before_first_result(tmp_path):
    host = c.Controller(h.operator(env(tmp_path)))
    ticket = begin(host)
    ticket.bind({})
    with pytest.raises(ValueError, match="dispatch"):
        ticket.bind({})
    assert host.audit()["pending"] == 1


def test_expired_ticket_cannot_be_bound(tmp_path):
    cfg = h.operator(env(tmp_path))
    t = begin(c.Controller(cfg))
    begin(c.Controller(dict(cfg,batch=2)), 1)
    with pytest.raises(ValueError, match="stale"):
        t.bind({})


def test_excess_wall_time_is_billed_without_becoming_training_data(tmp_path):
    opts = h.operator(env(tmp_path))
    host = c.Controller(opts)
    t = begin(host)
    r,kw = completion(t)
    kw["calls"][-1]["seconds"] = 600.
    paid = t.finish(r, **kw)
    assert paid["cpu_s"] == 2 and not paid["on_time"] and not paid["usable"]
    assert host.audit()["cpu_s"] == 2.
    assert c.Controller(dict(opts,batch=2)).history() == []


def test_observer_cannot_relabel_an_unmetered_interruption_free(tmp_path):
    host = c.Controller(h.operator(env(tmp_path)))
    ticket = begin(host)
    r = {}
    ticket.bind(r)
    paid = ticket.interrupt(r, [dict(call("flow"), cpu=None, complete=False)])
    assert paid["cpu_s"] is None and paid["observed_cpu_s"] == 0
    assert not paid["usable"] and host.audit()["unknown_costs"] == 1


def test_tampered_raw_evidence_blocks_next_choice(tmp_path):
    opts = h.operator(env(tmp_path))
    t = begin(c.Controller(opts))
    r,kw = completion(t)
    t.finish(r, **kw)
    with sqlite3.connect(opts["state"]) as db:
        db.execute("UPDATE evidence70 SET body='{}'")
    with pytest.raises(ValueError, match="checksum"):
        begin(c.Controller(dict(opts,batch=2)),1)
