"""Development timing escalation from paid stage metrics only.

The floorplan test decides whether to *try* implementation. Only full
implementation and matched signoff can replace a result. Hosts enforce limits.
"""
from __future__ import annotations

from copy import deepcopy
from math import fsum

from . import harness_joint as joint, rsi_evidence as ev

RECIPES={
    "light":dict(stage="route",restart="4_cts",steps=[["setup",1,50]]),
    "speed":dict(stage="synthesis",restart="rtl",flags=["ABC_AREA=0"]),
    "place":dict(stage="placement",restart="2_floorplan",flags=["ENABLE_PLACE_REPAIR_TIMING=1"]),
    "cts":dict(stage="cts",restart="3_place",flags=["SETUP_SLACK_MARGIN=1","TNS_END_PERCENT=50"]),
}
LIMIT=240
EARLY=90
UM={"M5.S.4","M5.S.5","M6.S.4","M6.S.5","M7.S.4","M7.S.5"}


def context(row):
    """Return only pre-intervention values, in ps. Never read repair outcomes."""
    x=row["item"]
    m=x["baseline_metrics"]
    stages=row["stages"]
    nets=row["nets"]
    ev.check(type(nets) is int and nets>=0 and type(x["synth_cells"]) is int and x["synth_cells"]>0
             and ev.number(m["period"]) and m["period"]>0 and m["lvs"]=="CORRECT"
             and type(m["drc_violations"]) is int and m["drc_violations"]==sum(m["drc_rules"].values())
             and all(type(n) is int and n>0 for n in m["drc_rules"].values())
             and type(m["setup_violating_endpoints"]) is int and m["setup_violating_endpoints"]>0
             and ev.number(m["setup_wns"]) and m["setup_wns"]<0 and ev.number(m["setup_tns"])
             and ev.number(m["hold_wns"]) and m["hold_wns"]>=0
             and all(ev.number(stages[s]["tns"]) and stages[s]["tns"]<=0 for s in ("place","cts","grt","finish"))
             and m["setup_tns"]==stages["finish"]["tns"]<0,"invalid stage trace")
    final=-m["setup_tns"]
    placed=-stages["place"]["tns"]
    cts=-stages["cts"]["tns"]
    return dict(cells=x["synth_cells"],nets=nets,drc=m["drc_violations"],
                endpoints=m["setup_violating_endpoints"],wns_fraction=-m["setup_wns"]/m["period"],
                placement_fraction=placed/final,cts_fraction=cts/final,
                mean_slack_fraction=final/(m["period"]*m["setup_violating_endpoints"]))


def propose(row,*,budget,attempted=(),light_ready=False,protected=False,screen=None):
    """Order one authorized trial. The light arm needs a clean intermediate.
    A new speed mapping reserves both an early paired check and full proof.
    """
    x=context(row)
    ev.check(ev.number(budget) and budget>=0 and type(protected) is bool and type(light_ready) is bool
             and isinstance(attempted,(tuple,list)) and all(k in RECIPES for k in attempted)
             and len(attempted)==len(set(attempted)),"bad budget or prior")
    def result(status,action=None,cost=0):
        return dict(reason=status,action=action,recipe=deepcopy(RECIPES.get(action)),
                    retain_upper_metal=bool(action and x["drc"]),reserve_s=cost,
                    max_model_calls=0,automatic_fanout=False,promotion_authorized=False)
    if protected:
        return result("keep_incumbent")
    if not set(row["item"]["baseline_metrics"]["drc_rules"]).issubset(UM):
        return result("unsupported_physical_failure")
    if any(a!="light" for a in attempted):
        return result("one_escalation_only")
    if light_ready and "light" not in attempted:
        return result("cheap_first","light",LIMIT) if budget>=LIMIT else result("budget")
    # No tree if the tool explicitly reported zero nets, even with an SDC clock.
    if row.get("clock")=="real" and x["nets"] and x["cts_fraction"]-x["placement_fraction"]>.5:
        action="cts"
    elif x["placement_fraction"]<.5 and x["cts_fraction"]<.5:
        action="place"
    else:
        action="speed"
    if action=="speed" and screen is not None:
        ev.check(type(screen) is dict and set(screen)=={"area","speed"} and
                 all(v["case"]==row["item"]["id"] and v["src"]==row["config"] for v in screen.values()),
                 "wrong screen origin")
        if not early_pair(screen["area"],screen["speed"])["eligible"]:
            return result("early_rejection")
    cost=LIMIT+(2*EARLY if action=="speed" and screen is None else 0)
    if budget<cost:
        return result("budget")
    return result("needs_paired_check" if cost>LIMIT else "ready",action,cost)


