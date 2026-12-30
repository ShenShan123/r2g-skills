"""One optional paid synthesis hint for a shadow ranking study.

A hit authorizes no physical result. A warning is calibrated against subsequent
route screens and signed gains. Comparisons retain a no-probe control.
"""
from __future__ import annotations
from . import harness_signoff64 as policy, rsi_evidence as ev
from .rsi_evidence import check

def warning(base, measurement, *, period, key):
    """Detect large expansions or marginal PPA pressure at the same period."""
    check(key in policy.KEYS and measurement['key']==key and base['key']=='fa_none0_map9_b1_c'
          and measurement['tag']==base['tag'] and base['period']==period==measurement['period']
          and ev.number(period) and period>0,'probe mismatch')
    if base['status']!='ok' or measurement['status']!='ok':
        return 'unknown'
    ratios=[]
    for name in ('area','power','leak'):
        x,y=base['after'][name],measurement['after'][name]
        if not all(ev.number(v) and 0<v<1.e12 for v in (x,y)):return 'unknown'
        ratios.append(y/x)
    if max(ratios)>1.25:return 'severe'
    return 'pressure' if max(ratios)>1.05 else 'normal'


def observe(history, family, key, signal, result):
    """Append only a verified paid outcome or an explicit abstention."""
    check(type(family) is str and bool(family) and key in policy.KEYS and
          signal in ('severe','pressure','normal','unknown') and
          all(r['family']!=family for r in history),'duplicate or invalid advisory')
    if result is not None:
        check(result['status'] in policy.STATUSES and ev.number(result['cpu_s']) and result['cpu_s']>0
              and (result['status']=='accepted')==(bool(result['gain']))
              and (result['status'] in policy.SIGNED)==(result['gain'] is not None),
              'inadmissible advisory evidence')
    history.append(dict(family=family,key=key,signal=signal,paid=result))


def advise(history, current, key, signal):
    check(key in policy.KEYS and signal in ('severe','pressure','normal','unknown')
          and all(r['family']!=current for r in history),'invalid preflight decision')
    # No veto on a missing, unbound or successful measurement. Never turn a
    # tooling outage into new evidence against a class of mappings.
    if signal not in ('severe','pressure'):return 'pass_through'
    common=[r for r in history if r['signal']==signal]
    usable=[r['paid'] for r in common if r['paid'] is not None and r['paid']['status']!='failed']
    window=usable[-4:]
    if any(a['status']=='accepted' for a in window):return 'protected'
    count=1 if signal=='severe' else 2
    if len(window)<count or sum(a['cpu_s'] for a in window)<500:return 'learn'
    if len(common)>=2 and all(r['paid'] is None for r in common[-2:]):return 'sentinel'
    return 'save'
