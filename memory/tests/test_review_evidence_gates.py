"""Regression cases for the shadow evidence boundaries. No real stores."""
import json
import sqlite3

import pytest

from tehm import db, honesty
from tehm.artifact_store import ArtifactStore
from tehm.causal.matcher import match_causal_path
from tehm.crystallization.validity import ValidityConfig, _v2_non_triviality
from tehm.graph import build_run_context_graph
from tehm.lifecycle.rule_authority import _rule_content_digest, _RULE_CONTENT_FIELDS
from tehm.parametric.calibration import calibrate_lineage_grouped
from tehm.views.base import upsert_view
from tehm.views.semantic import build_semantic_view


def _calibrate(fields, **kwargs):
    measurements = {"area_um2": 100., "wns_ns": .2}
    return calibrate_lineage_grouped([
        dict(lineage_id=name, predicted=measurements, observed_deltas=measurements,
             **fields) for name in ("A", "B", "C")], **kwargs)


@pytest.mark.parametrize("baseline", [{}, {"area_um2": 0}, {"area_um2": -1},
                                      {"area_um2": float("nan")}])
def test_unscaled_regression_cannot_be_pareto_safe_or_shadow_support(baseline):
    report = _calibrate({"baseline": baseline}, max_harmful_rate=1.)
    assert report["status"] == "shadow_calibration_failed"
    assert not report["checks"]["relative_regression_verified"]
    assert report["safety"]["rows"][0]["unscaled_metrics"] == ["area_um2"]
    assert report["safety"]["positive_utility_rate"] == 0.


@pytest.mark.parametrize("record", [
    {"before_ppa": {"area_um2": 1000.}},
    {"before_ppa": {"summary": {"area": {"design_area_um2": 1000.}}}},
    {"relative_deltas": {"area_um2": .1}},
])
def test_flat_nested_and_precomputed_relative_deltas(record):
    report = _calibrate(record)
    assert report["safety"]["harmful_rate"] == 1.
    assert report["safety"]["rows"][0]["relative_regression_deltas"]["area_um2"] == .1


def test_absolute_and_relative_thresholds_do_not_silently_replace_each_other():
    data = {"baseline": {"area_um2": 1000.}}
    abs_budget = {"area_um2": 110.}
    report = _calibrate(data, max_regression=abs_budget, max_relative_regression={"power_w": .2})
    assert "area_um2" not in report["thresholds"]["max_relative_regression"]
    assert report["status"] == "ready_for_shadow"
    for absolute, relative in ((90., .2), (110., .09)):
        report = _calibrate(data, max_regression={"area_um2": absolute},
                             max_relative_regression={"area_um2": relative})
        assert report["safety"]["harmful_rate"] == 1.


def test_untrusted_precomputed_delta_cannot_hide_a_known_regression():
    report = _calibrate({"baseline": {"area_um2": 1000.},
                         "relative_deltas": {"area_um2": .001}})
    assert report["status"] == "shadow_calibration_failed"


@pytest.mark.parametrize("field", ["transformation_family", "action_domain"])
def test_conflicting_core_signature_rejects_even_when_the_module_matches(field):
    query = {"action_domain": "flow.CONFIG_DELTA", "transformation_family": "ADDER_MAP_DROP",
             "mechanism_family": "SETUP", "compatibility_profile": "sky130hd", "module": "m"}
    signature = {**query, field: "different"}
    path = {**query, "support": {"mechanism_signatures": [signature]}}
    assert not match_causal_path(path, query).eligible
    path["support"]["mechanism_signatures"].append(query)
    assert match_causal_path(path, query).mechanism_match


def test_missing_lineage_cannot_certify_a_concrete_pair():
    rule = {"abstraction_metrics": {"hole_ratio": 0., "num_sources": 2}}
    result = _v2_non_triviality(rule, ValidityConfig(min_sources_for_concrete_repeat=2))
    assert "instance_memorization" in result.detail["flags"]


