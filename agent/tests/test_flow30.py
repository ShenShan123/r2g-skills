"""R30 cold-start purchases, cross-branch retention and conditional script reuse."""
import re

import pytest

from r2g_agent import (harness_forge as forge, harness_joint as joint, harness_lab as lab,
                       rsi_evidence as ev)
from test_conditions30 import case, cases
from test_forge27 import lab_db
from test_joint30 import answer, never, roots, trial
from test_rescue29 import _metrics, _row, _seal


@pytest.fixture
def flow(roots, lab_db):
    p, ct = roots
    receipts = {"drc":ct, "timing":p["slots"][1], "joint":p["slots"][0]}
    paid = []

    def purchase(action, recipes, limit):
        assert recipes == joint.ROOT_ACTIONS[action] and limit == 60
        paid.append(action)
        return receipts[action]

    def run(**options):
        args = dict(split=lab_db[0], purchase=purchase, execute=never, budget=400, limit=60)
        args.update(options)
        return joint.run_flow(p, **args)

    return p, receipts, paid, run


def timing_win(p, slot):
    slot["metrics"].update(drc_violations=0, drc_rules={}, setup_tns=-70, setup_wns=-15)
    slot["score"] = ev.grade(lab.baseline(p), slot["metrics"])
    slot["ppa"]["leakage"] = 1


def test_global_floor_survives_a_locally_better_but_rejected_continuation(flow):
    p, receipts, paid, run = flow
    timing_win(p, receipts["timing"])

    def execute(action, program, limit):
        assert paid == ["timing", "drc"] and limit == 60
        # First wins on TNS alone but loses to timing's WNS. Second beats
        # timing on both, although it looks weaker than the rejected first.
        tns, wns = {"default":(-20,-20), "light":(-40,-10)}[action]
        return _row(receipts["drc"], action, program,
                    _metrics(p["case"], action, tns, setup_wns=wns))

    result = run(start="timing", stop=False, execute=execute)
    timing, drc, first, second, last = result["events"]
    assert paid == ["timing", "drc", "joint"]
    assert timing["reason"] == "improved" and drc["reason"] == last["reason"] == "rejected"
    assert first["reason"] == "protected_result" and not first["gain"]
    assert first["comparison"]["risks"] == ["setup_wns"]
    assert second["reason"] == "improved" and second["gain"] == pytest.approx(.165)
    assert result["selected"] == second["receipt"] and result["score"] == pytest.approx(.78)
    assert result["spent"] == 122 and not result["promotion_authorized"]


def test_history_drives_first_purchase_and_stop_prevents_lookahead(flow, cases):
    p, receipts, paid, run = flow
    timing_win(p, receipts["timing"])
    history = joint.History()
    history.add(cases[1][1], "timing", gain=.75, seconds=20)
    result = run(history=history)
    assert paid == ["timing"] and result["order"][0] == "timing"
    assert result["spent"] == 10 and result["selected"] == receipts["timing"]["report"]


@pytest.mark.parametrize("start", ["timing", "joint", "drc"])
def test_missing_first_arm_censors_without_free_fallback(flow, start):
    p, receipts, paid, run = flow
    receipts[start] = None
    result = run(start=start)
    assert paid == [start] and result["missing"] == start
    assert result["selected"] == p["receipt"] and result["spent"] == 0
    assert result["events"] == []


def test_missing_later_arm_keeps_sunk_cost_and_prior_win(flow):
    p, receipts, paid, run = flow
    timing_win(p, receipts["timing"])
    receipts["drc"] = None
    result = run(start="timing", stop=False)
    assert paid == ["timing", "drc"] and result["missing"] == "drc"
    assert result["spent"] == 10 and result["selected"] == receipts["timing"]["report"]


@pytest.mark.parametrize("budget,expected", [(59, []), (60, ["drc"]), (101, ["drc"]),
                                             (102, ["drc","timing"]), (112, ["drc","timing","joint"])])
def test_reserve_before_each_cold_purchase(flow, budget, expected):
    p, receipts, paid, run = flow
    result = run(budget=budget, max_jobs=0)
    assert paid == expected and result["missing"] is None
    assert result["selected"] == p["receipt"]
    assert result["spent"] == sum(receipts[k]["seconds"] for k in expected)
    assert result["remaining"] == budget-result["spent"]


def test_timeout_of_safe_sibling_cannot_replace_original(flow):
    p, receipts, paid, run = flow
    timing_win(p, receipts["timing"])
    receipts["timing"]["seconds"] = 61
    result = run(start="timing", budget=60)
    event, = result["events"]
    assert event["reason"] == "timeout" and event["comparison"] is None
    assert result["selected"] == p["receipt"] and paid == ["timing"]
    assert result["spent"] == 61 and result["overrun"] == 1 and result["remaining"] == 0


def test_late_metal_prefix_cannot_launch_continuation(flow):
    p, receipts, paid, run = flow
    receipts["drc"] = _seal(receipts["drc"], seconds=61)
    result = run()
    assert paid == ["drc", "timing", "joint"] and result["spent"] == 81
    assert result["selected"] == p["receipt"] and result["events"][0]["reason"] == "timeout"


def test_late_eco_charges_entire_flow_and_stops_if_reserve_exhausted(flow):
    p, receipts, paid, run = flow
    def execute(action, program, limit):
        return _row(receipts["drc"], action, program, _metrics(p["case"], "late", 0), seconds=68)
    result = run(budget=102, execute=execute)
    assert [e["reason"] for e in result["events"]] == ["rejected", "timeout"]
    assert paid == ["drc"] and result["spent"] == 110 and result["overrun"] == 8
    assert result["selected"] == p["receipt"] and not result["closed"]


