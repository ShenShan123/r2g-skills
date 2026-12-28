"""Measured feedback and memory routing for multi-check GRT trials.

The book has no authority. The host binds every observation to physical files,
provides the allowed menu on each step, and separately authorizes a trial.
All prices below are dimensionless preferences, not conversion to money.
"""
import hashlib
import json
import math
from collections import defaultdict
from statistics import mean, median
import feedback_sequences as sequences
import feedback_engineering

CORNERS = ('SS', 'FF')


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, allow_nan=False).encode()).hexdigest()


def check(ok, why):
    if not ok:
        raise ValueError(why)


def finite(x):
    return type(x) in (float, int) and math.isfinite(x) and abs(x) < 1e20


def read_state(row):
    """Never allow missing view, unconstrained timing, or stale counters to look clean."""
    check(row['status']=='MEASURED' and set(row['metrics'])==set(CORNERS), 'unmeasured')
    check(row['placement_ok'] is True and type(row['area_ok']) is bool, 'unchecked envelope')
    check(type(row['period_ps']) is int and row['period_ps']>0, 'clock')
    check(row['binding'] and row['odb_sha256'], 'unbound state')
    deficits={}
    for c in CORNERS:
        m=row['metrics'][c]
        for family in ('slew','cap'):
            count=m[family]
            check(type(count) is int and count>=0,'invalid count')
            if count:
                deficits[c+'.'+family]=[count]
        for family in ('setup','hold'):
            w,t,n=[m[family+s] for s in ('_ps','_tns_ps','_count')]
            check(finite(w) and finite(t) and type(n) is int and n>=0 and t<=0
                  and (n>0)==(w<0)==(t<0),'inconsistent slack')
            if n:
                deficits[c+'.'+family]=[-w,-t,n]
        check(finite(m['rounded_area_um2']) and m['rounded_area_um2']>0,'invalid area')
    area=row['metrics']['SS']['rounded_area_um2']
    check(row['metrics']['FF']['rounded_area_um2']==area,'area differs by view')
    return dict(state=digest([row['binding'],row['odb_sha256']]), layout=row['odb_sha256'], deficits=deficits,
                area=area, area_ok=row['area_ok'],period_ps=row['period_ps'])


def ratio(current, base):
    if not current:
        return 0.
    check(len(current)==len(base),'different check')
    return mean(a/b for a,b in zip(current,base))


def residual(initial, state):
    """Report remaining *initial* failures separately from magnitude or new violations."""
    b=initial['deficits']
    a=state['deficits']
    return dict(remaining=sorted(a.keys() & b.keys()),new=sorted(a.keys()-b.keys()),
                fraction=len(a.keys() & b.keys())/len(b) if b else None,
                severity=mean(ratio(a.get(k),b[k]) for k in b) if b else None)


def transition(initial, current, trial):
    """Compare to the retained state, using a fixed original denominator throughout."""
    start,pre,post=map(read_state,(initial,current,trial))
    check(initial['binding']==current['binding']==trial['binding']
          and start['period_ps']==pre['period_ps']==post['period_ps'] and pre['area_ok']
          and trial['parent_sha256']==current['odb_sha256'], 'wrong parent or constraints')
    check(pre['deficits'] and pre['deficits'].keys()<=start['deficits'].keys(),'invalid parent')
    a,b=pre['deficits'],post['deficits']
    new=sorted(b.keys()-a.keys())
    cleared=sorted(a.keys()-b.keys())
    losses=[k for k in sorted(a.keys() & b.keys()) if any(y>x for x,y in zip(a[k],b[k]))]
    before,after=residual(start,pre),residual(start,post)
    gain=before['severity']-after['severity']
    if new or not post['area_ok']:
        code='regression'
    elif not b:
        code='clear'
    elif gain< -1e-9:
        code='regression'
    elif gain<=1e-9:
        code='no_progress'
    elif losses:
        # Never let count reductions hide a deeper worst timing deficit.
        # Mixed progress may be retained only within the original failure
        # envelope and with an explicit target for the following step.
        safe=all(len(b[k])==3 and b[k][0]<=a[k][0]
                 and all(x<=baseline for x,baseline in zip(b[k],start['deficits'][k]))
                 for k in losses)
        code='partial_tradeoff' if safe else 'regression'
    else:
        code='partial'
    keep=code in ('clear','partial','partial_tradeoff')
    return dict(outcome=code,keep=keep,cleared=cleared,new=new,worsened=losses,
                benefit=round(gain,9),attempted=after,current=after if keep else before,
                compensation=losses if keep else [],area_delta=post['area']-pre['area'])


def signature(state):
    return tuple(sorted(state['deficits']))


