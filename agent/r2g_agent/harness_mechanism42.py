"""Opt-in ASAP7 timing exploration. Predictions may purchase a branch, never accept it."""
from __future__ import annotations

from . import harness_forge as forge, harness_timing36 as timing, rsi_evidence as ev

PREFIX = 'path_v42_'
RULE = dict(schema='r2g-stage-42.1', platform='asap7', corner='RVT-FF', deep=8,
            fallback='R37', extra_probes=4, additional_routes=1, promotion=False)
VERSION = ev.digest(RULE)


def stage(parent, *, remaining_s):
    """Prefer fixing the source of a deep logic deficit over another pre-route ECO."""
    m = parent['metrics']
    ev.metrics(m)
    d = parent['diagnosis']
    e = d['evidence']
    if (not ev.number(remaining_s) or remaining_s < 270 or m['setup_tns'] >= 0
            or m['hold_tns'] or m['drc_violations'] or e.get('invalid')
            or d['mechanism'] == 'hold_risk'):
        return dict(action=None, reason='unqualified')
    if (d['mechanism']=='logic_depth' and (e.get('logic_depth') or 0) >= RULE['deep']
            and d['recommendation']['action']=='speed' and e.get('wire_fraction',1) <= .25):
        return dict(action='speed', reason='logic_depth', restart='synthesis')
    return dict(action='probe', reason=d['mechanism'], restart='4_cts')


def options(parent):
    """Cross two bounded actions on the same CTS snapshot, deduplicating known programs."""
    metrics = parent['metrics']
    known = set(timing.programs(metrics).values())
    # A keeps the slack margin small but repairs all endpoints, B resizes loaded nets.
    a = ['setup',1,100]
    b = ['buffer',min(15, max(1, round(-metrics['setup_wns']/4)))]
    result = {}
    for label, steps in (('A',[a]),('B',[b]),('AB',[a,b]),('BA',[b,a])):
        script = forge.tcl(forge.build(steps))
        if script not in known:
            result[PREFIX+label] = script
            known.add(script)
    return result


def interaction(parent, receipt):
    """Compare both orders with the best single, retaining nulls for unexecuted trials."""
    rows = {k:v for k,v in receipt['trials'].items() if v['rc']==0}
    ids = {v['program']:k for k,v in rows.items()}
    programs = options(parent)
    def seen(label):
        script = programs.get(PREFIX+label)
        if script is None and label=='A':
            script = forge.tcl(forge.build([['setup',1,100]]))
        return ids.get(timing.digest(script)) if script else None
    names = {k:seen(k) for k in ('A','B','AB','BA')}
    eligible = receipt['plan']['eligible']
    values = {k:eligible.get(v) for k,v in names.items()}
    singles = [v for k,v in eligible.items() if k not in (names['AB'],names['BA'])]
    return dict(scope='CTS only', authorized=False, observed=names, safe_gain=values,
                best_single=max(singles,default=None),
                delta={k:values[k]-max(singles) if values[k] is not None and singles
                       and all(names.values()) else None for k in ('AB','BA')})
