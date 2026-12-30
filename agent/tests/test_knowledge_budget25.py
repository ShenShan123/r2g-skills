"""Bound post-ingest feedback without modifying the user's live knowledge."""
import json
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from r2g_agent import knowledge as kb, pipeline as pl
from r2g_agent.jobs import JobStore


def _snapshot(generation):
    return json.dumps(dict(schema_version=3, generation=generation, source_run_count=2,
                           families={}, platforms={}, symptoms={}, recipes={}))


@pytest.fixture
def target():
    path = kb.paths()["heuristics"]
    path.write_text(_snapshot(1))
    return path


def _writer(monkeypatch, target, output, *, rc=0, on_finish=None):
    def run(command, **kwargs):
        stage = Path(command[command.index("--out") + 1])
        assert stage != target and str(stage) == kwargs["env"]["R2G_HEURISTICS_PATH"]
        assert stage.read_text() == target.read_text() == _snapshot(1)
        stage.write_text(output)
        assert target.read_text() == _snapshot(1)
        if on_finish:
            on_finish()
        return subprocess.CompletedProcess(command, rc, f"Wrote {stage}", "")
    mock = Mock(side_effect=run)
    monkeypatch.setattr(kb.subprocess, "run", mock)
    return mock


def test_no_design_deadline_keeps_legacy_timeout_and_seeds_diff(monkeypatch, target):
    run = _writer(monkeypatch, target, _snapshot(2))
    assert kb.learn() == (True, f"Wrote {target}")
    assert run.call_args.kwargs["timeout"] == 1800
    assert target.read_text() == _snapshot(2)
    assert not list(target.parent.glob(".learn-*"))


@pytest.mark.parametrize("rc,output", [(1, _snapshot(2)), (0, "{"), (0, "{}"), (0, '{"families":{}}')])
def test_invalid_or_failed_rebuild_never_replaces_known_good(monkeypatch, target, rc, output):
    _writer(monkeypatch, target, output, rc=rc)
    assert kb.learn(deadline=time.time()+20)[0] is False
    assert target.read_text() == _snapshot(1)
    assert not kb._LOCK.locked() and not list(target.parent.glob(".learn-*"))


def test_lock_and_subprocess_share_the_same_deadline(monkeypatch, target):
    clock = [10.]
    lock = Mock()

    def wait(timeout):
        assert timeout == 5
        clock[0] += 3.75
        return True

    lock.acquire.side_effect = wait
    monkeypatch.setattr(kb, "_LOCK", lock)
    monkeypatch.setattr(kb, "time", SimpleNamespace(time=lambda: clock[0]))
    run = _writer(monkeypatch, target, _snapshot(2))
    assert kb.learn(deadline=15)[0]
    assert run.call_args.kwargs["timeout"] == 1.25
    lock.release.assert_called_once()


@pytest.mark.parametrize("wait", [0, .05])
def test_expiry_never_breaks_another_learners_lock(monkeypatch, target, wait):
    lock = threading.Lock()
    monkeypatch.setattr(kb, "_LOCK", lock)
    run = _writer(monkeypatch, target, _snapshot(2))
    with lock:
        start = time.time()
        with pytest.raises(kb.LearningDeadlineExpired):
            kb.learn(deadline=start+wait)
        assert lock.locked() and time.time()-start < 2
    run.assert_not_called()
    assert target.read_text() == _snapshot(1)


def test_late_success_is_not_published(monkeypatch, target):
    now = [1.]
    monkeypatch.setattr(kb, "time", SimpleNamespace(time=lambda: now[-1]))
    _writer(monkeypatch, target, _snapshot(2), on_finish=lambda: now.append(4.0))
    with pytest.raises(kb.LearningDeadlineExpired):
        kb.learn(deadline=3)
    assert target.read_text() == _snapshot(1)
    assert not kb._LOCK.locked() and not list(target.parent.glob(".learn-*"))


def test_real_timed_out_subprocess_never_publishes_even_after_write(monkeypatch, target, tmp_path):
    # Mirror the actual writer ordering. The learner has more bookkeeping
    # after writing --out and can still fail or exceed its budget there.
    marker = tmp_path/"written"
    script = tmp_path/"learn_heuristics.py"
    script.write_text("from pathlib import Path\nimport sys,time\n"
                      f"Path(sys.argv[-1]).write_text({_snapshot(2)!r})\n"
                      f"Path({str(marker)!r}).touch()\ntime.sleep(10)\n")
    monkeypatch.setattr(kb, "shipped_dir", lambda: tmp_path)
    start = time.time()
    with pytest.raises(kb.LearningDeadlineExpired):
        kb.learn(deadline=start+1)
    assert marker.exists() and time.time()-start < 5
    assert target.read_text() == _snapshot(1)
    assert not kb._LOCK.locked() and not list(target.parent.glob(".learn-*"))


def test_pipeline_records_lock_timeout_as_design_expiry(monkeypatch, tmp_path, target):
    store = JobStore()
    jid = store.create_job("budget", {}, [{"name": "d"}])
    store.set_job(jid, "running")
    store.set_design(jid, "d", status="running", stage="signoff",
                     detail=dict(slot_started=time.time(), minutes_per_design=1))
    pipe = pl.Pipeline(store, ingest=False, min_free_gb=0)
    monkeypatch.setattr(pipe, "ingest", True)
    monkeypatch.setattr(pipe, "_sh", Mock(return_value=0))
    monkeypatch.setattr(pipe, "_run_design_inner", lambda *args: pipe._ingest(jid, "d", tmp_path))
    monkeypatch.setattr(pl.housekeeping, "drop_orfs_copies", Mock(return_value=0))
    lock = Mock()
    lock.acquire.return_value = False
    monkeypatch.setattr(kb, "_LOCK", lock)
    try:
        pipe._run_design_locked(jid, "d", tmp_path, None, tmp_path, "nangate45")
    finally:
        pipe.pool.shutdown()
    assert 0 < lock.acquire.call_args.kwargs["timeout"] <= 60
    lock.release.assert_not_called()
    row = store.design(jid, "d")
    assert row["status"] == "failed" and row["detail"]["budget_expired"]
    assert target.read_text() == _snapshot(1)


def test_staging_never_bypasses_shipped_guard(monkeypatch, target):
    monkeypatch.setattr(kb, "shipped_store", lambda: (target.parent/"other.sqlite", target))
    monkeypatch.delenv("R2G_ALLOW_SHIPPED_STORE_WRITE", raising=False)
    run = _writer(monkeypatch, target, _snapshot(2))
    assert not kb.learn()[0]
    run.assert_not_called()
    assert target.read_text() == _snapshot(1)


def test_real_learner_publishes_complete_generations_in_private_home(tmp_path):
    if not (kb.shipped_dir()/"learn_heuristics.py").is_file():
        pytest.skip("optional signoff skill unavailable")
    p = kb.paths()
    assert p["db"].is_relative_to(tmp_path) and not p["db"].exists()
    for generation, deadline in enumerate((time.time()+20, None), 1):
        ok, message = kb.learn(deadline=deadline)
        assert ok, message
        data = json.loads(p["heuristics"].read_bytes())
        assert data["generation"] == generation and data["source_run_count"] == 0
