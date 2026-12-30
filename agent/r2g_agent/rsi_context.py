"""Read-only triage for development replays and opt-in failure diagnoses.

The caller supplies already ranked, historical examples. They are suggestions,
never measurements of the current design or evidence for a verdict. The planner
uses only fields visible before dispatch. It has no store, clock or model calls.
"""
from __future__ import annotations

import json
import math
from contextlib import contextmanager
from contextvars import ContextVar

_EXAMPLES = ContextVar("r2g_diagnosis_examples", default=None)


@contextmanager
def with_examples(by_design):
    """Scope optional evidence to this request, keyed by (job_id, design).

    Use only frozen, pre-decision retrieval results. The dispatcher takes a
    per-design snapshot before starting workers. Never reuse a global index.
    """
    token = _EXAMPLES.set(by_design)
    try:
        yield
    finally:
        _EXAMPLES.reset(token)


def examples_for(job_id, design):
    return (_EXAMPLES.get() or {}).get((job_id, design), ())


def _number(x):
    return type(x) in (int, float) and (type(x) is int or math.isfinite(x))


def _route(s):
    remaining = s.get("remaining_s")
    if remaining is not None and (not _number(remaining) or remaining <= 0):
        return "defer", [], "no_budget"
    drc = s.get("drc_violations")
    setup, hold = s.get("setup_tns"), s.get("hold_tns")
    if s.get("lvs") not in (None, "clean"):
        return "verify", ["lvs"], "lvs_not_clean"
    if s.get("drc") in ("missing", "stuck", "incomplete") or s.get("signoff_complete") is False:
        return "verify", ["signoff"], "missing_report"
    rules = s.get("drc_rules")
    has_markers = isinstance(rules, dict) and any(_number(n) and n > 0 for n in rules.values())
    if (type(drc) is not int or drc < 0 or s.get("drc") not in (None, "fail" if drc else "clean")
            or (drc == 0 and has_markers)):
        return "diagnose", ["diagnosis"], "check_drc_record"
    timing = any(_number(x) and x < 0 for x in (setup, hold))
    if drc and timing:
        overlap = s.get("overlap")
        return "joint", ["timing", "drc"], ("shared_region" if _number(overlap) and overlap > 0
                                            else "mixed_violations")
    if timing:
        return "timing", ["timing"], "hold_risk" if _number(hold) and hold < 0 else "setup_deficit"
    if drc:
        return "drc", ["drc"], "drc_markers"
    if (s.get("lvs") == "clean" and s.get("lvs_mismatches", 0) in (0, None)
            and s.get("dual_clean") is not False and all(_number(v) and v == 0 for v in (setup, hold))
            and s.get("setup_violating_endpoints", 0) == 0 and s.get("hold_violating_endpoints", 0) == 0):
        return "local", [], "no_recorded_violation"
    return "diagnose", ["diagnosis"], "incomplete_metrics"


def _examples(state, examples):
    # Prefer a matched counterexample for the first ranked action. Do not let
    # one family take both positions or inject arbitrary text fields.
    candidates = []
    for e in examples:
        if not isinstance(e, dict) or e.get("outcome") not in ("positive", "negative"):
            continue
        if (any(not isinstance(e.get(k), str) or not e[k].strip() or len(e[k]) > 128
                for k in ("case", "action"))
                or e["case"] == state.get("case")
                or (e.get("platform") and e["platform"] != state.get("platform"))
                or (e.get("family") and e["family"] == state.get("family"))):
            continue
        candidates.append(e)
    if not candidates:
        return []
    first = candidates[0]
    others = [e for e in candidates if e["case"] != first["case"] and e["outcome"] != first["outcome"]
              and (not e.get("family") or e["family"] != first.get("family"))]
    chosen = [first]
    if others:
        chosen.append(next((e for e in others if e["action"] == first["action"]), others[0]))
    result = []
    for e in chosen:
        item = {k: e[k] for k in ("case", "action", "outcome")}
        if _number(e.get("gain")):
            item["gain"] = e["gain"]
        if isinstance(e.get("detail"), str):
            item["detail"] = e["detail"][:200]
        result.append(item)
    return result


