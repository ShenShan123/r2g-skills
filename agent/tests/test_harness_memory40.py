"""R40 independent evidence, failure memory and bounded planning."""
from copy import deepcopy

import pytest

from r2g_agent import harness_memory40 as h, rsi_evidence as ev


def job(case, *, family=None, rtl=None, kind="result", attempt="1", **kwargs):
    key = "end" if kind == "result" else "B"
    identity = ["dev", case, case, attempt, kind, key]
    return dict(namespace="dev", job=case, case=case, attempt=attempt, family=family or case,
                kind=kind, key=key, evidence_id=ev.digest(identity), cells=300, version="v0",
                billable=kind == "result", seconds=10., cpu=12., hashes=rtl or [ev.digest(case)], **kwargs)


def diagnostic(**kwargs):
    return dict(dict(stage="route", mechanism="logic", symptom="rejected route", scope="ASAP7",
                     verdict="negative", avoidable_ceiling_s=3), **kwargs)


def assemble(*events):
    return h.organize(events, {x["evidence_id"]:diagnostic() for x in events})


def simple(n=2):
    data = assemble(*(job(f"c{i}") for i in range(n)))
    return next(iter(data["engineering"].values()))


def offer(group=None, **kw):
    options = dict(layer="scheduler", edit="test ranking", beneficiary="expensive failures",
                   exceptions="unknown inputs", expected="fewer rejections", controls=["baseline"],
                   stop="any missed improvement", cap_s=10.)
    return h.propose(group or simple(), **dict(options, **kw))


def test_only_one_charge_for_repeated_events_and_arms():
    base, side = job("A"), job("A", kind="arm")
    data = assemble(side, base, side, base)
    assert data["bill"] == dict(families=1, jobs=1, seconds=10, cpu=12)
    assert len(data["designs"]["A"]) == 2
    group, = data["engineering"].values()
    assert group["families"] == 1 and group["ceiling_s"] == 3
    assert h.admit(offer(group))["state"] == "local_only"
    assert not h.agenda(data)


def test_conflicting_replay_and_bad_ledger_identity_rejected():
    a = job("a")
    for changes in (dict(seconds=1), dict(job="other"), dict(cpu=float("nan")), dict(billable=False)):
        with pytest.raises(ValueError):
            assemble(a, dict(a, **changes))
    with pytest.raises(ValueError):
        assemble(job("b", kind="arm"))
    with pytest.raises(ValueError):
        h.organize([a], {"other":diagnostic()})


def test_overlapping_files_and_case_aliases_never_gain_extra_votes():
    x, y = ev.digest("x"), ev.digest("y")
    a, b = job("X", rtl=[x]), job("Y", rtl=[y])
    data = assemble(a, b, job("bridge", rtl=[x,y]), job("alt", family="y"))
    assert data["bill"]["jobs"] == 4 and data["bill"]["families"] == 1
    assert not h.agenda(data)


@pytest.mark.parametrize("error", ["timeout","license","missing_input","environment"])
def test_faults_remain_billable_and_separate(error):
    data = assemble(job("a", failure_kind=error), job("b"))
    assert data["bill"]["seconds"] == 20
    assert data["infrastructure"][0]["reason"] == error and not h.agenda(data)


def test_unknown_not_converted_to_zero_or_vote():
    data = assemble(dict(job("a"), cpu=None, hashes=[]), job("b"))
    assert data["bill"]["cpu"] is None and not h.agenda(data)
    a = job("bad")
    with pytest.raises(ValueError):
        h.organize([a], {a["evidence_id"]:diagnostic(avoidable_ceiling_s=11)})


def test_conflicts_preserved_and_quarantine_first():
    a, b, c = job("a"), job("b"), job("b", attempt="2")
    change = dict(receipt="sealed", version="v1", quarantine=True, lost_action="adaptive")
    data = h.organize([a,b,c], {a["evidence_id"]:diagnostic(), b["evidence_id"]:diagnostic(),
                               c["evidence_id"]:diagnostic(verdict="positive")}, changes=[change])
    queue = h.agenda(data, changed_dependencies=["model"])
    assert [i["kind"] for i in queue] == ["quarantine", "recheck", "investigate"]
    assert queue[0]["recover"] == "adaptive" and queue[-1]["caution"]
    assert next(iter(data["engineering"].values()))["conflicts"] == ["b"]


