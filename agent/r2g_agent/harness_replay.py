"""Development-only replay. A dispatcher can see only a signed prefix.

Actions keep their observed order, parent, and cost. A separate measurement
arm is never an option. Budgets are serial seconds after baseline signoff.
"""
from __future__ import annotations

from copy import deepcopy
import math
from .harness_dispatch import Dispatch, Request
from .rsi_evidence import check, closed, grade, number


def ceiling(m):
    return (.45 if m["drc_violations"] else 0.) + (.55 if m["setup_tns"] < 0 else 0.)


def retain(base, winner, obs):
    if obs["passed"] and obs["valid"]:
        score = grade(base["metrics"], obs["metrics"])
        check(number(score) and score == obs["score"], "unverified score")
        if score > winner["score"]:
            return obs
    return winner


def replay(projects, mode, budget=None, *, advisor=None):
    """advisor(project prefix) may defer a second slot, never cancel it.

    The executor alone opens a slot. An empty menu is learned on dispatch,
    not through a look ahead into the number of attempted branches.
    """
    check(budget is None or (number(budget) and budget >= 0), "invalid budget")
    catalog = {p["case"]: p for p in projects}
    check(len(catalog) == len(projects) and catalog, "empty or duplicate projects")
    policy = Dispatch(mode)
    ready, later, log, paid = [], [], [], []
    winners = {k: p["baseline"] for k, p in catalog.items()}
    for k, p in catalog.items():
        b = winners[k]
        check(b["passed"] and b["valid"] and b["score"] == 0, "bad baseline")
        if not closed(b["metrics"]):
            ready.append(Request(k, p["tag"], p["cells"], 0, ceiling(b["metrics"])))
    while ready or later:
        if budget is not None and math.fsum(paid) >= budget:
            break
        queue = ready or later
        req = policy.select(queue)
        idx = queue.index(req)
        queue.pop(idx)
        k = req.case
        p = catalog[k]
        if req.step >= len(p["slots"]):
            log.append(dict(case=k, slot=req.step+1, status="unavailable", charged=0))
            continue
        obs = p["slots"][req.step]
        dt = obs["seconds"]
        check(number(dt) and dt > 0 and not obs["control"], "invalid slot")
        if budget is not None and math.fsum([*paid, dt]) > budget:
            left = budget - math.fsum(paid)
            paid.append(left)
            log.append(dict(case=k, slot=req.step+1, status="truncated", charged=left))
            break
        paid.append(dt)
        winners[k] = best = retain(p["baseline"], winners[k], obs)
        log.append(dict(case=k, slot=req.step+1, status="executed", charged=dt,
                        delivered=best["run"], score=best["score"]))
        policy.observe(req, best["score"], dt)
        if req.step == 0 and not closed(best["metrics"]):
            nxt = Request(k, req.context, req.cells, 1, req.ceiling, best["score"], dt)
            defer = False
            if advisor and best is obs:
                prefix = {key: p[key] for key in ("case", "scope", "family_hash", "origin")}
                def project_arm(arm):
                    fields = ("lvs","drc_violations","drc_rules","setup_tns","hold_tns","setup_wns",
                              "hold_wns","setup_violating_endpoints","hold_violating_endpoints","time_unit")
                    metrics = {k:arm["metrics"][k] for k in fields if k in arm["metrics"]}
                    keys = ("run","parent","recipes","passed","valid","control","score","seconds")
                    return dict(metrics=metrics, **{k:arm[k] for k in keys if k in arm})
                prefix.update(baseline=project_arm(p["baseline"]), first=project_arm(obs),
                              intent=p.get("intent"))
                # No final receipt, sibling metadata, or delivered result is visible.
                advice = advisor(deepcopy(prefix))
                if isinstance(advice, dict):
                    ev_order = advice["order"]
                    # A shadow/trial response may be recorded but never acted on.
                    if advice.get("status") != "active":
                        ev_order = None
                else:
                    ev_order = advice
                check(ev_order in (None, "normal", "defer"), "unsafe queue action")
                defer = ev_order == "defer"
            if defer:
                later.append(nxt)
                log[-1]["defer"] = True
            else:
                ready.insert(idx, nxt)
    values = {k: dict(run=v["run"], score=v["score"], **{f:v["metrics"][f] for f in
              ("drc_violations", "hold_tns", "setup_tns")}) for k,v in winners.items()}
    return dict(summary=dict(
        projects=len(projects), covered=len({r["case"] for r in log if r["status"] == "executed"}),
        slots=sum(r["status"] == "executed" for r in log),
        seconds=round(math.fsum(paid), 6),
        score=round(math.fsum(v["score"] for v in winners.values()), 6),
        improved=sum(v["score"] > 0 for v in winners.values()),
        drc_clean=sum(v["metrics"]["drc_violations"] == 0 for v in winners.values()),
        drc_fixed=sum(p["baseline"]["metrics"]["drc_violations"] > 0 and
                      not winners[k]["metrics"]["drc_violations"] for k,p in catalog.items()),
        setup_clean=sum(v["metrics"]["setup_tns"] == 0 for v in winners.values()),
        hold_clean=sum(v["metrics"]["hold_tns"] == 0 for v in winners.values()),
        closed=sum(closed(v["metrics"]) for v in winners.values())),
        results=values, purchases=log)


def differences(out, reference):
    """Compare on the identical enrolled designs, including those not served."""
    a, b = out["results"], reference["results"]
    check(a.keys() == b.keys(), "mismatched cohort")
    return dict(gain=round(out["summary"]["score"] - reference["summary"]["score"], 6),
                ahead=[k for k in b if a[k]["score"] > b[k]["score"]],
                behind=[k for k in b if a[k]["score"] < b[k]["score"]],
                lost=[k for k in b if b[k]["score"] > 0 == a[k]["score"]],
                lost_drc=[k for k in b if b[k]["drc_violations"] == 0 < a[k]["drc_violations"]],
                lost_setup=[k for k in b if b[k]["setup_tns"] == 0 > a[k]["setup_tns"]],
                lost_hold=[k for k in b if b[k]["hold_tns"] == 0 > a[k]["hold_tns"]])
