"""H3 must audit the owner's actual graph, including external semantic views."""
import json
import sqlite3

import pytest

from tehm import db, honesty
from tehm.artifact_store import ArtifactStore
from tehm.graph import build_run_context_graph, extract_features, extract_predicates
from tehm.graph.predicates import PredicateObservation, PredicateSnapshot
from tehm.views.base import upsert_view
from tehm.views.semantic import build_semantic_view


def _graph(status):
    return build_run_context_graph({"route": {"status": status}}, design_id="top")


@pytest.fixture
def case(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.ensure_schema(conn)
    store = ArtifactStore(tmp_path / "artifacts")
    graph = _graph("violations")
    ref = store.put_json("graph", graph.to_dict())
    conn.execute(
        "INSERT INTO tehm_states (state_id, domain, context_graph_digest, "
        "artifact_manifest_json, created_at, schema_version) VALUES "
        "('owner', 'flow', ?, ?, 'now', 'tehm-v4')",
        (graph.digest(), json.dumps({"after_graph": ref})))
    record = build_semantic_view("state", "owner", graph)
    yield conn, store, record, ref
    conn.close()


def _external(record):
    payload = record.payload
    payload.pop("graph")
    payload["graph_digest"] = payload["context_graph_digest"]
    payload["graph_ref"] = "artifact:" + payload["graph_digest"]


def test_embedded_graph_still_checks_without_external_store(case):
    conn, _, record, _ = case
    upsert_view(conn, record)
    assert honesty.h3_unknown_not_false(conn)[0]


def test_h3_never_skips_external_view_without_artifacts(case):
    conn, _, record, _ = case
    _external(record)
    upsert_view(conn, record)
    assert not honesty.h3_unknown_not_false(conn)[0]


@pytest.mark.parametrize("value", ["TRUE", "FALSE"])
def test_h3_rejects_fabricated_conclusions_without_evidence(case, monkeypatch, value):
    conn, _, record, _ = case
    upsert_view(conn, record)
    bogus = PredicateObservation(value=value, coverage_scope="insufficient_observation")
    monkeypatch.setattr(honesty, "extract_predicates",
                        lambda _: PredicateSnapshot({"drc_clean": bogus}))
    assert not honesty.h3_unknown_not_false(conn)[0]


@pytest.mark.parametrize("key", ["before_graph", "after_graph", "graph"])
def test_h3_resolves_the_exact_graph_under_its_own_state(case, key, monkeypatch):
    conn, store, record, ref = case
    _external(record)
    wrong = store.put_json("graph", _graph("clean").to_dict())
    conn.execute("UPDATE tehm_states SET artifact_manifest_json=?",
                 (json.dumps({"before_graph": wrong, key: ref}),))
    upsert_view(conn, record)
    observed = []

    def capture(graph):
        observed.append(graph.digest())
        return extract_predicates(graph)

    monkeypatch.setattr(honesty, "extract_predicates", capture)
    ok, report = honesty.run_all(conn, store, "tehm.sqlite")
    assert ok, report
    assert observed == [record.payload["context_graph_digest"]]


@pytest.mark.parametrize("problem", [
    "no_manifest", "other_graph", "owner_digest", "ref", "graph_digest",
    "missing_blob", "corrupt_blob", "both", "neither", "count", "malformed",
    "bad_inline_digest",
])
def test_invalid_graph_binding_fails_even_with_recomputed_view_digest(case, problem):
    conn, store, record, ref = case
    if problem not in ("malformed", "bad_inline_digest"):
        _external(record)
    payload = record.payload
    if problem == "no_manifest":
        conn.execute("UPDATE tehm_states SET artifact_manifest_json='{}'")
    elif problem == "other_graph":
        other = store.put_json("graph", _graph("clean").to_dict())
        conn.execute("UPDATE tehm_states SET artifact_manifest_json=?",
                     (json.dumps({"graph": other}),))
    elif problem == "owner_digest":
        conn.execute("UPDATE tehm_states SET context_graph_digest='ctx_wrong'")
    elif problem == "ref":
        payload["graph_ref"] = "artifact:ctx_wrong"
    elif problem == "graph_digest":
        payload["graph_digest"] = "ctx_wrong"
    elif problem == "missing_blob":
        (store.root / ref["relative_path"]).unlink()
    elif problem == "corrupt_blob":
        # Same semantic digest; only the content address detects a changed blob.
        with (store.root / ref["relative_path"]).open("ab") as handle:
            handle.write(b" ")
    elif problem == "both":
        payload["graph"] = _graph("violations").to_dict()
    elif problem == "neither":
        del payload["graph_ref"]
    elif problem == "count":
        payload["edge_count"] += 1
    elif problem == "malformed":
        payload["graph"] = {}
    elif problem == "bad_inline_digest":
        payload["graph"] = _graph("clean").to_dict()
    upsert_view(conn, record)
    assert honesty.h2_view_provenance(conn)[0]
    _, report = honesty.run_all(conn, store, "tehm.sqlite")
    assert not report["H3"]["ok"]
    assert "owner" in report["H3"]["detail"]
    assert "gate crashed" not in report["H3"]["detail"]


@pytest.mark.parametrize("status", ["unknown", "UNKNOWN", "skipped", None, ""])
def test_unobserved_check_is_neither_a_success_nor_a_failure(status):
    graph = _graph(status)
    features = extract_features(graph)
    assert features["meta.num_failed_checks"] == 0
    snap = extract_predicates(graph)
    for name in ("route_clean", "target_check_failed"):
        assert snap[name].value == "UNKNOWN"
        assert snap[name].coverage_scope == "insufficient_observation"


@pytest.mark.parametrize("status,expected", [
    ("fail", "TRUE"), ("violations", "TRUE"), ("clean", "UNKNOWN"),
])
def test_unobserved_check_cannot_hide_a_measured_failure(status, expected):
    graph = build_run_context_graph(
        {"route": {"status": status}, "drc": {"status": "skipped"}})
    snap = extract_predicates(graph)
    assert snap["drc_clean"].value == "UNKNOWN"
    assert snap["route_clean"].value == ("TRUE" if status == "clean" else "FALSE")
    assert snap["target_check_failed"].value == expected
