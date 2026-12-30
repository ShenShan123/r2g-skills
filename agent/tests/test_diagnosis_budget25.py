"""Exercise the built-in turn loop, actual diagnosis scheduler and usage store offline."""
import json
import threading

import pytest

from r2g_agent import agent_loop, subagents, tools
from r2g_agent.jobs import JobStore


@pytest.fixture
def jobs(monkeypatch, tmp_path):
    for key in ("R2G_DIAG_TURN_LIMIT", "R2G_DIAG_GROUPED", "R2G_RSI_CONTEXT"):
        monkeypatch.delenv(key, raising=False)
    store = JobStore()
    monkeypatch.setattr(tools.RT, "store", store)
    names = ["a", "b", "c", "d", "local"]
    for d in names:
        log = tmp_path / d / "agent_logs"
        log.mkdir(parents=True)
        (log / "flow.log").write_text("unexpected width at pin " + d)
    ids = []
    for _ in range(2):
        jid = store.create_job("queue", {}, [{"name": d} for d in names])
        ids.append(jid)
        for d in names:
            reason = "内部错误：database is locked" if d == "local" else "flow failed"
            store.set_design(jid, d, project=str(tmp_path/d), status="failed", stage="flow",
                             detail=dict(failed_stage="flow", reason=reason))
    return ids


class Chat:
    """Main model requests batches of tools. Only diagnosis workers see the script below."""

    def __init__(self, *steps, worker="answer"):
        self.steps = iter(steps)
        self.worker = worker
        self.attempts = []
        self.prompts = []
        self.seq = 0

    def stream(self, messages, specs, system):
        if any(s["name"] == "diagnose_failures" for s in specs):
            self.prompts.append(system)
            for req in next(self.steps, []):
                args = dict(req)
                if args.get("cursor") is True:
                    args["cursor"] = json.loads(messages[-1]["content"])["next_cursor"]
                    assert args["cursor"]
                self.seq += 1
                yield dict(type="tool_call", id=str(self.seq), name="diagnose_failures", arguments=args)
        else:
            d = messages[0]["content"].split("design ")[1].split(" failed")[0]
            self.attempts.append(d)
            if self.worker == "error":
                raise OSError("sensitive")
            if self.worker == "retry" and specs:
                yield dict(type="tool_call", id="detail", name="design_detail", arguments={})
            else:
                yield dict(type="text", delta=json.dumps(dict(stage="flow", cause="width", confidence="high",
                                                              evidence="unexpected width at pin " + d)))
        yield dict(type="usage", total_tokens=10, usage_reported=True, stream_complete=True)
        yield dict(type="done")


def run(chat):
    sessions = agent_loop.SessionStore()
    sid = sessions.create()
    events = list(agent_loop.run_turn(chat, sessions, sid, "diagnose"))
    assert events[-1]["type"] == "done"
    assert tools.DIAG_TURN_BUDGET.get() is None
    results = [ev["result"] for ev in events if ev["type"] == "tool_result"]
    ledger = [c for c in sessions.usage(sid)["calls"] if c.get("subagent") == "diagnose_failures"]
    assert sum(r["subagent_model_calls"] for r in results) == len(ledger) == len(chat.attempts)
    return results, ledger


def test_same_step_cross_job_cursor_and_parallel_workers_share_one_turn(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "3")
    page = dict(job_id=jobs[0], designs=list("abcd"), max_designs=2, workers=4)
    deep = dict(job_id=jobs[1], mode="deep", designs=["a"], max_model_calls=1)
    chat = Chat([deep, page], [dict(page, cursor=True)], [dict(job_id=jobs[1], mode="deep")])
    results, _ = run(chat)
    assert [r["subagent_model_calls"] for r in results] == [1, 2, 0, 0]
    assert [r["dispatch"]["turn_budget"]["remaining"] for r in results] == [2, 0, 0, 0]
    assert [r["dispatch"]["model_call_limit"] for r in results] == [1, 2, 0, 0]
    assert results[2]["unresolved"] and results[2]["dispatch"]["budget_exhausted"]
    assert results[3]["diagnosed"] == 0
    assert results[3]["dispatch"]["turn_budget"] == dict(limit=3, spent=3, remaining=0, exhausted=True)


def test_parallel_credits_do_not_serialize_streams_or_overrun(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "2")
    barrier = threading.Barrier(2, timeout=3)

    class Concurrent(Chat):
        def stream(self, messages, specs, system):
            if not any(s["name"] == "diagnose_failures" for s in specs):
                barrier.wait()
            yield from super().stream(messages, specs, system)

    req = dict(job_id=jobs[0], mode="deep", workers=4)
    results, ledger = run(Concurrent([req], [req]))
    assert [r["diagnosed"] for r in results] == [2, 0]
    assert len(ledger) == 2 and all(c["stream_complete"] for c in ledger)