def test_confidence_remains_bound_by_rule_authority():
    row = {f: ("{}" if f.endswith("_json") else "v") for f in _RULE_CONTENT_FIELDS}
    assert _rule_content_digest(row) != _rule_content_digest({**row, "confidence_json": '{"rule":1}'})


def test_h3_finds_attested_graph_not_first_manifest_item(tmp_path, monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        db.ensure_schema(conn)
        store = ArtifactStore(tmp_path / "artifacts")
        pre, post = [build_run_context_graph({"route": {"status": status}}, design_id="top")
                     for status in ("violations", "clean")]
        manifest = {"before_graph": store.put_json("graph", pre.to_dict()),
                    "after_graph": store.put_json("graph", post.to_dict())}
        conn.execute(
            "INSERT INTO tehm_states (state_id, domain, context_graph_digest, "
            "artifact_manifest_json, created_at, schema_version) VALUES "
            "('state-1', 'flow', ?, ?, 'now', 'tehm-v4')",
            (post.digest(), json.dumps(manifest)))
        view = build_semantic_view("state", "state-1", post)
        view.payload.pop("graph", None)
        view.payload["graph_ref"] = "artifact:" + post.digest()
        upsert_view(conn, view)
        captures = []
        extract = honesty.extract_predicates

        def capture(graph):
            captures.append(graph.digest())
            return extract(graph)

        monkeypatch.setattr(honesty, "extract_predicates", capture)
        assert honesty.h3_unknown_not_false(conn, store)[0]
        assert captures == [post.digest()]
        assert not honesty.h3_unknown_not_false(conn)[0]
        manifest["after_graph"] = manifest["before_graph"]
        conn.execute("UPDATE tehm_states SET artifact_manifest_json=?", (json.dumps(manifest),))
        assert not honesty.h3_unknown_not_false(conn, store)[0]
    finally:
        conn.close()


def test_shadow_bridge_rechecks_evidence_not_just_ready_label():
    from tehm.parametric.calibration import calibrate_exact_groups, materialize_shadow_policy

    scope = dict(platform="sky130hd", family="setup", dataset_tier="heldout")
    action = {"knob": "test"}
    kwargs = dict(scope=scope, action_signature=action, max_distance=1.)
    values = {"area_um2": 1., "wns_ns": .1}
    samples = [dict(**scope, action_signature=action, baseline={"area_um2": 100.},
                    lineage_id=name, observed_deltas=values, predicted=values)
               for name in ("A", "B", "C")]
    report = calibrate_exact_groups(samples)
    assert materialize_shadow_policy(report, **kwargs)["status"] == "ready"
    group = next(iter(report["groups"].values()))
    del group["checks"]["relative_regression_verified"]
    with pytest.raises(ValueError, match="safety"):
        materialize_shadow_policy(report, **kwargs)


@pytest.mark.parametrize("data", [
    {"before_ppa": {"summary": {"area": {"design_area_um2": 0}},
                    "geometry": {"die_area_um2": 1e6}}},
    {"before_ppa": {"summary": {"area": 3}}},
    {"baseline": {"area_um2": -2}, "relative_deltas": {"area_um2": .001}},
    {"relative_deltas": {"area_um2": 0}},
    {"relative_deltas": {"area_um2": .001}, "area_rel_increase": .3},
    {"baseline_metrics": {"area_um2": 500.}, "baseline": {"area_um2": 5000.}},
])
def test_unknown_or_conflicting_area_scale_remains_unverified(data):
    result = _calibrate(data, max_harmful_rate=1.)
    assert result["status"] == "shadow_calibration_failed"
    assert not result["checks"]["relative_regression_verified"]
    assert not result["safety"]["rows"][0]["pareto_safe"]


def test_mixed_signatures_cannot_supply_separate_halves_of_a_match():
    plan = {"action_domain": "flow.CONFIG_DELTA", "transformation_family": "A",
            "mechanism_family": "setup", "compatibility_profile": "test"}
    path = {**plan, "support": {"mechanism_signatures": [
        dict(plan, action_domain="rtl.GUARD"), dict(plan, transformation_family="B")
    ]}}
    assert not match_causal_path(path, plan).eligible
