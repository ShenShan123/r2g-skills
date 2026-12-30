"""Limited-memory search. Data here buy a *trial*, never a physical release.

No model or repository path is executed from a profile. Utility refers to
ideal-wire delay, not the setup TNS or closure of a signed design.
"""
from __future__ import annotations

import math
import re

from . import harness_structural55 as structure, rsi_evidence as ev
from .rsi_evidence import check

THRESHOLD = .10
INITIAL = structure.SEEDS
KNOWN = INITIAL + structure.LEARNED


def features(row, net):
    counts = {}
    for kind in re.findall(r"^\s*([A-Za-z0-9]+)_ASAP7_75t_",net,re.M):
        counts[kind] = counts.get(kind,0)+1
    n = sum(counts.values())
    check(n>0, "empty standard cell netlist")
    def f(p):
        return sum(v for k,v in counts.items() if re.match(p,k))/n
    p = row["period"] - row["after"]["wns"]
    q = row["period"] - row["before"]["wns"]
    check(p>0 and q>0, "nonpositive delay")
    return [math.log(n),math.log(p),math.log(max(.001,q/p)),20*f("FA|HA"),5*f("XOR|XNOR"),
            4*f("DFF|DLL|DHL"),4*f("AO|OA"),4*f("INV|BUF"),4*f("NAND|NOR|AND|OR"),10*f("MAJ")]


def value(b, r, *, strict=True):
    if b["status"]!="ok" or r["status"]!="ok":
        return 0.
    x,y = b["after"], r["after"]
    check(b["period"]==r["period"] and ev.number(b["period"]) and b["period"]>0, "clock mismatch")
    for k in ("area","power","leak"):
        if (not all(ev.number(v) and v>=(0 if not strict else 1.e-300) for v in [x[k],y[k]]) or
                y[k]>1.05*x[k]):
            return 0.
    p,q = (b["period"]-a["wns"] for a in (x,y))
    check(ev.number(p) and p>0 and ev.number(q) and q>0, "invalid delay")
    # Preserve the archived arithmetic except at the exact live threshold.
    return THRESHOLD if strict and q == .9*p else max(0.,1.-q/p)


def utility(score):
    return score + THRESHOLD*(score>=THRESHOLD)


def vector(f):
    check(isinstance(f,list) and len(f)==10 and all(ev.number(v) and abs(v)<100 for v in f),
          "invalid features")
    return f


def validate(profile):
    menu = profile["ranking"]
    rows = profile["history"]
    check(profile.get("schema")=="r2g-search-58" and isinstance(menu,list)
          and set(INITIAL)<=set(menu)<=set(KNOWN) and len(menu)==len(set(menu))
          and isinstance(rows,dict) and len(rows)<=2000, "unapproved menu or training scope")
    for tag,r in rows.items():
        check(isinstance(tag,str) and tag and set(r["paid"])==set(menu), "missing training support")
        vector(r["features"])
        for score, seconds in r["paid"].values():
            check(ev.number(score) and 0<=score<=1 and ev.number(seconds) and 0<seconds<=86400,
                  "invalid historical outcome")
    return profile


def closest(rows, query):
    vector(query)
    if not rows:
        return []
    n = len(rows)
    cols = list(zip(*(r["features"] for r in rows.values())))
    means = [sum(c)/n for c in cols]
    scale = [(sum((x-m)**2 for x in c)/n)**.5 or 1. for c,m in zip(cols,means)]
    def distance(t):
        return sum(((a-b)/d)**2 for a,b,d in zip(rows[t]["features"],query,scale))
    return sorted(rows,key=distance)[:25]


def order(profile, query, method):
    menu = profile["ranking"]
    rows = profile["history"]
    if method in ("thrift","thrift_fixed"):
        return thrift(profile,seeded=method=="thrift_fixed")
    if method=="initial":
        return list(INITIAL)
    if method=="global" or not rows:
        return menu[:4]
    check(method in ("nearest","reserve"), "unknown search strategy")
    local = closest(rows,query)
    picks = menu[:2] if method=="reserve" else []
    choices = INITIAL if method=="reserve" else menu
    table = {k:{t:utility(r["paid"][k][0]) for t,r in rows.items()} for k in menu}
    while len(picks)<4:
        best = {t:max((table[k][t] for k in picks),default=0.) for t in rows}
        def gain(key):
            delta = {t:max(0.,table[key][t]-best[t]) for t in rows}
            near = sum(delta[t] for t in local)/len(local)
            return near if method=="nearest" else (near+sum(delta.values())/len(rows))*.5
        picks.append(max((k for k in choices if k not in picks), key=gain))
    return picks


