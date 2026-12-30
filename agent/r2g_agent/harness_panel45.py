"""Held-family enrollment and adaptive comparison. Host supplies pre-allocated task budgets."""
from __future__ import annotations

from statistics import median
from . import rsi_evidence as ev, harness_review38 as review


def enroll(panel, specs, *, excluded, history=(), budget=490):
    """Family/top/source checks happen before a job. No result-based substitutions."""
    ev.check(set(panel)=={'selection','holdout'} and all(type(v) is list and v for v in panel.values())
             and type(budget) is int and budget>0,'invalid split')
    order=panel['selection']+panel['holdout']
    ev.check(len(order)==len(specs)==len(set(order)) and set(order)==set(specs),'reused case')
    used={name.casefold() for name in excluded}
    files=set()
    for item in history:
        used.add(item['family'].casefold())
        files.update(item['hashes'])
    for case in order:
        s=specs[case]
        family=s['family'].casefold()
        ev.check(family and family not in used and s['design'].startswith(case+'__')
                 and case in panel[s['split']] and s['top'] and ev.number(s['period']) and s['period']>0
                 and s['hashes'] and all(type(d) is str and ev.HEX.fullmatch(d) for d in s['hashes'])
                 and not files.intersection(s['hashes']),'overlap or unbound design')
        used.add(family)
        files.update(s['hashes'])
    plan=dict(roles=panel,sources=specs,limit=budget,attempts=len(order))
    return dict(plan,digest=ev.digest(plan))


def group(rows, expected):
    ev.check(expected and len(set(expected))==len(expected)
             and len({r['family'] for r in rows})==len(rows) and
             len({r['case'] for r in rows})==len(rows) and all(r['case'] in expected for r in rows),
             'invalid pairing')
    def arm(k):
        return dict(seconds=sum(r['seconds'][k] for r in rows),cpu=sum(r['cpu'][k] for r in rows),
                    improved=sum(r['fixed'][k] for r in rows),closed=sum(r['closed'][k] for r in rows))
    b,e=arm(0),arm(1)
    missing=sorted(set(expected)-{r['case'] for r in rows})
    lost=[r['case'] for r in rows if r['risks'] or r['loss']]
    net=[(r['seconds'][0]-r['seconds'][1],r['case']) for r in rows]
    check=review._split(rows)
    wins=sum(r['improved'] for r in rows)
    coverage=0<b['improved']<len(rows)
    def at_order(label):
        paired=[r for r in rows if r['order']==label]
        return dict(n=len(paired),median=median(r['seconds'][1]/r['seconds'][0] for r in paired) if paired else None)
    return dict(B=b,E=e,n=len(rows),wins=wins,regressions=lost,missing=missing,
                same=sum(r['identical'] for r in rows),opportunity_coverage=coverage,
                missed=sum(r['fixed']==[True,False] for r in rows),
                rescued=sum(r['fixed']==[False,True] for r in rows),
                median_ratio=check['median_ratio'] if 'median_ratio' in check else
                       (median(r['seconds'][1]/r['seconds'][0] for r in rows) if rows else None),
                sensitivity_without_biggest_saving_s=(sum(v for v,_ in net)-max(net)[0] if len(net)>1 else None),
                removed_case=max(net)[1] if len(net)>1 else None,
                by_order={s:at_order(s) for s in ('BE','EB')},
                engineering=check,
                eligible_for_review=bool(not missing and not lost and coverage and check['passes']),
                production_authorized=False)
