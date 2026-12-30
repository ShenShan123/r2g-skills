"""Synthetic purchase and safety tests with R30 signed development fixtures."""
from copy import deepcopy

import pytest

from r2g_agent import (harness_forge as forge, harness_joint as joint, harness_lab as lab,
                       harness_proposal30 as proposal, rsi_evidence as ev)
from test_conditions30 import case, cases
from test_forge27 import lab_db
from test_rescue29 import _metrics, _row, _seal


def never(*args):
    pytest.fail("unexpected purchase")


@pytest.fixture
def trial(cases, lab_db):
    _, projects = cases
    p, ct, _ = case(projects[0])
    split = lab_db[0]

    def run(execute=never, **options):
        args = dict(split=split, limit=60, budget=120, execute=execute)
        args.update(options)
        return joint.run(p, ct, **args)
    return p, ct, run


def answer(payload, code="S01050E"):
    symbols = iter(code)
    _, program = proposal.generate(lambda allowed: next(symbols))
    return dict(model="stub", request=payload["request"],
                prompt=ev.digest([proposal.SYSTEM, proposal.prompt(payload)]),
                code=code, program=program, prefill=40, tokens=40+len(code), seconds=.5)


def test_plan_uses_only_paid_prefix_and_eligibility(trial, lab_db):
    p, ct, _ = trial
    basic = {k:p[k] for k in ("scope", "case", "family_hash", "origin")}
    assert joint.root_order(basic, start="timing") == ["timing", "drc", "joint"]
    assert joint.root_order(basic, start="joint", history=joint.History())[0] == "joint"
    full = joint.plan(p, ct, split=lab_db[0])
    p["slots"] = [{k:p["slots"][0][k] for k in ("recipes", "passed", "valid")}, object()]
    assert joint.plan(p, ct, split=lab_db[0]) == full
    p["aliases"] = ["duplicate"]
    with pytest.raises(ValueError):
        joint.plan(p, ct, split=lab_db[0])


@pytest.mark.parametrize("symptom", ["tns_only", "wns_only", "both", "endpoints"])
def test_setup_loss_may_continue_but_is_never_the_fallback(cases, lab_db, symptom):
    p, ct, _ = case(cases[1][0], symptom)
    def execute(action, program, limit):
        return _row(ct, action, program, None)
    result = joint.run(p, ct, split=lab_db[0], execute=execute, budget=500)
    assert [e["reason"] for e in result["events"]] == ["failed", "failed"]
    assert result["previous"] == result["selected"] == p["receipt"]
    assert result["spent"] == 60 and result["score"] == result["improvement"] == 0
    assert not result["promotion_authorized"]


@pytest.mark.parametrize("symptom", ["safe", "hold", "leakage", "drc"])
def test_no_recovery_for_unrelated_conditions(cases, lab_db, symptom):
    p, ct, _ = case(cases[1][0], symptom, kind="light")
    result = joint.run(p, ct, split=lab_db[0], execute=never, provider=never,
                       model="stub", budget=1000)
    keep = ct if symptom == "safe" else p
    assert result["selected"] == result["previous"] == keep["receipt"]
    assert result["events"] == [] and result["spent"] == 0 and result["bill"] is None


def test_protect_existing_eco_and_ignore_weaker_prior(trial):
    p, ct, run = trial
    _, _, kept = case(p, score=-40)
    other = _row(ct, "weak", kept["program"], _metrics(p["case"], "weak", -80))
    result = run(prior=[kept, other])
    assert result["selected"] == result["previous"] == kept["receipt"]
    assert result["score"] == result["protected_score"] == ev.grade(lab.baseline(p), kept["metrics"])
    assert result["improvement"] == 0 and not result["events"]


@pytest.mark.parametrize("field,change", [
    ("setup_wns", dict(setup_wns=-30)),
    ("setup_violating_endpoints", dict(setup_violating_endpoints=12)),
    ("hold_tns", dict(hold_tns=-5, hold_wns=-3, hold_violating_endpoints=2)),
    ("drc", dict(drc_violations=1, drc_rules={"M5.S":1})),
    ("drc_rule", dict(drc_violations=1, drc_rules={"M7.X":1})),
    ("area", dict(area=1.051)), ("power", dict(power=1.051)), ("leakage", dict(leakage=1.051)),
])
def test_score_cannot_buy_a_safety_regression(trial, field, change):
    p, _, _ = trial
    original = lab.baseline(p)
    protected = _metrics(p["case"], "kept", -60, setup_violating_endpoints=10)
    candidate = _metrics(p["case"], "new", -35, setup_violating_endpoints=10)
    candidate.update(change)
    result = joint.compare(original, protected, candidate)
    assert not result["accepted"] and field in result["risks"] and result["gain"] == 0


