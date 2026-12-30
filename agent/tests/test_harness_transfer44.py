"""No inference transport or EDA required. Use host callbacks with synthetic data."""
from copy import deepcopy

import pytest

from r2g_agent import harness_transfer44 as x, rsi_evidence as ev
from test_harness_model38 import batch, row, provider, receipts


def environment(**changes):
    defaults = dict(provider="test", model_id="m", revision="v1", runtime="host",
                    settings={"n": 1}, prompt="p1", toolchain="tools", platform="asap7",
                    rules="drc", weight_pin=ev.digest("weights"))
    return x.environment(**dict(defaults, **changes))


def inputs():
    training = [row(i) for i in range(6)]
    groups = dict(selection=[row(i) for i in range(6, 10)], validation=[row(i) for i in range(10, 14)])
    return dict(train=training, training=receipts(training, 1), splits=groups,
                tests=receipts(groups["selection"] + groups["validation"]))


def perform(*args, reverse="KKKS", **kwargs):
    host = environment()
    code = x.profile_id(host)
    answers = iter(["SSSS", "KKKK", "SKKK"] * 2 + [reverse, reverse])
    def invoke(request):
        return provider(next(answers), profile=code)(request)
    opts = dict(env=host, historical=False, invoke=invoke, call_budget=8)
    return x.challenge(**inputs(), **dict(opts, **kwargs))


def serve(card, env, run, **kw):
    tasks = [row(i) for i in range(21, 25)]
    opts = dict(env=env, invoke=run, challenge_record=card,
                expected=ev.digest(card), inference_budget_s=10)
    return x.route(tasks, [{"budget": 500}] * 4, **dict(opts, **kw))


def forbidden(_):
    pytest.fail("unexpected inference")


def test_order_sensitive_guide_is_quarantined_with_real_costs():
    rejected = perform(reverse="SKKK")
    assert rejected["costs"]["calls"] == 7 and rejected["costs"]["input_tokens"] == 700
    assert rejected["active"] == "always_try" and rejected["reason"] == "unstable_or_invalid_order"
    assert serve(rejected, environment(), forbidden)["charged_s"] == 0


def test_verified_context_applies_only_to_authorized_and_uncharged_work():
    record = perform()
    assert record["costs"]["calls"] == 8 and record["active"] == "revised"
    assert record["costs"]["usd"] is None
    result = serve(record, environment(), provider("SKKK", profile=x.profile_id(environment())))
    assert [p["action"] for p in result["plans"]] == ["speed", None, None, None]
    assert not any(p["promotion_authorized"] for p in result["plans"])
    assert serve(record, environment(), forbidden, inference_budget_s=0)["charged_s"] == 0
    assert serve(record, environment(), forbidden, expected="tamper")["charged_s"] == 0


@pytest.mark.parametrize("changes,physical,rescore", [
    (dict(runtime="alt"), False, False), (dict(revision="v2"), False, False),
    (dict(provider="host2"), False, False), (dict(model_id="new"), False, False),
    (dict(settings={"n": 2}), False, False), (dict(prompt="p2"), False, False),
    (dict(weight_pin=None), False, False), (dict(rules="rules_v2"), False, True),
    (dict(toolchain="other"), True, True), (dict(platform="gf180"), True, True)])
def test_profile_invalidation_has_scope(changes, physical, rescore):
    env = environment(**changes)
    delta = x.invalidations(environment(), env)
    assert delta["reassess_adviser"] and delta["retain_raw"] and len(delta["changed"]) == 1
    assert delta["rerun_physical"] is physical and delta["rescore"] is rescore
    assert serve(perform(), env, forbidden)["charged_s"] == 0


@pytest.mark.parametrize("changes", [dict(call_budget=7), dict(historical=True),
                                    dict(env=environment(weight_pin=None))])
def test_ineligible_challenge_does_not_spend(changes):
    assert perform(invoke=forbidden, **changes)["costs"]["calls"] == 0


def test_provider_exception_keeps_unreported_charge_unknown():
    def fail(request):
        raise ValueError("private data")
    result = perform(invoke=fail)
    assert result["active"] == "always_try" and result["costs"]["calls"] == 1
    assert result["costs"]["seconds"] >= 0 and result["costs"]["input_tokens"] is None
    assert "private" not in str(result)


def test_heldout_only_evaluates_never_selects_and_same_retraining_budget(batch):
    packet = dict(inputs(), records=batch["records"], profile=batch["profile"])
    failed = deepcopy(packet)
    failed["records"]["validation"]["revised"]["choices"] = "KKKK"
    def check(other):
        return x.ablate(packet, other, source_pin=ev.digest(packet), target_pin=ev.digest(other))
    a, b = check(packet), check(failed)
    assert a["same_profile"] and a["active"] == "always_try" and not a["signoff_credit"]
    for arm in ("continue", "with_history", "scratch"):
        aa, bb = a["candidates"][arm], b["candidates"][arm]
        assert aa["chosen"] == bb["chosen"] == "revised" and aa["found"] > bb["found"]
        assert aa["calibration_inference"]["calls"] == aa["calls_budget"] == 2
        assert aa["calibration_eda_s"] == a["candidates"]["continue"]["calibration_eda_s"]
    with pytest.raises(ValueError):
        x.ablate(packet, failed, source_pin=ev.digest(packet), target_pin=ev.digest(packet))


def test_reuse_is_exact_and_preserves_costs_including_negative_reviews():
    for rev in ("SKKK", "KKKS"):
        first = perform(reverse=rev)
        repeated = perform(previous=first, expected=ev.digest(first), call_budget=0, invoke=forbidden)
        assert repeated["reused"] and repeated["costs"] == first["costs"]
        other = perform(previous=first, expected=ev.digest(first), call_budget=0,
                        env=environment(prompt="changed"), invoke=forbidden)
        assert not other["reused"] and other["active"] == "always_try"
        assert not serve(first, {}, forbidden)["charged_s"]
        with pytest.raises(ValueError, match="unverified"):
            perform(previous=first, expected="changed", call_budget=0, invoke=forbidden)
