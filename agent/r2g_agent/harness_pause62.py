"""Pause optional structural discovery on matched, previously unseen families.

Only a recommendation to stop spending. This code cannot sign off a design,
issue a new release or authorize the next batch. A failed observation is
never a witness. The caller must continue to meter all work.
"""
from __future__ import annotations
import math
from . import harness_search58 as search, rsi_evidence as ev
from .rsi_evidence import check


def policy(profile):
    """The order and skip decision that actually affect the first three trials."""
    search.validate(profile)
    menu=profile["ranking"][:4]
    step=search.next_trial(profile,menu,[0.,0.])
    return tuple(menu[:3 if "key" in step else 2])


def review(batches):
    """Two successive ten-family panels. Fee savings must survive any one omission."""
    check(len(batches)==2,"need two consecutive panels")
    seen=set()
    deltas=[]
    supported=[]
    results=[]
    previous=None
    for batch in batches:
        order=batch["order"]
        check(type(batch["prior"]) is int and batch["prior"]>=0 and
              (previous is None or batch["prior"]==previous+10) and len(batch["rows"])==10 and
              len(order) in (2,3) and len(set(order))==len(order) and set(order)<=set(search.KNOWN),
              "nonconsecutive observations or bad policy")
        previous=batch["prior"]
        wins=losses=valid=0
        savings=[]
        supported_batch=[]
        for x in batch["rows"]:
            family=x["family"]
            check(isinstance(family,str) and family and family not in seen and
                  type(x["valid"]) is bool, "repeated or unverified family")
            seen.add(family)
            for arm,menu in (("fixed",search.INITIAL[:3]),("learned",order)):
                r=x[arm]
                check(ev.number(r["cpu"]) and r["cpu"]>0 and ev.number(r["value"]) and
                      0<=r["value"]<=1 and 1<=len(r["keys"])<=len(menu) and
                      tuple(r["keys"])==tuple(menu[:len(r["keys"])]) and
                      (len(r["keys"])==len(menu) or r["value"]>=search.THRESHOLD),
                      "unpriced or inconsistent prefix")
            ref,new=x["fixed"],x["learned"]
            savings.append(ref["cpu"]-new["cpu"])
            # Pay for every failure. A short abandoned run with missing
            # measurements must never be what makes a policy look cheaper.
            supported_batch.append(savings[-1] if x["valid"] else min(0.,savings[-1]))
            old=ref["value"]>=search.THRESHOLD
            now=new["value"]>=search.THRESHOLD
            valid+=x["valid"]
            wins+=int(x["valid"] and now and not old)
            losses+=int(old and not now)
        deltas.extend(savings)
        supported.extend(supported_batch)
        results.append(dict(valid=valid,wins=wins,losses=losses,saved=math.fsum(savings),
                            supported=math.fsum(supported_batch)))
    net=math.fsum(deltas)
    robust=net-max(deltas)
    conservative=math.fsum(supported)
    without_largest=conservative-max(supported)
    same=tuple(batches[0]["order"])==tuple(batches[1]["order"])
    reason=("order_changed" if not same else
            "insufficient_evidence" if any(x["valid"]<8 for x in results) else
            "lost_hit" if any(x["losses"] for x in results) else
            "no_repeat_gain" if any(not x["wins"] for x in results) else
            "unstable_savings" if min(x["saved"] for x in results)<=0 or robust<=0 else
            "unsupported_savings" if min(x["supported"] for x in results)<=0 or without_largest<=0 else
            "pause_discovery")
    return dict(reason=reason,pause=reason=="pause_discovery",observed=previous+10,
                savings=net,omit_one=robust,supported=conservative,supported_omit_one=without_largest,
                panels=results,proof=ev.digest(batches),
                auto_release=False,authorize_spend=False)
