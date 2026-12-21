"""Diagnosis sub-agents (r2g_agent/subagents.py, tools.diagnose_failures)."""
from pathlib import Path

from r2g_agent import agent_loop, subagents, tools
from r2g_agent.jobs import JobStore, FAILED, RUNNING


class PerDesignModel:
    """A scripted sub-agent model: reads design_detail then read_log, then answers for whichever design it saw."""
    def __init__(self, evidence_ok=True):
        self.evidence_ok = evidence_ok
        self.calls = 0

    def stream(self, messages, specs, system=""):
        self.calls += 1
        names = {s["name"] for s in specs}
        assert names <= set(subagents.READ_ONLY)                # never a writing tool
        n_tool = sum(m["role"] == "tool" for m in messages)
        if n_tool == 0:
            yield {"type": "tool_call", "id": "a", "name": "design_detail", "arguments": {}}
        elif n_tool == 1:
            yield {"type": "tool_call", "id": "b", "name": "read_log", "arguments": {"stage": "flow"}}
        else:
            ev = "[ERROR PDN-0185] Insufficient width" if self.evidence_ok else "something it never read"
            yield {"type": "text", "delta": '{"stage": "flow", "error_code": "PDN-0185", "cause": "core too small", '
                                            '"evidence": "%s", "class": "backend_flow", "next_step": "grow the core", '
                                            '"confidence": "high"}' % ev}
        yield {"type": "usage", "input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
        yield {"type": "done", "stop_reason": "end"}


def _job(tmp_path, n=3):
    st = JobStore(); tools.RT.store = st
    designs = []
    for i in range(n):
        p = tmp_path / ("d%d" % i); (p / "agent_logs").mkdir(parents=True)
        (p / "agent_logs" / "flow.log").write_text("ok\n[ERROR PDN-0185] Insufficient width   of core\nmake: *** Error 1\n")
        designs.append({"name": "d%d" % i, "project": str(p)})
    jid = st.create_job("t", {}, designs)
    st.set_job(jid, RUNNING)
    for d in designs:
        st.set_design(jid, d["name"], project=d["project"], status=FAILED, stage="flow",
                      detail={"failed_stage": "flow", "reason": "flow failed"})
    return jid


def test_each_design_gets_its_own_grounded_verdict(tmp_path):
    jid = _job(tmp_path)
    got = [subagents.diagnose_one(PerDesignModel(), tools, jid, "d%d" % i) for i in range(3)]
    assert all(v["grounded"] and v["error_code"] == "PDN-0185" and v["model_calls"] == 3 for v in got)
    assert len(got[0]["usage"]) == 3


def test_an_ungrounded_claim_is_marked(tmp_path):
    jid = _job(tmp_path, 1)
    v = subagents.diagnose_one(PerDesignModel(evidence_ok=False), tools, jid, "d0")
    assert v["cause"] == "core too small" and v["grounded"] is False


def test_tool_groups_verdicts_and_feeds_the_cost_ledger(tmp_path, fake_adapter):
    jid = _job(tmp_path, 4)
    ss = agent_loop.SessionStore(); sid = ss.create()

    class Main:
        """main chat: one diagnose_failures call, then an answer; sub-agents run on the same adapter"""
        def __init__(self):
            self.sub = PerDesignModel(); self.n = 0
        def stream(self, messages, specs, system=""):
            # A sub-agent's final call can legitimately have no tools.
            if system == subagents.SYSTEM:
                yield from self.sub.stream(messages, specs, system); return
            self.n += 1
            if self.n == 1:
                yield {"type": "tool_call", "id": "m1", "name": "diagnose_failures", "arguments": {"job_id": jid}}
            else:
                yield {"type": "text", "delta": "all four ran out of core"}
            yield {"type": "usage", "input_tokens": 5, "output_tokens": 1, "total_tokens": 6}
            yield {"type": "done", "stop_reason": "end"}
    evs = list(agent_loop.run_turn(Main(), ss, sid, "why did they fail?"))
    res = [e for e in evs if e["type"] == "tool_result"][0]["result"]
    assert res["diagnosed"] == 4 and res["groups"][0]["count"] == 4 and res["groups"][0]["error_code"] == "PDN-0185"
    assert all(v["grounded"] for v in res["verdicts"]) and res["subagent_model_calls"] == 12   # per-design default
    assert not any(v.get("carried_from") for v in res["verdicts"])
    u = ss.usage(sid)
    assert u["model_calls"] == 2 + 12                                    # main calls + every sub-agent call
    assert sum(1 for c in u["calls"] if c.get("subagent") == "diagnose_failures") == 12


def test_without_a_chat_model_it_says_so(tmp_path):
    jid = _job(tmp_path, 1)
    assert "needs the chat's model" in tools.call("diagnose_failures", {"job_id": jid})["error"]


def test_grouped_diagnosis_runs_one_subagent_per_signature_and_checks_carry_over(tmp_path):
    jid = _job(tmp_path, 4)                               # four designs, one recorded failure signature
    # the fourth design's log shows a DIFFERENT error: the group verdict must not be carried over to it
    (tmp_path / "d3" / "agent_logs" / "flow.log").write_text("[ERROR GRT-0116] congestion too high\n")
    model = PerDesignModel()
    got = subagents.diagnose_grouped(model, tools, jid, ["d0", "d1", "d2", "d3"])
    carried = [v for v in got if v.get("carried_from")]
    assert sorted(v["design"] for v in carried) == ["d1", "d2"]
    assert [v["design"] for v in got] == ["d0", "d1", "d2", "d3"]
    assert model.calls == 2 * 3                           # d0 (the group) + d3 (re-diagnosed), 3 calls each
    assert all(v["model_calls"] == 0 for v in carried)
