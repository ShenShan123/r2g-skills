"""Deterministic, offline budget, grounding and isolation tests for diagnosis dispatch."""
import json
import threading
import time

import pytest
from r2g_agent import tools, subagents
from r2g_agent.jobs import JobStore


class Probe:
    def __init__(self, steps=1):
        self.steps = steps
        self.started = []
        self.lock = threading.Lock()
        self.peak = self.active = 0
        self.notes = []

    def stream(self, messages, specs, system):
        intro = messages[0]["content"]
        name = intro.split("design ")[1].split(" failed")[0]
        with self.lock:
            self.started.append(name)
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(.002)
        with self.lock:
            self.active -= 1
        n = sum(m["role"] == "tool" for m in messages)
        self.notes.append(messages[-1].get("content", ""))
        if n + 1 < self.steps:
            yield dict(type="tool_call", name="design_detail", id=str(n), arguments={})
        else:
            ev = next(line for line in intro.splitlines() if line.startswith("[ERROR"))
            body = dict(stage="flow", cause="local error", evidence=ev,
                        error_code=ev.split()[1].rstrip("]"), confidence="high")
            yield dict(type="text", delta=json.dumps(body))
        yield dict(type="usage", total_tokens=21)
        yield dict(type="done")


@pytest.fixture
def batch(tmp_path, monkeypatch):
    store = JobStore()
    monkeypatch.setattr(tools.RT, "store", store)
    monkeypatch.delenv("R2G_DIAG_GROUPED", raising=False)
    names = ["a", "b", "c", "d", "e"]
    jid = store.create_job("queue", {}, [{"name": d} for d in names])
    for d, code in zip(names, ["ABC-0001", "ABC-0001", "ABC-0002", "XYZ-0001", "ABC-0001"]):
        p = tmp_path / d
        (p / "agent_logs").mkdir(parents=True)
        (p / "agent_logs/flow.log").write_text(f"[ERROR {code}] unexpected width at pin {d}\n")
        store.set_design(jid, d, project=str(p), status="failed", stage="flow",
                         detail=dict(failed_stage="flow", reason=f"flow failed: {code}"))
    ledger = []
    usage = tools.CURRENT_USAGE.set(ledger.append)
    cache = tools.DIAG_CACHE.set({})
    try:
        def go(probe, **kw):
            token = tools.CURRENT_ADAPTER.set(probe)
            try:
                return tools.diagnose_failures(jid, **kw)
            finally:
                tools.CURRENT_ADAPTER.reset(token)
        yield go, ledger
    finally:
        tools.CURRENT_USAGE.reset(usage)
        tools.DIAG_CACHE.reset(cache)


def test_first_wave_spreads_across_failures_and_restores_display_order(batch):
    run, ledger = batch
    model = Probe()
    v = run(model, max_model_calls=3, workers=2)
    assert set(model.started) == {"a", "c", "d"} and 1 <= model.peak <= 2
    assert [x["design"] for x in v["verdicts"]] == ["a", "c", "d"]
    assert v["not_diagnosed"] == ["b", "e"] and v["dispatch"]["budget_exhausted"]
    assert v["subagent_model_calls"] == len(ledger) == 3
    assert all("No more tool calls" in text for text in model.notes)


@pytest.mark.parametrize("workers", [1, 2, 4])
def test_incomplete_workers_bill_every_call_and_do_not_starve_peers(batch, workers):
    run, ledger = batch
    model = Probe(3)
    result = run(model, max_model_calls=11, workers=workers)
    assert len(ledger) == len(model.started) == result["subagent_model_calls"] == 11
    assert result["diagnosed"] == 1 and result["verdicts"][0]["design"] == "a"
    assert set(result["not_diagnosed"]) == set(result["incomplete"]) == set("bcde")
    assert all(model.started.count(d) >= 2 for d in "abcde")
    assert model.peak <= workers and any("Already present" in m for m in model.notes)