def test_repeated_measurement_cannot_reopen_identical_edit():
    a,b = job("a"),job("b")
    card = offer(next(iter(assemble(a,b)["engineering"].values())))
    retry = offer(next(iter(assemble(a,b,job("a",attempt="2"))["engineering"].values())))
    assert retry["digest"] != card["digest"] and retry["key"] == card["key"]
    assert h.admit(retry, previous=[card["key"]])["state"] == "duplicate"
    assert offer(new_scope="new binary")["key"] != offer()["key"]
    assert offer(simple(3))["key"] != offer()["key"]


@pytest.mark.parametrize("terms,state", [
    ({}, "no_budget"), ({"remaining_s":11}, "no_demand"),
    ({"remaining_s":10, "future":3}, "no_payback"),
    ({"remaining_s":11, "future":11, "savings_s":1, "audit_s":1}, "no_payback"),
    ({"remaining_s":10, "future":12, "savings_s":1, "audit_s":1}, "no_budget"),
    ({"remaining_s":11, "future":12, "savings_s":1, "audit_s":1}, "trial_eligible"),
    ({"remaining_s":11, "quality":True}, "trial_eligible")])
def test_trial_requires_budget_and_plausible_return(terms, state):
    decision = h.admit(offer(), **terms)
    assert decision["state"] == state and not decision["production_authorized"]


def test_allocation_caps_sum_deduplicates_and_cannot_drop_audit():
    a, b = offer(), offer(edit="second")
    terms = dict(quality=True, audit_s=1)
    request = [(a, terms), (a, terms), (b, terms)]
    plan = h.allocate(request, remaining_s=21)
    assert [i["state"] for i in plan["decisions"]] == ["trial_eligible", "duplicate", "no_budget"]
    assert plan["remaining_s"] == 10 and plan["keys"] == [a["key"]]
    assert h.admit(offer(cap_s=0))["state"] == "shadow_only"
    assert h.admit(offer(cap_s=0), audit_s=1)["state"] == "no_budget"


def test_card_integrity_and_budget_validation():
    card = offer()
    changed = deepcopy(card)
    changed["controls"].clear()
    for arg in (dict(future=-1), dict(audit_s=-.01), dict(savings_s=float("nan"))):
        with pytest.raises(ValueError):
            h.admit(card, **arg)
    with pytest.raises(ValueError):
        h.admit(changed)
    with pytest.raises(ValueError):
        offer(layer="evaluator")


def test_arm_cannot_change_design_or_exceed_job_charge():
    base = job("a")
    for fields in ({"seconds":12}, {"hashes":[ev.digest("other")]}, {"cells":999}):
        with pytest.raises(ValueError):
            assemble(base, dict(job("a",kind="arm"), **fields))


def test_a_pinned_rejection_must_agree_with_retained_outcome():
    from test_harness_review38 import arm
    from r2g_agent import harness_rsi38 as rsi, harness_review38 as audit
    family = ev.digest("a")
    card = dict(version=ev.digest("v"), schedule="off", scope=rsi.scope(), retire=["adaptive"])
    old, new = arm(family, None, tns=-8), arm(family, card, tns=-12, ordinal=1)
    pair = audit.compare(old, new, version=card["version"])
    rec = h.reviewed_change("case",old,new,receipt=ev.digest([old,new]), pinned_result=pair)
    assert rec["quarantine"] and rec["setup_tns_ps"] == [-8,-12]
    with pytest.raises(ValueError):
        h.reviewed_change("case",old,new,receipt=pair["receipt"],pinned_result=dict(pair,risks=[]))
    with pytest.raises(ValueError):
        h.reviewed_change("case",old,new,receipt="forged",pinned_result=pair)
