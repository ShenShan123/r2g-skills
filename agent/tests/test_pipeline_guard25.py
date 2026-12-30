"""Recovery, per-design wall time and cancellation across pipeline stages."""
from contextlib import nullcontext
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from r2g_agent import pipeline as pl
from r2g_agent.jobs import JobStore


@pytest.fixture
def pipe(monkeypatch):
    p = pl.Pipeline(JobStore(), workers=1, ingest=False, min_free_gb=0)
    monkeypatch.setattr(p.pool, "submit", Mock())
    monkeypatch.setattr(p, "_watch_job", lambda jid: None)
    monkeypatch.setattr(pl.housekeeping, "wait_for_disk", Mock())
    monkeypatch.setattr(pl.housekeeping, "design_slot", lambda *a, **k: nullcontext())
    monkeypatch.setattr(pl.housekeeping, "drop_orfs_copies", Mock(return_value=0))
    yield p
    p.pool.shutdown()


def _running(pipe, tmp_path, **detail):
    st = pipe.store
    jid = st.create_job("test", {"output": "signoff"}, [{"name": "d"}])
    st.set_job(jid, "running")
    st.set_design(jid, "d", status="running", stage="flow", project=str(tmp_path/"proj"),
                  detail=dict(owner="999999999:1", source=str(tmp_path/"src"), **detail))
    return jid


@pytest.mark.parametrize("cancel", [False, True])
def test_unconfirmed_execution_cannot_be_replaced_or_forgotten(pipe, tmp_path, monkeypatch, cancel):
    st = pipe.store
    jid = _running(pipe, tmp_path, pgid=1234567, process_start="234", execution_id="token")
    if cancel:
        st.request_cancel(jid)
    confirmed = Mock(side_effect=[False, True])
    legacy = Mock(return_value=True)
    monkeypatch.setattr(pl, "stop_execution", confirmed)
    monkeypatch.setattr(pl, "stop_orphan", legacy)
    pipe.recover(resume=True)
    d = st.design(jid, "d")
    legacy.assert_not_called()
    pipe.pool.submit.assert_not_called()
    assert d["status"] == "running" and d["detail"]["execution_id"] == "token"
    assert not d["detail"].get("restarts")
    assert not pipe.finalize_if_done(jid)
    # Once inspection works again, a second recovery may finish the job.
    pipe.recover(resume=True)
    assert confirmed.call_count == 2
    d = st.design(jid, "d")
    if cancel:
        pipe.pool.submit.assert_not_called()
        assert d["status"] == st.job(jid)["status"] == "cancelled"
    else:
        pipe.pool.submit.assert_called_once()
        assert d["status"] == "pending" and d["detail"]["restarts"] == 1


def test_expired_recovery_confirms_exit_without_restarting(pipe, tmp_path, monkeypatch):
    jid = _running(pipe, tmp_path, pgid=1234567, process_start="234", execution_id="token",
                   slot_started=time.time()-1000, acquisition_key="src", minutes_per_design=1)
    stopped = Mock(return_value=True)
    monkeypatch.setattr(pl, "stop_execution", stopped)
    pipe.recover(resume=True)
    stopped.assert_called_once()
    pipe.pool.submit.assert_not_called()
    d = pipe.store.design(jid, "d")
    assert d["status"] == "failed" and d["detail"]["budget_expired"]
    assert d["detail"]["resumed_after_start"] and d["detail"]["failed_stage"] == "flow"


def _clock(monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(pl, "time", SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic))
    return now


@pytest.mark.parametrize("expired_at_entry", [False, True])
def test_no_work_after_slot_deadline(pipe, tmp_path, monkeypatch, expired_at_entry):
    now = _clock(monkeypatch)
    jid = _running(pipe, tmp_path, slot_started=now[0] - (70 if expired_at_entry else 50),
                   minutes_per_design=1, acquisition_key="src")

    def read_source(*args):
        now[0] += 20
        return "src"

    fingerprint = Mock(side_effect=read_source)
    monkeypatch.setattr(pl.acquisition, "fingerprint", fingerprint)
    monkeypatch.setattr(pipe, "_run_design_inner", Mock())
    pipe._run_design_locked(jid, "d", tmp_path/"src", None, tmp_path/"proj", "nangate45")
    assert fingerprint.call_count == int(not expired_at_entry)
    pipe._run_design_inner.assert_not_called()
    d = pipe.store.design(jid, "d")
    assert d["status"] == "failed" and d["detail"]["budget_expired"]


