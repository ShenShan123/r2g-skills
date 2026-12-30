"""Costed test-before-update replay of bounded reviewer edits on a purchased branch panel.

The proposal interface receives only a paid decision prefix. The oracle has a
separate interface. Unread arms remain unknown to both proposer and learner.
No selector is allowed to edit the grading function or displace an incumbent.
"""
from __future__ import annotations
from collections import defaultdict
from math import fsum
from . import rsi_evidence as ev

KINDS = ('single', 'search', 'frozen', 'fixed', 'adaptive')
STATES = ('tradeoff','unproductive','uncertain','retained')
SCHEMA = 'r2g-reviewer-46.1'


def prefix(*, family, source, state, first_s, improved, reserve_s, budget_s):
    ev.check(type(family) is str and family and type(source) is str and source and
             state in STATES and type(improved) is bool and (state=='retained')==improved
             and all(ev.number(x) and x>0 for x in (first_s,reserve_s,budget_s))
             and first_s<=budget_s, 'invalid paid prefix')
    return dict(family=family,source=source,state=state,first_s=first_s,improved=improved,
                reserve_s=reserve_s,budget_s=budget_s)


def propose(p, memory, *, method):
    """One bounded hypothesis. A successful audit after abstention reinstates the default."""
    p=prefix(**p)
    ev.check(method in KINDS and all(x['family']!=p['family'] for x in memory),'invalid policy or family reuse')
    ready=p['budget_s']-p['first_s']>=p['reserve_s']
    active=method!='single' and ready and not p['improved']
    trigger='unchanged' if active else 'disabled_or_no_budget'
    support=[x for x in memory if x['bought'] and
             (method=='fixed' or method=='adaptive' and x['state']==p['state'])]
    # Frozen planner encodes the human hypothesis from the discrepancy between TNS and WNS.
    if active and method=='frozen' and p['state']!='tradeoff':
        active=False
        trigger='conflict_only'
    # The fixed proposer generalizes failed edits over all mechanisms within a stream.
    # Adaptive uses the observed outcomes of previous proposals in the same failure state.
    elif active and method in ('fixed','adaptive'):
        min_support=2
        failures=sum(not x['rescued'] for x in support)
        avg=fsum(x['extra_s'] for x in support)/len(support) if support else 0.
        if len(support)>=min_support and failures==len(support) and avg>0:
            # Periodic measurements cost the same as ordinary ones; no unpaid feedback.
            related=[x for x in memory if not x['first_won'] and
                     (method!='adaptive' or x['state']==p['state'])]
            active=len(related)%4==3
            trigger='paid_audit' if active else 'repeated_null'
    return dict(schema=SCHEMA,method=method,state=p['state'],buy=active,reason=trigger,
                supporting=len(support),expected='additional_safe_gain' if active else 'retain',
                predicted_cost_s=fsum(x['extra_s'] for x in support)/len(support) if support else None,
                evidence=[x['receipt'] for x in support],promotion_authorized=False)


def run(stream, oracle, *, method, batch_size=2):
    """All decisions in one batch are fixed before any new feedback is revealed."""
    items=[prefix(**p) for p in stream]
    ev.check(items and type(batch_size) is int and batch_size>0 and
             len({x['family'] for x in items})==len(items) and
             len({x['source'] for x in items})==len(items),'empty or duplicated stream')
    history=[]
    previous=None
    for i in range(0,len(items),batch_size):
        actions=[(x,propose(x,history,method=method)) for x in items[i:i+batch_size]]
        for p,action in actions:
            result=None
            if action['buy']:
                result=oracle(p['source'])
                ev.check(result['source']==p['source'] and result['family']==p['family']
                         and type(result['rescued']) is bool and ev.number(result['extra_s'])
                         and 0<result['extra_s']<=p['reserve_s']+.05
                         and ev.number(result['gain']) and result['gain']>=0
                         and (result['gain']>0)==result['rescued']
                         and result.get('verified') is True and type(result['receipt']) is str
                         and ev.HEX.fullmatch(result['receipt']) and
                         all(x['receipt']!=result['receipt'] for x in history),'unverified additional action')
            row=dict(batch=i//batch_size+1,family=p['family'],source=p['source'],state=p['state'],
                     proposal=action,first_won=p['improved'],first_s=p['first_s'],bought=action['buy'],
                     extra_s=result['extra_s'] if result else 0,
                     rescued=result['rescued'] if result else None,gain=result['gain'] if result else None,
                     receipt=result['receipt'] if result else None,previous=previous)
            previous=ev.digest(row)
            history.append(row)
    return dict(method=method,head=previous,history=history,summary=summarize(history))


def summarize(rows):
    extras=[x for x in rows if x['bought']]
    safe=sum(x['first_won'] or bool(x['rescued']) for x in rows)
    spent=fsum(x['first_s']+x['extra_s'] for x in rows)
    return dict(tasks=len(rows),safe=safe,extra_actions=len(extras),rescued=sum(x['rescued'] for x in extras),
                no_change=sum(not x['rescued'] for x in extras),seconds=spent,
                extra_s=fsum(x['extra_s'] for x in extras),extra_gain=fsum(x['gain'] for x in extras),
                improvements_per_1000_s=1000*safe/spent if spent>0 else None)


