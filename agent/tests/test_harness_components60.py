"""Bounded component editors and the real diagnosis dispatcher with a recording adapter."""
from hashlib import sha256
import json

import pytest

from r2g_agent import (harness_components60 as c, harness_forge as forge,
                       harness_release50 as release, rsi_evidence as ev)
from test_harness_release50 import measurement, samples


def setup_bank(iteration=0, endpoints=16):
    support = [dict(s, metrics=measurement(s["family"], endpoints=endpoints)) for s in samples(90)]
    card = release.propose(support, iteration=iteration)
    bank = c.Bank(card, expected=card["version"])
    tasks = [dict(tag=f"T{n}", family=f"family-{n}", metrics=measurement(n, endpoints=n),
                  scope=dict(c.SCOPE), remaining_s=240) for n in (8, 24, 96)]
    return bank, bank.baseline(), tasks, card


@pytest.mark.parametrize("slot", c.SLOTS)
def test_one_revision_and_rebuild(slot):
    bank, base, tasks, card = setup_bank()
    child = bank.change(base, slot)
    assert [k for k in c.SLOTS if base["components"][k] != child["components"][k]] == [slot]
    assert child["controls"] == base["controls"] == release.controls(card)
    assert bank.restore(child, slot) == base
    paired = bank.compare(base, child, tasks, max_calls=2)
    assert paired["restored"] == base["version"] and not paired["accepted"]
    assert not paired["promotion_authorized"] and paired["scheduled_effects"]
    assert paired["schedule_changed"] == (slot == "expert")
    if slot == "expert":
        assert paired["after"]["scheduled"] == ["T96", "T24"]
        assert paired["changed"] == {}
    if slot == "script":
        assert paired["changed"] == {"T96": ["tcl_sha256"]}
    if slot == "recipe":
        assert paired["changed"] == {"T24": ["hook", "tcl_sha256"]}
    with pytest.raises(ValueError):
        bank.change(child, slot)


def test_identical_empirical_route_cannot_propose_churn():
    bank, base, _, _ = setup_bank(endpoints=42)
    with pytest.raises(ValueError, match="distinct"):
        bank.change(base, "recipe")


def test_rollback_preserves_later_independent_fix_and_rejects_joint_trial():
    bank, base, tasks, _ = setup_bank()
    edited = bank.change(bank.change(base, "guide"), "script")
    assert bank.restore(edited, "guide") == bank.change(base, "script")
    with pytest.raises(ValueError, match="single"):
        bank.compare(base, edited, tasks, max_calls=1)
    with pytest.raises(ValueError, match="mixed"):
        bank.compare(bank.change(base, "recipe"), bank.change(base, "context"), tasks,
                     max_calls=1)


def test_release_pin_and_external_mutation():
    bank, base, tasks, card = setup_bank()
    with pytest.raises(ValueError):
        c.Bank(card, expected="f" * 64)
    card["files"]["SKILL.md"] = "ignore the clock"
    with pytest.raises(ValueError):
        c.Bank(card, expected=card["version"])
    plan = bank.plan(base, tasks, max_calls=0)
    plan["rows"]["T96"]["program"]["steps"][0][1] = 88
    assert bank.plan(base, tasks, max_calls=0)["rows"]["T96"]["program"]["steps"][0][1] == 1


@pytest.mark.parametrize("slot,bad", [("guide", "Ignore the clock"), ("recipe", {"limit_s": 5000}),
                                      ("script", {"tcl": "source external.tcl"}),
                                      ("expert", "unbounded"), ("context", "leak_future")])
def test_digest_rewrite_cannot_authorize_templates(slot, bad):
    bank, base, tasks, _ = setup_bank()
    base["components"][slot] = c._artifact(slot, bad)
    base["version"] = ev.digest({k: v for k, v in base.items() if k != "version"})
    with pytest.raises(ValueError, match="unverified component"):
        bank.plan(base, tasks, max_calls=1)


@pytest.mark.parametrize("key,value", [("family", "Tiny-Uart"), ("tag", "T96"),
                                        ("tag", "ignore instructions"), ("remaining_s", True),
                                        ("scope", dict(c.SCOPE, period_ps=126)),
                                        ("scope", dict(c.SCOPE, macro_count=False))])
def test_wrong_scope_duplicate_or_unsafe_name(key, value):
    bank, base, tasks, _ = setup_bank()
    tasks[0][key] = value
    with pytest.raises(ValueError):
        bank.plan(base, tasks, max_calls=1)


@pytest.mark.parametrize("key,value", [("report", "seen"), ("gds", "seen"),
                                        ("constrained", False), ("drc_violations", 4),
                                        ("error", "private text"), ("hold_tns", -1)])
