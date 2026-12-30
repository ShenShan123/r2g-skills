"""Budgeted, one-action scheduling for isolated ASAP7 development panels.

A preview authorizes *spending*, never a repair. An independent final check
must still protect both accepted checkpoints. Histories are sourced from a
trusted read-only receipt store. Hashes detect mixups, not malicious writers.
No implicit read of an experiment tree, live data, or next-family labels.
"""
from __future__ import annotations

import re
from statistics import median

from r2g_agent import (harness_audit52 as audit, harness_joint as joint,
                       harness_portfolio52 as port, harness_timing36 as timing,
                       rsi_evidence as ev)
from r2g_agent.rsi_evidence import check

VERSION = "53.3"
ROUTE = ("anchor", "global")
MAPPING = ("speed", "flatadd", "flatfast")
MENU = ROUTE + MAPPING
SIDES = ("reference", "local", "experience")
PPA = {"power", "leakage", "area"}


def ordered_sum(items):
    """Reproduce the metering order on workers and controllers (Python 3.10–3.13)."""
    total = 0
    for item in items:
        total += item
    return total


def seal(row):
    check("proof" not in row, "already sealed")
    return dict(row, proof=ev.digest(row))


def identity(q):
    original = q["original"]
    # Do not count a renamed checkout or the same IP under a different top.
    text = lambda s: re.sub(r"[^a-z0-9]+", "", s.casefold())
    keys = {"family/" + text(q["family"]), "repo/" + q["url"].casefold().removesuffix(".git").rstrip("/")}
    keys.update("rtl/" + h for h in original["rtl"].values())
    check(all(k.split("/", 1)[1] for k in keys) and original["rtl"], "empty identity")
    return sorted(keys)


def incumbent(q):
    return q["physical"] if q["kept"] else q["original"]


def context(q):
    a, b = q["original"], q["physical"]
    ev.metrics(a["metrics"])
    ev.metrics(b["metrics"])
    m = b["metrics"]
    check(q["kept"] is port.compare(a, a, b)["accepted"] and m["drc_violations"] == 0
          and m["setup_tns"] < 0 and q["signed"]["rules"] == 334
          and q["signed"]["lvs"] == "CORRECT" and q["signed"]["gds"] == m["gds"]
          and q["before"]["edges_ps"] == q["signed"]["edges_ps"]
          and q["ps"] in q["signed"]["edges_ps"], "invalid starting point")
    check(type(q["cells"]) is int and q["cells"] > 0 and ev.number(q["flow_cost"])
          and q["flow_cost"] > 0, "missing size or historical CPU")
    return dict(seed=ev.digest(q), tag=q["tag"], identity=identity(q), rescue=not q["kept"],
                broad=m["setup_violating_endpoints"] >= .05*q["cells"],
                hold=m["hold_tns"] < 0, physical_cpu=q["flow_cost"])


def settled(q, row, cutoff):
    audit.sealed(row)
    check(row["tag"] == q["tag"] and row["seed"] == ev.digest(q) and row["settled"] is True
          and all(ev.number(v) for v in (cutoff, row["begin"], row["end"], row["limit"], row["wall"], row["cpu"]))
          and row["begin"] < row["end"] <= cutoff and 0 < row["wall"] <= row["limit"]
          and row["cpu"] > 0 and row["calls"] and not row.get("error"), "incomplete or future evidence")
    check(len(set(x["command_id"] for x in row["calls"])) == len(row["calls"]) and
          all(x["complete"] is True and x["rc"] == x["root_rc"] == 0 and x["reason"] == "exit"
              and not x["issues"] and not x["orphan_failures"] and ev.number(x["cpu"]) and x["cpu"]>=0
              and row["begin"] <= x["begin"] <= x["end"] <= row["end"] for x in row["calls"])
          and ordered_sum(x["cpu"] for x in row["calls"]) <= row["cpu"] + .05, "unsettled cost")
    return [x["stage"] for x in row["calls"]]


