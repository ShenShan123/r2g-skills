"""P1 offline diagnosis and history routing. No network, model or EDA."""
from copy import deepcopy
import json

import pytest

from r2g_agent import context, rsi_context, tools
from r2g_agent.jobs import JobStore

BASE = dict(case="D", family="new", platform="asap7", setup_tns=-30, hold_tns=0, lvs="clean",
            drc_violations=0, remaining_s=80)
HINT = dict(case="P", platform="asap7", family="old", detail="hint not in the terminal report",
            action="LVT", outcome="positive", gain=0.1)
FLOW = "[ERROR PDN-0185] Insufficient width (1.2 um) to add straps on met4."
EVIDENCE = "[ERROR ABC-1234] Unresolved condition"


@pytest.mark.parametrize("edits,route", [
    ({}, "timing"), (dict(lvs="missing"), "verify"), (dict(drc="incomplete"), "verify"),
    (dict(drc_violations=4, overlap=0.75), "joint"), (dict(remaining_s=0), "defer"),
    (dict(remaining_s=float("nan")), "defer"), (dict(setup_tns=0, hold_tns=-5), "timing"),
    (dict(setup_tns=0, hold_tns=0), "local"), (dict(setup_tns=0, drc_violations=3), "drc"),
    (dict(setup_tns=None), "diagnose"), (dict(hold_tns=float("inf"), setup_tns=0), "diagnose"),
    (dict(setup_tns=0, drc_rules={"M5": 1}), "diagnose"), (dict(drc_violations=False), "diagnose"),
    (dict(setup_tns=0, setup_violating_endpoints=4), "diagnose"),
])
def test_routes_require_consistent_observations(edits, route):
    state = dict(BASE, **edits)
    plan = rsi_context.context_plan(state, [HINT])
    assert plan["route"] == route
    if route in ("local", "verify", "defer"):
        assert not plan["examples"]
    if route == "joint":
        assert plan["specialists"] == ["timing", "drc"] and plan["reason"] == "shared_region"
    assert plan == rsi_context.context_plan(dict(state, delivered_run="C", score=0.92), [HINT])
    json.dumps(plan, allow_nan=False)


def test_context_keeps_counterexample_and_bounds_prompt():
    state = dict(BASE, drc_violations=21, drc_rules={f"M{i}": i for i in range(1, 7)})
    examples = [dict(HINT, platform="sky130"), dict(HINT, family="new"), dict(HINT, case="D"),
                dict(HINT, detail="x"*2000, ignored="ignored"),
                dict(HINT, outcome="negative", family="f", case="X", action="MAP"),
                dict(HINT, outcome="negative", family="g", case="N")]
    original = deepcopy(examples)
    for budget in (0, 1, 70, 280, 500, 800, 1600):
        p = rsi_context.context_plan(state, examples, budget_chars=budget)
        assert p["chars"] == len(p["context"]) <= budget
        assert [e["case"] for e in p["examples"]] in ([], ["P", "N"])
        if p["context"]:
            assert json.loads(p["context"]).get("historical_examples", []) == p["examples"]
    assert len(p["examples"]) == 2 and "ignored" not in p["context"]
    assert examples == original and json.loads(p["context"])["metrics"]["other_rules"] == 2
    with pytest.raises(ValueError):
        rsi_context.context_plan(state, [], budget_chars=-1)


@pytest.fixture
def dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("R2G_RSI_CONTEXT", "1")
    store = JobStore()
    monkeypatch.setattr(tools.RT, "store", store)
    cache = tools.DIAG_CACHE.set({})
    ledger = []
    token = tools.CURRENT_USAGE.set(ledger.append)

    def make(rows):
        job = store.create_job("test", {"platform": "asap7"}, [{"name": d} for d in rows])
        for name, (tail, fields) in rows.items():
            path = tmp_path / job / name
            stage = fields.get("failed_stage", "flow")
            (path / "agent_logs").mkdir(parents=True)
            (path / "agent_logs" / (stage + ".log")).write_text(tail)
            detail = {"reason": "stage failed", "failed_stage": stage, **fields}
            store.set_design(job, name, project=str(path), stage=stage, detail=detail, status="failed")
        return job

    def run(job, model=None, **opts):
        marker = tools.CURRENT_ADAPTER.set(model)
        try:
            return tools.diagnose_failures(job, **opts)
        finally:
            tools.CURRENT_ADAPTER.reset(marker)

    try:
        yield make, run, ledger
    finally:
        tools.CURRENT_USAGE.reset(token)
        tools.DIAG_CACHE.reset(cache)


def reply(evidence=EVIDENCE, stage="flow", tokens=25):
    answer = [dict(type="text", delta=json.dumps(dict(stage=stage, cause="failed",
                                                      confidence="high", evidence=evidence)))]
    if tokens is not None:
        answer.append(dict(type="usage", total_tokens=tokens))
    return answer


