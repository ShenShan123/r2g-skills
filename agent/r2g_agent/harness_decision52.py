"""Prequential, cross-family controller for a *second* physical repair.

The only votes come from earlier paid ON branches. Constraints, tool keys
and promotion decisions are outside of the generated action space.
"""
from __future__ import annotations
from math import ceil
from . import (harness_forge as forge, harness_learning51 as learn,
               harness_portfolio52 as port, harness_promotion as hp,
               harness_timing36 as timing, rsi_evidence as ev)
from .rsi_evidence import check

VERSION = 'asap7-125ps-rvt52.1'
COLD = ((1,1), (1,50))


def ticket(family, wave, original, physical, bill):
    """A physical candidate is a possible starting point even when it lost."""
    check(isinstance(family,str) and family.strip() and type(wave) is int and wave>=0,
          'bad source')
    check(ev.number(bill) and 0<bill<=5400, 'invalid shared repair bill')
    m=physical['metrics']
    hp._proof(original['metrics'])
    hp._proof(m)
    reused=original==physical
    if reused:
        check(not m['drc_violations'], 'cannot reuse dirty parent without repair')
    kept=reused or port.compare(original,original,physical)['accepted']
    gap='POST_GLOBAL_ROUTE_TCL' in port.targets(original['metrics'])['edits']
    # Padding and the gap-closing hook must never be stacked. Rebuild
    # the padding alternative without the hook from the same original.
    mode='pad' if gap else 'route'
    role='residual' if m['drc_violations'] else 'refine' if kept else 'rescue'
    # After the pilot, preserve a successful gap treatment during timing
    # search. Only a real physical residual justifies a padding rebuild.
    if gap and role!='residual' and wave>0:
        mode='route_gap'
    n=m['setup_violating_endpoints']
    shape=dict(endpoints=max(1,n),severity=max(.001,-m['setup_wns']),hold=m['hold_wns'],
               concentration=min(1.,m['setup_tns']/(n*m['setup_wns'])) if n else 0.,
               mechanism=physical['diagnosis']['mechanism'])
    return dict(family=family.casefold(),wave=wave,mode=mode,role=role,kept=kept,
                original=original['metrics']['gds'],layout=m['gds'],rtl=sorted(original['rtl'].values()),
                shape=shape,setup=n>0,closed=ev.closed(m) and kept,spent=bill)


def neighbors(case, history):
    used={case['family']}
    layouts={case['original'],case['layout']}
    rtl=set(case['rtl'])
    rows=[]
    for r in history:
        prev=r['ticket']
        check(r['version']==VERSION and r['side']=='ON' and
              r['proof']==ev.digest({k:v for k,v in r.items() if k!='proof'}) and
              prev['family'] not in used and 0<=prev['wave']<case['wave'] and
              not layouts.intersection((prev['layout'],prev['original'])) and not rtl.intersection(prev['rtl'])
              and ev.HEX.fullmatch(r['evidence']) and type(r['won']) is bool and
              ev.number(r['cpu']) and r['cpu']>0 and ev.number(r['seconds']) and r['seconds']>0 and
              r['kind'] in ('signed','negative_screen') and (not r['won'] or r['kind']=='signed'),
              'duplicate, unpaid, future or unverified history')
        used.add(prev['family'])
        layouts.update((prev['layout'],prev['original']))
        rtl.update(prev['rtl'])
        if case['mode']==prev['mode']:
            d=learn.distance(case['shape'],prev['shape'])
            rows.append(dict(r,distance=d,same=prev['role']==case['role']))
    return sorted(rows,key=lambda r:(not r['same'],r['distance'],r['proof']))[:8]