def make_fact(group,scope,origin,parent,trial,proof):
    """Record measured executions including rejected ones. No unknown as zero."""
    check(group and scope and proof and trial.get('action'), 'unbound evidence')
    result=transition(origin,parent,trial)
    a,b=read_state(parent),read_state(trial)
    cost=trial['cost']['wall_s']
    check(finite(cost) and cost>0,'missing execution cost')
    return dict(group=group,scope=scope,parent=a['state'],output=b['state'],proof=proof,
                parent_odb=a['layout'],output_odb=b['layout'],
                initial=a['state']==read_state(origin)['state'] and parent.get('parent_sha256') is None,
                before_checks=a['deficits'],after_checks=b['deficits'],
                signature=list(signature(a)),action=trial['action'],measurement=result,
                gain_by_check={k:1-ratio(b['deficits'].get(k),d) for k,d in a['deficits'].items()},
                demand={k:d[0]/a['period_ps'] if len(d)==3 else d[0] for k,d in a['deficits'].items()},
                area_growth=(b['area']-a['area'])/a['area'],wall_s=cost,
                strict='UNKNOWN',execution_authority=False)


def witnesses(pool, group, scope):
    """Split before ranking. Deduplicate physical copies without hiding distinct edits."""
    seen={}
    evidence={}
    owners={}
    for r in pool:
        if r['scope']!=scope:
            continue
        check(r['group'] and r['proof'] and r['execution_authority'] is False,'bad source')
        # An executor binding includes local paths. Copies may acquire a new
        # binding, but cannot constitute independent observations.
        for key in ('parent','output','parent_odb','output_odb'):
            check(r.get(key) and owners.setdefault(r[key],r['group'])==r['group'],
                  'layout has two sources')
        check(evidence.setdefault(r['proof'],r)==r,'conflicting proof')
        check(finite(r['wall_s']) and r['wall_s']>0 and finite(r['area_growth']),'invalid cost')
        if r['group']==group:
            continue
        key=(r['group'],r['parent'],digest(r['action']),r['output'])
        if key in seen:
            old=seen[key]
            check(old['measurement']==r['measurement'] and old['signature']==r['signature']
                  and old['gain_by_check']==r['gain_by_check'] and old['demand']==r['demand']
                  and old['area_growth']==r['area_growth']
                  and all(old.get(k)==r.get(k) for k in ('initial','before_checks','after_checks'))
                  and old.get('branch_only',False)==r.get('branch_only',False)
                  and old.get('compensated')==r.get('compensated'),'conflicting evidence')
            if old['wall_s']<r['wall_s']:
                seen[key]=r
            continue
        seen[key]=r
    return list(seen.values())