@pytest.mark.parametrize("mode", ["auto", "deep"])
def test_single_design_no_explicit_budget_retries_then_stops(jobs, monkeypatch, mode):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "2")
    req = dict(job_id=jobs[0], mode=mode, designs=["a"])
    results, _ = run(Chat([req], [dict(req, designs=["b"], max_model_calls=200)], worker="retry"))
    assert results[0]["diagnosed"] == 1
    assert [r["subagent_model_calls"] for r in results] == [2, 0]
    assert results[1]["unresolved"] == ["b"]


@pytest.mark.parametrize("adaptive", ["1", "0"])
def test_unused_slots_available_later_and_cache_works_after_exhaustion(jobs, monkeypatch, adaptive):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "2")
    monkeypatch.setenv("R2G_RSI_CONTEXT", adaptive)
    base = dict(job_id=jobs[0], designs=["a"])
    results, _ = run(Chat([base], [dict(base, designs=["b"])], [dict(base, designs=["a", "local", "d"])]))
    assert [r["subagent_model_calls"] for r in results] == [1, 1, 0]
    assert results[2]["dispatch"]["local"] == results[2]["dispatch"]["reused"] == 1
    assert results[2]["unresolved"] == ["d"]


def test_group_fallback_and_provider_errors_are_billed(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "2")
    monkeypatch.setenv("R2G_DIAG_GROUPED", "1")
    req = dict(job_id=jobs[0], workers=4, designs=["a", "b", "c", "d"])
    results, ledger = run(Chat([req], [dict(req, mode="deep")], worker="error"))
    assert results[0]["diagnosed"] == results[1]["subagent_model_calls"] == 0
    assert len(ledger) == len(results[0]["incomplete"]) == 2
    assert results[0]["dispatch"]["turn_budget"]["spent"] == 2
    assert all(not c["usage_reported"] and not c["stream_complete"] for c in ledger)
    assert "sensitive" not in str(results)


def test_failure_after_stream_neither_refunds_nor_invents_token_usage(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "1")

    def broken_parser(text):
        raise RuntimeError("invalid verdict")

    monkeypatch.setattr(subagents, "_parse", broken_parser)
    req = dict(job_id=jobs[0], designs=["a"])
    results, ledger = run(Chat([req], [req]))
    assert "error" in results[0] and results[0]["dispatch"]["turn_budget"]["spent"] == 1
    assert results[1]["subagent_model_calls"] == 0 and results[1]["unresolved"] == ["a"]
    assert len(ledger) == 1 and not ledger[0]["usage_reported"] and ledger[0].get("total_tokens") is None


def test_bad_cursor_and_local_page_do_not_consume_allowance(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "1")
    req = dict(job_id=jobs[0], designs=["a"])
    results, _ = run(Chat([dict(req, cursor="bad"), dict(req, max_model_calls=0)], [req]))
    assert "error" in results[0] and results[1]["dispatch"]["budget_exhausted"]
    assert [r["dispatch"]["turn_budget"]["remaining"] for r in results] == [1, 1, 0]


@pytest.mark.parametrize("raw", ["0", "-1", "oops", "1.0"])
def test_zero_or_invalid_limit_allows_local_only(jobs, monkeypatch, raw):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", raw)
    req = dict(job_id=jobs[0])
    results, ledger = run(Chat([req, dict(req, mode="deep"), dict(req, mode="records")]))
    assert not ledger and [r["diagnosed"] for r in results] == [1, 0, 1]
    report = results[0]["dispatch"]["turn_budget"]
    assert report["remaining"] == 0 and ("config_error" in report) == (raw != "0")


def test_unset_limit_preserves_independent_page_budgets(jobs):
    req = dict(job_id=jobs[0], max_model_calls=1, mode="deep")
    chat = Chat([req, req])
    results, _ = run(chat)
    assert [r["subagent_model_calls"] for r in results] == [1, 1]
    assert all("turn_budget" not in r["dispatch"] for r in results)
    assert all(p == agent_loop.system_prompt() for p in chat.prompts)


def test_interleaved_sessions_and_next_turn_are_independent(jobs, monkeypatch):
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "1")
    sessions = agent_loop.SessionStore()
    sid = sessions.create()
    req = dict(job_id=jobs[0], designs=["a"], mode="deep")

    def turns(session):
        chat = Chat([req], [req])
        for ev in agent_loop.run_turn(chat, sessions, session, "diagnose"):
            if ev["type"] == "tool_result":
                assert tools.DIAG_TURN_BUDGET.get() is None
                yield ev["result"]["subagent_model_calls"]

    a = turns(sid)
    assert next(a) == 1
    assert list(turns(sessions.create())) == [1, 0]
    monkeypatch.setenv("R2G_DIAG_TURN_LIMIT", "2")
    assert list(a) == [0]
    assert list(turns(sid)) == [1, 1]
