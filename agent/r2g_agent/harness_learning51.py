"""Bounded, cross-family setup repair for the isolated R51 Harness.

The cold and update policies share the same estimator and limits. Only paid
prior ON outcomes may change an action. A probe is never a positive label.
"""
from __future__ import annotations

from math import ceil, log2
from . import (harness_forge as forge, harness_release50 as release,
               harness_pipeline33 as native, harness_timing36 as timing,
               rsi_evidence as ev)
from .rsi_evidence import check

VERSION = "asap7-rvt-ff-125ps-setup-51.5"
ANCHORS = ((1, 1), (1, 50))
KEYS = ("setup_tns", "setup_wns", "hold_tns", "hold_wns")


def shape(parent):
    m = parent["metrics"]
    check(release._in_scope(m), "requires signed ASAP7, no macros, only setup debt")
    n = m["setup_violating_endpoints"]
    severity = -m["setup_wns"]
    return dict(endpoints=n, severity=severity, hold=m["hold_wns"],
                concentration=min(1., -m["setup_tns"] / (n * severity)),
                mechanism=parent["diagnosis"]["mechanism"])


def distance(x, y):
    # Cap the leverage of design size. Timing shape and path cause also matter.
    return (min(2., abs(log2(x["endpoints"]/y["endpoints"]))/2)
            + min(2., abs(log2(x["severity"]/y["severity"]))/2)
            + 2*abs(x["concentration"]-y["concentration"])
            + .75*(x["mechanism"] != y["mechanism"])
            + .5*((x["hold"] < 2) != (y["hold"] < 2)))


def _id(margin, pct):
    return f"m{margin}_p{pct}"


def _signed(data):
    return dict(data, proof=ev.digest(data))


def context(family, wave, parent, history):
    """One vote per family. Rank using only pre-route quantities."""
    check(type(family) is str and family.strip() and type(wave) is int and wave >= 0,
          "invalid family or wave")
    shape_now = shape(parent)
    votes, seen, parents = [], {family}, {parent["metrics"]["gds"]}
    for row in history:
        check(row["proof"] == ev.digest({k:v for k,v in row.items() if k!="proof"})
              and row["version"] == VERSION and row["arm"] == "ON"
              and 0 <= row["wave"] < wave and row["family"] not in seen
              and row["layout"] not in parents, "wrong version, duplicate or leaked example")
        seen.add(row["family"])
        parents.add(row["layout"])
        votes.append(dict(row, distance=distance(shape_now,row["shape"])))
    near = sorted(votes, key=lambda r:(r["distance"],r["proof"]))[:5]
    return dict(shape=shape_now, history=ev.digest(history), count=len(history),
                neighbors=[r for r in near if r["distance"] <= 3.])