def test_both_ppa_floors_and_strict_score(trial):
    p, ct, _ = trial
    original = lab.baseline(p)
    protected = _metrics(p["case"], "kept", -60, power=.9, area=1.05)
    candidate = _metrics(p["case"], "new", -35, power=.95, area=1.06)
    assert joint.compare(original, protected, candidate)["risks"] == ["area", "power"]
    equal = _metrics(p["case"], "equal", -60, power=.9)
    assert joint.compare(original, protected, equal)["risks"] == ["no_gain"]
    closed = _metrics(p["case"], "closed", 0, area=1.05, power=.9)
    result = joint.compare(original, protected, closed)
    assert result["closed"] and result["accepted"] and result["gain"] > 0
    with pytest.raises(ValueError, match="unsafe incumbent"):
        joint.compare(original, ct["metrics"], closed)
    for field in ("gds", "report"):
        for old in (original, protected):
            copy = dict(closed, **{field:old[field]})
            assert joint.compare(original, protected, copy)["risks"] == ["unchanged_proof"]


def test_first_success_stops_before_seeing_second_cost_or_outcome(trial):
    p, ct, run = trial
    def execute(action, program, limit):
        assert action == "light" and limit == 60 and program == forge.build([["setup", 1, 50]])
        return _row(ct, "one", program, _metrics(p["case"], "after"), seconds=17)
    result = run(execute, order="light")
    assert len(result["events"]) == 1 and result["id"] == "one"
    assert result["spent"] == 17 and result["remaining"] == 103 and result["bill"] is None


def test_distinct_action_labels_cannot_buy_same_program_twice(cases, lab_db):
    p, ct, _ = case(cases[1][0], "endpoints", extra={
        "setup_tns":-20, "setup_wns":-2, "setup_violating_endpoints":20})
    assert forge.synthesize(ct["metrics"]) == forge.build([["setup", 1, 50]])
    def execute(action, program, limit):
        assert action == "default"
        return _row(ct, "failure", program, None)
    result = joint.run(p, ct, split=lab_db[0], execute=execute, budget=500)
    assert result["spent"] == 30 and len(result["events"]) == 1


@pytest.mark.parametrize("second,reason", [(-50, "protected_result"), (-20, "improved")])
def test_optional_second_job_contributes_only_the_increment(trial, second, reason):
    p, ct, run = trial
    def execute(action, program, limit):
        score = -40 if action == "default" else second
        return _row(ct, action, program, _metrics(p["case"], action, score))
    result = run(execute, stop=False)
    first, last = result["events"]
    assert first["reason"] == "improved" and last["reason"] == reason
    assert result["selected"] == (last if second == -20 else first)["receipt"]
    assert last["gain"] == last["comparison"]["gain"]
    assert first["gain"] + last["gain"] == pytest.approx(result["improvement"])


@pytest.mark.parametrize("kwargs", [dict(budget=59), dict(max_jobs=0)])
def test_no_model_or_execution_without_a_fully_reserved_slot(trial, kwargs):
    _, _, run = trial
    result = run(provider=never, model="stub", **kwargs)
    assert result["bill"] is None and not result["events"] and not result["spent"]


@pytest.mark.parametrize("seconds,reason,overrun", [(60,"improved",0), (67,"timeout",7)])
def test_late_result_pays_full_cost_and_cannot_replace_original(trial, seconds, reason, overrun):
    p, ct, run = trial
    def execute(action, program, limit):
        return _row(ct, action, program, _metrics(p["case"], "closed", 0), seconds=seconds)
    result = run(execute, budget=60)
    event, = result["events"]
    assert result["spent"] == seconds and result["overrun"] == overrun and result["remaining"] == 0
    assert event["reason"] == reason
    if overrun:
        assert result["selected"] == p["receipt"] and not result["closed"]
        assert event["comparison"] is None and not event["gain"]
    else:
        assert result["closed"] and result["selected"] == event["receipt"]


def test_unspent_reserve_reused_only_when_full_timeout_fits(trial):
    _, ct, run = trial
    def execute(action, program, limit):
        return _row(ct, action, program, None, seconds=15)
    assert len(run(execute, budget=74)["events"]) == 1
    assert len(run(execute, budget=75)["events"]) == 2