@pytest.mark.parametrize("during_launch", [True, False])
def test_stage_rechecks_deadline_at_launch_and_exit(pipe, tmp_path, monkeypatch, during_launch):
    now = _clock(monkeypatch)
    jid = _running(pipe, tmp_path, slot_started=now[0]-50, minutes_per_design=1)
    checks = []

    def cancel(_):
        checks.append(True)
        if during_launch and len(checks) == 2:
            now[0] += 20

    def wait(timeout=None):
        now[0] += 20
        return 0

    spawn = Mock(return_value=SimpleNamespace(pid=1234567, wait=wait))
    monkeypatch.setattr(pipe, "_check_cancel", cancel)
    monkeypatch.setattr(pl.subprocess, "Popen", spawn)
    monkeypatch.setattr(pl, "_proc_start", lambda _: "234")
    monkeypatch.setattr(pl, "stop_execution", Mock(return_value=True))
    with pytest.raises(pl.DesignBudgetExpired):
        pipe._sh(jid, "d", "synth", ["dummy"], tmp_path)
    assert spawn.call_count == int(not during_launch)
    assert not pipe._procs


def test_unconfirmed_ingest_is_not_a_soft_failure(pipe, tmp_path, monkeypatch):
    jid = _running(pipe, tmp_path)
    monkeypatch.setattr(pipe, "ingest", True)
    monkeypatch.setattr(pl.knowledge, "env", lambda: {"R2G_KNOWLEDGE_DB": str(tmp_path/"k.sqlite")})
    monkeypatch.setattr(pipe, "_sh", Mock(side_effect=pl.StopUnconfirmed("not stopped")))
    with pytest.raises(pl.StopUnconfirmed):
        pipe._ingest(jid, "d", tmp_path)


def test_unwritable_stop_diagnostic_does_not_allow_cleanup(pipe, tmp_path, monkeypatch):
    jid = _running(pipe, tmp_path)
    (tmp_path/"agent_logs"/"process_cleanup.jsonl").mkdir(parents=True)
    process = SimpleNamespace(pid=1234567, wait=lambda timeout=None: 0, poll=lambda: 0)
    monkeypatch.setattr(pl.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(pl, "_proc_start", lambda _: "234")
    monkeypatch.setattr(pl, "stop_execution", Mock(return_value=False))
    monkeypatch.setattr(pipe, "_run_design_inner", lambda *a: pipe._sh(jid, "d", "flow", ["dummy"], tmp_path))
    pipe._run_design_locked(jid, "d", tmp_path/"src", None, tmp_path, "nangate45")
    pl.housekeeping.drop_orfs_copies.assert_not_called()
    d = pipe.store.design(jid, "d")
    assert d["status"] == "running" and d["detail"]["pgid"] == process.pid
    assert not pipe.finalize_if_done(jid)


def test_failed_flow_stays_active_until_ingest_ends(pipe, tmp_path, monkeypatch):
    jid = _running(pipe, tmp_path)
    monkeypatch.setattr(pipe, "_capture_view", Mock())
    monkeypatch.setattr(pipe, "_ingest", Mock(side_effect=pl.StopUnconfirmed("not stopped")))
    with pytest.raises(pl.StopUnconfirmed):
        pipe._fail(jid, "d", "flow", "flow failed", ingest_from=tmp_path)
    assert pipe.store.design(jid, "d")["status"] == "running"
    assert not pipe.finalize_if_done(jid)
    pipe._ingest.side_effect = None
    pipe._fail(jid, "d", "flow", "flow failed", ingest_from=tmp_path)
    assert pipe.store.design(jid, "d")["status"] == "failed"


def test_learning_cannot_complete_a_design_past_its_deadline(pipe, tmp_path, monkeypatch):
    now = _clock(monkeypatch)
    jid = _running(pipe, tmp_path, slot_started=now[0]-50, minutes_per_design=1)

    def learn(*, deadline):
        assert deadline == pytest.approx(now[0] + 10, abs=1e-4, rel=0)
        now[0] += 20
        return True, ""

    monkeypatch.setattr(pipe, "ingest", True)
    monkeypatch.setattr(pipe, "_sh", Mock(return_value=0))
    monkeypatch.setattr(pl.knowledge, "env", lambda: {"R2G_KNOWLEDGE_DB": str(tmp_path/"k.sqlite")})
    monkeypatch.setattr(pl.knowledge, "learn", learn)
    with pytest.raises(pl.DesignBudgetExpired):
        pipe._ingest(jid, "d", tmp_path)


def test_poll_is_independent_of_job_size(pipe, tmp_path, monkeypatch):
    st = pipe.store
    a, b = _running(pipe, tmp_path), _running(pipe, tmp_path)
    monkeypatch.setattr(st, "job", Mock(side_effect=AssertionError("deserialized full batch")))
    pipe._check_cancel(a)
    st.request_cancel(a)
    st.request_deletion("job", b)
    for jid in (a, b, "unknown"):
        with pytest.raises(pl.Cancelled):
            pipe._check_cancel(jid)


def test_recovery_is_not_capped_by_terminal_job_count(pipe, tmp_path):
    jid = _running(pipe, tmp_path)
    newest = time.time() + 20
    with pipe.store._conn(write=True) as conn:
        conn.executemany("INSERT INTO jobs VALUES (?,?,?,'done','finished','{}',NULL)",
                         ((f"history-{i}", newest, newest) for i in range(5001)))
    assert pipe.recover(resume=True) == [jid]
    pipe.pool.submit.assert_called_once()
