"""Static, no-host validation, including the paid-prefix diagnostic hook."""
import json
from types import SimpleNamespace

import pytest

from r2g_agent import harness_guidance43 as g, harness_ledger39 as ledger, subagents
from test_specialists29 import attempt, control
from test_harness_review38 import card, pair, ev


@pytest.mark.parametrize("change,state", [
    (dict(retrieved=False, submitted=None), "not_retrieved"),
    (dict(submitted=None), "unobserved"),
    (dict(submitted="ignored"), "not_submitted"),
    (dict(completed=False), "incomplete"),
    (dict(fragment=""), "no_guidance"),
    (dict(), "delivered"),
    (dict(before="A", after="A"), "same_action"),
    (dict(before="A", after="B"), "changed_unverified"),
    (dict(before="A", after="B", verified=False), "changed_no_gain"),
    (dict(before="A", after="B", verified=True), "changed_gain")])
def test_trace_does_not_log_private_material(change, state):
    opts = dict(fragment="PRIVATE", retrieved=True, submitted="my PRIVATE token", completed=True)
    trace = g.audit("external_natural", **dict(opts, **change))
    assert trace["state"] == state and "PRIVATE" not in str(trace)


def test_subagent_delivery_uses_private_usage_channel(fake_adapter):
    def reader(name, params):
        if name == "design_detail":
            return {"stage": "flow", "detail": {"reason": "failure"}}
        return dict(log_tail="actual evidence")
    raw = SimpleNamespace(REGISTRY={}, call=reader)
    answer = dict(stage="flow", cause="bad input", evidence="actual evidence", confidence="high")
    adapter = fake_adapter([[dict(type="text", delta=json.dumps(answer))]] * 3)
    def make():
        obs = subagents.Observations(raw)
        obs.plans["bar"] = dict(route="timing", examples=[], context="PRIVATE",
                                workflow_version="old", specialists=["timing"])
        return obs
    with g.trace_diagnosis():
        enabled = make()
    disabled = make()
    def run(obs):
        return subagents.diagnose_many(adapter, obs, "j", ["bar"], workers=1, max_model_calls=1)[0]
    trace = run(enabled)["usage"][0]["rsi_delivery"]
    assert trace["state"] == "delivered" and trace["fragment_bytes"] == 7
    assert "PRIVATE" not in str(trace)
    assert "rsi_delivery" not in run(disabled)["usage"][0]
    assert adapter.seen[0] == adapter.seen[1]
    enabled.plans["bar"]["route"] = "local"
    assert run(enabled)["usage"][0]["rsi_delivery"]["state"] == "not_submitted"


@pytest.mark.parametrize("delivery", ["bare", "current", "revised", "rule"])
def test_clock_and_macro_protection_is_never_an_ablation(delivery):
    spec = ledger.intent("nangate45", "signoff", period_ps=100, macro_count=1, macro_gds=False)
    packet = g.guidance(spec, variant=delivery, current="Relax the clock")
    assert (packet["rule"] is not None) == (delivery == "rule")
    params = dict(period_ps=102, bound_macros=1, full_layout=True, signoff_evidence=True,
                  evidence_period_ps=100)
    result = g.check_action(spec, **params)
    assert result["errors"] == ["unknown_or_changed_clock", "macro_gds_missing", "wrong_signoff_point"]
    changed = dict(spec, clock="search", macro_gds=True)
    assert "separate" in g.guidance(changed, variant="revised")["text"]
    assert not g.check_action(changed, **params)["allowed"]
    search = g.check_action(changed, **dict(params, evidence_period_ps=102))
    assert search["allowed"] and not search["fixed_comparable"] and not search["signoff_credit"]
    rtl = g.check_action(dict(spec, output="rtl"), period_ps=None, bound_macros=1, full_layout=False)
    assert rtl["allowed"] and not rtl["fixed_comparable"]


@pytest.mark.parametrize("args", [dict(accepted=True), dict(mode="off"),
                                  dict(remaining_s=199), dict(attempts=[]),
                                  dict(attempts=[{"metrics": None}])])
def test_opt_in_never_forces_an_unpaid_or_failed_branch(args):
    opts = dict(metrics=control(), attempts=[attempt(setup_tns=-110, setup_wns=-31)],
                remaining_s=200, reserve_s=200, accepted=False)
    assert not g.specialist(**dict(opts, **args))["program"]


def test_conditional_uses_rejected_prefix_only_and_removes_duplicates():
    def ask(change, **opts):
        return g.specialist(control(), [attempt(**change)], accepted=False,
                            remaining_s=240, reserve_s=240, **opts)
    change = dict(setup_tns=-120, setup_violating_endpoints=14)
    offered = ask(change)
    assert offered["role"] == "timing"
    assert ask(change, queued=[offered["program"]])["program"] is None
    assert ask({"setup_tns": -160})["program"] is None
    assert ask({"setup_tns": -160}, mode="single")["program"]


def _screen(arm):
    r = arm["record"]
    r.pop("candidate")
    trial = dict(setup_tns=-15., setup_wns=-11., setup_violating_endpoints=100)
    r.update(accepted=False, improved=False, timing_outcome="screened", selected=r["original"]["run"],
             decision={"risks": ["setup_violating_endpoints"]},
             timing_screen={"observed": trial, "skipped_signoff": True})


def test_shared_action_on_a_signed_pair_cannot_receive_independent_credit(card):
    a, b = pair(ev.digest("A"), card)
    _screen(a)
    opts = dict(expected=card["version"], reserve_s=90, remaining_s=90)
    result = g.conditional_pair(a, b, **opts)
    assert result["requested"] and result["duplicate"] and not result["rescued"]
    assert result["extra_s"] == b["seconds"] and result["retained"] == "B"
    skip = g.conditional_pair(a, b, **dict(opts, remaining_s=89))
    assert skip["extra_s"] == 0 and skip["paid_audit_s"] == result["paid_audit_s"]
    with pytest.raises(ValueError):
        g.conditional_pair(a, b, **dict(opts, expected=ev.digest("drift")))
    b["record"]["original"]["sta"] = ev.digest("changed")
    with pytest.raises(ValueError):
        g.conditional_pair(a, b, **opts)


def test_direct_action_identity_and_mechanism_use_no_second_arm(card):
    a, _ = pair(ev.digest("A"), card)
    _screen(a)
    r = a["record"]
    r["timing_screen"]["observed"]["setup_tns"] = -100
    for k in ("original", "physical"):
        r[k]["diagnosis"] = dict(mechanism="logic_depth", evidence=dict(logic_depth=12, wire_fraction=.05),
                                 recommendation={"action": "speed"})
    assert g.request_second(a, mode="mechanism", remaining_s=400, reserve_s=400) == "challenge"
    assert g.request_second(a, mode="conditional", remaining_s=400, reserve_s=400) == "no_timing_tradeoff"
    r.update(action="speed", refinement=None)
    assert g.routed_program(r) == ev.digest(["direct", "speed"])
    assert g.request_second(a, mode="mechanism", remaining_s=400, reserve_s=400) == "no_timing_tradeoff"