def propose(ctx):
    """Keep two stable anchors. Synthesize *one* new bounded counterproposal."""
    x = ctx["shape"]
    # Approximate the share of endpoints with meaningful timing debt. Avoid
    # interpreting hundreds of tiny endpoint violations as hundreds of WNSes.
    pct = max(3, min(95, ceil(100*x["concentration"])))
    margin = min(8, max(1, ceil(x["severity"]*.04)))
    why, ref = "debt_shape", None
    if ctx["neighbors"]:
        prior = ctx["neighbors"][0]
        ref = prior["proof"]
        m, p = prior["knobs"]
        risks = prior["risks"]
        if prior["won"]:
            why = "transfer_verified"
            margin, pct = m, p
            if (m,p) in ANCHORS:
                # Keep the winning probe and test a local change in its reach.
                pct = max(2, min(100, ceil((p+pct)/2)))
        elif any(k.startswith(("hold_", "drc")) or k in ("power","area","leakage") for k in risks):
            if p<=3:
                # The 1% anchor already tests the smallest legal coverage.
                # No invented "reduction" that actually increases it.
                why, margin, pct = "minimum_coverage_anchor", 1, 1
            else:
                why, margin, pct = "reduce_footprint", 1, min(p-1,max(2, min(pct,p)//2))
        elif "setup_wns" in risks or "setup_violating_endpoints" in risks:
            why, margin, pct = "protect_worst", min(8, max(2,m+1)), max(2, min(p,pct)//2)
        else:
            why, margin, pct = "expand_coverage", m, min(100, max(pct,2*p))
    if (margin,pct) in ANCHORS and why!="minimum_coverage_anchor":
        pct += 1
    programs = {_id(m,p):forge.build([["setup",m,p]]) for m,p in (*ANCHORS,(margin,pct))}
    return dict(programs=programs,reason=why,reference=ref,proposal_key=_id(margin,pct))


def choose(ctx, proposal, probes):
    """Prefer an observed safe improvement. Route a weak lead only if affordable.

    Failed near hits penalize the *specific* knob pair. A stop needs repeated
    independent, expensive misses and a weak estimate in the same region.
    """
    check(proposal == propose(ctx) and set(probes) <= set(proposal["programs"]), "wrong bank")
    scores, rejected = {}, {}
    baseline = None
    for key,row in probes.items():
        prog = proposal["programs"][key]
        check(row["program"] == timing.digest(forge.tcl(prog)), "wrong probe program")
        if row["rc"] != 0:
            rejected[key] = "probe_failed"
            continue
        b,a = row["before"],row["after"]
        check(all(ev.number(y[k]) for y in (b,a) for k in KEYS)
              and max(y[k] for y in (b,a) for k in ("setup_tns","hold_tns"))<=0,
              "invalid estimate")
        if baseline is None:
            baseline = [b,row["source"]]
        check(baseline == [b,row["source"]], "mixed checkpoints")
        if a["hold_tns"] < b["hold_tns"] or a["hold_wns"] < min(0.,b["hold_wns"]):
            rejected[key] = "hold"
            continue
        if a["setup_wns"] < min(0.,b["setup_wns"]) or a["setup_tns"] < b["setup_tns"]:
            rejected[key] = "setup"
            continue
        if b["setup_tns"] >= 0 or b["setup_wns"] >= 0:
            rejected[key] = "no_estimated_debt"
            continue
        gain = 1-a["setup_tns"]/b["setup_tns"]
        worst = 1-min(0.,a["setup_wns"])/b["setup_wns"]
        _,m,p = prog["steps"][0]
        same = [r for r in ctx["neighbors"] if r["knobs"]==[m,p]]
        weights = [1/(1+r["distance"]) for r in same]
        # Shrink outcomes towards a neutral prior. The cost correction is
        # relative to ordinary CPU on the same historical design.
        reliability = sum(w*(1 if r["won"] else -1)*min(2.,max(.5,
                       1/r["cost"] if r["won"] else r["cost"]))
                       for w,r in zip(weights,same))/(2+sum(weights))
        # A single success or failure may suggest a new action, but it cannot
        # reprice an observed alternative. Families are unique in context().
        if len(same)<2:
            reliability=0.
        value = (.8*gain+.2*worst+.002)*max(.2,1+reliability)
        scores[key] = dict(value=value, gain=gain, worst=worst, correction=reliability,
                           evidence=len(same))
    # Only compare historical efficiency along the local Pareto frontier.
    # Keep ties and real TNS/WNS tradeoffs. The screen already excluded
    # newly broken hold paths. No CTS estimate can authorize delivery.
    def dominates(x,y):
        return (x["gain"]>=y["gain"] and x["worst"]>=y["worst"]
                and (x["gain"]>y["gain"] or x["worst"]>y["worst"]))
    dominated={k:sorted(j for j,x in scores.items() if dominates(x,y))
               for k,y in scores.items()}
    frontier=[k for k in scores if not dominated[k]]
    selected = max(frontier, key=lambda k:(scores[k]["value"],k=="m1_p50",k=="m1_p1",k),
                   default=None)
    reason = "best_estimate" if selected else "no_safe_probe"
    if selected:
        best = scores[selected]
        knobs = proposal["programs"][selected]["steps"][0][1:]
        analog = [r for r in ctx["neighbors"] if r["distance"]<=2.5
                  and r["knobs"]==knobs and max(r["estimate"],r["worst_estimate"])<.02]
        if (max(best["gain"],best["worst"])<.02 and sum(r["cost"]>=.1 for r in analog)>=2
                and not any(r["won"] for r in analog)):
            selected,reason = None,"repeated_weak_misses"
    return dict(selected=selected, scores=scores, rejected=rejected, reason=reason,
                dominated_by=dominated)


def feedback(family, wave, parent, ordinary_cpu, arm):
    """Admit a signed result or a definitive post-route loss. Never train on
    missing signoff, timeout, stale layout or an infrastructure failure."""
    check(arm["name"]=="ON", "control feedback prohibited")
    r = arm["result"]
    if not r or r["error"] or r["superseded"] or arm.get("error"):
        return None
    check(r["proof"]==ev.digest({k:v for k,v in r.items() if k!="proof"})
          and r["parent"]==ev.digest(parent) and not r["kept"], "unbound result")
    plan = arm["plan"]
    key = plan["selected"]
    check(key and r["hook"]==timing.digest(forge.tcl(arm["program"]))
          and arm["program"]==arm["proposal"]["programs"][key], "wrong executed proposal")
    if r["verified"]:
        decision = native.decide(parent,parent,r["candidate"])
        check(all(r[k]==decision[k] for k in decision), "inconsistent decision")
    elif r.get("screened"):
        from .harness_joint import timing_risks
        screen = r["timing_screen"]
        m, obs = parent["metrics"], screen["observed"]
        reasons = sorted(set(timing_risks(m,obs))) or timing.routed_risks(m,m,obs,min_gain=0.)
        check(reasons and screen["skipped_signoff"] and r["risks"]==screen["risks"]==reasons
              and not r["accepted"] and r["gain"]==0, "unjustified stop")
    else:
        return None
    check(ev.number(ordinary_cpu) and ordinary_cpu>0 and ev.number(arm["cpu"]) and arm["cpu"]>0,
          "missing charge")
    return _signed(dict(version=VERSION, arm="ON", family=family, wave=wave, shape=shape(parent),
            layout=parent["metrics"]["gds"], evidence=r["proof"], knobs=arm["program"]["steps"][0][1:],
            won=r["accepted"], gain=r["gain"], risks=r["risks"], cost=arm["cpu"]/ordinary_cpu,
            estimate=plan["scores"][key]["gain"],worst_estimate=plan["scores"][key]["worst"]))