def next_trial(profile, picks, tried, *, limit=3, adaptive=True, stop=True):
    """Observe only the executed prefix. Evaluate the third purchase on prior designs."""
    check(1<=limit<=4 and len(picks)==4 and len(set(picks))==4
          and set(picks)<=set(profile["ranking"]) and len(tried)<=limit
          and all(ev.number(x) and 0<=x<=1 for x in tried), "invalid search state")
    n = len(tried)
    if stop and max(tried,default=0.)>=THRESHOLD:
        return dict(reason="hit")
    if n==limit:
        return dict(reason="limit")
    result = dict(reason="try", key=picks[n])
    if n==2 and adaptive:
        rows = [r["paid"] for r in profile["history"].values()
                if all(r["paid"][k][0]<THRESHOLD for k in picks[:n])]
        hits = sum(r[picks[n]][0]>=THRESHOLD for r in rows)
        cost = sum(r[picks[n]][1] for r in rows)
        result.update(earlier=len(rows),extra_hits=hits,cpu=cost)
        # Only an empirical stop, not a confidence guarantee.
        if len(rows)>=20 and hits==0 and hits*3600 < .1*cost:
            result.pop("key")
            result.update(reason="no_marginal_hits")
    return result


def evidence(discover, confirm, *, paid_seconds, remaining, saved_per_hit):
    """Independent confirmation and a conservative *planning* horizon for a new candidate.

    Historical pilot improvements are excluded from the confirmation estimate.
    A pass admits another bounded comparison, never a delivery.
    """
    check(set(discover).isdisjoint(confirm) and type(remaining) is int and remaining>=0 and
          ev.number(paid_seconds) and paid_seconds>0 and ev.number(saved_per_hit) and saved_per_hit>0,
          "invalid validation budget or family overlap")
    check(all(isinstance(t,str) and t and ev.number(v) and -1<=v<=1
              for g in (discover,confirm) for t,v in g.items()), "invalid evidence")
    wins = sum(v>.01 for v in confirm.values())
    n = len(confirm)
    losses = sum(v<-.01 for v in confirm.values())
    rate = wins/max(1,n)
    # Wilson lower bound with z=1.96, as a conservative budget heuristic.
    z = 1.96
    lower = ((rate+z*z/(2*n)-z*math.sqrt(rate*(1-rate)/n+z*z/(4*n*n)))/(1+z*z/n)
             if wins else 0.)
    expected = remaining*lower*saved_per_hit
    if len(discover)<4 or not any(v>.01 for v in discover.values()):
        reason = "weak_pilot"
    elif n<8 or wins<2 or losses or sum(confirm.values())/n<=.003:
        reason = "unconfirmed"
    elif expected<=paid_seconds:
        reason = "not_repaid"
    else:
        reason = "challenge_only"
    return dict(reason=reason,wins=wins,validation=n,losses=losses,lower=lower,
                saved_s=expected,auto_release=False)


def thrift(profile, *, seeded=False):
    """Exploratory R62. Always try the original strong first choice.

    A candidate earns priority by helping families on which earlier actions
    would not have stopped. Rank by the worse of two disjoint historical
    halves per CPU second. A single lucky family cannot justify priority.
    This is a scheduling heuristic, not a claim of unbiased validation.
    """
    rows = profile["history"]
    menu = list(INITIAL if seeded else profile["ranking"])
    if len(rows)<20:
        return list(INITIAL)
    order = [INITIAL[0]]
    remaining = [k for k in list(dict.fromkeys([*INITIAL,*menu])) if k!=order[0]]
    stable = sorted(rows,key=ev.digest)
    while len(order)<4:
        def benefit(k):
            rates = []
            for fold in (stable[::2],stable[1::2]):
                gain = seconds = 0.
                for t in fold:
                    v=rows[t]["paid"]
                    previous=max(v[a][0] for a in order)
                    if previous>=THRESHOLD:
                        continue
                    score, price = v[k]
                    gain += max(0.,score-previous) + float(score>=THRESHOLD)
                    seconds += price
                rates.append(gain/max(seconds,1.e-6))
            return min(rates),sum(rates)
        key=max(remaining,key=benefit)
        order.append(key)
        remaining.remove(key)
    return order
