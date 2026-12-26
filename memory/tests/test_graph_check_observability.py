"""Unmeasured checks contribute neither failure roles nor diagnostic evidence."""
import json
import sqlite3

import pytest

from tehm import db, honesty
from tehm.adapters.r2g_evidence import build_execution_records
from tehm.artifact_store import ArtifactStore
from tehm.canonical.capture import capture
from tehm.graph import RoleProjector, build_run_context_graph, extract_predicates
from tehm.graph.feature_extractor import check_is_clean
from tehm.retrieval.vetoes import verified_outcomes
from tehm.views import diagnostic, procedural


@pytest.mark.parametrize("status", [
    None, "UNKNOWN", "skipped", "timeout", "failed", "error", "crash",
    "INCOMPLETE", "UNVERIFIED", "stuck", "new_vendor_status",
])
def test_unmeasured_report_cannot_become_failure_evidence(status):
    reports = {"timing": {"status": status, "first_divergence": 4,
                          "fail_stage": "cts",
                          "categories": {"antenna": {"count": 7}}}}
    graph = build_run_context_graph(reports, run_tag="run")
    assert check_is_clean(status) is None
    roles = RoleProjector()
    projected = roles.project_all(graph)
    for node in ("run:check:timing", "run:check:timing:vc:antenna", "run:stage:cts"):
        assert projected[node] == roles.project(graph, node) == "UNKNOWN"
    snapshot = extract_predicates(graph)
    for name in ("target_check_failed", "timing_clean", "antenna_present"):
        assert snapshot.value_of(name) == "UNKNOWN"
    signature = diagnostic.extract_diagnostic_signature({"reports": reports})
    assert signature["observable_symptom"] == {"check": None, "class": None, "count": None}
    assert signature["first_divergence"] is None


def test_unknown_checks_do_not_mask_a_measured_failure():
    reports = {
        "drc": {"status": "skipped", "total_violations": 8},
        "lvs": {"status": "pass"},
        "timing": {"status": "unknown"},
        "route": {"status": "violations", "fail_stage": "route",
                  "categories": {"density": {"count": 3}, "antenna": {"count": 0}}},
    }
    graph = build_run_context_graph(reports, run_tag="run")
    roles = RoleProjector().project_all(graph)
    assert roles["run:check:drc"] == roles["run:check:timing"] == "UNKNOWN"
    assert roles["run:check:lvs"] == "PRESERVE_CHECK"
    assert roles["run:check:route"] == "TARGET_CHECK"
    assert roles["run:check:route:vc:density"] == "FAILURE_SIGNATURE"
    assert roles["run:check:route:vc:antenna"] == "UNKNOWN"
    assert roles["run:stage:route"] == "RERUN_STAGE"
    snapshot = extract_predicates(graph)
    assert snapshot.value_of("density_violation_present") == "TRUE"
    assert snapshot.value_of("antenna_present") != "TRUE"
    assert diagnostic.extract_diagnostic_signature({"reports": reports})["observable_symptom"] == {
        "check": "route", "class": "density", "count": 3}


@pytest.mark.parametrize("measured", [True, False])
def test_new_extractor_versions_preserve_existing_record_and_authority(tmp_path, monkeypatch, measured):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.ensure_schema(conn)
    store = ArtifactStore(tmp_path / "artifacts")
    record, = build_execution_records({
        "config": {"DESIGN_NAME": "test", "PLATFORM": "sky130hd"}, "project": tmp_path,
        "reports": {"drc": {"status": "unknown"}},
        "fix_log": [{"fix_session_id": "demo", "iter": 1, "check": "route",
                     "before": 3, "after": 0 if measured else None,
                     "verdict": "cleared" if measured else "inconclusive", "rolled_back": False,
                     "strategy": "relief", "config_delta": {"CORE_UTILIZATION": "65"},
                     "from_stage": "floorplan", "situation": {"check": "route"}}],
    })
    with monkeypatch.context() as old:
        old.setattr(diagnostic, "DIAGNOSTIC_EXTRACTOR_VERSION", "diagnostic-v0.1")
        old.setattr(procedural, "PROCEDURAL_EXTRACTOR_VERSION", "procedural-instance-v0.1")
        old.setattr(RoleProjector, "project_all", lambda self, graph: {"legacy": "TARGET_CHECK"})
        first = capture(conn, store, record)
    old_rows = list(conn.execute(
        "SELECT * FROM tehm_views WHERE view_type IN ('diagnostic', 'procedural') "
        "ORDER BY owner_id"))
    authority = verified_outcomes(conn)
    assert len(authority) == int(measured)
    second = capture(conn, store, record)
    assert first.state_ids == second.state_ids and first.transition_id == second.transition_id
    assert verified_outcomes(conn) == authority
    assert list(conn.execute(
        "SELECT * FROM tehm_views WHERE view_type IN ('diagnostic', 'procedural') "
        "AND extractor_version LIKE '%-v0.1' ORDER BY owner_id")) == old_rows
    new = list(conn.execute(
        "SELECT owner_type, view_type, payload_json FROM tehm_views "
        "WHERE extractor_version IN ('diagnostic-v0.2','procedural-instance-v0.2')"))
    assert len(new) == 3
    state = next(json.loads(row[2]) for row in new if row[0] == "state")
    assert state["failure_signature"]["observable_symptom"]["check"] == "route"
    assert honesty.h2_view_provenance(conn)[0]
    conn.close()
