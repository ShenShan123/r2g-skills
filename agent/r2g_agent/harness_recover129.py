"""An opt-in diagnostic on an already exhausted whole-signoff retry chain."""
from math import ceil
from . import harness_stage83 as guard
from .rsi_evidence import check,number

HISTORY="a923747c2076144cd21d16ebdbef0e2694aa7fd384109ffff0eb3f519fc7b8c7"


def allowance(history):
    guard.audit.sealed(history)
    check(history["proof"]==HISTORY and history["all_costs_verified"]
          and history["authorizes_delivery"] is False and not history["original_outcomes_changed"],
          "not the locked diagnostic history")
    charged=[x["recovery"] for x in history["rows"] if x["recovery"]["status"]!="excluded_timeout"]
    check(len(charged)==5 and len(set(x["receipt"] for x in charged))==len(charged)
          and all(x["charge_verified"] and x["restored"] and number(x["wall_s"])
                  and 0<x["wall_s"]<=7200 and x["status"] in ("verified","failed") for x in charged),
          "unsettled support")
    return guard.seal(history=HISTORY,eligible=sum(x["status"]=="verified" for x in charged)>=4,
                      reserve_s=ceil(1.1*max(x["wall_s"] for x in charged)),deployed=False)


def eligible(b,plan):
    guard.audit.sealed(plan)
    guard.audit.sealed(b)
    check(plan["proof"]=="ddbf685735d46d1f7424638f6c3c91f08348ea3893fc9ca052886e360be83b81" and plan["history"]==HISTORY and plan["deployed"] is False and b["group"]=="base"
          and b["scope"]=="development120" and b["limit"]==7200
          and 0<b["end"]-b["begin"]<=7201,"different scope or time budget")
    if not plan["eligible"] or b["status"]!="failed" or b["end"]-b["begin"]+plan["reserve_s"]>7200:
        return False
    calls=b["calls"]
    if [c["stage"] for c in calls]!=["flow"]*2+["signoff"]*3:
        return False
    return ([guard.command(c) for c in calls]==["completed"]*2+["failed_aux"]*3
            and all([(x["name"],x["rc"]) for x in c["adopted"] if x["rc"]]==[("salt_mgls_async",6)]
                    for c in calls[2:])
            and b["mapped"]==b["scout"]["mapped"])

