"""Feature extractor ``psi: G_D -> F`` (design doc 6.5).

Both the RoleProjector and the PredicateExtractor consume the same feature set
so role/predicate extraction cannot drift apart. All features are deterministic
and derived from the LocalDesignGraph only.
"""
from __future__ import annotations

from typing import Any

from tehm.graph.local_design_graph import LocalDesignGraph

FeatureValue = bool | int | float | str | None

_CLEAN = frozenset({"clean", "clean_beol", "complete", "pass", "match"})
_FAILURE = frozenset({"violations", "mismatch", "fail", "residual"})


def check_is_clean(status: FeatureValue) -> bool | None:
    """Only a measured verdict establishes success or failure.

    In particular the DRC/LVS runners emit 'failed' for missing tools and
    invalidated layouts. Such a result says nothing about design correctness.
    """
    value = str(status).strip().lower()
    if value in _CLEAN:
        return True
    if value in _FAILURE:
        return False
    return None


def violation_count(count: FeatureValue) -> int | None:
    """A nonzero integer count supports a reported violation category."""
    if isinstance(count, str) and count.isdecimal():
        count = int(count)
    return count if type(count) is int and count > 0 else None


def failure_evidence_nodes(graph: LocalDesignGraph) -> set[str]:
    """Find stages and violation categories actually tied to a failing check."""
    failed = {node["id"] for node in graph.nodes if node.get("kind") == "CHECK"
              and check_is_clean((node.get("attrs") or {}).get("status")) is False}
    positive = {node["id"] for node in graph.nodes if node.get("kind") == "VIOLATION_CLASS"
                and violation_count((node.get("attrs") or {}).get("count")) is not None}
    evidence = set()
    for edge in graph.edges:
        if edge["kind"] == "FAILED_AT" and edge["src"] in failed:
            evidence.add(edge["dst"])
        if (edge["kind"] == "HAS_VIOLATION" and edge["dst"] in failed
                and edge["src"] in positive):
            evidence.add(edge["src"])
    return evidence


def extract_features(graph: LocalDesignGraph) -> dict[str, FeatureValue]:
    """Flatten the graph into a typed feature map.

    Naming: ``check.<name>.status``, ``check.<name>.violations``,
    ``violation.<class>.count``, ``knob.<name>.value``, ``stage.<name>.present``,
    ``meta.*``.
    """
    features: dict[str, FeatureValue] = {}

    check_nodes: dict[str, dict] = {}
    violation_counts: dict[str, int] = {}
    knob_values: dict[str, Any] = {}
    stages: set[str] = set()
    evidence = failure_evidence_nodes(graph)

    for node in graph.nodes:
        kind = node.get("kind")
        label = node.get("label", "")
        attrs = node.get("attrs") or {}
        if kind == "DESIGN":
            features["meta.design"] = label
        elif kind == "PLATFORM":
            features["meta.platform"] = label
        elif kind == "CHECK":
            check_nodes[label] = dict(attrs)
        elif kind == "VIOLATION_CLASS" and node["id"] in evidence:
            violation_counts[label] = int(attrs["count"])
        elif kind == "CONFIG_KNOB":
            knob_values[label] = attrs.get("value")
        elif kind == "STAGE" and node["id"] in evidence:
            stages.add(label)
        elif kind == "MODULE":
            features.setdefault("meta.modules", [])
            features["meta.modules"].append(label)  # type: ignore[union-attr]
        elif kind == "SIGNAL":
            features.setdefault("meta.signals", [])
            features["meta.signals"].append(label)  # type: ignore[union-attr]

    for check in sorted(check_nodes):
        attrs = check_nodes[check]
        features[f"check.{check}.status"] = str(attrs.get("status", "unknown"))
        vc = attrs.get("total_violations")
        features[f"check.{check}.violations"] = vc

    for vclass in sorted(violation_counts):
        features[f"violation.{vclass}.count"] = violation_counts[vclass]

    for knob in sorted(knob_values):
        features[f"knob.{knob}.value"] = knob_values[knob]

    for stage in sorted(stages):
        features[f"stage.{stage}.present"] = True

    # Graph-level aggregates.
    features["meta.num_nodes"] = graph.node_count()
    features["meta.num_edges"] = graph.edge_count()
    outcomes = [check_is_clean(attrs.get("status")) for attrs in check_nodes.values()]
    features["meta.num_checks"] = len(outcomes)
    features["meta.num_failed_checks"] = outcomes.count(False)
    features["meta.num_unknown_checks"] = outcomes.count(None)
    features["meta.num_violation_classes"] = len(violation_counts)
    features["meta.num_knobs"] = len(knob_values)
    return features


def check_status(graph: LocalDesignGraph, check: str) -> str | None:
    """Status of one CHECK node (by label), or None if absent."""
    for node in graph.nodes:
        if node.get("kind") == "CHECK" and node.get("label") == check:
            return str((node.get("attrs") or {}).get("status", "unknown"))
    return None
