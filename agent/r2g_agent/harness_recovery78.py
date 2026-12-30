"""Bounded counterproposal for repeated PPA expansion, development only.

Keep the approved controller untouched. Derive a testable menu after physical
failures in separate design families. A trial is an expense, never a vote.
"""
from __future__ import annotations
import math
import re
from . import (harness_assets74 as assets, harness_control70 as ctl, harness_audit52 as audit,
               harness_structural55 as physical, harness_search58 as search, harness_signoff64 as policy,
               rsi_evidence as ev)
from .rsi_evidence import check

FIXED=policy.KEYS[0]
LIMIT=120
LABEL="r2g-counterproposal-78.1"
PPA={"area","power","leakage"}


def failures(parent, probe, result):
    """A counterexample or missing payment prevents this observation from backing a skip."""
    for item in (parent,probe,result,probe["advice"]):
        audit.sealed(item)
    r=result["structural"]
    tag=result["tag"]
    check(tag==probe["tag"]==parent["tag"] and result["group"]=="initial"
          and result["scope"]==parent["scope"]=="discover" and result["restored"] is True
          and parent["status"]=="verified" and result["reference"]==probe["parent"]==parent["proof"]
          and result["enrollment"]==parent["enrollment"] and r["forecast73"]==probe["proof"]
          and probe["end"]<=result["begin"]<result["end"] and r["key"]==FIXED
          and probe["advice"]["signal"]=="severe" and r["status"]==result["status"]
          and r["before"]==parent["signed"] and r["source"]==ev.digest(parent["parent"]),
          "missing severe forecast or paid parent")
    charge=r["control70"]
    ctl._price(charge["cpu_s"],result["calls"])
    status,gain,closed=ctl.outcome(parent["parent"],parent["clock"],FIXED,r,result["calls"],
                                    restored=True,apply=False)
    check(charge["on_time"] is True and charge["usable"] is True
          and (status,gain,closed)==(charge["status"],charge["gain"],charge["closed"])
          and charge["cpu_s"]<=result["cpu"]+.01 and charge["receipt"]==ev.digest(
              {k:v for k,v in r.items() if k!="control70"}) and result["cpu"]>0
          and result["end"]-result["begin"]+probe["wall"]<=7200, "bad reference cost")
    family=re.sub("[^a-z0-9]","",parent["family"].lower())
    return assets.seal(tag=tag,family=family,rtl=sorted(set(parent["parent"]["rtl"].values())),
                       parent=parent["proof"],forecast=probe["proof"],evidence=result["proof"],
                       baseline=FIXED,observed=status,cpu=result["cpu"],time=result["end"],
                       risk=sorted(PPA.intersection(r.get("screen",{}).get("risks",[]))))


def propose(items):
    """One immutable episode. A change can modify mapper but not cell library or clock."""
    units=set()
    for item in items:
        audit.sealed(item)
        ids={item["evidence"],item["parent"],item["tag"],item["family"],*item["rtl"]}
        check(item["baseline"]==FIXED and item["family"] and item["rtl"] and
              len(ids)==4+len(item["rtl"]) and ids.isdisjoint(units)
              and ev.number(item["cpu"]) and item["cpu"]>0, "overlapping feedback")
        units.update(ids)
    common=set.intersection(PPA,*(set(t["risk"]) for t in items))
    supported=(len(items)>=2 and {"area","leakage"}<=common and
               all(t["observed"]=="screened" for t in items))
    # FA keeps the arithmetic mapping enabled, unlike both historical arms.
    menu=[k for k in search.KNOWN if k.startswith("fa_none2_") and
          k.endswith("_b1_c") and k in physical.ACTIONS] if supported else []
    check(len(menu)<=2 and all("ADDER_MAP_FILE" not in physical.program(k)[0] for k in menu),
          "unbounded action set")
    cost=min((i["cpu"] for i in items),default=0.)
    if cost<=2*len(menu)*LIMIT:
        menu=[]
    return assets.seal(schema=LABEL, witnesses=[i["proof"] for i in items],
                       receipt=[i["evidence"] for i in items],scope=sorted(common),
                       ceiling=cost,menu=menu,permit_release=False)


def select(proposal, base, measurements):
    """Only non-worsening ideal-wire timing and guarded PPA can buy a branch."""
    audit.sealed(proposal)
    check(proposal["schema"]==LABEL and proposal["permit_release"] is False
          and proposal["menu"] and [m["key"] for m in measurements]==proposal["menu"]
          and base["status"]=="ok" and base["key"]=="fa_none0_map9_b1_c", "invalid trial")
    scores={}
    valid=[]
    for m in measurements:
        k=m["key"]
        check(k in ("fa_none2_map9_b1_c","fa_none2_nf_b1_c") and
              m["tag"]==base["tag"] and m["period"]==base["period"] and
              m["status"] in ("ok","failed") and ev.number(m["cpu"]) and m["cpu"]>=0,
              "mismatched trial")
        if m["status"]!="ok" or m["wall"]>LIMIT or m["net"]==base["net"]:
            scores[k]=None
            continue
        b=base["after"]
        z=m["after"]
        dimensions=("power","area","leak")
        check(all(ev.number(x[n]) for n in (*dimensions,"wns","tns") for x in (b,z)) and
              all(x[n]>0 for n in dimensions for x in (b,z)), "invalid measurements")
        pressure=max(z[n]/b[n] for n in dimensions)
        delta=z["wns"]-b["wns"]
        allowed=pressure<=1.05 and delta>=0 and z["tns"]>=b["tns"]
        scores[k]=dict(pressure=pressure,wns_change=delta,tns=z["tns"],eligible=allowed)
        if allowed:
            valid.append((-delta,pressure,k))
    order=sorted(valid)
    selected=order[0][2] if order else None
    return assets.seal(version=proposal["proof"],base=ev.digest(base),measured=ev.digest(measurements),
                       selected=selected,scores=scores,reason="paid_test" if selected else "no_safe_probe",
                       shadow=True,permit_release=False)

