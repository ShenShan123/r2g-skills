"""Pure controller tests; no model, layout tool, or production knowledge store."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from r2g_agent import harness_ledger39 as journal, pipeline
from r2g_agent.jobs import JobStore
from r2g_agent.rsi_evidence import digest


def clean():
    return dict(dual_clean=True, lvs="clean", drc_violations=0, gds="a"*64, report="b"*64,
                setup_tns=0, hold_tns=0, setup_wns=1, hold_wns=1, constrained=True,
                setup_violating_endpoints=0, hold_violating_endpoints=0)


def spec(**options):
    return journal.intent("asap7", "graph", **dict(dict(macro_count=0, period_ps=100), **options))


def test_same_report_different_intent():
    observed = clean()
    fixed = journal.assess(spec(), observed, actual_period_ps=150)
    search = journal.assess(spec(clock="search"), observed, actual_period_ps=150)
    assert fixed["clock_allowed"] is fixed["timing_closed"] is False
    assert fixed["physical_pass"] is True and fixed["delivery_verified"] == "unknown"
    assert search["clock_allowed"] is search["timing_closed"] is True


@pytest.mark.parametrize("key,changed,want", [
    ("setup_tns", -0.01, False), ("hold_wns", -2, False), ("setup_violating_endpoints", 1, False),
    ("constrained", False, None), ("hold_violating_endpoints", None, None), ("hold_tns", float("nan"), None),
])
def test_timing_is_independent(key, changed, want):
    m = clean()
    m[key] = changed
    facts = journal.assess(spec(), m, actual_period_ps=100, verify={"total": 1, "passed": 1})
    assert facts["timing_closed"] is want
    assert facts["physical_pass"] is True and facts["delivery_verified"] == "verified"


def test_missing_layout_is_only_partial():
    for views in [None, False]:
        facts = journal.assess(spec(macro_count=1, macro_gds=views), clean())
        assert facts["partial_layout"] and facts["physical_pass"] is None
    facts = journal.assess(journal.intent("asap7", "signoff"), clean())
    assert facts["physical_pass"] is None and facts["delivery_verified"] == "not_requested"
    assert journal.assess(spec(), dict(clean(), gds=None))["physical_pass"] is None
    assert journal.assess(spec(), dict(clean(), lvs="failed"))["physical_pass"] is False
    gf = spec(macro_count=2, macro_gds=True)
    for blackboxes in [None, ["sram"]]:
        assert journal.assess(gf, dict(clean(), blackboxed_macros=blackboxes))["partial_layout"]
    assert journal.assess(gf, dict(clean(), blackboxed_macros=[]))["physical_pass"] is True
    assert journal.assess(spec(), dict(clean(), report="missing"))["physical_pass"] is None


def test_verification_counts():
    assert journal.assess(spec(), clean(), verify=dict(total=0, passed=0))["delivery_verified"] == "unknown"
    assert journal.assess(spec(), clean(), verify=dict(total=9, passed=8))["delivery_verified"] == "failed"
    assert journal.assess(spec(), clean(), verify=dict(total=8, passed=8, failed=True))["delivery_verified"] == "failed"


def test_receipts_conflicts_restarts_and_duplicate_billing(tmp_path):
    def attempt(wall=4):
        log = journal.Ledger(tmp_path)
        s = log.start("test", "job", "case", "family", intent=spec())
        s.record("stage", "repair", seconds=2, cpu=3)
        s.record("arm", "A", seconds=2, cpu=3)
        return s.finish("passed", seconds=wall, cpu=5)
    with ThreadPoolExecutor(max_workers=5) as pool:
        ids = list(pool.map(lambda _: attempt(), range(8)))
    assert len(set(ids)) == 1
    log = journal.Ledger(tmp_path)
    assert log.bill() == dict(attempts=1, unfinished=0, seconds=4, cpu=5)
    with pytest.raises(ValueError, match="conflicting"):
        attempt(3)
    with pytest.raises(ValueError, match="conflicting"):
        log.start("test", "job", "case", "family", version="changed")
    second = log.start("test", "job", "case", "family", attempt="2")
    assert log.bill()["unfinished"] == 1
    with pytest.raises(ValueError):
        second.record("stage", "fake", billable=True)
    with pytest.raises(ValueError):
        second.record("stage", "fake", seconds=-1)
    second.finish("failed", seconds=3)
    second.record("verify", "late", passed=2, total=2)
    assert log.bill() == dict(attempts=2, unfinished=0, seconds=7, cpu=None)
    assert len(log.events("result")) == 2 and not log.events("verify")[0]["billable"]


def test_ledger_integrity(tmp_path):
    ledger = journal.Ledger(tmp_path)
    ledger.start("test", "job", "case", "family").finish("failed", seconds=10)
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE receipts SET checksum='broken' WHERE kind='result'")
    with pytest.raises(ValueError, match="corrupt"):
        ledger.bill()


SCOPE = {"platform": "asap7", "kit": "test-only", "version": "1"}


def decision(pinned, key, status):
    return dict(status=status, scope=digest(SCOPE), candidate=key, previous=pinned["revision"],
                production_authorized=False, receipts=[digest(key)], blocked=[], missing=[],
                gates={s: {"passes": True} for s in ("selection", "holdout")})


def apply(registry, draft, status="development_only"):
    d = decision(registry.pin(SCOPE), draft, status)
    return registry.review(d, expected_digest=digest(d))


def test_registry_scope_reject_rollback_and_restart(tmp_path):
    registry = journal.DevelopmentVersions(tmp_path)
    a, b, c = [registry.draft(SCOPE, {"plan": k}) for k in "abc"]
    pinned = apply(registry, a)
    assert pinned["candidate"] == a
    assert apply(registry, b, "reject")["candidate"] == a
    with pytest.raises(ValueError, match="retired"):
        apply(registry, b)
    registry = journal.DevelopmentVersions(tmp_path)
    assert registry.pin(dict(SCOPE, kit="new"))["candidate"] is None
    assert registry.pin(SCOPE)["candidate"] == a
    assert apply(registry, c)["candidate"] == c
    assert pinned["payload"] == {"plan": "a"}
    assert apply(registry, c, "rollback")["candidate"] == a
    assert apply(registry, a, "rollback")["candidate"] is None
    with pytest.raises(ValueError, match="retired"):
        apply(registry, c)


def test_concurrent_publishers_one_winner(tmp_path):
    registry = journal.DevelopmentVersions(tmp_path)
    pinned = registry.pin(SCOPE)
    def submit(n):
        key = registry.draft(SCOPE, {"n": n})
        d = decision(pinned, key, "development_only")
        try:
            return registry.review(d, expected_digest=digest(d))
        except ValueError as e:
            assert "stale" in str(e)
    with ThreadPoolExecutor(max_workers=4) as pool:
        successes = [v for v in pool.map(submit, range(4)) if v]
    assert successes == [registry.pin(SCOPE)]


def test_candidate_cannot_change_its_gate_or_payload(tmp_path):
    reg = journal.DevelopmentVersions(tmp_path)
    a = reg.draft(SCOPE, {"p": "only"})
    d = decision(reg.pin(SCOPE), a, "development_only")
    with pytest.raises(ValueError, match="unsealed"):
        reg.review(d, expected_digest="wrong")
    broke = dict(d, missing=["missing family"])
    with pytest.raises(ValueError, match="incomplete"):
        reg.review(broke, expected_digest=digest(broke))
    repeated = dict(d, receipts=d["receipts"]*2)
    with pytest.raises(ValueError, match="incomplete"):
        reg.review(repeated, expected_digest=digest(repeated))
    gate = reg.review(d, expected_digest=digest(d))
    assert reg.review(d, expected_digest=digest(d)) == gate
    with sqlite3.connect(reg.path) as db:
        db.execute("UPDATE docs SET data='{}' WHERE bucket='candidate'")
    with pytest.raises(ValueError, match="changed"):
        reg.pin(SCOPE)


def test_legacy_readers_are_isolated(tmp_path):
    old, other = tmp_path/"old", tmp_path/"other"
    old.mkdir()
    other.mkdir()
    (old/"HEAD").write_text("empty\n")
    doc = {"proof": []}
    key = digest(doc)
    (other/"HEAD").write_text(key+"\n")
    (other/(key+".json")).write_text(json.dumps(doc))
    reg = journal.DevelopmentVersions(tmp_path)
    assert reg.archive("workspace", old, expected="")
    assert reg.archive("review38", other, expected=key) == key
    assert reg.archive("model", other/(key+".json"), expected=key) == key
    assert reg.pin(SCOPE)["candidate"] is None
    assert (old/"HEAD").read_text() == "empty\n"
    assert (other/"HEAD").read_text() == key+"\n"
    assert not (tmp_path/"HEAD").exists()


@pytest.mark.parametrize("enabled", [False, True, "full"])
def test_pipeline_side_channel(tmp_path, monkeypatch, enabled):
    root = tmp_path/"evidence"
    monkeypatch.delenv("R2G_RSI_LEDGER39", raising=False)
    if enabled:
        monkeypatch.setenv("R2G_RSI_LEDGER39", str(root))
    if enabled == "full":
        root.write_text("cannot open database here")
    st = JobStore()
    pipe = pipeline.Pipeline(st, workers=1, ingest=False, min_free_gb=0)
    target = tmp_path/"design"
    (target/"constraints").mkdir(parents=True)
    (target/"constraints/constraint.sdc").write_text("frozen clock")
    jid = st.create_job("job", {"output": "graph"}, [{"name": "dut"}])
    st.set_job(jid, "running")
    st.set_design(jid, "dut", status="running", stage="flow", project=str(target),
                  detail={"sizing":{"period_ns": 0.1, "cells": 55}, "macros":[]})
    def work(jid, name, *a):
        pipe._stage(jid, name, "flow")
        rc = pipe._sh(jid, name, "flow", [sys.executable, "-c", "print('private-example')"], target)
        assert rc == 0
        st.set_design(jid, name, detail={"signoff":{"drc_violations":0, "lvs":"clean"}})
        pipe._ingest(jid, name, target)
        st.set_design(jid, name, status="failed", stage="verify", detail={"failed_stage":"verify"})
    monkeypatch.setattr(pipe, "_run_design_locked", work)
    try:
        pipe._run_design(jid, "dut", target, "dut", target, "asap7", "graph")
    finally:
        pipe.pool.shutdown()
    assert st.design(jid, "dut")["status"] == "failed"
    if enabled is True:
        ledger = journal.Ledger(root)
        events = ledger.events()
        assert [r["kind"] for r in events] == ["start", "inputs", "stage", "checkpoint", "result"]
        assert events[1]["intent"]["period_ps"] == 100
        assert "private-example" not in json.dumps(events)
        assert events[-2]["verification_pending"] is True
        assert events[-1]["outcome_checks"]["delivery_verified"] == "failed"
        assert ledger.bill()["attempts"] == 1 and ledger.bill()["cpu"] is None
    else:
        assert not (root/"ledger39").exists()


def test_atomic_import_has_no_partial_receipts(tmp_path):
    db = journal.Ledger(tmp_path)
    with pytest.raises(ValueError):
        with db.offline_import() as active:
            s = active.start("demo", "j", "c", "f")
            s.finish("passed", seconds=5)
            s.finish("passed", seconds=6)
    assert db.events() == []
    with db.offline_import() as active:
        active.start("demo", "j", "c", "f").finish("failed", seconds=4)
    assert db.bill()["attempts"] == 1


def test_controller_recovers_clock_and_detects_constraint_change(tmp_path, monkeypatch):
    f = tmp_path/"constraints/constraint.sdc"
    f.parent.mkdir()
    f.write_text("approved")
    st = JobStore()
    jid = st.create_job("test", {"params":{"period_ns": 0.1}}, [{"name":"dut"}])
    st.set_design(jid, "dut", status="passed", stage="done", detail={"sizing":{"period_ns": 0.15}, "macros":[]})
    pipe = pipeline.Pipeline(st, workers=1, ingest=False, min_free_gb=0)
    monkeypatch.setattr(journal, "_signed_result", lambda *args: (clean(), 150, "different"))
    try:
        with journal.observing(tmp_path, pipe, jid, "dut", tmp_path, "asap7", "signoff", "dut"):
            journal.observe_stage("flow")
    finally:
        pipe.pool.shutdown()
    ledger = journal.Ledger(tmp_path)
    assert ledger.events("inputs")[0]["intent"]["period_ps"] == 100
    verdict = ledger.events("result")[0]["outcome_checks"]
    assert verdict["clock_allowed"] is False and verdict["timing_closed"] is False
    assert verdict["physical_pass"] is True and verdict["delivery_verified"] == "not_requested"