def proposal(case, history):
    """Two anchors and a single local or transferred candidate."""
    past=neighbors(case, history)
    x=case['shape']
    pct=min(90,max(3,ceil(100*x['concentration'])))
    margin=max(1,min(8,ceil(.04*x['severity'])))
    similar=[r for r in past if r['same'] and r['distance']<=3]
    reason='local'
    wins=[r for r in similar if r['won']]
    if wins:
        margin,pct=wins[0]['knobs']
        reason='prior_winner'
        if (margin,pct) in COLD:
            pct=max(2,min(100,ceil((pct+100*x['concentration'])/2)))
    elif len(similar)>=2:
        reason='protect_paths'
        if any(any(k.startswith(('hold','drc')) for k in r['risks']) for r in similar):
            margin,pct=1, min(10,max(2,pct//4))
        else:
            margin,pct=min(8,margin+1),max(2,pct//2)
    if (margin,pct) in COLD:pct+=1
    keys=(*COLD,(margin,pct))
    return dict(reason=reason,history=ev.digest(history),neighbors=[r['proof'] for r in past],
                programs={learn._id(m,p):forge.build([['setup',m,p]]) for m,p in keys})


def plan(case,history,offer,probes,*,extend_second=False):
    """Never price a local loss positively. Compare only non-dominated probes."""
    expected=set(offer['programs'])
    if extend_second and probes.get('m1_p50',{}).get('seconds',0.)>=90:
        expected={'m1_p1','m1_p50'}
    check(offer==proposal(case,history) and set(probes)==expected,'wrong probe bank')
    prior=neighbors(case,history)
    scores={}
    reference=None
    for key,row in probes.items():
        text=forge.tcl(offer['programs'][key])
        check(row['program']==timing.digest(text), 'different hook')
        if row['rc']!=0:continue
        a,b=row['before'],row['after']
        check(timing.measure(row['raw'])==dict(before=a,after=b),'probe mismatch')
        if reference is None:reference=(row['source'],a)
        check(reference==(row['source'],a), 'not the same CTS')
        if any(b[k]<min(0.,a[k]) for k in learn.KEYS) or a['setup_tns']>=0 or a['setup_wns']>=0:
            continue
        g=1-b['setup_tns']/a['setup_tns']
        w=1-min(0,b['setup_wns'])/a['setup_wns']
        scores[key]=dict(gain=g,worst=w,value=.8*g+.2*w)
    front=[k for k,s in scores.items() if not any(t['gain']>=s['gain'] and t['worst']>=s['worst']
                 and (t['gain']>s['gain'] or t['worst']>s['worst']) for t in scores.values())]
    # Deterministic tie-break favouring a smaller intervention.
    best=max(front,key=lambda k:(scores[k]['value'],-offer['programs'][k]['steps'][0][2],k),default=None)
    decision=dict(selected=best,reason='local_frontier',scores=scores,front=sorted(front),refs=[])
    if case['closed'] or not case['setup']:
        return dict(decision,selected=None,reason='already_closed_or_no_setup')
    if not reference:
        return dict(decision,selected=None,reason='unavailable_probes')
    if best is None:
        if case['mode']=='pad' and case['role']=='residual':
            # Pure physical recovery is still possible. No unmeasured timing hook.
            best='pad_only'
            decision.update(selected=best,reason='physical_fallback')
        else:
            return dict(decision,reason='no_safe_estimate')
    # Abstentions need repeated evidence on the very same action.
    # A different OFF action is not an audit of the skipped proposal.
    peers=[r for r in prior if r['same'] and r['distance']<=3.5]
    weak=best=='pad_only' or max(scores[best]['gain'],scores[best]['worst'])<.02
    knobs=offer['programs'][best]['steps'][0][1:] if best!='pad_only' else None
    exact=[r for r in peers if r['knobs']==knobs and r.get('lead',1)<.02]
    misses=[r for r in exact if not r['won'] and r.get('incremental_cpu',0)>=30]
    if weak and len(misses)>=2 and not any(r['won'] for r in peers):
        decision.update(selected=None,declined=best,reason='repeated_costly_miss',
                        refs=[r['proof'] for r in misses])
    return decision


def feedback(case, arm, *, original=None, physical=None):
    """Never infer a failure from a timeout, a missing deck or a skipped action."""
    check(arm['side']=='ON','no control feedback')
    x=arm.get('trial')
    if not x or arm.get('error') or x.get('error') or not x.get('restored'):return None
    from . import harness_audit52 as audit
    check(original is not None and physical is not None, 'source snapshots required')
    audit.trial(original,physical,case,arm)
    check(x['proof']==ev.digest({k:v for k,v in x.items() if k!='proof'}) and
          x['ticket']==ev.digest(case) and x['action']==arm['plan']['selected'], 'unbound trial')
    if x['verified']:
        check(x['signed']['run']==x['candidate']['run'] and x['audit']['ok'], 'unverified candidate')
        kind='signed'
    elif x['screened'] and x['screen']['risks'] and not x['accepted']:
        kind='negative_screen'
    else:return None
    if x['action']=='pad_only':return None
    prog=arm['proposal']['programs'][x['action']]
    check(x['hook']==timing.digest(forge.tcl(prog)), 'different program')
    data=dict(version=VERSION,side='ON',ticket=case,evidence=x['proof'],kind=kind,
              won=x['accepted'],knobs=prog['steps'][0][1:],risks=x['risks'],cpu=arm['cpu'],seconds=arm['seconds'])
    s=arm['plan']['scores'][x['action']]
    data.update(lead=max(s['gain'],s['worst']),
                incremental_cpu=sum(r['cpu'] for r in arm['commands'][len(arm['probes']):]))
    return dict(data,proof=ev.digest(data))
