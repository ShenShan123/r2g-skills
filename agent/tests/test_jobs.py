from r2g_agent.jobs import JobStore, PASSED


def test_job_lifecycle():
    st = JobStore()
    jid = st.create_job("t", {"platform": "nangate45"}, [{"name": "a"}, {"name": "b"}])
    st.set_design(jid, "a", stage="synth", status="running", detail={"x": 1})
    st.set_design(jid, "a", status=PASSED, detail={"y": 2})
    d = st.design(jid, "a")
    assert d["status"] == PASSED and d["detail"] == {"x": 1, "y": 2}   # detail merges
    st.event(jid, "a", "synth", "ok", "done")
    evs = st.events(jid)
    assert [e["kind"] for e in evs] == ["created", "ok"]
    assert st.events(jid, after=evs[0]["id"])[0]["message"] == "done"
    assert st.jobs()[0]["counts"] == {"passed": 1, "pending": 1}


def test_recover_closes_finished_and_leaves_orphans_to_the_server():
    from r2g_agent.jobs import FAILED, RUNNING
    from r2g_agent.pipeline import Pipeline
    st = JobStore()
    done = st.create_job("t", {}, [{"name": "a"}])
    st.set_job(done, RUNNING)
    st.set_design(done, "a", status=FAILED)               # finished, but its watcher died
    orphan = st.create_job("u", {}, [{"name": "b"}])
    st.set_job(orphan, RUNNING)
    st.set_design(orphan, "b", status=RUNNING, stage="flow", detail={"owner": "999999999:1"})
    Pipeline(st, workers=1, ingest=False).recover()       # a terminal command: adopts nothing
    assert st.job(done)["status"] == "failed"
    assert st.design(orphan, "b")["status"] == RUNNING     # left for the web server to resume


def test_a_job_is_closed_once_even_by_two_runtimes():
    from r2g_agent.jobs import RUNNING
    from r2g_agent.pipeline import Pipeline
    st = JobStore()
    jid = st.create_job("t", {}, [{"name": "a"}])
    st.set_job(jid, RUNNING)
    st.set_design(jid, "a", status="failed")
    a, b = Pipeline(st, workers=1, ingest=False), Pipeline(st, workers=1, ingest=False)
    assert a.finalize_if_done(jid) and b.finalize_if_done(jid)
    assert [e["kind"] for e in st.events(jid)].count("done") == 1
    assert st.job(jid)["status"] == "failed"


def _wait_setup(monkeypatch):
    from r2g_agent import tools
    from r2g_agent.jobs import RUNNING
    st = JobStore()
    tools.RT.store = st
    monkeypatch.setattr(tools, "WAIT_POLL_S", 0.02)
    jid = st.create_job("t", {"platform": "nangate45"}, [{"name": "a"}, {"name": "b"}])
    st.set_job(jid, RUNNING)
    st.set_design(jid, "a", stage="synth", status=RUNNING)
    return tools, st, jid


def test_wait_for_job_returns_when_a_design_finishes(monkeypatch):
    import threading, time
    tools, st, jid = _wait_setup(monkeypatch)
    threading.Timer(0.15, lambda: st.set_design(jid, "a", status=PASSED)).start()
    t0 = time.monotonic()
    r = tools.call("wait_for_job", {"job_id": jid, "timeout_s": 20})
    assert time.monotonic() - t0 < 5                       # returned on the change, not at the timeout
    assert r["changed"] == [{"name": "a", "from": "in progress", "to": PASSED}] and r["timed_out"] is False
    assert {d["name"]: d["status"] for d in r["designs"]}["a"] == PASSED       # job_status's answer rides along


def test_wait_for_job_ignores_a_design_merely_starting_and_times_out(monkeypatch):
    import threading
    from r2g_agent.jobs import RUNNING
    tools, st, jid = _wait_setup(monkeypatch)
    threading.Timer(0.05, lambda: st.set_design(jid, "b", stage="synth", status=RUNNING)).start()
    r = tools.call("wait_for_job", {"job_id": jid, "timeout_s": 1})
    assert r["timed_out"] is True and r["changed"] == []


def test_wait_for_job_ends_with_the_job_and_obeys_stop(monkeypatch):
    from r2g_agent.jobs import FAILED
    tools, st, jid = _wait_setup(monkeypatch)
    token = tools.CURRENT_STOP.set(lambda: True)            # the user pressed stop
    try:
        r = tools.call("wait_for_job", {"job_id": jid, "timeout_s": 600})
    finally:
        tools.CURRENT_STOP.reset(token)
    assert r["stopped_by_user"] is True and r["timed_out"] is False
    st.set_design(jid, "a", status=FAILED)
    st.set_design(jid, "b", status=FAILED)
    st.set_job(jid, FAILED)
    r = tools.call("wait_for_job", {"job_id": jid, "timeout_s": 600})          # already over: no wait at all
    assert r["status"] == FAILED and r["timed_out"] is False
    assert tools.call("wait_for_job", {"job_id": "nope"}) == {"error": "no such job"}
    assert tools.call("wait_for_job", {"job_id": jid, "timeout_s": "soon"})["status"] == FAILED