def test_identical_turn_reuses_only_confirmed_and_unchanged_evidence(batch, tmp_path):
    run, ledger = batch
    probe = Probe()
    first = run(probe, designs=["a"])
    assert first["verdicts"][0]["grounded"]
    second = run(probe, designs=["a"])
    assert second["dispatch"]["reused"] == 1 and second["subagent_model_calls"] == 0
    assert len(ledger) == 1 and second["verdicts"][0]["source"] == "turn_cache"
    (tmp_path/"a/agent_logs/flow.log").write_text("[ERROR NEW-0123] different failure\n")
    assert run(probe, designs=["a"])["verdicts"][0]["error_code"] == "NEW-0123"
    assert run(probe, designs=["a"], mode="deep")["subagent_model_calls"] == 1
    assert len(ledger) == 3


def test_group_retry_cannot_reset_budget(batch, monkeypatch):
    run, ledger = batch
    monkeypatch.setenv("R2G_DIAG_GROUPED", "1")
    result = run(Probe(), max_model_calls=3)
    assert result["subagent_model_calls"] == len(ledger) == 3
    assert result["not_diagnosed"] and result["dispatch"]["budget_exhausted"]


def test_limits_and_no_model(batch):
    run, ledger = batch
    model = Probe()
    assert len(run(model, max_model_calls=0)["not_diagnosed"]) == 5
    for bad in (True, -1, 201, "12"):
        assert "error" in run(model, max_model_calls=bad)
    for bad in (False, 0, 5):
        assert "error" in run(model, workers=bad)
    assert not ledger


def test_cancel_stream_keeps_partial_usage_and_blocks_queue(batch):
    run, ledger = batch
    cancelled = threading.Event()

    class Cancel:
        def stream(self, *args):
            yield dict(type="usage", total_tokens=3)
            cancelled.set()
            yield dict(type="done")

    marker = tools.CURRENT_STOP.set(cancelled.is_set)
    try:
        r = run(Cancel(), max_model_calls=10, workers=1)
        assert len(r["not_diagnosed"]) == 5 and r["diagnosed"] == 0
        assert len(ledger) == 1 and not ledger[0]["stream_complete"] and ledger[0]["total_tokens"] == 3
    finally:
        tools.CURRENT_STOP.reset(marker)


def test_guarded_local_evidence():
    row = dict(status="failed", stage="repair", name="x", detail=dict(
        reason="修复后仍未双清：DRC stuck，LVS clean", failed_stage="repair",
        signoff=dict(dual_clean=False, drc="stuck", lvs="clean", lvs_mismatches=0, drc_violations=None),
        repair=[dict(check="drc", verdict="stop_stuck")]))
    assert subagents.from_record(row)["error_code"] == "stop_stuck"
    row["detail"]["repair"].append(dict(check="drc", verdict="cleared"))
    assert subagents.from_record(row) is None
    image = dict(status="failed", stage="graph", name="x", detail=dict(
        failed_stage="verify", reason="图像数据集未通过（status=invalid），未通过项：a；b"))
    tail = " [FAIL] a values\n [FAIL] b units\nERROR: image verifier failed"
    assert subagents.from_log(image, tail)["stage"] == "verify"
    assert not subagents.from_log(image, tail.replace("b units", "x units"))
    flow = dict(status="failed", stage="flow", name="x", detail=dict(failed_stage="flow", reason="布局布线失败"))
    log = "[ERROR PPL-0024] Number of IO pins (5) exceeds maximum number of available positions (4)."
    assert subagents.from_log(flow, log)["error_code"] == "PPL-0024"
    assert not subagents.from_log(flow, log + "\n[ERROR DPL-0001] Other issue")


def test_grouped_requires_substantive_high_confidence_evidence():
    ev = "[ERROR PDN-0185]"
    verdict = dict(grounded=True, _reusable=True, confidence="high", error_code="PDN-0185", evidence=ev)
    line = ev + " Insufficient width"
    assert not subagents._applies(verdict, line)
    verdict.update(evidence=line)
    assert subagents._applies(verdict, line)
    assert not subagents._applies(dict(verdict, confidence="medium"), line)
    assert not subagents._applies(dict(verdict, _reusable=False), line)