def test_local_flow_requires_own_record_and_log(dispatch, monkeypatch, fake_adapter):
    make, run, ledger = dispatch
    detail = dict(reason="布局布线失败（rc=2）：" + FLOW)
    job = make({"a": (FLOW, detail), "b": (FLOW + "\n" + EVIDENCE, detail),
                "c": (FLOW, {"reason": "stale"}), "d": (EVIDENCE, detail)})
    local = run(job, max_model_calls=0)
    assert local["unresolved"] == ["b", "c", "d"] and not ledger
    assert local["dispatch"]["rsi"]["total_tokens"] == 0
    assert local["verdicts"][0]["evidence"] == FLOW
    deep = run(job, fake_adapter([reply(FLOW)]), designs=["a"], mode="deep")
    assert deep["diagnosed"] == 1 and len(ledger) == 1 and "rsi" not in deep["dispatch"]
    monkeypatch.delenv("R2G_RSI_CONTEXT")
    assert run(job, max_model_calls=0)["unresolved"] == list("abcd")


def test_adaptive_context_preserves_focus_and_actual_usage(dispatch, fake_adapter):
    make, run, ledger = dispatch
    tail = "x"*2300 + "\n" + EVIDENCE + "\n" + "shutdown"*850
    assert EVIDENCE in context.diagnosis_tail(tail)
    job = make({"a": (tail, {"notes": "y"*5000})})
    model = fake_adapter([reply()])
    result = run(job, model)
    metrics = result["dispatch"]["rsi"]
    assert metrics["message_chars"] == len(json.dumps(model.seen[0], ensure_ascii=False)) < 3000
    assert metrics["total_tokens"] == ledger[0]["total_tokens"] == 25
    assert result["verdicts"][0]["grounded"]
    cached = run(job, model)
    assert cached["dispatch"]["reused"] == 1 and cached["dispatch"]["rsi"]["message_chars"] == 0
    assert len(ledger) == 1


def test_scoped_examples_never_ground_or_leak(dispatch, fake_adapter, monkeypatch):
    make, run, ledger = dispatch
    monkeypatch.setenv("R2G_DIAG_GROUPED", "1")
    job = make({"a": (EVIDENCE, {}), "b": (EVIDENCE, {})})
    model = fake_adapter([reply(HINT["detail"]), reply(tokens=None)])
    with rsi_context.with_examples({(job, "a"): [HINT]}):
        result = run(job, model, workers=1)
    assert result["unconfirmed"] == ["a"] and len(ledger) == 2
    assert result["dispatch"]["rsi"]["total_tokens"] is None
    assert result["dispatch"]["rsi"]["with_examples"] == 1
    assert HINT["detail"] in model.seen[0][0]["content"] and HINT["detail"] not in model.seen[1][0]["content"]
    model = fake_adapter([reply()])
    assert run(job, model, designs=["a"])["subagent_model_calls"] == 1
    assert HINT["detail"] not in model.seen[0][0]["content"]
    with rsi_context.with_examples({(job, "a"): [HINT]}):
        # The scoped advice changes the snapshot and must not itself seed a cache hit.
        model = fake_adapter([reply(), reply()])
        assert run(job, model, designs=["a"])["subagent_model_calls"] == 1
        assert run(job, model, designs=["a"])["subagent_model_calls"] == 1


def test_diversify_by_route_and_consume_only_allowed_budget(dispatch, fake_adapter):
    make, run, ledger = dispatch
    timing = {"failed_stage": "repair", "signoff": BASE}
    joint = {"failed_stage": "repair", "signoff": dict(BASE, drc_violations=1)}
    job = make({"a": (EVIDENCE, timing), "b": (EVIDENCE, timing), "c": (EVIDENCE, joint)})
    result = run(job, fake_adapter([reply(stage="repair"), reply(stage="repair")]), max_model_calls=2)
    assert result["not_diagnosed"] == ["b"] and len(ledger) == 2
    assert result["dispatch"]["rsi"]["calls_by_route"] == {"timing": 1, "joint": 1}


def test_immediately_finish_after_asking_only_for_preloaded_detail(dispatch, monkeypatch):
    make, run, ledger = dispatch
    job = make({"a": (EVIDENCE, {"failed_stage": "repair", "signoff": BASE})})

    class Repeater:
        def stream(self, messages, specs, system):
            if specs:
                yield dict(type="tool_call", name="design_detail", id=str(len(messages)), arguments={})
            else:
                yield from reply(stage="repair")
            yield dict(type="done")

    with monkeypatch.context() as patch:
        patch.delenv("R2G_RSI_CONTEXT")
        baseline = run(job, Repeater())
        assert baseline["subagent_model_calls"] == 3 and baseline["diagnosed"] == 1
    result = run(job, Repeater())
    assert len(ledger) == 5 and result["subagent_model_calls"] == 2 and result["diagnosed"] == 1
    assert result["dispatch"]["rsi"]["total_tokens"] is None


def test_one_additional_read_is_safe_with_surplus_but_not_a_final_grant(dispatch, fake_adapter):
    make, run, ledger = dispatch
    job = make({"a": (EVIDENCE, {"failed_stage": "repair", "signoff": BASE})})
    requests = [[dict(type="tool_call", name="design_detail", id="d", arguments={})],
                [dict(type="tool_call", name="read_log", id="l", arguments={"stage": "repair"})]]
    limited = run(job, fake_adapter(requests), max_model_calls=2)
    assert limited["subagent_model_calls"] == 2 and limited["unresolved"] == ["a"]
    retry = run(job, fake_adapter(requests + [reply(stage="repair")]), max_model_calls=3)
    assert retry["subagent_model_calls"] == 3 and retry["verdicts"][0]["grounded"]
    assert len(ledger) == 5
