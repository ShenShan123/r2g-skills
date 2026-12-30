"""Limit structural experiments to one purchase for a nearly closed incumbent.

The gain over its own ideal-wire reference is a hypothesis, not actual slack.
The physical controller must separately verify mapped identity and every gate.
"""
from __future__ import annotations

import re
from . import rsi_evidence as ev
from .rsi_evidence import check

INCUMBENT = "ks_none0_map9_b1_c"
ORDER = ("ks_none2_map9_b1_c","fa_none2_map9_b1_c","ks_none0_nf_b1_none",
         "fa_none2_nf_b1_c","bk_dc21_map_b0_c")


def _snapshot(row,key,period,sdc):
    check(row["key"]==key and row["status"]=="ok" and ev.number(row["period"])
          and row["period"]==period and row["sdc"]==sdc
          and all(re.fullmatch("[0-9a-f]{64}",row[k]) for k in
                  ("sdc","mapped","odb","script","log")), "unbound probe")
    for stage in ("before","after"):
        m=row[stage]
        check(type(m["cells"]) is int and m["cells"]>0 and
              all(ev.number(m[k]) and abs(m[k])<1e30 for k in
                  ("wns","tns","power","leak","area")) and
              m["area"]>0 and 0<m["leak"]<=m["power"] and
              m["tns"]<=min(0.,m["wns"]+.0001) and m["wns"]<period and
              (m["tns"]<0)==(m["wns"]<0),"invalid sizing evidence")
    return row["after"]


def plan(reference,trials,*,period,sdc,mapped,slack):
    check(ev.number(slack) and slack<0 and ev.number(period) and period>0
          and reference["mapped"]==mapped and len(trials)<=len(ORDER),"invalid source")
    ref=_snapshot(reference,INCUMBENT,period,sdc)
    prior={mapped}
    results=[]
    for i,row in enumerate(trials):
        m=_snapshot(row,ORDER[i],period,sdc)
        gain=m["wns"]-ref["wns"]
        veto=[k for k in ("area","leak","power") if m[k]>1.10*ref[k]]
        if row["mapped"] in prior:
            veto.append("same_mapping")
        prior.add(row["mapped"])
        if m["tns"]<ref["tns"]:
            veto.append("tns")
        if gain<1.-slack:
            veto.append("gap")
        results.append(dict(key=ORDER[i],gain_ps=gain,veto=veto))
        if not veto:
            check(i+1==len(trials),"additional trials after decision")
            return dict(results=results,next_key=None,selected=ORDER[i],mapped=row["mapped"])
    return dict(results=results,selected=None,next_key=ORDER[len(trials)] if
                len(trials)<len(ORDER) else None,mapped=None)

