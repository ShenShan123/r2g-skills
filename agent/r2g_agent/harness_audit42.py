"""Offline review of R42 sealed receipts. No execution or promotion authority."""
from __future__ import annotations

from . import (harness_joint as joint, harness_mechanism42 as planner, harness_probe36 as probe,
               harness_physical as ph, harness_review38 as review, harness_rsi38 as rsi,
               harness_reuse33 as cache, harness_timing36 as timing, rsi_evidence as ev)


def _panel(parent, receipt, seconds):
    ids = receipt['manifest']
    ctx = ids['context']
    trials = receipt['trials']
    known = timing.programs(parent['metrics'])
    extra = planner.options(parent)
    required = (set(known)-{'sizing'}) | set(extra)
    ev.check(receipt.get('cross42') == planner.VERSION and not receipt.get('evolution')
             and not receipt['denied'] and required <= trials.keys()
             and ids['schema']=='r2g-checkpoint-33-v1' and ctx['stage']=='4_cts'
             and ctx['sdc']==ids['files']['4_cts.sdc']==parent['applied']
             and ctx['sources']==parent['rtl'] and ctx['options']==dict(platform='asap7',run=parent['run'])
             and ctx['tools']==dict(openroad=ph.TOOLS['binary'],kit=timing.digest(probe.KIT))
             and rsi._hash(ids['files']['4_cts.odb']), 'incomplete or stale R42 panel')
    for name,row in trials.items():
        ev.check(row['rc']==0 and ev.number(row['seconds']) and row['seconds']>0
                 and row['source']==cache.digest(ids) and rsi._hash(row['program'])
                 and (name in required or name.startswith('path_') and not name.startswith(('path_v42_', 'path_v38_'))),
                 'unknown or unpaid probe')
    ev.check(sum(t['seconds'] for t in trials.values()) <= seconds+.02,'unpaid panel')
    ev.check(receipt['interaction42']==planner.interaction(parent,receipt),'changed order effect')


def compare(old, new, *, version):
    """Verify comparison using the signed parent, all paid actions, and retained results."""
    ev.check(version==planner.VERSION==new['version'] and old['family']==new['family']
             and new['limit']==old['limit'] and {old['ordinal'],new['ordinal']}=={0,1}
             and all(ev.number(new[k]) and new[k]>0 for k in ('seconds','cpu','limit','start'))
             and new['seconds']<=new['limit'], 'unbound R42 pair')
    first,second=sorted((old,new),key=lambda t:t['ordinal'])
    ev.check(first['start']+first['seconds']<=second['start']+.03,'overlapping arms')
    a = review._audit(old, rsi.BASE)
    left, right = old['record'],new['record']
    root = left['original']
    ev.check(root == right['original'] == left['physical'] == right['physical'], 'different parents')
    b = review.selected(right)
    panel = right.get('cts_trials')
    before = left.get('cts_trials')
    if panel:
        _panel(root,panel,new['seconds'])
        rows = panel['trials']
        ev.check(before and before['manifest']==panel['manifest']
                 and set(rows)-set(planner.options(root))==set(before['trials'])
                 and all(t['program']==rows[k]['program'] and t['before']==rows[k]['before']
                         for k,t in before['trials'].items()),'unmatched control or probe scope')
        # The signed native worker binds existing path-specific Tcl to the path report.
        # Crossed programs are regenerated here. Check the ranking including older path controls.
        generic = timing.programs(root['metrics'])
        extra = planner.options(root)
        planned = timing.choose(root['metrics'], {k:t for k,t in rows.items() if k in generic or k in extra},
                                targets=extra)
        eligible = dict(planned.get('eligible',{}))
        eligible.update({k:g for k,g in before['plan'].get('eligible',{}).items()
                         if k not in generic})
        for k in set(before['trials'])-set(generic):
            ev.check(rows[k]['after']==before['trials'][k]['after'],'path control changed')
        direct = [k for k in eligible if not k.endswith('_hold')]
        winner = max(direct or eligible, key=lambda k:(eligible[k],not k.startswith('path_'),
                      k!='pin_first',k=='light',not k.startswith('path_v38_'),k),default=None)
        plan=panel['plan']
        ev.check(plan.get('eligible',{})==eligible and plan['selection']==winner
                 and plan.get('gain')==eligible.get(winner)
                 and (right.get('refinement')==winner or
                      (winner is None and right.get('refinement')=='residual'
                       and right.get('route_feedback',{}).get('margin_ps')))
                 and bool(right.get('refinement'))==(right['timing_outcome']!='not_attempted'),
                 'changed probe winner')
    elif right.get('action')=='speed':
        ev.check(right['stage42']==planner.stage(root,remaining_s=new['limit'])
                 and right['stage42']['action']=='speed' and right['reason']=='deep_logic_recovery'
                 and right['timing_outcome']!='not_attempted','unqualified resynthesis')
    else:
        ev.check(not before and right['timing_outcome']=='not_attempted','missing R42 panel')
    ref,best=a['metrics'],b['metrics']
    r = joint._violations(ref,best)
    if a['strict'] and not b['strict']:
        r.append('lost_strict')
    g0,g1=[ev.grade(root['metrics'],m) for m in (ref,best)]
    ev.check(g0 is not None and g1 is not None,'incomplete grade')
    same=all(best[k]==v for k,v in ref.items() if k not in ('gds','report')) and a['strict']==b['strict']
    return dict(family=old['family'], version=version, paired=True, receipt=ev.digest([old,new]),
                risks=sorted(set(r)), loss=g1<g0, improved=g1>g0 and not r, identical=same,
                active=bool(panel or right.get('stage42')), control=g0,score=g1,delta=g1-g0,
                seconds=[old['seconds'],new['seconds']],cpu=[old['cpu'],new['cpu']])
