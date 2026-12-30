"""Negative memory must earn an abstention on the exact repeated design."""
from copy import deepcopy

import pytest

from test_harness_review38 import arm, card
from test_pipeline33 import project
from test_timing36 import obs
from r2g_agent import (harness_closure37 as closure, harness_counterexample38 as negative,
                       harness_pipeline33 as native, harness_retry38 as retry,
                       harness_reuse33 as cache, harness_timing36 as timing, rsi_evidence as ev)


GATE = "path_gate_0"
ALT = "path_v38_arc"
PROGRAMS = {GATE: "synthetic gate", ALT: "synthetic alternative"}


def measure(identifier, policy=None, *, memory=None, accepted=False):
    """A different sealed checkpoint per execution, with unchanged physical observations."""
    trace = arm(ev.digest("fifo"), policy)
    record = trace["record"]
    parent = record["physical"]
    receipt = record["cts_trials"]
    manifest = receipt["manifest"]
    manifest["files"]["4_cts.odb"] = ev.digest(identifier)
    trials = receipt["trials"]
    targets = {GATE: PROGRAMS[GATE]} if not policy else PROGRAMS
    for name, hook in targets.items():
        result = obs(-4, -2) if name == GATE else obs(-6, -3)
        trials[name] = dict(trials["light"], program=timing.digest(hook), after=result)
        if policy:
            receipt["evolution"]["options"][name] = timing.digest(hook)
    for t in trials.values():
        t["source"] = cache.digest(manifest)
    receipt["plan"] = timing.choose(parent["metrics"], trials, targets=targets)
    assert receipt["plan"]["selection"] == GATE
    if memory is not None:
        signature = negative.key(parent, GATE, trials[GATE])
        record["counterexample"] = dict(excluded=GATE, control=deepcopy(receipt),
                                        signature=signature, memory=ev.digest(memory))
        del trials[GATE]
        receipt["plan"] = timing.choose(parent["metrics"], trials, targets=targets)
        assert receipt["plan"]["selection"] == ALT
    record.update(refinement=receipt["plan"]["selection"], seconds=4)
    if not accepted:
        del record["candidate"]
        reasons = ["setup_violating_endpoints"]
        screen = dict(skipped_signoff=True, run="RUN_" + identifier, sta=ev.digest("routed_sta"),
                      observed=dict(parent["metrics"], setup_violating_endpoints=3), risks=reasons)
        record.update(accepted=False, improved=False, selected=parent["run"],
                      timing_outcome="screened", timing_screen=screen,
                      decision=dict(accepted=False, score=None, gain=0., closed=False,
                                    risks=reasons, screened=True))
    return trace


@pytest.fixture
def policy(card):
    body = dict(card, scripts=[ALT], schedule="explore")
    del body["version"]
    return dict(body, version=ev.digest(body))


@pytest.fixture
def evidence(policy):
    traces = [measure("one"), measure("two", policy)]
    alternative = measure("three", policy, memory=negative.mine(traces))
    return traces, alternative


@pytest.fixture
def memory(evidence):
    traces, alternative = evidence
    return retry.learn(traces, [alternative])


def match(memory, trace):
    record = trace["record"]
    return retry.match(memory, ev.digest(memory), record["physical"], record["cts_trials"])


def test_learning_requires_two_failures_and_a_separate_screened_alternative(evidence, memory):
    traces, alternative = evidence
    assert not retry.learn(traces, [])["items"]
    assert not retry.learn([traces[0]]*2, [alternative])["items"]
    key, = memory["items"]
    item = memory["items"][key]
    assert len(item["history"]) == 2 and item["alternate"] == ALT
    assert item["alternate_receipt"] == ev.digest(alternative)
    assert match(memory, measure("fresh")) == key
    for checkpoint in ("one", "two", "three"):
        assert match(memory, measure(checkpoint)) is None


def test_any_successful_alternative_revokes_the_skip(evidence, policy):
    traces, alternative = evidence
    winner = measure("success", policy, memory=negative.mine(traces), accepted=True)
    for order in ([alternative, winner], [winner, alternative]):
        assert not retry.learn(traces, order)["items"]


def test_wrong_risk_label_cannot_teach_abstention(evidence):
    traces, alternative = evidence
    alternative["record"]["timing_screen"]["observed"]["setup_violating_endpoints"] = 2
    assert not retry.learn(traces, [alternative])["items"]


@pytest.mark.parametrize("fault", ["memory", "selected", "ineligible", "other_probe", "source",
                                   "failed", "denied", "unpaid", "over_budget", "reused_screen"])
def test_unbound_alternative_cannot_be_learned(evidence, fault):
    traces, alternative = evidence
    record = alternative["record"]
    event = record["counterexample"]
    control = event["control"]
    winner = control["trials"][GATE]
    if fault == "memory":
        event["memory"] = ev.digest("foreign history")
    elif fault == "selected":
        control["plan"]["selection"] = ALT
    elif fault == "ineligible":
        del control["plan"]["eligible"][GATE]
    elif fault == "other_probe":
        control["trials"]["light"]["after"] = obs(-8, -4)
    elif fault == "source":
        winner["source"] = ev.digest("unsigned checkpoint")
    elif fault == "failed":
        winner["rc"] = 1
    elif fault == "denied":
        control["denied"] = [GATE]
    elif fault == "unpaid":
        winner["seconds"] = 0
    elif fault == "over_budget":
        winner["seconds"] = alternative["seconds"]
    else:
        record["timing_screen"]["run"] = traces[0]["record"]["timing_screen"]["run"]
    with pytest.raises(ValueError):
        retry.learn(traces, [alternative])