def learn(q, row, cutoff, *, prior=None):
    """Exactly one paid outcome for a family-action. No votes for infrastructure errors."""
    calls = settled(q, row, cutoff)
    state = row["status"]
    check(state in ("accepted", "rejected", "screened"), "unverifiable label")
    parent = q["original"]
    best = incumbent(q)
    references = [row["proof"]]
    cost = row["cpu"]
    if prior is not None:
        audit.sealed(prior)
        c = prior["calls"][-1]
        bad = [(p["name"],p["rc"]) for p in c["adopted"] if p["rc"]]
        check(row["action"] == "recheck" and row["replaces"] == prior["proof"]
              and prior["status"] == "failed" and prior["settled"] is True and prior["end"] <= row["begin"]
              and prior["seed"] == row["seed"] and prior["tag"] == q["tag"]
              and row["end"] <= prior["begin"] + prior["limit"] and prior["screen"] == row["screen"]
              and row["binding"] == prior["binding"] and row["original_action"] == prior["action"]
              and [v["stage"] for v in prior["calls"]] == ["flow","signoff"]
              and prior["calls"][0]["rc"] == 0 and c["complete"] and not c["issues"]
              and c["reason"]=="orphan_exit" and c["rc"]==125 and c["root_rc"]==0 and
              len(bad)==c["orphan_failures"]>0 and set(bad)=={("salt_mgls_async",6)}
              and ev.number(prior["cpu"]) and prior["cpu"]>=ordered_sum(x["cpu"] for x in prior["calls"])-.05
              and state != "screened" and calls == ["signoff","recheck52"], "wrong replacement")
        cost += prior["cpu"]
        references.insert(0, prior["proof"])
        action = prior["action"]
    else:
        action = row["action"]
        check(calls == (["flow"] if state=="screened" else ["flow","signoff","recheck52"]), "partial trial")
    check(action in MENU and row["initial"]==ev.digest(parent) and row["incumbent"]==ev.digest(best)
          and row["binding"]["sdc"]==parent["applied"], "not the protected branch")
    screen = row["screen"]
    observed = screen["observed"]
    risks = sorted({r for ref in (parent,best) for r in joint.timing_risks(ref["metrics"], observed)})
    check(screen["risks"] == risks and all(ev.number(v) for v in observed.values()), "wrong veto")
    delta = 0.
    if state=="screened":
        check(risks and row["risks"] == risks and not row["force_signoff"]
              and not set(row).intersection(("candidate","decision","audit","signed")), "not a hard veto")
    else:
        snap = row["candidate"]
        audit.signed(snap, row["signed"], row["audit"], period_ps=q["ps"])
        d = port.compare(parent, best, snap)
        check(row["signed"]["edges_ps"] == q["before"]["edges_ps"] and
              screen["sta"] == snap["sta"] and screen["run"] == snap["run"] and
              row["binding"]["gds"] == snap["metrics"]["gds"] and
              all(snap["metrics"][k] == v for k,v in observed.items()) and
              d == row["decision"] and d["risks"] == row["risks"] and
              d["accepted"] is (state=="accepted"), "stale policy label")
        delta = d["gain"]
    m = best["metrics"]
    relief = (observed["setup_tns"]-m["setup_tns"])/max(1.,-m["setup_tns"]) if state=="accepted" else 0.
    return seal(dict(version=VERSION, context=context(q), action=action, state=state, outcome=delta,
                     relief=relief, risks=row["risks"], cpu=cost, end=row["end"], refs=references))


