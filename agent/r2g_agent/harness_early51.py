"""Learn on isolated CTS copies, before the signoff bottleneck.

A global-route estimate can only train this estimator. Its type, evidence and
namespace are intentionally incompatible with the signoff release controller.
"""
from __future__ import annotations
from math import log2,ceil,isclose
from .rsi_evidence import check, number, digest

VERSION = "r51.3-grt-asap7-rvt-ff-125ps"
NARROW, WIDE = [1,1], [1,50]


def eligible(row):
    return bool(row and row["setup_tns"] < 0 and row["setup_wns"] < 0)


def _check_reading(row):
    # The two reports round independently to five decimals. Many tiny
    # violations can still accumulate negative TNS when WNS rounds to zero.
    for phase in ("setup", "hold"):
        t,w=row[phase+"_tns"],row[phase+"_wns"]
        check(number(t) and number(w) and t<=0, "bad timing")
        check((t<=w or isclose(t,w,abs_tol=1e-5 + 1e-12))
              and not (t<0 and w>1e-5), "inconsistent timing")


def judge(parent, candidate):
    """A global-route screen never authorizes delivery."""
    check(eligible(parent), "no setup problem")
    _check_reading(parent)
    if candidate is None:
        return dict(gain=0., gain_ps=0., risks=["unmeasured"])
    _check_reading(candidate)
    risks=[]
    for k in ["setup_tns","setup_wns","hold_tns","hold_wns"]:
        x,y=parent[k],candidate[k]
        if y < min(0.,x):
            risks.append(k)
    if candidate["setup_tns"]==parent["setup_tns"]:
        risks.append("unchanged")
    gain=0. if risks else candidate["setup_tns"]-parent["setup_tns"]
    return dict(gain=gain/-parent["setup_tns"],gain_ps=gain,risks=risks)


def identity(family,wave,layout,cells,parent):
    check(type(family) is str and family.strip() and type(wave) is int and wave>=0
          and type(cells) is int and cells>0 and eligible(parent),"invalid case")
    _check_reading(parent)
    return dict(family=family,wave=wave,layout=layout,cells=cells,
        worst=-parent["setup_wns"],debt=parent["setup_tns"]/parent["setup_wns"]/cells,
        hold=parent["hold_tns"]<0)


def distance(a,b):
    return (.5*abs(log2(a["cells"]/b["cells"])) + .5*abs(log2(a["worst"]/b["worst"]))
            +.75*abs(log2(a["debt"]/b["debt"])) + (a["hold"]!=b["hold"]))


def prior(case,records):
    seen={case["family"]}
    used={case["layout"]}
    matches=[]
    for row in records:
        item=row["case"]
        check(row["proof"]==digest({k:v for k,v in row.items() if k!="proof"})
              and row["version"]==VERSION and row["side"]=="ON"
              and item["wave"]<case["wave"] and item["family"] not in seen
              and item["layout"] not in used,"leaked or unconfirmed GRT history")
        seen.add(item["family"])
        used.add(item["layout"])
        d=distance(case,item)
        if d<=3.5:
            matches.append((d,row["proof"],row))
    return [r for _,_,r in sorted(matches)[:5]]


def plan(case,history,first=None):
    """Select at most two independent attempts, with no borrowing of unused time."""
    near=prior(case,history)
    refs=[r["proof"] for r in near]
    def pick(action,why):
        return dict(action=action,reason=why,refs=refs)
    # Prefer a repeatable winner. If different variants have a single win,
    # use the nearest, independent of family name or catalogue order.
    wins=[r["chosen"] for r in near if r["chosen"]]
    primary=max(wins,key=wins.count) if wins else WIDE
    if first is None:
        return pick(primary,"transfer" if wins else "anchor")
    check(first["action"]==primary,"wrong first action")
    # Two *observed head-to-head* wins for this setup parameter. A skipped
    # fallback, an execution failure, or equal quality cannot certify dominance.
    other=WIDE if primary==NARROW else NARROW
    both=[r for r in near if all(a in [v["action"] for v in r["samples"]] for a in (primary,other))]
    def value(r,key):
        return next(v["gain"] for v in r["samples"] if v["action"]==key)
    if (first["gain"]>0 and len(both)>=2 and
            all(value(r,primary)>value(r,other) for r in both)):
        return pick(None,"confirmed_lead")
    if near and not first["gain"] and first["risks"]!=["unmeasured"]:
        # Repeated misses of this specific coverage: try a genuinely new
        # margin/coverage pair scaled to the current observed timing debt.
        def repeated_miss(action):
            return sum(any(v["action"]==action and not v["gain"] for v in r["samples"])
                       for r in near)>=2
        if repeated_miss(primary) and primary not in wins:
            pct=max(3,min(95,ceil(1000*case["debt"])))
            margin=max(2,min(8,ceil(.025*case["worst"])))
            if any(k.startswith("hold_") for k in first["risks"]):
                pct=min(12,pct)
                margin=1
            if not repeated_miss([margin,pct]):
                return pick([margin,pct],"new_scope")
    return pick(other,"complement")


def evidence(case,side,trials):
    check(side=="ON","cannot learn from control")
    samples=[t for t in trials if "unmeasured" not in t["risks"]]
    if not samples:return None
    best=max(samples,key=lambda t:t["gain"])
    record=dict(version=VERSION,side=side,case=case,samples=samples,
                chosen=best["action"] if best["gain"] else None)
    return dict(record,proof=digest(record))
