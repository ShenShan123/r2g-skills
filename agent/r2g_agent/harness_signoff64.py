"""Cost-aware structural choice from paid, cross-family physical outcomes.

A decision may buy one normal structural attempt, never approve it. Callers
append only audited observations of the chosen arm after it settles. Archived
two-arm experiments may seed the history when explicitly charged as such.
"""
from __future__ import annotations

import math
from pathlib import Path
import re

from . import rsi_evidence as ev
from .rsi_evidence import check

KEYS = ("ks_none0_map9_b1_c", "ksB_dc22_nf_b1_c")
SCHEMA = "r2g-paid-signoff-64"
SIGNED = ("accepted", "rejected")
STATUSES = SIGNED + ("screened", "failed")


def _positive(x):
    return ev.number(x) and 1.e-9 <= x < 1.e10


def context(family, hashes, m, period):
    ev.metrics(m)
    check(_positive(period) and m["setup_tns"] < 0, "requires a timing deficit")
    check(isinstance(family, str), "invalid family")
    data = dict(family=re.sub("[^a-z0-9]", "", family.lower()), rtl=sorted(set(hashes)),
                area=m["area"], delay=-m["setup_wns"]/period,
                drc=bool(m["drc_violations"]), hold=m["hold_tns"] < 0)
    _context(data)
    return data


def _context(x):
    check(type(x) is dict and set(x)=={"family","rtl","area","delay","drc","hold"}
          and type(x["family"]) is str and re.fullmatch("[a-z0-9]{1,512}", x["family"])
          and type(x["rtl"]) is list and 0 < len(x["rtl"]) <= 10000
          and all(type(h) is str and ev.HEX.fullmatch(h) for h in x["rtl"])
          and sorted(set(x["rtl"]))==x["rtl"]
          and _positive(x["area"]) and _positive(x["delay"])
          and type(x["drc"]) is bool and type(x["hold"]) is bool, "invalid context")


def validate(history):
    check(type(history) is list and len(history)<=2048, "invalid physical history")
    seen, files, receipts = set(), set(), set()
    for r in history:
        check(type(r) is dict and set(r)=={"context","paid"}, "unknown history fields")
        x, paid = r["context"], r["paid"]
        _context(x)
        check(x["family"] not in seen and not files.intersection(x["rtl"]),
              "duplicate historical design")
        seen.add(x["family"])
        files.update(x["rtl"])
        check(type(paid) is dict and set(paid)<=set(KEYS), "bad action set")
        for a in paid.values():
            check(type(a) is dict and set(a)=={"status","gain","closed","cpu_s","receipt"}
                  and a["status"] in STATUSES and _positive(a["cpu_s"])
                  and type(a["receipt"]) is str and ev.HEX.fullmatch(a["receipt"])
                  and a["receipt"] not in receipts, "bad paid outcome")
            receipts.add(a["receipt"])
            if a["status"]=="accepted":
                check(ev.number(a["gain"]) and 0<a["gain"]<=1 and type(a["closed"]) is bool,
                      "invalid signed improvement")
                maximum=1. if x["drc"] else .55
                check((.45 if x["drc"] else 0.)<=a["gain"]<=maximum and
                      (not a["closed"] or a["gain"]==maximum), "impossible signed score")
            elif a["status"]=="rejected":
                check(ev.number(a["gain"]) and a["gain"]==0 and a["closed"] is False,
                      "rejected action cannot deliver gain")
            else:
                check(a["gain"] is a["closed"] is None, "unsigned result has no quality label")


def _similar(a, b):
    return (a["drc"]==b["drc"] and a["hold"]==b["hold"]
            and .5 <= a["area"]/b["area"] <= 2
            and (a["delay"]>.3)==(b["delay"]>.3))


def _estimate(current, history, key):
    # Separate probability of reaching signoff, quality conditional on
    # reaching it and observed work. Tool errors only enter the cost term.
    exposure = signed = gain = cost = 0.
    count = labels = paid = 0
    for row in history:
        a=row["paid"].get(key)
        if not a:
            continue
        paid+=1
        b=row["context"]
        ratio=current["area"]/b["area"]
        w=(1 if _similar(current,b) else .25)/(1+abs(math.log(ratio)))
        cost+=w*a["cpu_s"]*max(.5,min(2.,ratio))
        if a["status"]!="failed":
            exposure+=w
            count+=1
        if a["status"] in SIGNED:
            labels+=1
            signed+=w
            gain+=w*a["gain"]
    reach=(1+signed)/(2+exposure)
    utility=(.25+gain)/(1+signed)
    # A cheap crash cannot lower the cost of reaching a usable observation.
    cpu=(current["area"]+cost)/(1+exposure)
    return dict(paid=paid, valid=count, signed=labels, reach=reach, conditional_gain=utility,
                cost_cpu_s=cpu, priority=reach*utility/cpu)