def test_alternative_from_unrelated_family_does_not_teach_abstention(evidence):
    traces, alternative = evidence
    alternative["family"] = ev.digest("different family")
    assert not retry.learn(traces, [alternative])["items"]


@pytest.mark.parametrize("change", ["source", "sdc", "rtl", "path", "other_probe", "missing",
                                   "different_winner", "ineligible", "denied", "failed", "empty"])
def test_only_an_unchanged_fresh_complete_probe_set_can_match(memory, change):
    trace = measure("fresh")
    parent = trace["record"]["physical"]
    receipt = trace["record"]["cts_trials"]
    if change == "source":
        receipt["trials"][GATE]["source"] = ev.digest("unbound")
    elif change == "sdc":
        parent["applied"] = ev.digest("different constraint")
    elif change == "rtl":
        parent["rtl"]["rtl/a.v"] = ev.digest("different design")
    elif change == "path":
        parent["path_report"] = ev.digest("new path")
    elif change == "other_probe":
        receipt["trials"]["light"]["after"] = obs(-8, -4)
    elif change == "missing":
        del receipt["trials"]["pin_first"]
    elif change == "different_winner":
        receipt["plan"]["selection"] = "light"
    elif change == "ineligible":
        del receipt["plan"]["eligible"][GATE]
    elif change == "denied":
        receipt["denied"] = ["pin_first"]
    elif change == "failed":
        receipt["trials"]["light"]["rc"] = 1
    else:
        receipt["plan"]["selection"] = None
    assert match(memory, trace) is None


@pytest.mark.parametrize("stale", [False, True])
def test_stale_or_modified_memory_cannot_bind_a_worker(memory, stale, monkeypatch):
    pin = ev.digest(memory)
    if stale:
        monkeypatch.setattr(retry, "_scope", lambda: ev.digest("upgraded worker"))
    else:
        memory["items"].clear()
    record = measure("fresh")["record"]
    with pytest.raises(ValueError, match="stale"):
        retry.match(memory, pin, record["physical"], record["cts_trials"])
    with pytest.raises(ValueError, match="unverified"):
        retry.RetryPipeline(None, memory=memory, expected_memory=pin)


@pytest.fixture
def worker(memory, monkeypatch):
    # Skip the site-specific pipeline constructor. The real refinement
    # comparator and checkpoint validation run against local test files.
    monkeypatch.setattr(native.TimingPipeline, "__init__", lambda self, store: None)
    return retry.RetryPipeline(None, memory=memory, expected_memory=ev.digest(memory))


def checkpoint(project, monkeypatch):
    record = measure("fresh")["record"]
    parent, receipt = record["physical"], record["cts_trials"]
    folder = project / "backend" / parent["run"] / "results"
    for suffix in ("odb", "sdc"):
        (folder / ("4_cts." + suffix)).write_text("fresh " + suffix)
    ctx = receipt["manifest"]["context"]
    ctx["sdc"] = cache.file_digest(folder / "4_cts.sdc")
    receipt["manifest"] = cache.seal(folder, ctx)
    for t in receipt["trials"].values():
        t["source"] = cache.digest(receipt["manifest"])
    monkeypatch.setattr(closure, "targeted", lambda *_: {GATE: PROGRAMS[GATE]})
    return parent, receipt


def test_worker_preserves_measured_receipt_and_never_rewrites_input_memory(
        worker, memory, project, monkeypatch):
    parent, receipt = checkpoint(project, monkeypatch)
    frozen, pin = deepcopy(receipt), ev.digest(memory)
    memory["items"].clear()
    assert worker.worker_policy == "rsi-retry-38-" + pin
    record = {}
    result = worker._refinement_plan(project, parent, receipt, record)
    assert receipt == frozen and record["skipped_repeat"]["control"] == frozen["plan"]
    assert result["selection"] is None and result["reason"] == "repeated_endpoint_regression"
    worker.retry_memory["items"].clear()
    with pytest.raises(ValueError):
        worker._refinement_plan(project, parent, receipt, {})


def test_worker_remeasures_losers_and_checks_database_before_abstaining(worker, project, monkeypatch):
    parent, receipt = checkpoint(project, monkeypatch)
    receipt["trials"]["light"]["after"] = obs(-8, -4)
    receipt["plan"] = timing.choose(parent["metrics"], receipt["trials"], targets={GATE: PROGRAMS[GATE]})
    record = {}
    assert worker._refinement_plan(project, parent, receipt, record)["selection"] == GATE
    assert "skipped_repeat" not in record
    (project / "backend" / parent["run"] / "results/4_cts.odb").write_text("changed")
    with pytest.raises(ValueError, match="changed branch input"):
        worker._refinement_plan(project, parent, receipt, record)


def test_worker_cannot_suppress_an_ineligible_selection(worker, project, monkeypatch):
    parent, receipt = checkpoint(project, monkeypatch)
    del receipt["plan"]["eligible"][GATE]
    with pytest.raises(ValueError, match="changed CTS decision"):
        worker._refinement_plan(project, parent, receipt, {})


def test_worker_leaves_a_different_native_fallback_alone(worker, monkeypatch):
    record = measure("fresh")["record"]
    fallback = dict(selection="residual", reason="measured_route_optimism")
    monkeypatch.setattr(native.ResidualClosurePipeline, "_refinement_plan", lambda *_: fallback)
    log = {}
    result = worker._refinement_plan(None, record["physical"], record["cts_trials"], log)
    assert result == fallback and not log
