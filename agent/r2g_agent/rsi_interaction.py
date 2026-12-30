"""A single experimental missing control, separate from the execution policy.

The private runner can call this function in a dedicated one-flow experiment.
No new recipes or writes. The regular planner and the release catalog never
call this function. Its output cannot be used to claim a held-out improvement.
"""
from __future__ import annotations


def missing_control(cfg, offers, m, parent, seen, weight, policy, *, compose_drc=False):
    import branch_policy as bp

    ids = (bp.UM, bp.LVT, bp.MAP)
    rules = m.get("drc_rules") or {}
    if (parent != "RUN_001" or policy is not None or compose_drc or weight != .55
            or m.get("lvs") != "clean" or m["hold_wns"] < 0 or m["hold_tns"] != 0
            or m["setup_tns"] >= 0 or not rules
            or not all(r.startswith(("M5.", "M6.", "M7.")) and type(n) is int and n > 0
                       for r, n in rules.items())
            or sum(rules.values()) != m["drc_violations"]):
        raise ValueError("requires the signed upper-metal and setup root")
    expected = ({"TECH_LEF"}, {"ASAP7_USE_VT", "ADDITIONAL_LEFS"}, {"ABC_AREA", "SYNTH_HIERARCHICAL"})
    for name, keys in zip(ids, expected):
        proposal = offers.get(name, {})
        if (proposal.get("target") != ("drc" if name == bp.UM else "timing")
                or set(proposal.get("config_edits", {})) != keys or proposal.get("sdc_edits")):
            raise ValueError("unexpected scope for " + name)
    final = bp.compose(cfg, offers, ids, m)
    key = bp.digest(final)
    if key in seen:
        return [], []
    # Require all three simpler configurations under the original parent.
    menu, _ = bp.rank_plans(cfg, offers, m, parent, set(), weight, None)
    keys = {tuple(item["recipes"]): item["key"] for item in menu}
    arms = [(bp.LVT,), (bp.UM, bp.LVT), (bp.LVT, bp.MAP)]
    if (not all(a in keys for a in arms) or len({key, *(keys[a] for a in arms)}) != 4
            or key in keys.values() or final["ABC_AREA"] != "0"
            or final["SYNTH_HIERARCHICAL"] != "0"
            or bp.targeted_drc(cfg, final, ids, m) != m["drc_violations"]):
        raise ValueError("incomplete or degenerate comparison")
    return [dict(parent=parent, route="joint", recipes=list(ids), key=key,
                 targeted_drc=m["drc_violations"], priority=bp.frozen_priority(ids, weight),
                 candidate=True)], []


def contrast(original, probe):
    """Join two verified receipts for analysis only, without emitting a training sample."""
    from dataclasses import replace
    from .rsi_evidence import check, interactions, parse

    first, extra = parse(original), parse(probe)
    common = ("case", "family", "applied_period", "harness_build", "cores", "intervention")
    check(all(original[k] == probe[k] for k in common)
          and first.receipt != extra.receipt
          and original["ledger"]["RUN_001"] == probe["ledger"]["RUN_001"]
          and first.arms[""].physical == extra.arms[""].physical, "unmatched signed root")
    um = "asap7_upper_metal_skip"
    lvt = "asap7_vt_swap_lvt"
    synth = "backend_aware_synth_retune"
    joint = "+".join((um, lvt, synth))
    left, right = um + "+" + lvt, lvt + "+" + synth
    check(first.prefix.first == left and first.prefix.default == lvt
          and set(first.arms) == {"", lvt, left, right} and set(extra.arms) == {"", joint}
          and probe["caps"]["run_flow"] == probe["caps"]["run_signoff"] == 1,
          "missing independent branch")
    current, alternative = first.best(lvt), extra.arms[joint]
    combined = replace(first, arms={**first.arms, joint: alternative})
    pair, = [c for c in interactions(combined) if c.get("joint_action") == joint and c["base"] == lvt]
    return dict(case=first.prefix.case, comparison=pair,
                observations={k: dict(metrics=a.m, score=a.score,
                                       physical=a.physical, seconds=round(a.seconds, 6))
                              for k, a in combined.arms.items() if k},
                score_change=round(max(0., alternative.score - current.score), 8)
                             if alternative.score is not None else 0.,
                raw_score=alternative.score, previous_score=current.score,
                extra_seconds=round(alternative.seconds, 6),
                score_winner=alternative.action if alternative.score is not None
                             and alternative.score > current.score else current.action,
                exploratory=True, votes=0, promotion_authorized=False)