def test_optional_model_billed_once_and_deduplicated(trial):
    p, ct, run = trial
    def provide(payload):
        assert payload == proposal.task(lab.baseline(p), ct["metrics"])
        return answer(payload)
    def execute(action, program, limit):
        return _row(ct, action, program, None)
    result = run(execute, provider=provide, model="stub", max_jobs=3, budget=200)
    assert [e["action"] for e in result["events"]] == ["model", "default"]
    assert result["bill"]["tokens"] == 47 and result["bill"]["seconds"] == .5
    assert result["spent"] == 60 and result["selected"] == p["receipt"]
    result = run(execute, provider=never, model="stub", token_cap=1035)
    assert result["bill"] is None and result["events"][0]["action"] == "default"


@pytest.mark.parametrize("change", [dict(tokens=1), dict(model="other"), dict(request=ev.digest(0))])
def test_model_drift_blocks_eda(trial, change):
    _, _, run = trial
    with pytest.raises(ValueError):
        run(provider=lambda task:dict(answer(task), **change), model="stub")


@pytest.mark.parametrize("change", [dict(id="original"), dict(seconds=-1),
                                    dict(control=ev.digest(1)), dict(binding={"ckpt":ev.digest(1)}),
                                    dict(program=forge.build([["setup", 1, 1]]))])
def test_signed_intervention_drift_is_rejected(trial, change):
    p, ct, run = trial
    def execute(action, program, limit):
        row = _row(ct, action, program, _metrics(p["case"], "changed"))
        return _seal(row, **change)
    with pytest.raises(ValueError):
        run(execute)


def test_history_ignores_related_and_out_of_scope_and_counts_failed_seconds(cases, lab_db):
    _, (p, q, r, *_) = cases
    history = joint.History()
    history.add(p, "timing", gain=.8, seconds=50)
    history.add(p, "drc", gain=0., seconds=50)
    assert joint.root_order(q, history=history) == ["timing", "joint", "drc"]
    for same in [p, dict(q, origin=deepcopy(p["origin"])), dict(q, family_hash=p["family_hash"])]:
        assert joint.root_order(same, history=history) == joint.root_order(same)
        with pytest.raises(ValueError, match="repeated source"):
            history.add(same, "timing", gain=.9, seconds=40)
    assert joint.root_order(dict(q, scope=ev.digest("other")), history=history)[0] == "drc"
    history.add(q, "default", gain=.6, seconds=300)
    history.add(q, "light", gain=.5, seconds=30)
    _, ct, _ = case(r)
    plan = joint.plan(r, ct, split=lab_db[0], history=history)
    assert plan["estimates"]["light"] > plan["estimates"]["default"]
    assert plan["jobs"][0]["action"] == "light"


def test_unconfirmed_memory_affects_only_validation_until_cross_checked(cases, lab_db):
    memory, (donor, challenge, target, *_) = cases
    assert memory.observe(*case(donor, kind="light"))
    def first(validation):
        return joint.plan(*case(target)[:2], split=lab_db[0], memory=memory,
                          validation=validation)["jobs"][0]
    assert first(False)["action"] == "default"
    assert first(True)["action"] == "light" and first(True)["support"] == "challenge"
    assert memory.observe(*case(challenge, kind="light"), phase="challenge")
    assert first(False)["action"] == "light" and first(False)["support"] == "supported"


@pytest.fixture
def roots(trial):
    p, ct, _ = trial
    p["baseline"]["sdc"] = ev.digest("clock")
    for i, slot in enumerate(p["slots"]):
        slot.update(effective_recipes=slot["recipes"][:], sdc=p["baseline"]["sdc"],
                    gds=ev.digest([i,0,"arm"]), report=ev.digest([i,1,"arm"]),
                    ppa=dict(area=1, power=1, leakage=2))
    return p, ct


def test_root_report_keeps_negative_evidence_and_missing_siblings(roots):
    p, ct = roots
    table = joint.report_roots(p, ct)
    assert table["drc"]["receipt"] == ct["receipt"] and "setup_tns" in table["drc"]["risks"]
    assert "drc" in table["timing"]["risks"]
    assert table["joint"]["leakage_ratio"] == 2 and table["joint"]["risks"] == ["leakage"]
    p["slots"].pop()
    assert joint.report_roots(p, ct)["timing"] is None
    p["slots"].append(deepcopy(p["slots"][0]))
    with pytest.raises(ValueError, match="duplicate root"):
        joint.report_roots(p, ct)


@pytest.mark.parametrize("change", [dict(score=.123), dict(sdc=ev.digest("changed")),
                                    dict(parent="child"), dict(recipes=[]), dict(abnormal=["x"]),
                                    dict(passed=False), dict(seconds=0), dict(control=True)])
def test_root_measurement_drift(roots, change):
    p, _ = roots
    p["slots"][0].update(change)
    with pytest.raises(ValueError):
        joint.root_metrics(p, p["slots"][0])
