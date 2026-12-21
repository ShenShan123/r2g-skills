"""Context management: the model is sent a shortened view; the stored conversation stays whole."""
import json

from r2g_agent import agent_loop, context


def _turn(i, result_chars=0, job=None, n_tools=1):
    """One stored turn: user, assistant with tool calls, tool results, assistant answer."""
    msgs = [{"role": "user", "content": "request %d" % i}]
    calls = [{"id": "c%d_%d" % (i, k), "name": "job_status", "arguments": {"job_id": job or "x"}} for k in range(n_tools)]
    msgs.append({"role": "assistant", "content": "", "thinking": "", "tool_calls": calls})
    for c in calls:
        body = {"job_id": job, "status": "done", "designs": [{"name": "d", "log": "L" * result_chars}]}
        msgs.append({"role": "tool", "tool_call_id": c["id"], "name": "job_status",
                     "content": json.dumps(body, ensure_ascii=False)})
    msgs.append({"role": "assistant", "content": "answer %d" % i, "thinking": "", "tool_calls": []})
    return msgs


def _paired(view):
    """Every tool result follows an assistant message that made that call (what providers require)."""
    open_ids = set()
    for m in view:
        if m["role"] == "assistant":
            open_ids = {tc["id"] for tc in m.get("tool_calls") or []}
        elif m["role"] == "tool":
            if m["tool_call_id"] not in open_ids:
                return False
    return True


def test_short_conversation_is_sent_unchanged():
    msgs = _turn(1, 100) + _turn(2, 100)
    assert context.plan(msgs) is False
    assert context.view(msgs) == msgs
    assert not any(k.startswith("_") for m in msgs for k in m)


def test_old_tool_results_become_stubs_and_storage_keeps_them(monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "20000")
    msgs = []
    for i in range(8):
        msgs += _turn(i, 5000, job="1203070%d-abcdef" % i)
    stored = json.dumps(msgs)
    assert context.plan(msgs) is True
    v = context.view(msgs)
    tools_sent = [m for m in v if m["role"] == "tool"]
    stubs = [m for m in tools_sent if m["content"].startswith(context.STUB_NOTE)]
    assert len(tools_sent) == 8 and len(stubs) == 7          # 5 k results, 20 k threshold: one stays whole
    assert all(len(m["content"]) < 600 for m in stubs)
    # a stub still says which call it was and keeps the short fields (the job id above all)
    assert "12030700-abcdef" in stubs[0]["content"] and '"status": "done"' in stubs[0]["content"]
    assert "<1 items>" in stubs[0]["content"]
    # the newest results are whole, the pairing is intact, nothing private leaks to the wire
    assert "LLLL" in tools_sent[-1]["content"]
    assert _paired(v) and not any(k.startswith("_") for m in v for k in m)
    # the stored text of every message is untouched (only marks were added)
    assert [m["content"] for m in msgs] == [m["content"] for m in json.loads(stored)]


def test_plan_is_stable_between_compactions(monkeypatch):
    """The view's prefix must not change call after call, or the provider cache is lost every time."""
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "20000")
    msgs = []
    for i in range(8):
        msgs += _turn(i, 5000)
    context.plan(msgs)
    first = context.view(msgs)
    assert context.plan(msgs) is False                      # idempotent
    for i in (8, 9):                                        # two more results: still below the threshold
        msgs += _turn(i, 5000)
        assert context.plan(msgs) is False
        assert context.view(msgs)[:len(first)] == first     # the old prefix is byte-identical


def test_oldest_turns_are_omitted_with_a_digest(monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "1000000")     # tier 1 off: exercise tier 2 alone
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "30000")
    msgs = []
    for i in range(10):
        msgs += _turn(i, 5000, job="1203071%d-0a1b2c" % i)
    assert context.plan(msgs) is True
    v = context.view(msgs)
    assert context.view_size(msgs) <= 30000 * context.OMIT_TO + 2000
    assert v[0]["role"] == "user" and v[0]["content"].startswith(context.OMIT_NOTE)
    # the digest names the earlier requests and every job id that is no longer in view
    assert "request 0" in v[0]["content"] and "12030710-0a1b2c" in v[0]["content"]
    assert v[0]["content"].rstrip().endswith("request %d" % (10 - sum(1 for m in v if m["role"] == "user")))
    assert _paired(v)
    assert len(msgs) == 40                                  # nothing was deleted from storage
    # stable until the limit is passed again
    assert context.plan(msgs) is False