def context_plan(state: dict, examples, *, budget_chars: int = 1600) -> dict:
    """Build a bounded JSON context. The route recommends read-only expertise.

    `local` means no further physical diagnosis indicated by the available
    metrics. It never marks a failed job successful or certifies signoff.
    """
    if type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("budget_chars must be a nonnegative integer")
    route, specialists, reason = _route(state)
    selected = _examples(state, examples) if route in ("timing", "drc", "joint", "diagnose") else []
    metrics = {k: state[k] for k in ("drc_violations", "setup_tns", "hold_tns",
                                     "setup_violating_endpoints", "hold_violating_endpoints",
                                     "overlap", "remaining_s") if _number(state.get(k))}
    for key in ("platform", "lvs", "drc"):
        if isinstance(state.get(key), str):
            metrics[key] = state[key][:64]
    rules = state.get("drc_rules")
    if isinstance(rules, dict):
        active = sorted(((k, n) for k, n in rules.items() if isinstance(k, str)
                         and type(n) is int and n > 0), key=lambda p: (-p[1], p[0]))
        if active:
            metrics["top_rules"] = dict(active[:4])
            metrics["other_rules"] = max(0, len(active) - 4)
    brief = [{k: v for k, v in e.items() if k != "detail"} for e in selected]
    body = ""
    # Keep both sides of a comparison together, even on small budgets.
    for rows, fields in ((selected, metrics), (brief, metrics), ([], metrics), ([], {})):
        payload = {"route": route, "reason": reason}
        if fields:
            payload["metrics"] = fields
        if rows:
            payload["historical_examples"] = rows
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(text) <= budget_chars:
            body = text
            break
    return dict(route=route, specialists=specialists, reason=reason, context=body, chars=len(body),
                examples=rows if body else [])


_WORKFLOW = ContextVar("r2g_workflow_prefixes", default=None)


@contextmanager
def with_workflow(workspace, prefixes, *, split, profile=None, executor=None):
    """Bind verified first-branch prefixes to one development diagnosis request.

    The dispatcher supplies the observations, never model arguments or logs.
    Pin one immutable guide/recipe/program revision for all workers.
    """
    from .harness_workspace import load
    from .rsi_evidence import reserved_families
    from copy import deepcopy
    obj, version = load(workspace)
    reserved = reserved_families(split, include_train=True)
    coach = None
    if profile is not None:
        from .harness_coach import load_profile
        # Never transfer a learned presentation to an unrelated model implicitly.
        try:
            coach = load_profile(profile, obj, version, reserved, executor)
        except (OSError, TypeError, KeyError, ValueError, AttributeError, OverflowError):
            import logging
            logging.getLogger(__name__).warning("Unavailable or stale RSI profile, using ordinary guidance")
    token = _WORKFLOW.set((obj, version, deepcopy(prefixes), reserved, coach))
    try:
        yield version
    finally:
        _WORKFLOW.reset(token)


def workflow_plan(job_id, design, state, plan):
    value = _WORKFLOW.get()
    if not value or state.get("platform") != "asap7" or plan["route"] not in ("timing", "drc", "joint"):
        return plan
    from .harness_workspace import enrich
    from .rsi_evidence import Origin
    obj, version, prefixes, reserved, coach = value
    prefix = prefixes.get((job_id, design))
    if not prefix:
        return plan
    try:
        m = prefix["first"]["metrics"]
        if (state.get("family") != prefix["family_hash"] or prefix["family_hash"] in reserved
                or not Origin.read(prefix["origin"]).folders.isdisjoint(reserved)
                or any(state.get(k) != m[k] for k in ("lvs","drc_violations","setup_tns","hold_tns",
                                                      "setup_violating_endpoints","hold_violating_endpoints"))
                or any(state[k] != m.get(k) for k in ("setup_wns","hold_wns","drc_rules","time_unit")
                       if k in state)):
            return plan
        if coach:
            from .harness_coach import hint
            updated = hint(obj, prefix, reserved, coach, plan)
            if updated is not plan:
                return dict(updated, workflow_version=version)
        updated, decision = enrich(obj, prefix, plan)
        if decision and updated is not plan:
            return dict(updated, workflow_version=version)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        pass
    return plan
