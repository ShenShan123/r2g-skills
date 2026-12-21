"""Offline tests for diagnostic routing, bounded reads and wire context."""
import json
from pathlib import Path

from r2g_agent import context, subagents, tools
from r2g_agent.jobs import JobStore


def batch(tmp_path):
    store = tools.RT.store = JobStore()
    records = [
        ("drc", "repair", dict(reason="修复后仍未双清：DRC fail，LVS clean",
                               signoff=dict(dual_clean=False, drc="fail", drc_violations=2,
                                            lvs="clean", lvs_mismatches=0))),
        ("verify", "verify", dict(reason="数据集校验未通过：1/2，未通过项：ext.irdrop",
                                  verify=dict(passed=1, total=2, failed_checks=["ext.irdrop"]))),
        ("stuck", "repair", dict(reason="修复后仍未双清：DRC stuck，LVS clean",
                                 signoff=dict(dual_clean=False, drc="stuck", lvs="clean"))),
        ("skip", "flow", dict(filtered=True))]
    jid = store.create_job("test", {}, [{"name": n} for n, _, _ in records])
    for name, stage, detail in records:
        store.set_design(jid, name, project=str(tmp_path / name), stage=stage, status="failed",
                         detail=dict(detail, failed_stage=stage))
    return jid


def test_records_and_ambiguous_fallback(tmp_path, monkeypatch):
    jid = batch(tmp_path)
    r = tools.diagnose_failures(jid, mode="records")
    assert r["failed"] == 3 and r["not_diagnosed"] == ["stuck"]
    assert r["subagent_model_calls"] == 0
    assert [v["class"] for v in r["verdicts"]] == ["signoff_drc", "dataset_check"]
    assert all(v["grounded"] and v["source"] == "record" for v in r["verdicts"])
    seen = []
    def fake(adapter, mod, job, todo, should_stop):
        seen.extend(todo)
        return [dict(design=d, grounded=False, model_calls=1) for d in todo]
    monkeypatch.delenv("R2G_DIAG_GROUPED", raising=False)
    monkeypatch.setattr(subagents, "diagnose_many", fake)
    token = tools.CURRENT_ADAPTER.set(object())
    try:
        r = tools.diagnose_failures(jid, ["drc", "skip", "stuck", "stuck", "verify"])
        assert seen == ["stuck"] and r["subagent_model_calls"] == 1
        assert [v["design"] for v in r["verdicts"]] == ["drc", "stuck", "verify"]
        tools.diagnose_failures(jid, ["verify"], mode="deep")
        assert seen == ["stuck", "verify"]
        assert tools.diagnose_failures(jid, [])["diagnosed"] == 0
    finally:
        tools.CURRENT_ADAPTER.reset(token)


def test_contradiction_and_cancellation(tmp_path, monkeypatch):
    jid = batch(tmp_path)
    row = tools.RT.store.design(jid, "drc")
    row["detail"]["signoff"]["drc_violations"] = 0
    assert subagents.from_record(row) is None
    row = tools.RT.store.design(jid, "verify")
    row["detail"]["verify"]["passed"] = 2
    assert subagents.from_record(row) is None
    done = []
    def one(*args, **kw):
        done.append(args[-1])
        return dict(design=args[-1])
    monkeypatch.setattr(subagents, "diagnose_one", one)
    assert subagents.diagnose_many(None, None, jid, ["a", "b"], 1, lambda: bool(done)) == [{"design": "a"}]
    token = tools.CURRENT_STOP.set(lambda: True)
    try:
        r = tools.diagnose_failures(jid)
        assert r["not_diagnosed"] == ["drc", "verify", "stuck"]
    finally:
        tools.CURRENT_STOP.reset(token)


def test_latest_events_and_oversized_tail(tmp_path, monkeypatch):
    jid = batch(tmp_path)
    with tools.RT.store._conn(write=True) as c:
        c.executemany("INSERT INTO events (job_id,design,message) VALUES (?,?,?)",
                      ((jid, "verify" if i < 2001 else "drc", str(i)) for i in range(2021)))
    assert [int(e["message"]) for e in tools.design_detail(jid, "drc")["events"]] == list(range(2006, 2021))
    p = tmp_path / "drc/agent_logs/repair.log"
    p.parent.mkdir(parents=True)
    p.write_text("长行" * 90000 + "\n[ERROR] 最后一行")
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("whole log")))
    result = tools.read_log(jid, "drc", "repair")
    assert result["truncated"] and len(result["log_tail"]) <= 10000
    assert json.loads(context.tool_body(result, 800))["log_tail"].endswith("[ERROR] 最后一行")


def test_stage_and_own_evidence_are_required(tmp_path, fake_adapter):
    jid = batch(tmp_path)
    v = dict(evidence="修复后仍未双清：DRC fail，LVS clean", stage="flow", cause="wrong stage")
    adapter = fake_adapter([[dict(type="text", delta=json.dumps(v))]])
    assert not subagents.diagnose_one(adapter, tools, jid, "drc")["grounded"]
    assert not subagents._applies(dict(v, grounded=True, error_code="PDN-0185"), "PDN-0185 other failure")
    assert not subagents._applies(dict(v, grounded=False), v["evidence"])


def test_context_preserves_failure_and_short_results(monkeypatch):
    detail = dict(history="x" * 20000, failed_stage="repair", reason="DRC fail",
                  repair=[dict(strategy="fix", verdict="regressed")])
    obj = dict(design="d", stage="repair", status="failed", detail=detail, events=["long" * 800])
    assert json.loads(context.tool_body(obj, 500))["detail"]["last_repair"]["verdict"] == "regressed"
    original = json.dumps(obj)
    tiny = '{"ok": true}'
    messages = [dict(role="user", content="help"),
                dict(role="assistant", tool_calls=[dict(id=str(i), name="design_detail") for i in range(3)])]
    messages += [dict(role="tool", tool_call_id=str(i), name="design_detail", content=body)
                 for i, body in enumerate([tiny, original, original])]
    # The model has consumed the batch. Its results are now eligible for compression.
    messages.append(dict(role="assistant", content="answer"))
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "30000")
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "24000")
    assert context.plan(messages)
    view = context.view(messages)[:-1]
    assert view[-3]["content"] == tiny and view[-1]["content"] == original
    assert "DRC fail" in view[-2]["content"] and "regressed" in view[-2]["content"]
    assert not context.plan(messages) and messages[-3]["content"] == original
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "1300")
    assert context.plan(messages) and context.view_size(messages) <= 1300
    assert len(context.view(messages)) == len(messages)


def test_large_diagnosis_retains_followup(tmp_path):
    batch_result = tools.diagnose_failures(batch(tmp_path), mode="records")
    batch_result["verdicts"][0]["cause"] = "x" * 20000
    summary = json.loads(context.tool_body(batch_result, 2000))
    assert summary["truncated"] and summary["not_diagnosed"] == ["stuck"] and len(summary["groups"]) == 2

def test_incomplete_and_broken_model_calls_are_counted(tmp_path, fake_adapter):
    jid = batch(tmp_path)
    class Interrupted:
        def stream(self, *args):
            yield {"type": "usage", "output_tokens": 2}
            raise OSError("private diagnostic")
    v = subagents.diagnose_one(Interrupted(), tools, jid, "stuck")
    assert v["model_calls"] == 1 and len(v["usage"]) == 1
    assert not v["usage"][0]["stream_complete"] and "private" not in v["error"]
    v = subagents.diagnose_one(fake_adapter([[]]), tools, jid, "stuck", max_steps=1)
    assert v["usage"] == [dict(usage_reported=False, stream_complete=True)]