def early_pair(a,s):
    """A passing probe has no signoff credit, even when its setup TNS is zero."""
    ev.check(a["case"]==s["case"] and (a["arm"],s["arm"])==("area","speed")
             and all(type(r["ok"]) is bool and ev.number(r["seconds"]) and r["seconds"]>0 for r in (a,s)),
             "different pair or payment")
    reasons=[]
    if any(not r["ok"] or r["seconds"]>EARLY for r in (a,s)):
        reasons.append("failed_or_late")
    else:
        ev.check(all(a[k]==s[k] for k in ("config","canonical","sdc","synth_sdc","core","die","src"))
                 and a["abc"]=="1" and s["abc"]=="0" and a["sdc"]==a["synth_sdc"]
                 and all(ev.number(r[k]) for k in ("tns","wns","hold","area","core","die") for r in (a,s))
                 and all(r["area"]>0 and 0<r["core"]<=r["die"] and r["tns"]<=0 and r["hold"]<=0
                         and (r["tns"]<0)==(r["wns"]<0) for r in (a,s)),"changed pairing or invalid timing")
        if s["tns"]<=a["tns"]:
            reasons.append("no_tns_gain")
        if s["wns"]<min(0,a["wns"]):
            reasons.append("wns")
        if s["hold"]<a["hold"]:
            reasons.append("hold")
        if s["area"]>1.05*a["area"]:
            reasons.append("area")
    return dict(case=a["case"],eligible=not reasons,risks=reasons,seconds=a["seconds"]+s["seconds"],
                delta_tns_ps=s["tns"]-a["tns"] if "failed_or_late" not in reasons else None,
                signed=False,promotion_authorized=False)


def retain(original,incumbent,*,measured,seconds):
    ev.check(ev.number(seconds) and seconds>0,"missing stage cost")
    if measured is None or seconds>LIMIT:
        return dict(accepted=False,risks=["failed" if measured is None else "timeout"],gain=0.)
    return joint.compare(original,incumbent,measured)


def fit(rows):
    """Frozen, cheap abstention policy. Find a pure failure region in the discovery group."""
    ids=[p["item"]["id"] for p,event in rows]
    ev.check(len(ids)==len(set(ids)) and all(x["item"]["id"]==e["case"] for x,e in rows),
             "duplicate or mismatched training design")
    usable=[(context(p),e) for p,e in rows if "failed_or_late" not in e["risks"]]
    if sum(e["eligible"] for _,e in usable)<3:
        return None
    candidates=[]
    for key in sorted(usable[0][0]):
        xs=sorted({f[key] for f,_ in usable})
        for lo,hi in zip(xs,xs[1:]):
            for op in ("le","gt"):
                cut=.5*lo+.5*hi
                excluded=[e for f,e in usable if (f[key]<=cut)==(op=="le")]
                if len(excluded)>=3 and not any(e["eligible"] for e in excluded):
                    candidates.append(dict(feature=key,op=op,value=cut,training=list(ids),examples=[e["case"] for e in excluded]))
    return max(candidates,key=lambda d:len(d["examples"]),default=None)


def skip(row,rule):
    if rule is None:
        return False
    features=context(row)
    ev.check(rule["feature"] in features and rule["op"] in ("le","gt") and ev.number(rule["value"])
             and row["item"]["id"] not in rule["training"],"invalid or reused stop rule")
    return (features[rule["feature"]]<=rule["value"])==(rule["op"]=="le")


def compare(rows,receipts,choices,*,inference_s=0.):
    """Score the choice to purchase a speed probe, never the final design."""
    ev.check(len(rows)==len(choices)>0 and all(type(c) is bool for c in choices)
             and ev.number(inference_s) and inference_s>=0,"bad decisions")
    log=[]
    for row,buy in zip(rows,choices):
        c=row["item"]["id"]
        a,s=[receipts[c+"/"+k] for k in ("area","speed")]
        pair=early_pair(a,s)
        ev.check(pair["case"]==c,"wrong case in comparison")
        log.append(dict(case=c,buy=buy,eligible=pair["eligible"],speed_s=s["seconds"],base_s=a["seconds"]))
    ev.check(len({r["case"] for r in log})==len(rows),"duplicate comparison")
    total=fsum(t["speed_s"] for t in log)
    spent=fsum(t["speed_s"] for t in log if t["buy"])
    return dict(eligible=sum(t["eligible"] for t in log),found=sum(t["eligible"] and t["buy"] for t in log),
                missed=[t["case"] for t in log if t["eligible"] and not t["buy"]],
                calls=sum(choices),paired_base_s=fsum(t["base_s"] for t in log),
                speed_s=spent,inference_s=inference_s,net_saved_vs_all_s=total-spent-inference_s,log=log)


def challenge(rows,receipts,choices,*,inference_s=0.,training_s=0.):
    """Veto a skip policy after one missed gain or a cost loss.

    A successful shadow check permits further evaluation only. Early probes
    cannot establish a safe post-route outcome, or authorize a policy change.
    """
    ev.check(ev.number(training_s) and training_s>=0,"invalid training cost")
    result=compare(rows,receipts,choices,inference_s=inference_s)
    net=result["net_saved_vs_all_s"]-training_s
    failures=[]
    if not result["eligible"]:
        failures.append("no_positive_reference")
    if result["missed"]:
        failures.append("missed_improvement")
    if net<=0:
        failures.append("no_net_savings")
    return dict(result,training_s=training_s,net_s=net,risks=failures,
                further_evaluation=not failures,promotion_authorized=False)


def select(original,incumbent,trials):
    """Re-evaluate paid branches against the protected design, without pooling scores."""
    kept=incumbent
    selected="incumbent"
    decisions={}
    billed=[]
    for name,candidate,seconds in trials:
        ev.check(isinstance(name,str) and name and name!="incumbent" and name not in decisions,
                 "duplicate or reserved trial name")
        evidence=retain(original,kept,measured=candidate,seconds=seconds)
        decisions[name]=evidence
        billed.append(seconds)
        if evidence["accepted"]:
            kept=candidate
            selected=name
    return dict(selected=selected,metrics=deepcopy(kept),decisions=decisions,
                seconds=fsum(billed),promotion_authorized=False)
