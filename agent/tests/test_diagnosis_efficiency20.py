"""Offline checks for successful read reuse, evidence scope and wire compaction."""
import copy
import json

import pytest

from r2g_agent import context, subagents as sub

FAILURE = "[ERROR PDN-0185] Insufficient width of core"
EXTRA = "a recipe is not local evidence"


class Reads:
    REGISTRY = {name: dict(spec={"name": name}) for name in sub.READ_ONLY}

    def __init__(self):
        self.calls = []
        self.fail_once = set()
        self.tail = FAILURE

    def call(self, name, args):
        self.calls.append((name, args))
        if name in self.fail_once:
            self.fail_once.remove(name)
            return {"error": "transient error"}
        if name == "design_detail":
            return dict(design=args["design"], stage="flow", detail={"reason": "flow failed"})
        if name == "read_log":
            return dict(stage=args["stage"], log_tail=self.tail)
        return dict(text=EXTRA, more="x" * 4000)

    def count(self, name):
        return sum(k == name for k, _ in self.calls)


def read(name, identity="1", **kwargs):
    return dict(type="tool_call", id=identity, name=name, arguments=kwargs)


def answer(evidence=FAILURE):
    return [dict(type="text", delta=json.dumps(dict(stage="flow", evidence=evidence,
                                                   cause="failure", confidence="high")))]


@pytest.mark.parametrize("name,kwargs", [
    ("diagnose", dict(check="drc")), ("read_rtl", dict(file="d.sv", start=2)),
    ("knowledge_lookup", dict(query="error")),
])
def test_success_keeps_one_copy_and_stops_only_after_a_repeat_wave(name, kwargs):
    tools = Reads()
    history = []

    class UntilFinal:
        def stream(self, messages, specs, system):
            history.append(copy.deepcopy(messages))
            if specs:
                args = kwargs if len(history) == 1 else dict(reversed(list(kwargs.items())))
                yield read(name, str(len(history)), **args)
            else:
                yield from answer()
            yield dict(type="usage", total_tokens=20)
            yield dict(type="done")

    result = sub.diagnose_one(UntilFinal(), tools, "j", "a")
    assert result["model_calls"] == len(result["usage"]) == len(history) == 3
    assert result["grounded"] and not result.get("_reusable")
    assert tools.count(name) == 1
    replies = [m for m in history[-1] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in replies] == ["1", "2"]
    assert EXTRA in replies[0]["content"] and json.loads(replies[1]["content"]) == {"already_supplied_in": "1"}
    assert "No more tool calls" in history[-1][-1]["content"]


@pytest.mark.parametrize("name,args", [("design_detail", {}), ("read_log", {"stage": "flow", "lines": 80})])
def test_repeated_preloaded_evidence_ends_read_loop(name, args, fake_adapter):
    reads = Reads()
    model = fake_adapter([[read(name, "first", **args)], [read(name, "again", **args)], answer()])
    result = sub.diagnose_one(model, reads, "j", "a")
    assert result["model_calls"] == 3 and result["grounded"] and result["_reusable"]
    assert reads.count(name) == 1
    assert "No more tool calls" in model.seen[-1][-1]["content"]
    replies = [m for m in model.seen[-1] if m["role"] == "tool"]
    assert "Already present" in replies[0]["content"]
    assert json.loads(replies[1]["content"]) == {"already_supplied_in": "first"}


def test_mixed_wave_keeps_new_requests_and_scopes_arguments(fake_adapter):
    tools = Reads()
    model = fake_adapter([[read("diagnose", check="lvs", design="other", job_id="wrong"),
                           read("diagnose", "2", check="lvs")],
                          [read("diagnose", "3", check="lvs"), read("diagnose", "4", check="drc")],
                          answer(EXTRA)])
    result = sub.diagnose_one(model, tools, "j", "a")
    assert not result["grounded"] and not result.get("_reusable")
    assert [args for k, args in tools.calls if k == "diagnose"] == [
        dict(check=check, job_id="j", design="a") for check in ("lvs", "drc")]
    assert model.seen[-1][-1]["role"] == "tool"
    assert [m["tool_call_id"] for m in model.seen[-1] if m["role"] == "tool"] == ["1", "2", "3", "4"]


@pytest.mark.parametrize("name", sub.READ_ONLY)
def test_failed_read_can_be_retried_and_never_reused_across_turns(name, fake_adapter):
    tools = Reads()
    tools.fail_once.add(name)
    args = dict(stage="flow", lines=80) if name == "read_log" else {}
    turns = [[read(name, "1", **args)]]
    if name == "design_detail":
        turns.append([read("read_log", "2", stage="flow")])
    elif name != "read_log":
        turns.append([read(name, "2", **args)])
    model = fake_adapter(turns + [answer()])
    result = sub.diagnose_one(model, tools, "j", "a")
    assert tools.count(name) == 2
    assert result["grounded"] and not result.get("_reusable")
    assert "transient error" not in model.seen[-1][-1]["content"]