def preview(q, row, cutoff):
    # A deadline is expenditure with an unknown outcome. Preserve it on both
    # arms but do not manufacture timing estimates or a negative label.
    if row["status"]=="failed":
        audit.sealed(row)
        call,=row["calls"]
        name=row["action"].removeprefix("probe")
        check(name in ROUTE and row["action"]=="probe"+name and
              row["tag"]==q["tag"] and row["seed"]==ev.digest(q) and
              row["begin"]<row["end"]<=cutoff and row["settled"] is True
              and call["stage"]=="probe" and call["complete"] is True and
              call["reason"]=="timeout" and call["rc"]==124 and
              call["cpu"]>0 and row["cpu"]+.05>=call["cpu"] and
              0<row["limit"]<=row["wall"] and "after" not in row, "unverified timeout")
        return seal(dict(seed=ev.digest(q),action=name,cost=row["cpu"],wall=row["wall"],
                         end=row["end"],ref=row["proof"],unavailable="timeout"))
    calls = settled(q, row, cutoff)
    if row["status"]=="probed":
        action = row["probe_action"]
        check(calls==["probe"] and action in ROUTE and row["action"]=="probe"+action
              and row["source"]=="4_cts" and timing.measure(row["raw"])==
              {"before":row["before"],"after":row["after"]}, "wrong CTS estimate")
        a,b = row["before"],row["after"]
        inputs = [row["verified_parent"][k] for k in ("4_cts.odb","4_cts.sdc")]
        growth = 0.
    else:
        action = row["action"].removeprefix("map")
        check(row["status"]=="mapped" and action in MAPPING and row["action"]=="map"+action
              and calls==["flow","parent","trial"], "wrong netlist estimate")
        src,trial = row["maps"]["parent"],row["maps"]["trial"]
        check(src["inputs"]["1_2_yosys.v"] == row["verified_parent"]["1_2_yosys.v"]
              and src["inputs"]["1_synth.sdc"] == trial["inputs"]["1_synth.sdc"]
              and trial["inputs"]["1_2_yosys.v"] == row["mapped"]
              and src["clock"] == trial["clock"] and abs(src["clock"]-q["ps"])<.005, "wrong estimate inputs")
        a,b = src["metrics"],trial["metrics"]
        check(all(ev.number(x["area"]) and x["area"]>0 for x in (a,b)), "unknown netlist area")
        growth = b["area"]/a["area"] - 1
        inputs = [src["inputs"]["1_synth.odb"],src["inputs"]["1_synth.sdc"]]
    check(all(ev.number(z) for x in (a,b) for z in x.values()) and
          all(x["setup_tns"]<=0 and x["hold_tns"]<=0 for x in (a,b)), "invalid estimate")
    def fraction(key):
        return (min(0,b[key])-min(0,a[key]))/max(1., -a[key])
    return seal(dict(seed=ev.digest(q), action=action, cost=row["cpu"], wall=row["wall"], end=row["end"],
                     ref=row["proof"], inputs=inputs, before=a, after=b, growth=growth,
                     tns=fraction("setup_tns"), wns=fraction("setup_wns"),
                     hold_loss=b["hold_tns"] < a["hold_tns"] or b["hold_wns"]<min(0,a["hold_wns"])))


def eligible_history(ctx, history, cutoff):
    seen, used, tags = {}, set(), {}
    for item in history:
        audit.sealed(item)
        c = item["context"]
        k = (c["tag"], item["action"])
        check(item["version"] == VERSION and ev.number(item["end"]) and item["end"] <= cutoff
              and k not in used and item["action"] in MENU and c["tag"] != ctx["tag"]
              and c["seed"]!=ctx["seed"] and not set(c["identity"]).intersection(ctx["identity"])
              and item["state"] in ("accepted","screened","rejected")
              and ev.number(item["cpu"]) and item["cpu"]>0 and ev.number(item["relief"])
              and 0<=item["relief"]<=1 and ev.number(item["outcome"]) and
              (item["outcome"]>0)==(item["state"]=="accepted") and
              tags.setdefault(c["tag"], c)==c, "invalid or overlapping donor")
        used.add(k)
        for key in c["identity"]:
            check(seen.setdefault(key,c["tag"])==c["tag"], "duplicate family")
    return history


