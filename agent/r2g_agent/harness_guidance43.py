"""Host-side context accounting, task-specific guidance and bounded re-diagnosis.

No editor-owned text changes a constraint. The host supplies actual handoff
evidence, measurements and the independent acceptance decision. This module
never dispatches a process or treats suggestions as validated repairs.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from math import isclose

from . import harness_specialists29 as experts, rsi_evidence as ev

ENTRIES = ("external_natural", "forced", "internal")
VARIANTS = ("bare", "current", "revised", "rule")


@contextmanager
def trace_diagnosis():
    """Append a small trace to the normal usage sink for this request only."""
    from .subagents import DELIVERY_AUDIT
    token = DELIVERY_AUDIT.set(audit)
    try:
        yield
    finally:
        DELIVERY_AUDIT.reset(token)


def audit(entry, *, fragment, retrieved, submitted, completed, version=None,
          before=None, after=None, verified=None):
    """Observe one request. Only content hashes and derived fields leave this call.

    submitted is the actual submitted instruction section (not an entire log).
    None means there is no observable handoff. A completed stream is evidence of
    adapter delivery, not proof of attention. changed is paired behavior, not
    causal attribution. verified is a separate outcome supplied by the host.
    """
    ev.check(entry in ENTRIES and type(fragment) is str and
             (submitted is None or type(submitted) is str), "invalid delivery trace")
    ev.check(all(x is None or type(x) is bool for x in (retrieved, completed, verified)),
             "unknown result must be None")
    ev.check((before is None) == (after is None), "unpaired actions")
    changed = None if before is None else ev.digest(before) != ev.digest(after)
    present = None if submitted is None else bool(fragment and fragment in submitted)
    if not fragment:
        state = "no_guidance"
    elif retrieved is False:
        state = "not_retrieved"
    elif present is False:
        state = "not_submitted"
    elif present is None or completed is None:
        state = "unobserved"
    elif not completed:
        state = "incomplete"
    elif changed is None:
        state = "delivered"
    elif not changed:
        state = "same_action"
    elif verified is None:
        state = "changed_unverified"
    else:
        state = "changed_gain" if verified else "changed_no_gain"
    return dict(entry=entry, state=state, fragment_bytes=len(fragment.encode()),
                fragment_sha256=sha256(fragment.encode()).hexdigest() if fragment else None,
                version=ev.digest(version) if version is not None else None,
                submitted_bytes=None if submitted is None else len(submitted.encode()),
                retrieved=retrieved, submitted=present, completed=completed,
                changed=changed, verified=verified)


def guidance(spec, *, variant, current=""):
    """Compile one host-frozen intent into the four delivery ablations.

    Caller provides the real old instruction for the current variant. An old
    paragraph can be compared offline, but has no executable privileges.
    """
    clock, output = spec["clock"], spec["output"]
    candidates = spec.get("macro_count")
    gds = spec.get("macro_gds")
    ev.check(variant in VARIANTS and clock in ("fixed", "search") and
             output in ("rtl", "implementation", "signoff", "graph", "image")
             and (candidates is None or type(candidates) is int and candidates >= 0)
             and (gds is None or type(gds) is bool), "bad intent")
    ev.check(variant != "current" or isinstance(current, str) and current.strip(),
             "missing reference instruction")
    clock_note = ("Keep the requested clock fixed. Never relax the SDC to count a repair."
                  if clock == "fixed" else
                  "Report a changed period only as a separate search point.")
    if output == "rtl":
        macro_note = "Check actual macro binding. An RTL match makes no layout claim."
    elif candidates is None or (candidates and gds is not True):
        macro_note = "Macro views incomplete. Do not claim full physical verification."
    else:
        macro_note = "Check required views and signoff reports even when binding succeeds."
    text = {"bare": "", "current": current, "revised": clock_note + " " + macro_note, "rule": ""}[variant]
    return dict(variant=variant, text=text, intent=ev.digest(spec),
                rule="task_boundary43" if variant == "rule" else None)


def check_action(spec, *, period_ps, bound_macros, full_layout, signoff_evidence=False,
                 evidence_period_ps=None):
    """Mandatory in every guidance arm. This does not grant a signoff pass."""
    guidance(spec, variant="rule")
    ev.check(type(full_layout) is bool and type(signoff_evidence) is bool,
             "invalid evidence flag")
    base, n = spec.get("period_ps"), spec.get("macro_count")
    known = ev.number(base) and base > 0 and ev.number(period_ps) and period_ps > 0
    same = known and isclose(period_ps, base, abs_tol=1e-9, rel_tol=0)
    clock_ok = (same or (spec["clock"] == "search" and ev.number(period_ps) and period_ps > 0)
                or (spec["output"] == "rtl" and period_ps is None))
    binding = type(bound_macros) is int and n is not None and n == bound_macros
    errors = []
    if not clock_ok:
        errors.append("unknown_or_changed_clock")
    if not binding:
        errors.append("macro_binding_unproven")
    if full_layout:
        if spec["output"] == "rtl":
            errors.append("not_requested")
        if n and spec.get("macro_gds") is not True:
            errors.append("macro_gds_missing")
        if not signoff_evidence:
            errors.append("signoff_unproven")
        elif (not ev.number(evidence_period_ps) or not ev.number(period_ps)
              or not isclose(evidence_period_ps, period_ps, abs_tol=1e-9, rel_tol=0)):
            errors.append("wrong_signoff_point")
    return dict(allowed=not errors, errors=errors,
                changed_period=bool(known and not same),
                fixed_comparable=bool(not errors and same and spec["clock"] == "fixed"),
                signoff_credit=False)


def specialist(metrics, attempts, *, accepted, remaining_s, reserve_s,
               mode="conditional", queued=()):
    """Offer one de-duplicated, bounded action on a rejected paid prefix.

    'conditional' asks the timing expert to address collateral damage only
    when the main action reduced TNS. It is an exploratory opt-in rule.
    Queued programs always take precedence. No extra grant is implied.
    """
    ev.check(mode in ("off", "single", "conditional") and type(accepted) is bool
             and all(ev.number(n) for n in (remaining_s, reserve_s))
             and remaining_s >= 0 and reserve_s > 0, "invalid request or budget")

    def abstain(why):
        return dict(program=None, reason=why, role=None, reserve_s=0)

    if accepted or mode == "off":
        return abstain("keep_result" if accepted else "disabled")
    if remaining_s < reserve_s:
        return abstain("preserve_budget")
    if not attempts or attempts[-1].get("metrics") is None:
        return abstain("missing_measurement")
    options = experts.specialists(metrics, attempts)
    if not options:
        return abstain("outside_scope")
    trial = attempts[-1]["metrics"]
    conflict = any((trial["setup_wns"] < metrics["setup_wns"],
                    trial["setup_violating_endpoints"] > metrics["setup_violating_endpoints"]))
    if mode == "conditional" and (not conflict or trial["setup_tns"] <= metrics["setup_tns"]):
        return abstain("no_timing_tradeoff")
    blocked = {ev.digest(experts.forge.validate(p)) for p in queued}
    timing = next((p for p in options if p["role"] == "timing"), None)
    if not timing or ev.digest(timing["program"]) in blocked:
        return abstain("no_unique_timing_action")
    return dict(timing, reserve_s=reserve_s)


def request_second(before, *, mode, remaining_s, reserve_s):
    """An advisory made from the first paid arm only. No second-arm peeking."""
    from .harness_review38 import selected

    ev.check(mode in ("off", "single", "conditional", "mechanism") and ev.number(remaining_s)
             and remaining_s >= 0 and ev.number(reserve_s) and reserve_s > 0, "invalid re-diagnosis")
    record = before["record"]
    retained = selected(record)
    if mode == "off" or record["improved"] or record["closed"]:
        return "disabled_or_already_improved"
    if reserve_s > remaining_s:
        return "preserve_budget"
    if mode == "single":
        return "challenge"
    if mode == "mechanism":
        # A stage change is known *before* buying E. Only fall back to
        # re-diagnosis of a conflicting timing result on other mechanisms.
        from . import harness_mechanism42 as planner, harness_pipeline33 as native
        parent = record["physical"]
        if (planner.stage(parent, remaining_s=reserve_s)["action"] == "speed"
                and native.plan(parent, reserve_s)[0] == "speed"
                and record.get("action") != "speed"):
            return "challenge"
    if record["timing_outcome"] == "screened":
        candidate = record["timing_screen"]["observed"]
    elif record["timing_outcome"] == "rejected":
        candidate = record["candidate"]["metrics"]
    else:
        return "no_counterexample"
    control = retained["metrics"]
    ev.check(all(ev.number(candidate[k]) for k in
                 ("setup_tns", "setup_wns", "setup_violating_endpoints")), "missing timing")
    if (candidate["setup_tns"] > control["setup_tns"] and
            (candidate["setup_wns"] < control["setup_wns"]
             or candidate["setup_violating_endpoints"] > control["setup_violating_endpoints"])):
        return "challenge"
    return "no_timing_tradeoff"


def routed_program(record):
    """Use program content for de-duplication, not a user-selected name."""
    name = record.get("refinement")
    if not name:
        if record["timing_outcome"] == "not_attempted":
            return None
        action = record.get("action")
        ev.check(action in ("speed", "light", "place", "cts"), "unknown direct action")
        return ev.digest(["direct", action])
    if name == "residual":
        return ev.digest([name, record["route_feedback"]["margin_ps"]])
    value = record["cts_trials"]["trials"][name]["program"]
    ev.check(type(value) is str and ev.HEX.fullmatch(value), "missing program identity")
    return value


def conditional_pair(before, after, *, expected, reserve_s, remaining_s,
                     mode="conditional", compare=None):
    """Evaluate a sealed pair, charging the full E cost for any dispatched E.

    'compare' can be a host-provided, independent paired verifier with the
    harness_review38.compare contract. The router never reads E to decide
    eligibility. Duplicate actions found after E cannot claim hypothetical
    savings. Receipts are authoritative for the external audit bill.
    """
    from . import harness_review38 as review
    reason = request_second(before, mode=mode, remaining_s=remaining_s, reserve_s=reserve_s)
    requested = reason == "challenge"
    ev.check(before["family"] == after["family"] and before["record"]["original"] ==
             after["record"]["original"] and type(expected) is str and ev.HEX.fullmatch(expected)
             and after["version"] == expected and before["version"] != expected
             and after["limit"] <= reserve_s, "unbound challenge")
    verified = (compare or review.compare)(before, after, version=expected)
    old, new = (routed_program(r["record"]) for r in (before, after))
    duplicate = new is not None and old == new
    rescued = bool(requested and new and not duplicate and verified["improved"]
                   and not verified["loss"] and not verified["risks"])
    return dict(requested=requested, reason=reason, duplicate=duplicate,
                unique_action=bool(requested and new and not duplicate), rescued=rescued,
                baseline_improved=before["record"]["improved"], missed=bool(
                    not requested and new and not duplicate and verified["improved"]),
                retained="E" if rescued else "B",
                extra_s=after["seconds"] if requested else 0,
                extra_cpu_s=after["cpu"] if requested else 0,
                paid_audit_s=before["seconds"] + after["seconds"],
                receipt=ev.digest([before, after]), promotion_authorized=False)
