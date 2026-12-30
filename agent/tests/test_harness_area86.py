"""R86 shadow preview, transaction and journal replay. Synthetic Python fixtures only."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace
import time

import pytest

from r2g_agent import (harness_area86 as area, harness_control70 as control,
                       harness_structural55 as structural, rsi_evidence as ev)

import test_harness_control70 as journal
import test_harness_structure55_58 as physical
from test_harness_structure55_58 import design


A = journal.A
STAGES = ["synth", "floorplan", "place", "cts"]
PARENT_LOG = b"synthetic parent"


def signal(stop):
    # Equality on one reading keeps the run alive.
    return dict(parent_um2=dict(ifp="100", cts="100"),
                initial_um2=dict(ifp="106" if stop else "105", cts="107"),
                ratios=dict(ifp=1.06 if stop else 1.05, cts=1.07), warn=stop, enforce=False)


def row(i):
    return dict(group="historical" if i < 2 else "discover", family=f"Support-{i}",
                action_receipt=ev.digest(["action", i]), prediction=signal(True), warn=True,
                ppa=True, accepted=False, status="screened", upper_cpu_s=7.)


def history(rows=None):
    return area.guards.seal(rule=deepcopy(area.RULE), discovery=["historical", "discover"],
                            rows=rows if rows is not None else [row(i) for i in range(4)])


def reseal(value):
    value["proof"] = ev.digest({k: v for k, v in value.items() if k != "proof"})


def learn(rows=None):
    data = history(rows)
    return area.learn(data, data["proof"])


def trial(parent):
    version = learn()
    return area.Trial(version, version["proof"], ev.digest(parent),
                      sha256(PARENT_LOG).hexdigest(), PARENT_LOG, "family0")


def test_learning_requires_two_distinct_families_in_each_discovery_group():
    v = learn()
    assert v["enabled"] is True and v["allow_delivery"] is False
    assert v["key"] == A and len(v["support"]) == 4
    rows = [row(i) for i in range(4)]
    rows[1]["group"] = "discover"
    assert learn(rows)["enabled"] is False
    rows += [dict(row(5), group="outside")]
    assert learn(rows)["enabled"] is False
    assert learn([row(i) for i in range(4)] + [dict(row(5), group="outside", accepted=True)])[
        "support"] == v["support"]


@pytest.mark.parametrize("new", [dict(accepted=True), dict(accepted=None), dict(ppa=False),
                                 dict(status="failed"), dict(upper_cpu_s=0.)])
def test_one_adverse_or_unknown_warning_disables_rule(new):
    assert learn([row(i) for i in range(4)] + [dict(row(4), **new)])["enabled"] is False


@pytest.mark.parametrize("new", [dict(family="SUPport_0"), dict(action_receipt=row(1)["action_receipt"]),
                                 dict(prediction=signal(False))])
def test_no_manufactured_support(new):
    with pytest.raises(ValueError):
        learn([row(i) for i in range(4)] + [dict(row(4), **new)])


def test_history_binds_rule_and_operator_pin():
    data = history()
    with pytest.raises(ValueError):
        area.learn(data, ev.digest("wrong history"))
    data["rule"]["threshold"] = "1.04"
    with pytest.raises(ValueError):
        area.learn(data, data["proof"])
    reseal(data)
    with pytest.raises(ValueError):
        area.learn(data, data["proof"])


def test_trial_binds_new_family_rule_version_parent_and_log():
    p = journal.snap(0)
    t = trial(p)
    t.validate(p)
    for change in (dict(parent=ev.digest(journal.snap(1))), dict(source=ev.digest("other")),
                   dict(log=PARENT_LOG+b"\n"), dict(family="sUPPOrt:2"), dict(family=""),
                   dict(expected=ev.digest("version"))):
        with pytest.raises(ValueError):
            replace(t, **change).validate(p)
    for change in (dict(allow_delivery=True), dict(enabled=False), dict(key=journal.B),
                   dict(rule=ev.digest("other")), dict(support=t.version["support"][:3])):
        v = dict(t.version, **change)
        reseal(v)
        with pytest.raises(ValueError):
            replace(t, version=v, expected=v["proof"]).validate(p)


def flow(index, start):
    return dict(journal.call("flow"), cpu=4., wait_cpu=4., meter_cpu=.125,
                pid=index+20, reaped=1, orphan_failures=0, reason="exit",
                limit_s=600., begin=start, end=start+1., root_rc=0, sha256=ev.digest(["log", index]))


def lineage(stages):
    return dict(enforced=True, from_stage="route", design="top", platform="asap7",
                flow_variant="case", no_clean=False, violations=[], reused_stages=STAGES[:],
                parent_lineage={k: dict(verified=True, artifact=q["artifact"], parent_run=q["run_tag"],
                                        sha256=q["sha256"], parent_sha256=q["sha256"])
                                for k, q in stages.items()})


def receipt(tmp_path, stop):
    opts = structural.operator(journal.env(tmp_path))
    ticket = journal.begin(control.Controller(opts))
    p = ticket.parent
    t = trial(p)
    t.validate(p)
    if stop:
        r = {}
        ticket.bind(r)
        r.update(status="forecast_stop", key=A, source=t.parent, period=125., pins="both")
        calls = []
    else:
        r, kw = journal.completion(ticket)
        calls = [flow(1, 3.)] + kw["calls"][1:]
    calls.insert(0, flow(0, 1.))
    stages = {k: dict(run_tag="RUN_preview", artifact=f"{i}_{k}.odb", sha256=ev.digest(k))
              for i, k in enumerate(STAGES, 1)}
    preview = area.guards.seal(
        version=t.expected, rule=ev.digest(area.RULE), parent=t.parent, parent_log=t.source,
        charge=ev.digest(calls[0]), child_log=calls[0]["sha256"], run="RUN_preview", stages=stages,
        mapped=ev.digest("candidate"), top="top", variant="case", measured=signal(stop),
        stop=stop, decision_time=2.5)
    r.update(split86=t.expected, area86=preview)
    if not stop:
        r["route86"] = area.guards.seal(run="RUN_new", lineage=lineage(stages), preview=preview["proof"])
    return ticket, r, calls


def cost(calls):
    return sum(c["cpu"] + c.get("meter_cpu", 0.) for c in calls)


def replay(ticket, r, calls, *, apply=False, restored=True):
    return control.outcome(ticket.parent, 125., ticket.key, r, calls, restored=restored, apply=apply)


@pytest.mark.parametrize("stop", [True, False])
def test_full_charge_once_with_replay_only_final_results_can_vote(tmp_path, stop):
    t, r, calls = receipt(tmp_path, stop)
    assert area.contract(t.parent, r, calls, False) == int(not stop)
    verdict = replay(t, r, calls)
    if stop:
        assert verdict == ("forecast_stop", None, None)
    else:
        assert verdict[0] == "accepted"
    args = dict(restored=True, receipt=ev.digest(r), calls=calls, cpu_s=cost(calls))
    # Even the small per-command meter overhead must be paid, including CTS.
    with pytest.raises(ValueError, match="unpaid"):
        t.finish(r, **dict(args, cpu_s=sum(c["cpu"] for c in calls)))
    paid = t.finish(r, **args)
    assert paid == t.finish(r, **args)
    assert paid["on_time"] and paid["usable"] is (not stop)
    assert t.controller.audit() == dict(trials=1, pending=0, usable=int(not stop),
                                        commands=len(calls), unknown_costs=0, cpu_s=cost(calls))
    later = control.Controller(dict(t.controller.opts, batch=2))
    assert len(later.history()) == int(not stop)
    assert journal.begin(later, 1).key == (A if stop else journal.B)


@pytest.mark.parametrize("change", [dict(status="failed", error="late error"), dict(candidate={}),
                                    dict(route86={}), dict(status="eligible"), dict(applied=True),
                                    dict(error="error after decision")])
def test_stop_never_yields_failure_vote_or_delivery(tmp_path, change):
    t, r, calls = receipt(tmp_path, True)
    r.update(change)
    with pytest.raises(ValueError):
        t.finish(r, calls=calls, cpu_s=cost(calls), receipt=ev.digest(r), restored=True)
    assert t.controller.audit()["usable"] == 0


def test_shadow_only_and_no_extra_commands_after_veto(tmp_path):
    t, r, calls = receipt(tmp_path, True)
    with pytest.raises(ValueError):
        replay(t, r, calls, apply=True)
    with pytest.raises(ValueError):
        replay(t, dict(r, applied=True), calls, apply=True, restored=False)
    with pytest.raises(ValueError):
        replay(t, r, calls + [flow(1, 4.)])
    with pytest.raises(ValueError):
        replay(t, r, [])
    with pytest.raises(ValueError):
        replay(t, dict(r, split86=ev.digest("other")), calls)


@pytest.mark.parametrize("what", ["id", "log", "time", "root_exit", "declared_stop",
                                  "parent", "wrong_run", "wrong_artifact", "parent_stage", "mapping",
                                  "previous_run", "clock", "sdc", "no_recheck", "route_exit"])
def test_resealed_evidence_cannot_substitute_checkpoint_or_clock(tmp_path, what):
    t, r, calls = receipt(tmp_path, False)
    preview, route = r["area86"], r["route86"]
    if what == "id":
        calls[0]["command_id"] = "e"*32
    elif what == "log":
        preview["child_log"] = ev.digest("unrelated")
    elif what == "time":
        preview["decision_time"] = calls[1]["begin"] + .1
    elif what == "root_exit":
        calls[0]["root_rc"] = 4
        preview["charge"] = ev.digest(calls[0])
    elif what == "declared_stop":
        preview["measured"]["warn"] = True
        preview["stop"] = True
    elif what == "parent":
        preview["parent"] = ev.digest("other")
    elif what in ("wrong_run", "wrong_artifact"):
        preview["stages"]["cts"].update(dict(run_tag="RUN_other") if what == "wrong_run"
                                         else dict(artifact="4_foreign.odb"))
        route["lineage"] = lineage(preview["stages"])
    elif what == "parent_stage":
        route["lineage"]["parent_lineage"]["cts"]["parent_sha256"] = ev.digest("foreign")
    elif what == "mapping":
        preview["mapped"] = ev.digest("other")
    elif what == "previous_run":
        route["run"] = preview["run"]
    elif what == "clock":
        r["candidate_clock"]["period_ps"] += 1.
    elif what == "sdc":
        r["candidate"]["sdc"] = ev.digest("changed")
        r["audit"]["source"] = ev.digest(r["candidate"])
    elif what == "no_recheck":
        calls.pop()
    elif what == "route_exit":
        calls[1]["root_rc"] = 4
    reseal(preview)
    route["preview"] = preview["proof"]
    reseal(route)
    with pytest.raises(ValueError):
        replay(t, r, calls)


@pytest.mark.parametrize("change", [dict(key=journal.B), dict(pins="auto"), dict(apply=True),
                                    dict(record={"search": {}}), dict(lab65=True), dict(preview86={})])
def test_structural_entry_refuses_scope_expansion_before_invocation(design, monkeypatch, change):
    monkeypatch.setattr(structural.port.native, "site", lambda: pytest.fail("reached site"))
    args = dict(key=A, pins="both", deadline=time.monotonic()+60, preview86=trial(design.parent))
    with pytest.raises(ValueError, match="shadow-only"):
        structural.execute(None, "job", "top", design.path, **dict(args, **change))


def preview_tree(path):
    step = physical.write_run(path, "RUN_preview", A)
    physical.put(step/"run-meta.json", dict(make_status=0, finish_completed=False,
                  run_tag=step.name, flow_variant=path.name, platform="asap7", design_name="top"))
    physical.put(step/"stage_log.jsonl", "".join(json.dumps(dict(stage=s, status=0))+"\n" for s in STAGES))
    items = {}
    for i, stage in enumerate(STAGES, 1):
        name = f"{i}_{stage}.odb"
        digest = physical.put(step/"results"/name, f"mock {stage} odb")
        items[stage] = dict(stage=stage, status=0, run_tag=step.name, artifact=name,
                            platform="asap7", design="top", flow_variant=path.name, sha256=digest)
    physical.put(step/"stage_artifact_manifest.jsonl", "".join(json.dumps(v)+"\n" for v in items.values()))
    return step, items


def run_synthetic(design, monkeypatch, tmp_path, *, stop, mutation=None):
    pipe = SimpleNamespace(row={"calls": []}, out=tmp_path)
    calls = pipe.row["calls"]
    t = trial(design.parent)
    ledger = control.Controller(structural.operator(journal.env(tmp_path, parents=[design.parent])))
    ticket = journal.begin(ledger, parent=design.parent)
    record = {}
    ticket.bind(record)

    def invoke(pipe, jid, name, path, deadline, stage, flags):
        assert (jid, name, path, stage) == ("job", "top", design.path, "flow")
        index = len(calls)
        assert index == 0 or (not stop and index == 1)
        c = flow(index, time.time()-2. if not index else time.time())
        log = tmp_path/f"worker{index}.log"
        c.update(log=str(log), sha256=physical.put(log, "synthetic command"))
        calls.append(c)
        if not index:
            assert flags == {"ORFS_STAGES": "synth floorplan place cts"}
            pipe.step, pipe.stages = preview_tree(path)
            if mutation in ("constraint.sdc", "config.mk", "rsi55.tcl", "rsi55.lef"):
                physical.put(path/"constraints"/mutation, "changed")
            if mutation == "before_route":
                physical.put(pipe.step/"results/4_cts.odb", "stale")
            return
        assert flags["FROM_STAGE"] == "route" and flags["R2G_RESUME_LINEAGE_ENFORCE"] == "1"
        assert json.loads((tmp_path/"preview86.json").read_text()) == record["area86"]
        run = physical.write_run(path, "RUN_new", A)
        if mutation != "netlist":
            physical.put(run/"results/1_2_yosys.v", (pipe.step/"results/1_2_yosys.v").read_text())
        meta = lineage(pipe.stages)
        if mutation == "ancestry":
            meta["parent_lineage"]["cts"]["parent_run"] = "RUN_old"
        if mutation == "after_route":
            physical.put(pipe.step/"results/4_cts.odb", "changed")
        if mutation == "after_sdc":
            physical.put(path/"constraints/constraint.sdc", "set _per 135\n")
        if mutation == "error":
            c.update(root_rc=12, rc=12)
            raise ValueError("failed route")
        physical.put(run/"resume_meta.json", meta)
        physical.put(run/"stage_log.jsonl", "".join(json.dumps(dict(stage=s, status=0))+"\n"
                                                     for s in ["route", "finish"]))

    def screen(run, base, parent):
        assert not stop and mutation is None
        metrics = dict(parent["metrics"], area=2*parent["metrics"]["area"])
        observed = {k: v for k, v in metrics.items()
                    if k.startswith(("hold_", "setup_")) or k in ("area", "power", "leakage")}
        risks = sorted(set(structural.port.joint.timing_risks(parent["metrics"], observed)))
        assert risks
        return dict(run=run.name, sta=ev.digest("physical screen"), observed=observed, risks=risks)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected execution beyond screen")

    monkeypatch.setattr(structural.port, "invoke", invoke)
    monkeypatch.setattr(structural.port.native, "_screen_timing", screen)
    monkeypatch.setattr(structural, "prove", forbidden)
    monkeypatch.setattr(structural, "checked_signoff", forbidden)
    monkeypatch.setattr(structural.port, "crosscheck", forbidden)
    monkeypatch.setattr(area, "forecast", lambda parent, raw: signal(stop))
    result = structural.execute(pipe, "job", "top", design.path, key=A, pins="both",
                                deadline=ticket.deadline, record=record, preview86=t)
    assert result is record and result["applied"] is False and "candidate" not in result
    assert design.cfg.read_bytes() == design.original
    assert design.cfg.with_name("constraint.sdc").read_text() == "set _per 125\n"
    assert design.pointer.read_text() == "RUN_old"
    assert set((design.path/"backend").glob("RUN_*")) == {design.base}
    return ticket, result, calls


@pytest.mark.parametrize("stop", [True, False])
def test_real_transaction_quarantines_preview_and_restores_parent(design, monkeypatch, tmp_path, stop):
    t, r, calls = run_synthetic(design, monkeypatch, tmp_path, stop=stop)
    assert [c["stage"] for c in calls] == ["flow"]*(1 if stop else 2)
    assert r["status"] == ("forecast_stop" if stop else "screened")
    assert json.loads((tmp_path/"preview86.json").read_text()) == r["area86"]
    paid = t.finish(r, calls=calls, cpu_s=cost(calls), restored=True, receipt=ev.digest(r))
    assert paid["usable"] is (not stop)
    assert t.controller.audit()["cpu_s"] == cost(calls)


@pytest.mark.parametrize("change", ["constraint.sdc", "config.mk", "rsi55.tcl", "rsi55.lef",
                                    "before_route", "after_route", "ancestry", "after_sdc",
                                    "netlist", "error"])
def test_input_or_checkpoint_drift_fails_and_all_attempts_are_charged(design, monkeypatch, tmp_path, change):
    t, r, calls = run_synthetic(design, monkeypatch, tmp_path, stop=False, mutation=change)
    assert r["status"] == "failed" and r["error"]
    assert len(calls) == (2 if change in ("after_route", "ancestry", "after_sdc", "netlist", "error") else 1)
    assert "route86" not in r
    paid = t.finish(r, calls=calls, cpu_s=cost(calls), restored=True, receipt=ev.digest(r))
    assert paid["status"] == "failed" and paid["gain"] is None
    assert t.controller.audit()["cpu_s"] == cost(calls)


def test_unknown_measurement_must_finish_the_full_flow(tmp_path):
    t, r, calls = receipt(tmp_path, False)
    preview, route = r["area86"], r["route86"]
    preview["measured"].update(initial_um2=None, warn=None, ratios=None)
    reseal(preview)
    route["preview"] = preview["proof"]
    reseal(route)
    assert replay(t, r, calls)[0] == "accepted"
    with pytest.raises(ValueError):
        replay(t, r, calls[:1])


@pytest.mark.parametrize("mutation", ["same_command", "unpaid", "wait_mismatch", "unfinished"])
def test_invalid_charges_cannot_enter_history(tmp_path, mutation):
    t, r, calls = receipt(tmp_path, False)
    price = cost(calls)
    if mutation == "same_command":
        calls[1]["command_id"] = calls[0]["command_id"]
    elif mutation == "unpaid":
        price -= calls[0]["cpu"]
    elif mutation == "wait_mismatch":
        calls[1]["wait_cpu"] += 1.
    else:
        calls[1]["complete"] = False
    with pytest.raises(ValueError):
        t.finish(r, calls=calls, cpu_s=price, receipt=ev.digest(r), restored=True)
    assert t.controller.audit()["pending"] == 1 and t.controller.history() == []


def test_stop_without_protocol_cannot_be_a_failure_vote(tmp_path):
    ticket,r,calls=receipt(tmp_path,True)
    r.pop("split86")
    r.update(status="failed",error="missing metadata")
    with pytest.raises(ValueError):
        replay(ticket,r,calls)


def test_hidden_alarm_cannot_become_abstention(tmp_path):
    ticket,r,calls=receipt(tmp_path,False)
    a=r["area86"]
    a["measured"].update(initial_um2=dict(ifp="111",cts="107"),ratios=None,warn=None)
    reseal(a)
    r["route86"]["preview"]=a["proof"]
    reseal(r["route86"])
    with pytest.raises(ValueError):
        replay(ticket,r,calls)


def test_interrupt_includes_observer_once(tmp_path):
    ticket,r,calls=receipt(tmp_path,True)
    price=ticket.interrupt(r,calls)
    assert price["cpu_s"]==price["observed_cpu_s"]==4.125
    assert price["usable"] is False