def evaluate(panels):
    """A sealed search panel can audit a replay. Those audit records never enter its past."""
    known=set()
    results={}
    for label,pairs in panels.items():
        ev.check(pairs and all(p['family'] not in known for p,_ in pairs),'streams overlap')
        known.update(p['family'] for p,_ in pairs)
        index={p['source']:v for p,v in pairs}
        stream=[p for p,_ in pairs]
        runs={k:run(stream,index.__getitem__,method=k) for k in KINDS}
        reference=runs['search']['history']
        for name,trial in runs.items():
            trial['missed']=[b['source'] for a,b in zip(trial['history'],reference)
                             if b['rescued'] and not a['rescued']]
            trial['audit_only_s']=fsum(b['extra_s'] for a,b in zip(trial['history'],reference)
                                       if b['bought'] and not a['bought'])
            by_batch=defaultdict(list)
            for x in trial['history']:by_batch[x['batch']].append(x)
            trial['curve']=[summarize(v) for v in by_batch.values()]
        results[label]=runs
    ev.check(results,'no measurement stream')
    # These are previously inspected development data. A result here never publishes itself.
    return dict(streams=results, production_authorized=False, update='defer',
                reason='historical and development replay only',
                totals={k:summarize([r for trial in results.values() for r in trial[k]['history']])
                        for k in KINDS})


def revise(past):
    """Learn prohibitions from *paid audits* of decisions, not from unobserved alternatives."""
    bans=defaultdict(list)
    ev.check(past['streams'], 'missing audited streams')
    for label,runs in past['streams'].items():
        for method in ('adaptive','search'):
            log=runs[method]
            chain=None
            ev.check(log['method']==method and log['history'] and
                     log['summary']==summarize(log['history']), 'inconsistent study summary')
            for i,event in enumerate(log['history']):
                ev.check(event['previous']==chain and event['batch']==i//2+1
                         and event['proposal']['method']==method
                         and event['bought']==event['proposal']['buy'], 'broken audit chain')
                chain=ev.digest(event)
            ev.check(chain==log['head'],'stale audit head')
        candidates=runs['adaptive']['history']
        references=runs['search']['history']
        ev.check(len(candidates)==len(references),'missing audit')
        for trial,audit in zip(candidates,references):
            ev.check(trial['source']==audit['source'] and trial['state']==audit['state']
                     and trial['first_s']==audit['first_s'] and trial['family']==audit['family'],
                     'mismatched prefix')
            if trial['bought']:
                ev.check(audit['bought'] and all(trial[k]==audit[k] for k in
                         ('extra_s','gain','rescued','receipt')), 'different purchased outcomes')
            if not trial['bought'] and audit['rescued']:
                ev.check(audit['bought'] and audit['extra_s']>0 and audit['receipt'] and
                         trial['proposal']['reason']=='repeated_null','invalid audit')
                bans[trial['state']].append({'stream':label,'source':trial['source'],
                                             'receipt':audit['receipt'],'audit_s':audit['extra_s']})
    edit=dict(schema=SCHEMA,layer='optimizer',parent='adaptive',errors=dict(bans),
              scope='experimental advisory only',minimum_families=3,production_authorized=False)
    return dict(edit,digest=ev.digest(edit))


def reassess(panel, patch, *, expected):
    """Second generation: no omission on sparse evidence or known costly errors.

    Retrospective ranking remains visible. Actual permission to skip would need a
    separate independent review, which this module is not authorized to grant.
    """
    rule={k:v for k,v in patch.items() if k!='digest'}
    ev.check(ev.digest(rule)==patch['digest']==expected and not patch['production_authorized']
             and patch['schema']==SCHEMA and patch['minimum_families']>=3,'unbound edit')
    panel=list(panel)
    # Validate the entire paid stream and bind receipts before learning. Use
    # run() to preserve the original two-family decision boundary.
    lookup={p['source']:result for p,result in panel}
    paid=run([p for p,_ in panel],lookup.__getitem__,method='search')
    rows=[]; audit_only=0.
    for i,(pre,_) in enumerate(panel):
        prior=rows[:i//2*2]
        action=propose(pre,prior,method='adaptive')
        decision='preserve'
        if action['reason']=='repeated_null':
            if pre['state'] in patch['errors']:
                decision='known_miss'
            elif action['supporting']<patch['minimum_families']:
                decision='insufficient_evidence'
            else:
                decision='rank_later_only'
        # Reranking within a single opportunity confers no savings. Buy every
        # eligible comparison with the same cap as search to check opportunity cost.
        evaluated=paid['history'][i]
        if evaluated['bought'] and not action['buy']:
            audit_only+=evaluated['extra_s']
        # Label the search history separately. The revised proposal is advice,
        # never an invented observation for an unpurchased branch.
        row={k:v for k,v in evaluated.items() if k!='previous'}
        rows.append(dict(row,proposal=action,decision=decision))
    return dict(rows=rows,summary=summarize(rows),audit_subset_s=audit_only,skip_authorized=False,
                paid_head=paid['head'])