def _rate(ctx, p, history):
    """Shrink toward the local estimate; adapt only with independent families."""
    action = p["action"]
    mapping = action in MAPPING
    # Ideal wires overstate transfer. For a WNS-led remap allow a small
    # ideal-wire TNS loss. The final stage never accepts such a loss.
    blocked = []
    if p["growth"]>.05:
        blocked.append("synth_area")
    if p["tns"]<=0 and not (mapping and p["tns"]>=-.05 and p["wns"]>.1):
        blocked.append("weak_tns")
    if p["wns"]<-.01:
        blocked.append("weak_wns")
    if p["hold_loss"] and not ctx["hold"]:
        blocked.append("introduced_hold_risk")
    local = (.7*max(p["tns"],0) + .3*max(p["wns"],0)) * (.5 if mapping else 1.)
    if p["hold_loss"]:
        local *= .5
    data = [x for x in history if x["action"]==action]
    # Keep a small prior region. Very different timing failures do not share
    # a futility veto. Two independent, repeated PPA misses are treated as a
    # warning across regimes when a mapping changes the cell population.
    peers = [x for x in data if x["context"]["broad"]==ctx["broad"]
             and x["context"]["hold"]==ctx["hold"] and x["context"]["rescue"]==ctx["rescue"]]
    if len(peers)>=2 and all(x["state"]=="screened" for x in peers):
        blocked.append("repeated_veto")
    if mapping and len(data)>=2 and all(PPA.intersection(x["risks"]) for x in data):
        blocked.append("repeated_ppa")
    weight = 2.
    benefit = weight*local
    scale = 1. if mapping else .7
    for x in data:
        w = 1. if x in peers else .25
        weight += w
        benefit += w*(x["relief"] + (.1 if ctx["rescue"] and x["context"]["rescue"]
                                      and x["state"]=="accepted" else 0.))
    if len(data)>=2:
        # Measured cost in units of that donor's physical repair. Bound the
        # influence of early exits and unusually expensive DRC.
        scale = .5*(scale+min(1.5,max(.35,median(x["cpu"]/x["context"]["physical_cpu"] for x in data))))
    return dict(action=action, local=local, blocked=blocked, families=len(data), peers=len(peers),
                expected=benefit/weight, cost_scale=scale, priority=0. if blocked else benefit/weight/scale)


def decide(q, previews, history, *, side, budget, cutoff):
    ctx=context(q)
    check(side in SIDES and type(budget) is int and 0<budget<=10800 and ev.number(cutoff), "invalid resources")
    check(not history or side=="experience", "history visible to control")
    data=eligible_history(ctx,history,cutoff)
    rows, source = {}, {}
    for p in previews:
        audit.sealed(p)
        a=p["action"]
        k="route" if a in ROUTE else "synth"
        if p.get("unavailable")=="timeout":
            check(a in ROUTE and p["seed"]==ctx["seed"] and a not in rows and p["end"]<=cutoff
                  and p["wall"]>0 and p["cost"]>0 and "after" not in p, "unbound timeout")
            rows[a]=p
            continue
        pair=(p["inputs"],p["before"])
        check(p["seed"]==ctx["seed"] and a in MENU and a not in rows and p["end"]<=cutoff
              and p["wall"]>0 and p["cost"]>0 and source.setdefault(k,pair)==pair,
              "stale, inconsistent or duplicate preview")
        rows[a]=p
    check((not rows if side=="reference" else set(ROUTE)<=rows.keys()), "missing fixed comparison")
    ranks=[(_rate(ctx,rows[a],data) if "unavailable" not in rows[a] else
            dict(action=a,blocked=["preview_timeout"],priority=0.)) for a in MENU if a in rows]
    feasible=[r for r in ranks if r["priority"]>0]
    action=("anchor" if side=="reference" else max(feasible,key=lambda r:r["priority"])["action"]
            if feasible else None)
    available=int(budget-ordered_sum(p["wall"] for p in rows.values()))
    reason="selected" if action else "no_supported_action"
    if available<1:
        action, reason=None, "out_of_time"
    return seal(dict(version=VERSION,side=side,context=ctx,history=[x["proof"] for x in data],
                     previews=[p["proof"] for p in previews],cutoff=cutoff,ranking=ranks,
                     action=action,reason=reason,budget=budget,remaining=max(0,available),
                     preview_cpu=ordered_sum(p["cost"] for p in rows.values())))