def test_closed_eco_stops_even_when_exploring(flow):
    p, receipts, paid, run = flow
    def execute(action, program, limit):
        return _row(receipts["drc"], action, program, _metrics(p["case"], "closed", 0))
    result = run(execute=execute, max_jobs=1, stop=False)
    assert paid == ["drc"] and result["spent"] == 72 and result["closed"]
    assert result["selected"] == result["events"][-1]["receipt"] and result["score"] == 1.


def test_reject_a_real_receipt_for_another_root(flow):
    _, receipts, _, run = flow
    receipts["joint"] = receipts["timing"]
    with pytest.raises(ValueError, match="wrong root branch"):
        run(start="joint")


@pytest.mark.parametrize("options", [dict(budget=-1), dict(budget=float("nan")), dict(limit=True),
                                     dict(start="missing"), dict(max_jobs=3), dict(validation=1)])
def test_invalid_cold_settings_never_buy(flow, options):
    _, _, paid, run = flow
    with pytest.raises(ValueError):
        run(**options)
    assert not paid


@pytest.mark.parametrize("limit,seconds,retain", [(600,241,True), (60,60,True), (60,61,False)])
def test_prior_uses_requested_cutoff_not_implicit_240(trial, limit, seconds, retain):
    p, ct, run = trial
    prior = _seal(case(p)[2], seconds=seconds)
    result = run(limit=limit, prior=[prior], max_jobs=0)
    assert result["selected"] == (prior if retain else p)["receipt"]
    assert result["spent"] == 0


@pytest.mark.parametrize("reserved", ["original", "control"])
def test_prior_cannot_impersonate_a_reserved_id(trial, reserved):
    p, _, run = trial
    with pytest.raises(ValueError):
        run(prior=[_seal(case(p)[2], id=reserved)])


def test_memory_and_execution_deadlines_must_match(trial, cases):
    _, _, run = trial
    with pytest.raises(ValueError, match="deadline"):
        run(memory=cases[0])


def test_model_generated_exact_script_can_be_challenged_then_reused(cases, lab_db):
    memory, (a, b, target, *_) = cases
    op = forge.build([["buffer",3], ["setup",7,36]])
    memory.observe(*case(a, kind=op))
    p, ct, _ = case(target)
    def jobs(**options):
        return joint.plan(p, ct, split=lab_db[0], memory=memory, **options)["jobs"]
    assert all(job["program"] != op for job in jobs())
    assert jobs(validation=True)[0]["program"] == op
    memory.observe(*case(b, kind=op), phase="challenge")
    def execute(action, program, limit):
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,32}", action) and program == op
        return _row(ct, action, program, _metrics(p["case"], "learned"))
    result = joint.run(p, ct, split=lab_db[0], memory=memory, execute=execute, budget=240)
    event, = result["events"]
    assert event["support"] == "supported" and event["reason"] == "improved"
    assert result["revision"] == memory.revision and result["selected"] == event["receipt"]


def test_veto_follows_failed_concrete_script_as_well_as_template(cases, lab_db):
    memory, (a, b, c, target, *_) = cases
    failed = case(a, score=None)
    exact = failed[2]["program"]
    memory.observe(*failed)
    for donor, phase in [(b,"discovery"), (c,"challenge")]:
        memory.observe(*case(donor, kind=exact, extra={"setup_wns":-17}), phase=phase)
    p, ct, default = case(target, extra={"setup_wns":-18})
    assert default["program"] != exact
    assert not memory.recommend(p, ct)
    assert {ev.digest(x) for x in memory.vetoes(p, ct)} == {
        ev.digest(default["program"]), ev.digest(exact)}
    plan = joint.plan(p, ct, split=lab_db[0], memory=memory)
    assert [job["action"] for job in plan["jobs"]] == ["light"]


def test_model_cannot_reintroduce_veto_but_is_billed(cases, lab_db):
    memory, (a, target, *_) = cases
    memory.observe(*case(a, kind="light", score=None))
    p, ct, _ = case(target)
    def execute(action, program, limit):
        assert action == "default" and program != forge.build([["setup",1,50]])
        return _row(ct, action, program, None)
    result = joint.run(p, ct, split=lab_db[0], execute=execute, memory=memory,
                       model="stub", provider=answer, budget=500)
    assert result["bill"]["vetoed"] and result["bill"]["tokens"] == 47
    assert result["spent"] == 30 and result["selected"] == p["receipt"]


def test_probe_requires_explicit_validation_and_a_new_parameterization(cases, lab_db):
    memory, (a, b, target, other, *_) = cases
    memory.observe(*case(a, score=None))
    memory.observe(*case(b, kind="light", score=None))
    args = dict(split=lab_db[0], memory=memory)
    p, ct, row = case(target, extra={"setup_wns":-17})
    assert not joint.plan(p, ct, **args)["jobs"]
    with pytest.raises(ValueError):
        joint.plan(p, ct, probe=True, **args)
    mode = dict(args, probe=True, validation=True)
    assert not joint.plan(*case(target)[:2], **mode)["jobs"]
    job, = joint.plan(p, ct, **mode)["jobs"]
    assert job["program"] == row["program"] and job["support"] == "diagnostic"
    memory.observe(*case(other, score=None, extra={"setup_wns":-22}))
    assert not joint.plan(p, ct, **mode)["jobs"]


def test_withdrawn_success_cannot_be_reactivated_by_probe(cases, lab_db):
    memory, (discovery, negative, light_failure, target, *_) = cases
    memory.observe(*case(discovery))
    memory.observe(*case(negative, score=None), phase="challenge")
    memory.observe(*case(light_failure, kind="light", score=None))
    p, ct, _ = case(target, extra={"setup_wns":-17})
    assert not joint.plan(p, ct, memory=memory, probe=True, validation=True, split=lab_db[0])["jobs"]