def test_bad_tool_event_cannot_erase_peer_accounting(batch):
    run, ledger = batch

    class Broken(Probe):
        def stream(self, messages, *args):
            if "design a failed" in messages[0]["content"]:
                yield dict(type="tool_call", name="read_log")
                yield dict(type="done")
            else:
                yield from super().stream(messages, *args)

    response = run(Broken())
    assert response["diagnosed"] == 4
    assert response["not_diagnosed"] == ["a"]
    assert len(ledger) == response["subagent_model_calls"] == 5


def test_missing_reports_require_both_tracebacks_and_matching_record(batch, tmp_path):
    run, ledger = batch
    jid = tools.RT.store.jobs()[0]["id"]
    detail = dict(failed_stage="repair", reason="修复后仍未双清：DRC missing，LVS missing",
                  signoff=dict(dual_clean=False, drc="missing", lvs="missing"))
    tools.RT.store.set_design(jid, "a", stage="repair", status="failed", detail=detail)
    log = tmp_path / "a/agent_logs/repair.log"
    trace = ('Traceback (most recent call last):\n  File "/opt/extract_{}.py", line 14, in <module>\n'
             "    import report_io\nModuleNotFoundError: No module named 'report_io'\n")
    both = trace.format("drc") + trace.format("lvs")
    for text in [trace.format("drc"), trace.format("lvs"), both + "Traceback (most recent call last):\n",
                 both.replace("report_io", "other")]:
        log.write_text(text)
        assert run(None, designs=["a"], max_model_calls=0)["not_diagnosed"] == ["a"]
    log.write_text(both)
    verdict = run(None, designs=["a"])["verdicts"][0]
    assert verdict["source"] == "log" and "unknown" in verdict["cause"] and not ledger


def test_last_slot_never_runs_a_tool_without_a_reader(batch, monkeypatch):
    run, ledger = batch
    real = tools.call
    extra = []

    def counted(name, args):
        if name == "read_rtl":
            extra.append(name)
        return real(name, args)

    class Read:
        def stream(self, *args):
            yield dict(type="tool_call", id="t1", name="read_rtl", arguments={})
            yield dict(type="done")

    monkeypatch.setattr(tools, "call", counted)
    result = run(Read(), max_model_calls=2)
    assert len(ledger) == 2 and result["diagnosed"] == 0 and not extra
    assert set(result["incomplete"].values()) == {"model_call_budget"}


def test_missing_done_does_not_publish_or_cache_partial_model_output(batch):
    run, ledger = batch

    class Cut(Probe):
        def stream(self, *args):
            for event in super().stream(*args):
                if event["type"] != "done":
                    yield event

    assert run(Cut(), designs=["a"])["incomplete"] == {"a": "incomplete model stream"}
    assert not ledger[0]["stream_complete"]
    assert run(Probe(), designs=["a"])["subagent_model_calls"] == 1


@pytest.mark.parametrize("workers", [1, 2, 3, 4])
@pytest.mark.parametrize("budget", [3, 4, 5, 6, 7, 8])
def test_last_budget_wave_offers_only_a_final_answer(batch, workers, budget):
    run, ledger = batch
    reads = []

    class ToolIfAvailable(Probe):
        def stream(self, messages, specs, system):
            final = "No more tool calls" in messages[-1]["content"]
            assert bool(specs) != final
            if specs:
                reads.append(messages[0]["content"])
                yield dict(type="tool_call", name="design_detail", id="first", arguments={})
                yield dict(type="done")
                return
            yield from super().stream(messages, specs, system)

    result = run(ToolIfAvailable(), designs=["a", "b", "c"], mode="deep",
                 max_model_calls=budget, workers=workers)
    assert result["diagnosed"] == 3 and not result["incomplete"]
    assert all(v["grounded"] for v in result["verdicts"])
    assert result["subagent_model_calls"] == len(ledger) == budget
    assert len(reads) == budget - 3