def proposals(state, actions, facts, past, *, headroom, compensation=()):
    """Price one measured step and show linked successors for inspection.

    All scores are advisory. Exact action support, current eligibility and authority
    are checked independently. No historic failure can ban a model choice.
    """
    check(finite(headroom) and headroom>=0,'unmeasured headroom')
    active=state['deficits']
    if not active:
        return []
    relevant=[x for x in facts if not x.get('branch_only') and active.keys() & set(x['signature'])]
    prices=[x['wall_s'] for x in relevant]
    common_price=median(prices) if prices else 1.
    # Only observed successors from the same group and measured parent.
    links=defaultdict(list)
    for item in facts:
        links[item['group'],item['parent']].append(item)
    prev=sequences.previous(state,past)
    applicable=list(sequences.matches(state,facts,past))
    ranking=[]
    for action in actions:
        hit=[r for r in applicable if r['action']==action]
        match=hit or [r for r in relevant if r['action']==action]
        groups=defaultdict(list)
        for r in match:
            groups[r['group']].append(r)
        successes,negative=[],[]
        tradeoffs=defaultdict(set)
        targets=defaultdict(set)
        values=[]
        unpriced=[]
        for group,rows in groups.items():
            prices_in_group=[]
            gains_in_group=[]
            if all(r['measurement']['keep'] for r in rows):
                successes.append(group)
            else:
                negative.append(group)
            for r in rows:
                # A lower aggregate residual can hide a violated guard.
                # Compare independent groups, never the number of copies.
                m=r['measurement']
                if m['outcome']=='regression' and tuple(r['signature'])==signature(state):
                    for worse in (active.keys() & set(m['worsened'])) | set(m['new']):
                        for cleared in active.keys() & set(m['cleared']):
                            tradeoffs[worse,cleared].add(group)
                weights={k:1+int(k in compensation) for k in active}
                def gain(x):
                    return sum(weights[k]*max(-1.,x['gain_by_check'].get(k,0)) for k in active)/sum(weights.values())
                # Price the excess against the available envelope, not against
                # the edit's own growth. One percent is a scale floor only.
                risk=(int(not r['measurement']['keep'])+
                      max(0.,r['area_growth']-headroom)/max(.01,headroom))
                drift=[]
                for k,d in active.items():
                    need=d[0]/state['period_ps'] if len(d)==3 else d[0]
                    observed=r['demand'].get(k)
                    drift.append(min(observed,need)/max(observed,need) if observed else 0)
                score=(gain(r)-risk)*mean(drift)
                if score>0 and r['measurement']['keep']:
                    future=links.get((group,r['output']),[])
                    steps=[]
                    for q in future:
                        if (sequences.linked(r,q) and q['measurement']['keep']
                                and q['action']!=action and q['output']!=r['parent']):
                            credit=sum(weights[k]*max(0.,1-r['gain_by_check'].get(k,0))
                                       *q['gain_by_check'].get(k,0) for k in active)/sum(weights.values())
                            if credit>0:
                                steps.append((credit/(1+q['wall_s']/common_price),q))
                    if steps:
                        _,q=max(steps,key=lambda v:v[0])
                        # Historical successor for inspection only. Execution
                        # value is costed once over the reachable sequence.
                        targets[digest(q['action']),tuple(q['signature'])].add(group)
                gains_in_group.append(score)
                prices_in_group.append(score/(1+r['wall_s']/common_price))
            values.append(mean(prices_in_group))
            unpriced.append(mean(gains_in_group))
        failed=[e for e in past if not sequences.retained(e)]
        here=[e for e in failed if e['parent']==state['state']]
        repeated=any(e['action']==action for e in here)
        similar=sum(e['action']['op']==action['op'] and set(e['signature'])&active.keys()!=set()
                    for e in failed)
        # Downweight related failures. Keep all options available to the agent.
        value=median(values) if values else 0.
        repeated_partial=bool(prev and action==prev['action'] and not hit)
        score=value/(1+similar+int(repeated_partial)) if value>0 else value
        # Attenuate an apparent gain according to the strongest measured
        # conflict for the current checks. A tie gives a risk-only card.
        guards=[dict(protect=k,cleared=c,groups=sorted(gs))
                for (k,c),gs in sorted(tradeoffs.items())]
        downside=max((len(z['groups']) for z in guards),default=0)
        guard_factor=(max(0,len(successes)-downside)/(len(successes)+downside)
                      if downside else 1.)
        if score>0:
            score*=guard_factor
        supported=bool(hit) and len(successes)>=2 and not repeated and score>0
        successor=max(targets,key=lambda k:len(targets[k])) if targets else None
        ranking.append(dict(action=action,exact=bool(hit),support=sorted(successes),
                 failures=sorted(negative),same_state_failed=repeated,related_failures=similar,
                 prior_partial_without_repeat_evidence=repeated_partial,
                 score=score,sufficient=supported,tradeoffs=guards,
                 sequence_gain=median(unpriced) if unpriced else 0.,
                 evidence_factor=guard_factor/(1+similar+int(repeated_partial)),
                 forecast=(next(x['action'] for x in facts if digest(x['action'])==successor[0])
                           if successor and len(targets[successor])>=2 else None)))
    return sorted(ranking,key=lambda r:(r['same_state_failed'],-r['score'],len(r['failures']),
                                        -len(r['support']),digest(r['action'])))


def independent(state, pool, past, group, scope):
    layouts={state['layout']} | {x[k] for x in past for k in ('parent_odb','output_odb')}
    return [r for r in witnesses(pool,group,scope)
            if not layouts.intersection((r['parent_odb'],r['output_odb']))]


def recovery_menu(state, isolated, actions, pool, past, *, group, scope, headroom, authorize):
    """Only previously evidenced follow-ups, never relabel a rejected trial as kept."""
    mid=read_state(isolated)
    if not mid['area_ok'] or not mid['deficits'] or not past:
        return []
    last=past[-1]
    if (last.get('branch_only') or last['group']!=group or last['scope']!=scope
            or isolated.get('parent_sha256')!=state['layout']
            or last['parent_odb']!=state['layout'] or last['output_odb']!=mid['layout']
            or digest([isolated['binding'],state['layout']])!=state['state']
            or last['parent']!=state['state'] or last['output']!=mid['state']
            or last['action']!=isolated['action'] or last['measurement']['keep']):
        return []
    facts=independent(state,pool,past,group,scope)
    compatible=[r for r in sequences.matches(state,facts,past[:-1])
                if r['action']==last['action']]
    by_source=defaultdict(list)
    for q in facts:
        if tuple(q['signature'])==signature(mid) and any(
                sequences.linked(r,q) or sequences.branch_linked(r,q) for r in compatible):
            by_source[q['group']].append(q)
    permitted=[]
    for a in actions:
        if any(x['parent']==mid['state'] and x['action']==a for x in past):
            continue
        positives=[]
        for group_id, rows in by_source.items():
            examples=[q for q in rows if q['action']==a]
            if examples and all(sequences.retained(q) and q['area_growth']<=headroom
                                and q['gain_by_check'].get('SS.setup',0)>0 for q in examples):
                positives.append(group_id)
        if len(positives)>=2 and authorize(a,mid) is True:
            permitted.append(a)
    return permitted


