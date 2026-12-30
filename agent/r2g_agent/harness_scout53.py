"""Optional sequential scouting on top of the frozen 53.3 chooser.

A callback spends one preview at a time. It receives only an action name.
No project files, labels or process launchers are accessed by this planner.
Its recommendation can only authorize spending on a final trial. The
independent timing, physical and PPA acceptance check remains mandatory.
"""
from __future__ import annotations

from r2g_agent import harness_experience53 as xp
from r2g_agent.rsi_evidence import check

VERSION = "53.4"
MODES = ("prune", "rescue")


def exclusions(ctx, action, data):
    """Recognize just the two preview-independent vetoes in the pinned chooser."""
    samples = [d for d in data if d["action"] == action]
    peers = [d for d in samples if all(d["context"][k] == ctx[k] for k in ("hold", "broad", "rescue"))]
    reasons = []
    if len(peers) >= 2 and all(d["state"] == "screened" for d in peers):
        reasons.append("repeated_veto")
    if action in xp.MAPPING and len(samples) >= 2 and all(xp.PPA.intersection(d["risks"]) for d in samples):
        reasons.append("repeated_ppa")
    return reasons


def schedule(q, actions, history, request, *, cutoff, budget, mode="prune"):
    """Read a sealed, time-sliced history before asking for any trial results.

    request(action, remaining_seconds) returns an xp.preview receipt from
    the trusted controller. The historical cutoff does not move during
    scouting. The preview may be fresh or an exact replay at that cutoff.
    """
    ctx = xp.context(q)
    check(xp.VERSION == "53.3" and mode in MODES and type(budget) is int and 0 < budget <= 10800
          and xp.ev.number(cutoff) and tuple(actions) in (xp.MENU, xp.ROUTE + ("speed",)), "invalid menu")
    data = xp.eligible_history(ctx, history, cutoff)
    support = sorted({x["context"]["tag"] for x in data if x["context"]["rescue"]
                      and x["action"] in xp.ROUTE and x["state"] == "accepted"})
    veto = {a: r for a in actions if (r := exclusions(ctx, a, data))}
    asked, inputs, ranking = {}, {}, {}
    rescue = (mode == "rescue" and ctx["rescue"] and q["original"]["metrics"]["drc_violations"] > 0
              and len(support) >= 2)
    chosen = None
    reason = "no_supported_action"

    def remaining():
        return max(0, int(budget - xp.ordered_sum(x["wall"] for x in asked.values())))

    for a in actions:
        if a in veto:
            continue
        if remaining() < 1:
            break
        p = request(a, remaining())
        xp.audit.sealed(p)
        check(p["action"] == a and p["seed"] == ctx["seed"] and
              all(xp.ev.number(p[k]) and p[k] > 0 for k in ("end", "cost", "wall")), "unbound preview")
        asked[a] = p
        if "unavailable" in p:
            check(a in xp.ROUTE and p["unavailable"] == "timeout" and "after" not in p, "unknown failure")
            continue
        kind = "route" if a in xp.ROUTE else "synth"
        cohort = (p["inputs"], p["before"])
        check(inputs.setdefault(kind, cohort) == cohort and
              all(xp.ev.number(p[k]) for k in ("tns", "wns", "growth")) and
              type(p["hold_loss"]) is bool, "unmatched estimates")
        ranking[a] = xp._rate(ctx, p, data)
        if rescue and a == "anchor" and ranking[a]["priority"] > 0 and not p["hold_loss"]:
            # A physically clean but vetoed starting point leaves the
            # original DRC outstanding. Prioritize retaining that repair.
            chosen, reason = a, "prefer_physical_recovery"
            break
    if "route" in inputs and "synth" in inputs:
        check(inputs["route"][0][1] in {inputs["synth"][0][1], q["original"]["applied"]}, "clock mismatch")
    if not chosen:
        feasible = [a for a, r in ranking.items() if r["priority"] > 0]
        if feasible:
            chosen = max(feasible, key=lambda a: ranking[a]["priority"])
            reason = "selected"
        elif rescue and "anchor" in ranking:
            p = asked["anchor"]
            # An existing transient CTS hold deficit may disappear in the
            # final physical design. Never waive a *final* hold violation.
            if (ranking["anchor"]["blocked"] == ["introduced_hold_risk"]
                    and p["before"]["hold_tns"] < 0 and p["tns"] > 0
                    and q["original"]["metrics"]["hold_tns"] == 0
                    and q["physical"]["metrics"]["hold_tns"] == 0):
                chosen, reason = "anchor", "test_transient_hold"
    if remaining() < 1:
        chosen, reason = None, "out_of_time"
    return xp.seal(dict(version=VERSION, mode=mode, seed=ctx["seed"], cutoff=cutoff, budget=budget,
              skipped=[a for a in actions if a not in asked], exclusions=veto, support=support,
              history=[x["proof"] for x in data], requested=list(asked), ranking=ranking,
              previews=[p["proof"] for p in asked.values()], preview_cpu=xp.ordered_sum(p["cost"] for p in asked.values()),
              preview_time=xp.ordered_sum(p["wall"] for p in asked.values()), remaining=remaining(), action=chosen, reason=reason))