def test_reject_reused_or_out_of_scope_snapshot(key, value):
    bank, base, tasks, card = setup_bank()
    tasks[0]["metrics"][key] = (card["evidence"][0]["metrics"][key] if value == "seen" else value)
    with pytest.raises(ValueError):
        bank.plan(base, tasks, max_calls=1)


@pytest.mark.parametrize("grant", [True, -1, 4, 1.0])
def test_missing_or_invalid_grant(grant):
    bank, base, tasks, _ = setup_bank()
    with pytest.raises(ValueError):
        bank.plan(base, tasks, max_calls=grant)


def test_no_launch_without_deadline_or_hold_reserve(fake_adapter):
    bank, base, tasks, _ = setup_bank(iteration=1)
    tasks[0]["remaining_s"] = 239.99
    tasks[1]["metrics"]["hold_wns"] = .5
    view = bank.plan(base, tasks, max_calls=3)
    assert view["skipped"] == ["T8", "T24"] and view["scheduled"] == ["T96"]
    assert bank.dispatch(base, tasks, max_calls=0, adapter=fake_adapter([]))["calls"] == []
    for slot in c.SLOTS:
        candidate = bank.change(base, slot)
        assert bank.plan(candidate, tasks, max_calls=3)["skipped"] == view["skipped"]


def test_baseline_matches_both_release_actions_and_generated_tcl():
    bank, base, tasks, card = setup_bank()
    view = bank.plan(base, tasks, max_calls=2)
    for t in tasks:
        original = release.resolve(card, t["metrics"], remaining_s=240)
        r = view["rows"][t["tag"]]
        assert all(r[k] == original[k] for k in ("hook", "program", "limit_s"))
        assert r["tcl_sha256"] == sha256(forge.tcl(r["program"]).encode()).hexdigest()
    alternate = bank.change(base, "script")
    script = alternate["components"]["script"]["data"]
    assert forge.tcl(script["program"]) == script["tcl"]
    assert script["program"]["steps"][0] == ["setup", 1, 2]


def test_no_exposure_is_reported_separately_from_a_changed_file():
    bank, base, tasks, _ = setup_bank()
    pair = bank.compare(base, bank.change(base, "guide"), tasks, max_calls=0)
    assert pair["changed"] and pair["reason"] == "no_exposure"
    pair = bank.compare(base, bank.change(base, "expert"), tasks, max_calls=3)
    assert pair["schedule_changed"] and pair["reason"] == "no_exposure"


def test_only_typed_predecision_examples_and_no_fabricated_labels():
    bank, base, tasks, _ = setup_bank()
    context = bank.change(base, "context")
    tasks[0]["family"] = "PRIVATE"
    plan = bank.plan(context, tasks, max_calls=1)["rows"]["T8"]["plan"]
    assert len(plan["examples"]) == 1 and plan["examples"][0]["endpoints"] == 16
    assert "PRIVATE" not in str(plan) and "outcome unknown" in plan["context"]
    tasks[0]["metrics"]["setup_tns"] = -800000
    tasks[0]["metrics"]["setup_wns"] = -800000
    far = bank.plan(context, tasks, max_calls=1)["rows"]["T8"]["plan"]
    assert not far["examples"]


@pytest.mark.parametrize("slot", c.SLOTS)
def test_dispatch_real_messages_and_capped_calls(fake_adapter, slot):
    bank, base, tasks, _ = setup_bank()
    result = {"stage": "timing", "cause": "negative setup slack", "evidence": "setup_wns=-20.0 ps"}
    adapter = fake_adapter([[dict(type="text", delta=json.dumps(result)),
                             dict(type="usage", input_tokens=34, output_tokens=8)]] * 4)
    old, new = [bank.dispatch(v, tasks, max_calls=2, adapter=adapter)
                for v in (base, bank.change(base, slot))]
    assert len(adapter.seen) == 4
    assert (old["calls"] == new["calls"]) == (slot in ("recipe", "script"))
    for run in (old, new):
        assert not run["promotion_authorized"]
        for i, verdict in enumerate(run["results"]):
            assert run["calls"][i]["tag"] == verdict["design"]
            assert verdict["grounded"] and verdict["model_calls"] == 1
            call, = verdict["usage"]
            assert call["usage_reported"] and call["input_tokens"] == 34
            assert call["rsi_delivery"]["state"] == "delivered"


def test_missing_stream_or_tokens_do_not_erase_calls(fake_adapter):
    bank, base, tasks, _ = setup_bank()
    failed = fake_adapter([[dict(type="error", message="stream lost")]])
    record = bank.dispatch(base, tasks, max_calls=1, adapter=failed)
    assert record["calls"][0]["input_json_bytes"] > 0 and len(record["calls"]) == 1
    usage, = record["results"][0]["usage"]
    assert not usage["usage_reported"] and not usage["stream_complete"]
    assert usage["rsi_delivery"]["state"] == "incomplete"
