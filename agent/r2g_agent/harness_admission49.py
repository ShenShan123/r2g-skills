"""Derive, independently challenge, then retain or discard one conditional recipe."""
from __future__ import annotations
from math import fsum
from . import harness_strategy49 as strategy,rsi_evidence as ev


def cases(rows):
    """Only measured siblings. No reward for a missing or censored action."""
    return [dict(ticket=r['input'],ordinary=r['default'],proposal=r['alternatives']['eco'])
            for r in rows if 'eco' in r['alternatives']]


def score(pairs,scope):
    eligible=[p for p in pairs if strategy.member(p['ticket'],scope)]
    source=[r['ticket']['case'] for r in eligible]
    ev.check(len(set(source))==len(source),'duplicate design in validation')
    missing=[t for t,p in zip(source,eligible) if not all(p[k]['verified'] for k in ('ordinary','proposal'))]
    lost=[t for t,p in zip(source,eligible) if p['ordinary']['accepted'] and (
        not p['proposal']['accepted'] or p['proposal']['gain']<p['ordinary']['gain']
        or p['ordinary']['timing_closed'] and not p['proposal']['timing_closed'])]
    wins=[t for t,p in zip(source,eligible) if p['proposal']['accepted']]
    adds=[t for t,p in zip(source,eligible) if p['proposal']['accepted'] and not p['ordinary']['accepted']]
    diff={k:fsum(x['proposal'][k]-x['ordinary'][k] for x in eligible) for k in ('gain','cpu','seconds')}
    net=diff['gain']-(max(0,diff['cpu'])+max(0,diff['seconds']))/3600.
    tie=diff['gain']==0 and diff['cpu']<0 and diff['seconds']<0
    return dict(scope=scope,source=source,wins=wins,adds=adds,lost=lost,missing=missing,delta=diff,net=net,
                qualifies=bool(wins and not lost and not missing and (net>0 or tie)))


def generate(rows):
    variants=[score(cases(rows),scope) for scope in strategy.STRATA]
    best=max((x for x in variants if x['qualifies']),
        key=lambda x:(len(x['adds']),-x['delta']['cpu']-x['delta']['seconds'],len(x['source'])),default=None)
    proposal=None if not best else dict(scope=best['scope'],multiplier=1+len(best['adds'])/(len(best['source'])+2))
    return dict(cards=variants,proposal=proposal,development=[x['family'] for x in rows],
                evidence=ev.digest(rows),production=False)


def challenge(rows,draft):
    """Never refit on the validation set. A rejection cannot switch to runner-up."""
    ev.check(not set(draft['development']).intersection(x['family'] for x in rows),'reused family')
    rule=draft['proposal']
    result=score(cases(rows),rule['scope']) if rule else None
    admitted=rule if result and result['qualifies'] else None
    return dict(rule=admitted,verdict='retain' if admitted else 'rollback' if rule else 'no_eligible_proposal',
                verification=result,stamp=ev.digest(rows),production=False)