def choose(current, history, *, pause=True):
    """One decision from the already settled prefix, including explicit passes."""
    _context(current)
    validate(history)
    check(type(pause) is bool, "invalid pause mode")
    hashes=set(current["rtl"])
    check(all(current["family"]!=r["context"]["family"]
              and not hashes.intersection(r["context"]["rtl"]) for r in history),
          "family or RTL reuse")
    estimates={k:_estimate(current,history,k) for k in KEYS}
    local=[r for r in history if _similar(current,r["context"])]
    valid=[r for r in local if any(a["status"]!="failed" for a in r["paid"].values())]
    last=valid[-4:]
    # Do not let a skip count as another negative observation. The third
    # similar request buys a sentinel. New contexts still pay for evidence.
    skipped=0
    for r in reversed(local):
        if r["paid"]:
            break
        skipped+=1
    dry=(len(last)==4 and all(sum(k in r["paid"] and r["paid"][k]["status"]!="failed"
         for r in last)>=2 for k in KEYS) and
         not any(a["status"]=="accepted" for r in last for a in r["paid"].values()) and
         sum(a["cpu_s"] for r in last for a in r["paid"].values()
             if a["status"]!="failed")>=1200)
    # Failures are an availability signal, not signoff evidence. Stop paying
    # for a broken environment, retry only after two intervening requests.
    bought=[r for r in history if r["paid"]]
    outage=(len(bought)>=3 and all(any(k in r["paid"] for r in bought[-3:]) for k in KEYS)
            and all(a["status"]=="failed" for r in bought[-3:]
                                  for a in r["paid"].values()))
    if pause and outage and any(r["paid"] for r in history[-2:]):
        key,reason=None,"unavailable"
    elif pause and dry and skipped<2:
        key,reason=None,"pause"
    else:
        missing=[k for k in KEYS if not estimates[k]["paid"]]
        if missing:
            key,reason=missing[0],"cold"
        else:
            recent=bought[-2:]
            choices=[k for k in KEYS if not (pause and len(recent)==2 and all(
                set(r["paid"])=={k} and r["paid"][k]["status"]=="failed" for r in recent))]
            key=max(choices,key=lambda k:estimates[k]["priority"])
            reason="sentinel" if dry and pause else "rank"
    return dict(key=key,reason=reason,estimates=estimates,history=len(history),
                matched=len(valid),prefix=ev.digest(history))


def inputs(path, expected):
    from . import harness_physical as ph
    check(isinstance(path,Path) and path.is_absolute() and path.resolve()==path and path.is_file()
          and path.stat().st_size<=8*1024**2, "bad physical profile path")
    profile=ph._json(ph._read(path))
    check(set(profile)=={"schema","history","targets"} and profile["schema"]==SCHEMA
          and ev.digest(profile)==expected, "changed physical profile")
    validate(profile["history"])
    targets=profile["targets"]
    check(type(targets) is dict and 0<len(targets)<=2048 and
          all(ev.HEX.fullmatch(k) and type(f) is str and re.fullmatch("[a-z0-9]{1,512}",f)
              for k,f in targets.items()),"invalid target manifest")
    return profile


def select(path, options, record):
    from . import harness_portfolio52 as port
    profile=inputs(Path(options["profile"]),options["expected"])
    parent=port.native.observe(path)
    if parent["metrics"]["setup_tns"]>=0:
        return None
    raw=port.ph._read(path/"constraints/constraint.sdc",parent["sdc"])
    period,=re.findall(rb"^set _per ([0-9]+(?:\.[0-9]+)?)\s*$",raw,re.M)
    ps=float(period)
    port.branch._signed(path,parent,ps)
    files=sorted(set(parent["rtl"].values()))
    family=profile["targets"].get(ev.digest(files))
    check(family,"unregistered RTL")
    ctx=context(family,files,parent["metrics"],ps)
    choice=choose(ctx,profile["history"])
    record["signoff64"]=dict(choice,source=ev.digest(parent),profile=options["expected"])
    return choice["key"]
