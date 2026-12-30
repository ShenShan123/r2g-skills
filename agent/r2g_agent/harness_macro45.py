"""Evidence-limited macro advice. Pure functions; no dispatch or policy writes.

The host supplies a measured post-synthesis census and normalized, trusted
tool receipts. External DRC/LVS and full macro signoff are separate goals.
A historical receipt can explain an action but cannot authorize its reuse.
"""
from __future__ import annotations

from .rsi_evidence import HEX, digest, number

LEVELS = ("unknown", "bound", "implementation", "boundary", "full_signoff")


def _sha(value):
    return isinstance(value, str) and bool(HEX.fullmatch(value))


def capability(acquisition, catalog):
    """Check *used* masters only. A catalog hit alone proves no instance count."""
    masters = acquisition.get("masters")
    count = acquisition.get("macro_count")
    unknown = dict(bound=False, layouts=None, missing=[], reason="unverified_census")
    if not (type(count) is int and count > 0 and isinstance(masters, dict) and
            all(isinstance(k, str) and k and type(v) is int and v > 0 for k, v in masters.items())
            and sum(masters.values()) == count):
        return unknown
    missing = []
    for name in masters:
        views = catalog.get(name)
        if not (isinstance(views, dict) and
                all(isinstance(views.get(k), str) and views[k].strip() for k in ("lef", "lib"))):
            return dict(unknown, reason="missing_model")
        if not isinstance(views.get("gds"), str) or not views["gds"].strip():
            missing.append(name)
    measured = acquisition.get("physical")
    if measured is not None:
        if not isinstance(measured, list) or not all(isinstance(k, str) for k in measured):
            return dict(unknown, reason="invalid_layout_inventory")
        if set(masters)-set(measured) != set(missing):
            return dict(unknown, reason="conflicting_layout_inventory")
    return dict(bound=True, layouts=not missing, missing=sorted(missing),
                reason="missing_macro_gds" if missing else None)


