"""Offer one physical alternative after verified early expansion in a shadow job."""
from math import fsum
import re
from . import (harness_area86 as area, harness_audit52 as audit,
               harness_control70 as control, harness_portfolio52 as route,
               harness_stage83 as guards, rsi_evidence as ev)
from .rsi_evidence import check


def fallback(metrics):
    """Preserve the incumbent synthesis method. No timing or gap hook."""
    plan=route.targets(metrics)
    names={k for k,v in metrics["drc_rules"].items() if v}
    if (not names or plan["uncovered"] or
        not all(re.fullmatch(r"(M[567]|V1)\.S\.[0-9]+|M1\.S\.2",name) for name in names)
        or not plan["edits"] or set(plan["edits"])-{"TECH_LEF","SC_LEF"}):
        return None
    return plan


def propose(parent, worker, outer, history, *, expected, now):
    """The comparator is deliberately not an argument. A prediction never earns a vote."""
    for value in (parent,worker,outer,history):
        audit.sealed(value)
    check(history["proof"]==expected and history["enabled"] is True and
          history["rule"]==ev.digest(area.RULE) and history["allow_delivery"] is False,
          "inactive forecast")
    tag=parent["tag"]
    check(parent["status"]=="verified" and parent["limit"]==outer["limit"]==worker["limit"]==7200
          and parent["scope"]==worker["scope"]=="development83"
          and tag==outer["tag"]==worker["tag"] and worker["enrollment"]==parent["enrollment"]
          and outer["worker"]==worker["proof"] and outer["parent"]==parent["proof"]==worker["reference"]
          and outer["policy"]==expected and outer["side"]=="H" and outer["previous"] is None
          and outer["group"]==worker["group"]=="area86H" and outer["late"] is False
          and outer["restored"] is worker["restored"] is True
          and parent["end"]<=outer["begin"]<=worker["begin"]<worker["end"]<=outer["end"]<=now
          and 0<worker["cpu"]<=outer["cpu"]+.001 and worker["status"]==outer["status"]=="forecast_stop",
          "unverified stopped attempt")
    snap=parent["parent"]
    audit.signed(snap,parent["signed"],parent["audit"],period_ps=parent["clock"])
    r=worker["structural"]
    paid=r["control70"]
    control._price(paid["cpu_s"],worker["calls"])
    check(control.outcome(snap,parent["clock"],area.RULE["key"],r,worker["calls"],
          restored=True,apply=False)==("forecast_stop",None,None) and
          paid["status"]=="forecast_stop" and paid["usable"] is False and paid["on_time"] is True
          and paid["receipt"]==ev.digest({k:v for k,v in r.items() if k!="control70"})
          and r["split86"]==expected and r["before"]==parent["signed"]
          and r["area86"]["parent_log"]==parent["calls"][1]["sha256"]
          and paid["cpu_s"]<=worker["cpu"]+.001, "failed shadow settlement")
    plan=fallback(snap["metrics"])
    calls=parent["calls"]
    check([c["stage"] for c in calls[:2]]==["flow","flow"] and calls[-1]["stage"]=="recheck52"
          and [c["stage"] for c in calls[2:-1]]==["signoff"]*(len(calls)-3) and len(calls)>=4
          and all(c["complete"] is True and not c["issues"] and ev.number(c["seconds"])
                  and c["seconds"]>0 for c in calls),"unpriced prior flow")
    # Budget estimate only. The deadline is binding even on a bad estimate.
    quote=fsum(c["seconds"] for c in calls[1:])+180
    available=outer["begin"]+outer["limit"]-now
    reason=("no_compatible_action" if not plan else "insufficient_headroom" if available<quote
            else "trial")
    return guards.seal(schema="reroute-91",history=expected,base=parent["proof"],
                       shadow=outer["proof"],action=plan,method="original_mapping",
                       reason=reason,reserve=quote,available=available,issued=now,
                       allow_delivery=False,shadow_cpu_s=outer["cpu"])