def test_updated_60_line_log_cannot_seed_cache_for_old_snapshot():
    tools = Reads()
    changed = "another failure while diagnosing"

    class GrowingLog:
        def stream(self, messages, specs, system):
            if len(messages) == 1:
                tools.tail = changed
                yield read("read_log", stage="flow")
            else:
                yield from answer(changed)
            yield dict(type="done")

    result = sub.diagnose_one(GrowingLog(), tools, "j", "a")
    assert result["grounded"] and not result.get("_reusable")


def test_duplicate_read_is_private_to_each_investigation():
    tools = Reads()

    class Parallel:
        def stream(self, messages, specs, system):
            if len(messages) == 1:
                yield read("read_rtl", file="common.sv")
                yield read("read_rtl", "2", file="common.sv")
            else:
                yield from answer()
            yield dict(type="done")

    observations = sub.Observations(tools)
    result = sub.diagnose_many(Parallel(), observations, "j", ["a", "b"], workers=2, max_model_calls=4)
    assert sum(r["model_calls"] for r in result) == 4 and all(r["grounded"] for r in result)
    sub.diagnose_one(Parallel(), observations, "j", "a")
    assert sorted(a["design"] for k, a in tools.calls if k == "read_rtl") == ["a", "a", "b"]


def test_malformed_lookup_cannot_abort_peer_accounting():
    tools = Reads()

    class Invalid:
        def stream(self, messages, specs, system):
            if "design a failed" in messages[0]["content"]:
                yield read("knowledge_lookup", query=object())
            else:
                yield from answer()
            yield dict(type="done")

    a, b = sub.diagnose_many(Invalid(), tools, "j", ["a", "b"], workers=2)
    assert a["error"] == "malformed tool call" and not a["grounded"]
    assert b["grounded"] and len(a["usage"]) == len(b["usage"]) == 1
    assert not tools.count("knowledge_lookup")


def test_grouped_reads_each_snapshot_once_and_cannot_combine_code_and_evidence(fake_adapter):
    class Split(Reads):
        def call(self, name, args):
            data = super().call(name, args)
            if args["design"] == "b":
                if name == "read_log":
                    return dict(stage="flow", log_tail="Insufficient width of core")
                return dict(data, other="PDN-0185")
            return data

    tools = Split()
    verdict = dict(stage="flow", cause="failure", confidence="high",
                   evidence="Insufficient width of core", error_code="PDN-0185")
    model = fake_adapter([[dict(type="text", delta=json.dumps(verdict))], answer("Insufficient width of core")])
    got = sub.diagnose_grouped(model, tools, "j", ["a", "b"], workers=1)
    assert tools.count("design_detail") == tools.count("read_log") == 2
    assert [r["model_calls"] for r in got] == [1, 1] and all(r["grounded"] for r in got)


def test_huge_failure_preserves_check_counts_and_reason_without_mutation():
    raw = dict(design="a", stage="verify", detail=dict(
        failed_stage="verify", reason="failed" + "详情" * 8000 + "missing pins",
        verify=dict(passed=3, total=5003, failed_checks=["pin id"] * 5000),
        repair=[dict(strategy="pin", verdict="stop", before={"raw": "x" * 7000})]))
    original = copy.deepcopy(raw)
    body = context.tool_body(raw, 600)
    assert raw == original and len(body) <= 600
    d = json.loads(body)["detail"]
    assert d["verify"] == dict(passed=3, total=5003, failed_checks=["pin id"], failed_check_count=5000)
    assert d["reason"].startswith("failed") and d["reason"].endswith("missing pins")
    assert d["last_repair"] == dict(strategy="pin", verdict="stop")
    raw["detail"]["verify"]["failed_checks"][0] = "details" * 500
    assert json.loads(context.tool_body(raw, 600))["detail"]["verify"] == dict(
        passed=3, total=5003, failed_check_count=5000)


def test_compacted_log_keeps_last_explicit_error_and_terminal_status():
    log = "startup" * 300 + "\n" + FAILURE + "\n" + "trace" * 50 + "\nexit status 1"
    msg = dict(role="tool", name="read_log", content=json.dumps(dict(stage="flow", log_tail=log)))
    body = context.stub(msg, {})
    assert len(body) <= context.STUB_CHARS + len(context.STUB_NOTE)
    assert FAILURE in body and "exit status 1" in body and "startup" not in body
