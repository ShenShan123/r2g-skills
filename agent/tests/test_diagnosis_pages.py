"""Large batches should be inspectable through the same wire view as the agent."""
import json

import pytest

from r2g_agent import agent_loop, context, tools
from r2g_agent.jobs import JobStore


def batch(monkeypatch, count):
    store = JobStore()
    monkeypatch.setattr(tools.RT, "store", store)
    names = [f"accumulator_dma_decoder_core_{i:04}" for i in range(count)]
    detail = dict(failed_stage="verify", reason="数据集校验未通过：7/8，未通过项：nets",
                  verify=dict(total=8, passed=7, failed_checks=["nets"]))
    jid = store.create_job("diagnosis", {}, [dict(name=n, detail=detail) for n in names])
    with store._conn(write=True) as c:
        c.execute("UPDATE designs SET status='failed', stage='verify' WHERE job_id=?", (jid,))
    return jid, names


@pytest.mark.parametrize("count", [360, 700])
def test_auto_pages_cover_each_design_once_on_the_wire(monkeypatch, count):
    jid, names = batch(monkeypatch, count)
    args = dict(job_id=jid, max_model_calls=0, max_designs=40)
    seen = []
    while True:
        raw = tools.call("diagnose_failures", args)
        body = context.tool_body(raw, 12000)
        assert len(body) <= 12000
        page = json.loads(body)
        assert not page["unresolved"] and page["subagent_model_calls"] == 0
        assert page["groups"][0]["count"] == page["diagnosed"]
        seen.extend(page["groups"][0]["designs"])
        assert page["unchecked_count"] == count - len(seen)
        assert raw["not_diagnosed"] == names[len(seen):]
        if not page["next_cursor"]:
            break
        assert page["next_cursor"] != args.get("cursor") and len(seen) < count
        args["cursor"] = page["next_cursor"]
    assert seen == names


@pytest.mark.parametrize("mode", ["auto", "records"])
def test_one_local_overview_keeps_group_evidence_and_followups(monkeypatch, mode):
    jid, names = batch(monkeypatch, 700)
    store = tools.RT.store
    store.set_design(jid, names[-1], detail={"filtered": True})
    store.set_design(jid, names[-2], detail={"reason": "unknown"})
    store.set_design(jid, names[-3], detail={"reason": "内部错误：database is locked", "failed_stage": "verify"})
    raw = tools.call("diagnose_failures", dict(job_id=jid, mode=mode, max_model_calls=0))
    assert raw["diagnosed"] == len(raw["verdicts"]) == 698
    assert raw["groups"][0]["designs"] == names[:-3]
    body = context.tool_body(raw, 12000)
    assert len(body) < 1500
    summary = json.loads(body)
    assert summary["local_scan"] and summary["truncated"] and summary["failed"] == 699
    assert summary["next_cursor"] is None and summary["unchecked_count"] == 0
    assert summary["subagent_model_calls"] == summary["unconfirmed_count"] == 0
    assert summary["unresolved_count"] == 1 and summary["unresolved"] == [names[-2]]
    assert summary["group_count"] == 2 and [g["count"] for g in summary["groups"]] == [697, 1]
    assert "nets" in summary["groups"][0]["example_cause"]
    assert summary["groups"][1]["example_design"] == names[-3]
    # Compacting the model view must leave the direct API's full result intact.
    assert raw["groups"][0]["designs"] == names[:-3]


def test_large_batch_fits_one_chat_tool_request(monkeypatch, fake_adapter):
    jid, _ = batch(monkeypatch, 700)
    sessions = agent_loop.SessionStore()
    sid = sessions.create()
    request = dict(type="tool_call", id="one", name="diagnose_failures",
                   arguments=dict(job_id=jid, mode="auto", max_model_calls=0))
    model = fake_adapter([[request], [dict(type="text", delta="700 failures")]])
    list(agent_loop.run_turn(model, sessions, sid, "Explain the failures"))
    assert sessions.usage(sid)["model_calls"] == 2  # tool request plus final reply
    body = model.seen[1][-1]["content"]
    summary = json.loads(body)
    assert len(body) < 1000 and summary["groups"][0]["count"] == 700
    assert summary["next_cursor"] is None and summary["subagent_model_calls"] == 0


def test_overview_limits_preserve_totals_and_complete_names(monkeypatch):
    jid, names = batch(monkeypatch, 700)
    with tools.RT.store._conn(write=True) as c:
        c.execute("UPDATE designs SET detail='{}' WHERE job_id=? AND name!=?", (jid, names[0]))
    raw = tools.diagnose_failures(jid, max_model_calls=0)
    assert raw["not_diagnosed"] == raw["unresolved"] == names[1:]
    for limit in (12000, 1000, 500, 300, 100, 2):
        body = context.tool_body(raw, limit)
        assert len(body) <= limit
        summary = json.loads(body)
        if limit >= 500:
            assert summary["diagnosed"] == 1 and summary["unresolved_count"] == 699
            assert summary["unchecked_count"] == 0 and summary["next_cursor"] is None
            sample = summary["unresolved"]
            assert sample and len(sample) < 699 and sample == names[1:1 + len(sample)]
        if limit >= 1000:
            assert summary["groups"][0]["example_design"] == names[0]