def route(acquisition, catalog, proof=None, *, goal="full_signoff"):
    """Return exactly the highest *observed* stage. Missing inputs never buy a skip.

    For preflight, omit proof: only binding and missing GDS can be known.
    For evaluation, bind checks to the same finalized layout, and require
    positive coverage for every internal macro and the target timing corner.
    """
    if goal not in LEVELS[1:]:
        raise ValueError("unknown macro goal")
    views = capability(acquisition, catalog)
    preflight = proof is None
    proof = {} if preflight else proof
    reached = "bound" if views["bound"] else "unknown"
    blockers = [views["reason"]] if views["reason"] else []
    layout = proof.get("layout")
    complete = bool(views["bound"] and _sha(layout) and proof.get("finished") is True and
                    proof.get("power_connected") is True and type(proof.get("routed_drc")) is int
                    and proof["routed_drc"] == 0)
    if complete:
        reached = "implementation"
    elif views["bound"] and not preflight:
        blockers.append("implementation_unconfirmed")
    drc, lvs = proof.get("drc", {}), proof.get("lvs", {})
    matched = bool(complete and drc.get("layout") == layout == lvs.get("layout")
                   and _sha(drc.get("rules")) and _sha(lvs.get("receipt"))
                   and type(drc.get("count")) is int and drc["count"] >= 0
                   and drc.get("status") == ("violations" if drc["count"] else "clean")
                   and lvs.get("status") == "clean" and type(lvs.get("mismatches")) is int
                   and lvs["mismatches"] == 0)
    if matched and drc["count"] == 0:
        reached = "boundary"
    elif complete:
        blockers.append("external_drc" if matched else "no_matched_external_checks")
    if reached == "boundary":
        if lvs.get("blackboxes") != []:
            blockers.append("blackbox_or_unknown_lvs")
        if drc.get("full_deck") is not True or drc.get("rules") != proof.get("requested_rules"):
            blockers.append("limited_rule_scope")
        if proof.get("strict") is not True or proof.get("strict_missing") != []:
            blockers.append("strict_manifest_not_clean")
        internals = proof.get("internal") or {}
        if not all(isinstance(internals.get(k), dict) and internals[k].get("layout") == layout
                   and internals[k].get("verified") is True and _sha(internals[k].get("receipt"))
                   for k in acquisition["masters"]):
            blockers.append("macro_internals_unverified")
        sta = proof.get("sta") or {}
        if not (sta.get("layout") == layout and _sha(sta.get("sdc")) and
                sta.get("sdc") == proof.get("applied_sdc") == proof.get("requested_sdc")
                and sta.get("constraints_bound") is True
                and _sha(sta.get("corner")) and sta["corner"] == proof.get("requested_corner")
                and all(number(sta.get(k+"_tns")) and sta[k+"_tns"] == 0
                        and number(sta.get(k+"_wns")) and 0 <= sta[k+"_wns"] < 1e30
                        and type(sta.get(k+"_violating_endpoints")) is int
                        and sta[k+"_violating_endpoints"] == 0 for k in ("setup", "hold"))):
            blockers.append("timing_scope_unverified")
        if not blockers:
            reached = "full_signoff"
    achieved = LEVELS.index(reached) >= LEVELS.index(goal)
    # Never override the user's request for implementation or a scoped
    # external check merely because full signoff is unavailable.
    if achieved:
        next_step = "retain_observation"
    elif not views["bound"]:
        next_step = "verify_binding"
    elif goal == "full_signoff" and not views["layouts"]:
        next_step = "obtain_macro_layout"
    elif preflight:
        next_step = "measure_implementation"
    elif not complete:
        next_step = "diagnose_implementation"
    elif not matched:
        next_step = "verify_external_checks"
    elif drc["count"]:
        next_step = "diagnose_external_drc"
    else:
        next_step = "verify_remaining_scope"
    return dict(level=reached, goal=goal, achieved=achieved, blockers=blockers,
                next_step=next_step, missing_views=views["missing"], matched_checks=matched,
                proof=digest(proof), production_authorized=False)


def compare(before, after):
    """Compare observed scopes without equating independent rebuilds to a paired test."""
    keys = ("platform", "top", "repo", "commit", "rtl", "period_ns", "sdc",
            "geometry", "masters", "catalog", "stage_cap", "cores")
    matched = (all(before.get(k) and before[k] == after.get(k) for k in keys)
               and _sha(before["rtl"]) and _sha(before["sdc"])
               and all(r["masters"] == r.get("acquisition", {}).get("masters")
                       and capability(r["acquisition"], r["catalog"])["bound"]
                       and all(number(r[k]) and r[k] > 0 for k in ("seconds", "cpu", "period_ns"))
                       for r in (before, after)))
    if not matched:
        return dict(scope="unmatched", drc_change=None, cost_delta_s=None, paired=False)
    a, b = before["proof"], after["proof"]
    verdicts = [route(row["acquisition"], row["catalog"], row["proof"]) for row in (before, after)]
    comparable = (all(v["matched_checks"] for v in verdicts) and
                  a["drc"]["rules"] == b["drc"]["rules"] and
                  a["lvs"].get("blackboxes") == b["lvs"].get("blackboxes")
                  and isinstance(a["lvs"].get("blackboxes"), list) and
                  _sha(a.get("applied_sdc")) and a["applied_sdc"] == b.get("applied_sdc"))
    common = bool(_sha(before.get("parent")) and before.get("parent") == after.get("parent"))
    return dict(scope="same_checkpoint" if common else "same_input_rebuild", paired=common,
                before=verdicts[0]["level"], after=verdicts[1]["level"],
                drc_change=b["drc"]["count"]-a["drc"]["count"] if comparable else None,
                cost_delta_s=after["seconds"]-before["seconds"],
                cpu_delta_s=after["cpu"]-before["cpu"])