def test_newest_turn_is_always_sent(monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "1000000")
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "1000")
    msgs = _turn(0, 5000) + _turn(1, 5000)
    context.plan(msgs)
    v = context.view(msgs)
    assert [m["role"] for m in v] == ["user", "assistant", "tool", "assistant"]
    assert "request 1" in v[0]["content"]


def test_default_headroom_is_several_full_results():
    """With the defaults and results at the clip size, a compaction buys more than one call."""
    msgs = []
    for i in range(6):
        msgs += _turn(i, agent_loop.MAX_TOOL_RESULT_CHARS)
    assert context.plan(msgs) is True
    for i in (6, 7):
        msgs += _turn(i, agent_loop.MAX_TOOL_RESULT_CHARS)
        assert context.plan(msgs) is False


def test_bad_limit_values_fall_back(monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "abc")
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "-5")
    assert context.limits() == (context.COMPACT_AT_CHARS, context.MAX_CHARS)


def test_loop_sends_the_view_and_stores_the_whole(fake_adapter, monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "2000")
    ss = agent_loop.SessionStore()
    sid = ss.create()
    old = []
    for i in range(7):
        old += _turn(i, 1500, job="1203072%d-ffffff" % i)
    ss.save(sid, old, "t")
    ad = fake_adapter([[{"type": "text", "delta": "ok"}]])
    list(agent_loop.run_turn(ad, ss, sid, "and now?"))
    sent = ad.seen[0]
    assert sum(m["role"] == "tool" and m["content"].startswith(context.STUB_NOTE) for m in sent) == 6
    assert not any(k.startswith("_") for m in sent for k in m)
    stored = ss.load(sid)
    assert sum(1 for m in stored if m.get("_compacted")) == 6          # the decision is persisted
    assert all("LLLL" in m["content"] for m in stored if m["role"] == "tool")


def test_unseen_log_survives_repeated_calls_at_default_limits(monkeypatch):
    for key in ("R2G_CONTEXT_MAX_CHARS", "R2G_CONTEXT_COMPACT_CHARS"):
        monkeypatch.delenv(key, raising=False)
    msgs = [{"role": "user", "content": "y" * 125000}]
    body = json.dumps({"stage": "flow", "log_tail": "x" * 9000 + "\n[ERROR PDN-0185] boom"})
    for i in range(3):
        msgs += [{"role": "assistant", "tool_calls": [{"id": str(i), "name": "read_log"}]},
                 {"role": "tool", "tool_call_id": str(i), "name": "read_log", "content": body}]
        context.plan(msgs)
        sent = context.view(msgs)
        assert sent[-1]["content"] == body and _paired(sent)
        assert not context.plan(msgs)
        if i:
            assert sent[-3]["content"].startswith(context.STUB_NOTE)


def test_unseen_parallel_results_survive_both_tiers_until_consumed(monkeypatch):
    monkeypatch.setenv("R2G_CONTEXT_COMPACT_CHARS", "3000")
    monkeypatch.setenv("R2G_CONTEXT_MAX_CHARS", "6000")
    msgs = _turn(0, 5000) + _turn(1, 9000, n_tools=3)[:-1]
    before = [m["content"] for m in msgs[-3:]]
    assert context.plan(msgs)
    sent = context.view(msgs)
    assert _paired(sent) and [m["content"] for m in sent[-3:]] == before
    assert not context.plan(msgs)
    msgs.append({"role": "assistant", "content": "answer"})
    assert context.plan(msgs) and context.view_size(msgs) <= 6000
    assert [m["content"] for m in msgs[-4:-1]] == before