def decide(state, actions, pool, past, *, group, scope, headroom, arm,
           authorize, online_left, local_left, compensation=(), targets=None, observation=None,
           engineering=()):
    """Choose on every new physical state. Never auto-execute a forecast."""
    check(arm in ('TEHM','RECIPE','R2G') and group and scope, 'missing binding')
    check(state['area_ok'] is True, 'invalid initial state')
    check(type(local_left) is int and local_left>=0 and type(online_left) is int
          and 0<=online_left<=3,'invalid allowance')
    if not state['deficits']:
        return dict(route='stop',reason='stage_clear')
    candidates=[] if arm=='R2G' else independent(state,pool,past,group,scope)
    ranked=proposals(state,actions,candidates,past,headroom=headroom,compensation=compensation)
    if arm=='TEHM' and observation is not None:
        sequences.rerank(state,actions,candidates,past,ranked,observation=observation,
                         remaining=local_left,headroom=headroom)
    diagnostics={}
    if arm=='TEHM' and engineering:
        trace=feedback_engineering.rank(state,ranked,engineering,past,observation,headroom,local_left)
        if trace:
            diagnostics['engineering']=trace
    if arm=='RECIPE':
        # Matched DEV ablation: exact lookup, a fixed ordering by independent
        # positive support, ties by the common menu. No forecast or risk ranking.
        rank={digest(a):i for i,a in enumerate(actions)}
        ranked.sort(key=lambda x:(-len(x['support']),rank[digest(x['action'])]))
    # Explain omissions without pruning the agent's allowed parameter choices.
    # Exact, measured cross-effects may qualify even for an indirect target.
    for x in ranked:
        e=x.get('engineering')
        prefix=diagnostics.get('engineering',{}).get('prefix')
        reference=bool(prefix and feedback_engineering.reference_value(e)>0)
        if x['same_state_failed']:
            x['omit_reason']='already_tried_here'
        elif x['prior_partial_without_repeat_evidence']:
            # A paired third-step result on the *same order* may inform
            # advice about a repeat, but is never an execution witness.
            if reference and e['clear_sources']>=2 and not e['risk_sources']:
                x['local_omit_reason']='no_repeat_evidence'
            else:
                x['omit_reason']='no_repeat_evidence'
        elif (targets and not x['exact'] and
              state['deficits'].keys().isdisjoint(targets(x['action']))):
            x['omit_reason']='incidental_effect_only'
        elif not x['support']:
            if reference and not x['failures']:
                x['local_omit_reason']='no_positive_source'
            else:
                x['omit_reason']='no_positive_source'
        elif arm=='TEHM' and x['score']<=0:
            x['omit_reason']='expected_gain_insufficient'
    review=warning=None
    for x in ranked:
        if (arm=='TEHM' and x['tradeoffs'] and warning is None
                and x.get('omit_reason') in ('no_positive_source','expected_gain_insufficient')):
            warning=max(x['tradeoffs'],key=lambda z:len(z['groups']))
        if 'omit_reason' in x or 'local_omit_reason' in x:
            continue
        valid=x['exact'] and len(x['support'])>=2
        if (local_left>0 and valid and (arm=='RECIPE' or x['sufficient'])
                and authorize(x['action'],state) is True):
            return dict(route='local',action=x['action'],state=state['state'],ranking=ranked,**diagnostics)
        if arm=='TEHM' and review is None and x['support'] and x['score']>0:
            review=x
    advice=(feedback_engineering.suggestion(ranked)
            if not review and not warning and diagnostics.get('engineering',{}).get('prefix') else None)
    if not online_left:
        if advice:
            diagnostics['engineering']['unissued_reference']=advice
        return dict(route='stop',reason='online_limit',ranking=ranked,**diagnostics)
    if advice:
        return dict(route='assisted',ranking=ranked,hint=advice,**diagnostics)
    if review:
        return dict(route='assisted',ranking=ranked,**diagnostics,
                    hint=dict(action=review['action'],independent_gains=len(review['support']),
                              negative_groups=len(review['failures']),same_failures=review['exact']))
    if warning:
        return dict(route='assisted',ranking=ranked,**diagnostics,
                    hint=dict(protect=[warning['protect']],historical_tradeoff=[warning['cleared']]))
    return dict(route='solve',ranking=ranked,**diagnostics)
