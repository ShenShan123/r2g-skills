"""Admission of bounded experimental programs on a trusted control checkpoint.

This gate tests whether the ECO program can run. It makes no assertion
about layout quality. A worker result and an independent signoff are still
required to replace the retained result.
"""
from __future__ import annotations

from copy import deepcopy
from math import fsum

from . import (harness_forge as forge, harness_joint as joint, harness_physical as ph,
               harness_route31 as route, rsi_evidence as ev)

KIT="be0920ade029189d9b71bfaa700d50c82de1732d2b17fa52055f830a924b3564"


def verify(control,program,result,limit):
    compiled=forge.tcl(program).splitlines()
    ev.check(result["receipt"]==ev.digest({k:v for k,v in result.items() if k!="receipt"})
             and result["promotion_authorized"] is False and result["kit"]==KIT
             and result["binary"]==ph.TOOLS["binary"]==control["binding"]["binary"]
             and result["checkpoint"]==control["binding"]["checkpoint"]
             and result["program"]==ev.digest(program) and result["limit"]==limit
             and ev.HEX.fullmatch(result["stdout_sha256"])
             and ev.number(result["seconds"]) and ev.number(result["startup_s"])
             and 0<=result["startup_s"]<result["seconds"]
             and type(result["reached"]) is int and 0<=result["reached"]<=len(compiled)
             and result["last"]==(compiled[result["reached"]-1] if result["reached"] else None)
             and type(result["code"]) is int and result["status"] in ("complete","error","timeout")
             and result["completed"] is (result["status"]=="complete")
             and (not result["completed"] or
                  (result["code"]==0 and result["reached"]==len(compiled))),
             "wrong preflight script, trace, checkpoint or budget")
    return result["completed"]


def alternative(program,result):
    """One development-only reorder. Never change parameters or inject commands."""
    actions=deepcopy(forge.validate(program)["steps"][::3])
    if (result["status"] not in ("error","timeout") or actions[0][0]!="power"
            or result["last"]!=forge.ACTIONS["power"].format(actions[0][1])
            or not any(op[0]=="setup" for op in actions[1:])):
        return None
    return forge.build(actions[1:]+actions[:1])


def run(project,control,program,*,split,preflight,execute,budget,prior=(),retry=False,limit=240,probe_limit=5):
    """Purchase a checkpoint test before an expensive job, optionally a single reordered probe."""
    ev.check(type(retry) is bool and type(probe_limit) is int and 1<=probe_limit<=30
             and type(limit) is int and 1<=limit<=600 and ev.number(budget) and budget>=0,"bad guard budget")
    prior=tuple(prior)
    ev.check(all(row["seconds"]<=limit for row in prior),"ambiguous prior deadline")
    plan=joint.plan(project,control,split=split,limit=limit,prior=prior)
    kept=plan["incumbent"]
    op=deepcopy(forge.validate(program))
    seen={ev.digest(row["program"]) for row in prior}
    probes=[]
    events=[]
    stop="protected"
    while plan["eligible"]:
        if ev.digest(op) in seen:
            stop="duplicate"
            break
        left=budget-fsum(x["seconds"] for x in probes)
        if left<limit+probe_limit:
            stop="budget"
            break
        seen.add(ev.digest(op))
        receipt=deepcopy(preflight(deepcopy(op),probe_limit))
        success=verify(control,op,receipt,probe_limit)
        probes.append(receipt)
        if not success:
            stop=receipt["status"]
            changed=alternative(op,receipt) if retry and len(probes)==1 else None
            if changed is None:
                break
            op=changed
            continue
        if left-receipt["seconds"]<limit:
            stop="budget"
            break
        job=dict(action="guarded_"+ev.digest(op)[:20],program=op,support="verified_execution")
        row,event=route._buy(project,control,kept,job,execute,limit,{x["id"] for x in prior})
        events.append(event)
        if event["gain"]:
            kept=dict(id=row["id"],metrics=row["metrics"],receipt=row["receipt"],score=event["comparison"]["score"])
        stop=event["reason"]
        break
    probe_s=fsum(x["seconds"] for x in probes)
    eda_s=fsum(x["seconds"] for x in events)
    return dict(case=project["case"],probes=probes,events=events,stop=stop,
                selected=kept["receipt"],previous=plan["incumbent"]["receipt"],score=kept["score"],
                gain=round(kept["score"]-plan["incumbent"]["score"],6),closed=ev.closed(kept["metrics"]),
                probe_s=probe_s,eda_s=eda_s,total_s=probe_s+eda_s,overrun=max(0.,probe_s+eda_s-budget),
                promotion_authorized=False)