def test_local_scan_includes_logs_without_loading_unrelated_cache(monkeypatch, tmp_path):
    jid, names = batch(monkeypatch, 41)
    store = tools.RT.store
    for name in names:
        store.set_design(jid, name, stage="flow", project=str(tmp_path / name),
                         detail=dict(failed_stage="flow", reason="布局布线失败"))
    log = tmp_path / names[-1] / "agent_logs" / "flow.log"
    log.parent.mkdir(parents=True)
    log.write_text("[ERROR PPL-0024] Number of IO pins (7) exceeds maximum number of available positions (4).")
    events = []
    monkeypatch.setattr(store, "design_events", lambda job, name: events.append(name))
    token = tools.DIAG_CACHE.set({("other-job", names[0], "key"): {}})
    try:
        raw = tools.diagnose_failures(jid, max_model_calls=0)
    finally:
        tools.DIAG_CACHE.reset(token)
    assert raw["unresolved"] == names[:-1] and not events
    assert raw["groups"][0]["error_code"] == "PPL-0024" and raw["diagnosed"] == 1
    assert raw["dispatch"]["local"] == 1 and raw["dispatch"]["pending_initially"] == 40


def test_scan_cancellation_and_default_page_caps(monkeypatch):
    jid, names = batch(monkeypatch, 80)
    for kwargs in (dict(designs=names, max_model_calls=0), dict(max_model_calls=1), dict(mode="records")):
        page = tools.diagnose_failures(jid, **kwargs)
        assert page["diagnosed"] == 12 and page["unchecked_count"] == 68 and page["next_cursor"]
    stop = iter([False] * 17 + [True])
    token = tools.CURRENT_STOP.set(lambda: next(stop))
    try:
        raw = tools.diagnose_failures(jid, max_model_calls=0)
    finally:
        tools.CURRENT_STOP.reset(token)
    summary = json.loads(context.tool_body(raw, 12000))
    assert summary["diagnosed"] == 17 and summary["unresolved_count"] == 0
    assert summary["unchecked_count"] == 63 and raw["not_diagnosed"] == names[17:]


def test_shortlist_distinguishes_unresolved_from_unchecked(monkeypatch):
    jid, names = batch(monkeypatch, 5)
    a, b, c, d, e = names
    store = tools.RT.store
    store.set_design(jid, d, detail={"reason": "not yet confirmed"})
    store.set_design(jid, e, detail={"filtered": True})
    args = dict(job_id=jid, mode="records", designs=[d, b, b, e, a, c], max_designs=2)
    result = tools.diagnose_failures(**args)
    assert result["not_diagnosed"] == [d, a, c]
    assert result["unresolved"] == [d] and result["unchecked_count"] == 2
    assert json.loads(context.tool_body(result, 12000)) == result
    end = tools.diagnose_failures(**args, cursor=result["next_cursor"])
    assert [v["design"] for v in end["verdicts"]] == [a, c]
    assert end["not_diagnosed"] == [] and end["unchecked_count"] == 0
    assert end["next_cursor"] is None


def test_cursor_rejects_changed_candidates_and_budget_before_dispatch(monkeypatch):
    jid, names = batch(monkeypatch, 5)
    args = dict(job_id=jid, max_model_calls=0, max_designs=2)
    cursor = tools.diagnose_failures(**args)["next_cursor"]
    for bad in (True, "", "0", "garbage", cursor + "9"):
        assert "error" in tools.diagnose_failures(**args, cursor=bad)
    for override in (dict(designs=names[::-1]), dict(max_model_calls=1)):
        assert "error" in tools.diagnose_failures(**{**args, **override}, cursor=cursor)
    tools.RT.store.set_design(jid, names[-1], detail={"reason": "a changed failure"})
    assert "error" in tools.diagnose_failures(**args, cursor=cursor)
    cursor = tools.diagnose_failures(**args)["next_cursor"]
    tools.RT.store.set_design(jid, names[0], status="passed")
    assert "error" in tools.diagnose_failures(**args, cursor=cursor)


def test_large_groups_always_have_valid_json(monkeypatch):
    jid, _ = batch(monkeypatch, 80)
    result = tools.diagnose_failures(jid, max_model_calls=0, max_designs=40)
    result["groups"] = [dict(grounded=True, count=1, designs=[v["design"]],
                             error_code="X" * 1000, stage="verify") for v in result["verdicts"]]
    body = context.tool_body(result, 6000)
    assert len(body) <= 6000
    summary = json.loads(body)
    assert summary["truncated"] and summary["next_cursor"] == result["next_cursor"]
    assert summary["diagnosed"] == 40 and summary["unchecked_count"] == 40


def test_follow_up_names_survive_large_error_text(monkeypatch):
    jid, names = batch(monkeypatch, 700)
    tools.RT.store.set_design(jid, names[-1], detail={"reason": "unknown reason"})
    first = tools.diagnose_failures(jid, mode="records", max_designs=2)
    first["incomplete"] = {names[-1]: "provider error " * 1000}
    summary = json.loads(context.tool_body(first, 12000))
    assert summary["unresolved"] == [names[-1]] and summary["unchecked_count"] == 698
    assert summary["next_cursor"] == first["next_cursor"]
    later = tools.diagnose_failures(jid, mode="records", cursor=summary["next_cursor"])
    assert not later["unresolved"] and later["unchecked_count"] == 686
    assert names[-1] not in later["not_diagnosed"]
