"""DEV estimates for complete, physically linked repair sequences.

Never issue an execution grant. A hypothesis about shared wiring can only
reorder trials that passed the original admission check. Prices are historical
tool wall seconds, not a prediction of total tokens or signoff success.
"""
from collections import defaultdict
from statistics import mean, median


def edge(row, side):
    return row['scope'], row['group'], row[side], row[side+'_odb']


def retained(row):
    """A scratch edge may disagree with the verified two-step verdict in either direction."""
    if row.get('branch_only'):
        return row.get('compensated') is True
    return row['measurement']['keep']


def previous(state, past):
    """Find the retained predecessor even across later rejected or invalid proposals."""
    return next((e for e in reversed(past) if e['output']==state['state'] and retained(e)),None)


def _pair_digest(first, follow):
    from feedback_planner import digest
    return digest([first,{k:v for k,v in follow.items() if k!='settlement_pair'}])


def settlement_view(first, follow, settlement):
    """Host calls after settle and retained-layout verification. Raw facts stay immutable.

    The digest protects the association in the derived journal, not authority.
    A copied marker alone is insufficient to use a branch as a donor.
    """
    from feedback_planner import check
    keep=settlement['keep']
    check(type(keep) is bool and keep==(settlement['reason']=='compensated')
          and (not keep or settlement['measurement']['keep'] is True)
          and follow.get('branch_only') is True and not first.get('branch_only')
          and edge(first,'output')==edge(follow,'parent')
          and first['after_checks']==follow['before_checks'], 'invalid compensated chain')
    row=dict(follow,compensated=keep)
    row['settlement_pair']=_pair_digest(first,row)
    return row


def branch_linked(a,b):
    """Only for recovery matching, never for ordinary retained successors."""
    return (not a.get('branch_only') and b.get('branch_only') is True
            and b.get('initial') is False and type(b.get('compensated')) is bool
            and a['measurement']['keep'] is False and not a['measurement']['new']
            and a['measurement']['worsened']==['SS.setup']
            and a['action']['op']=='slew' and b['action']['op']=='setup'
            and a['after_checks']==b['before_checks'] and edge(a,'output')==edge(b,'parent')
            and b.get('settlement_pair')==_pair_digest(a,b))


def linked(a,b):
    """A rejected layout is not a retained predecessor."""
    return (not a.get('branch_only') and not b.get('branch_only')
            and b.get('initial') is False and a.get('after_checks')==b.get('before_checks')
            and edge(a,'output')==edge(b,'parent') and a['measurement']['keep']
            and not a['measurement']['new'] and a['measurement']['outcome']!='clear'
            and set(b['signature'])==set(a['signature'])-set(a['measurement']['cleared']))


def matches(state, facts, past):
    """Require the same incoming operation, physical source and open checks."""
    signature=sorted(state['deficits'])
    prev=previous(state,past)
    if prev is not None and prev.get('branch_only'):
        # No single-edge donor describes the retained compound predecessor.
        return
    incoming=defaultdict(list)
    for row in facts:
        incoming[edge(row,'output')].append(row)
    for row in facts:
        if sorted(row['signature'])!=signature or row.get('branch_only'):
            continue
        parents=incoming[edge(row,'parent')]
        if prev is None:
            if row.get('initial') is True and not parents:
                yield row
        elif any(linked(p,row)
                and p['action']==prev['action'] and p['signature']==prev['signature']
                for p in parents):
            yield row


def sequences(first, by_parent, allowed, remaining, seen=()):
    trace=seen+(first,)
    if remaining>1 and first['measurement']['keep'] and first['measurement']['outcome']!='clear':
        visited={r['parent_odb'] for r in trace}|{first['output_odb']}
        following=[q for q in by_parent[edge(first,'output')] if q['action'] in allowed
                   and q['output_odb'] not in visited and linked(first,q)]
        if following:
            for q in following:
                yield from sequences(q,by_parent,allowed,remaining-1,trace)
            return
    yield trace


def estimate(seq, unit_price, headroom):
    # Failed edits cost real seconds. Do not turn an incomplete prefix
    # into cheap completion: reserve one typical edit per unresolved check.
    from feedback_planner import ratio
    baseline=seq[0]['before_checks']
    retained=baseline
    size=peak=1.
    for r in seq:
        size*=1+r['area_growth']
        peak=max(peak,size)
        if r['measurement']['keep']:
            retained=r['after_checks']
    left={k:ratio(retained.get(k),v) for k,v in baseline.items()}
    spent=sum(r['wall_s'] for r in seq)
    clear=seq[-1]['measurement']['outcome']=='clear' and seq[-1]['measurement']['keep']
    reserve=0 if clear else max(1,sum(v>0 for v in left.values()))*unit_price
    return dict(spent=spent,tail=reserve,price=spent+reserve,
                gain=max(0.,1-mean(left.values())),clear=int(clear),
                over=int(peak-1>headroom+1e-9))


def overlap(state, obs, kind):
    """Score only measured violations on the path. Keep shared nets/drivers as diagnostics."""
    if not isinstance(obs,dict) or obs.get('status')!='MEASURED' or 'SS.setup' not in state['deficits']:
        return None
    from feedback_planner import digest
    try:
        n=state['deficits']['SS.setup'][2]
        if (not n or type(obs['endpoints']) is not int or obs['endpoints']!=n or obs['layout']!=state['layout']
                or digest([obs['binding'],obs['layout']])!=state['state']):
            return None
        counts=obs['checks'][kind]
        def lower(field):
            val=counts[field]
            if val=='UNKNOWN':
                val=counts.get(field+'_min',0)
            if type(val) is not int or not 0<=val<=n:
                raise ValueError('invalid count')
            return val
        pins,direct,indirect=map(lower,('pins','edge','indirect'))
        if direct>pins or pins+indirect>n or (counts.get('edge')=='UNKNOWN' and not direct):
            return None
        return direct/n
    except (ValueError,KeyError,TypeError):
        return None


def _summary(traces, unit, headroom):
    # Each source contributes one vote, including negative and incomplete paths.
    by_group=defaultdict(list)
    orders={}
    for seq in traces:
        group=seq[0]['group']
        by_group[group].append(estimate(seq,unit,headroom))
        if all(r['measurement']['keep'] for r in seq):
            from feedback_planner import digest
            route=[r['action'] for r in seq]
            record=orders.setdefault(digest(route),dict(actions=route,groups=set(),complete=set()))
            record['groups'].add(group)
            if seq[-1]['measurement']['outcome']=='clear':
                record['complete'].add(group)
    def balanced(key):
        return mean(mean(s[key] for s in rows) for rows in by_group.values())
    return dict(groups=len(by_group),observed_s=round(balanced('spent'),6),
                tail_estimate_s=round(balanced('tail'),6),
                completion_estimate_s=round(balanced('price'),6),
                clear_share=round(balanced('clear'),6),retained_gain=round(balanced('gain'),6),
                area_risk=round(balanced('over'),6),
                orders=[dict(actions=x['actions'],groups=len(x['groups']),
                             complete_groups=len(x['complete'])) for _,x in sorted(orders.items())])


def _joint(state, obs, rows):
    # Require actual cross-check improvements from two sources, including
    # complete removal of the electrical fault. A pin alone is not a remedy.
    best=None
    for kind in sorted({'SS.slew','SS.cap'} & state['deficits'].keys()):
        align=overlap(state,obs,kind)
        if align is None:
            continue
        groups=defaultdict(list)
        for r in rows:
            m=r['measurement']
            groups[r['group']].append(m['keep'] and kind in m['cleared']
                                     and r['gain_by_check'].get('SS.setup',0)>0)
        support=sum(all(v) for v in groups.values())
        # Only the additional timing check gets credit; never double-count
        # two electrical symptoms on the same timing path.
        extra=(align*support/len(groups)/len(state['deficits']) if support>=2 else 0.)
        if best is None or extra>best['bonus']:
            best=dict(checks=[kind,'SS.setup'],overlap=round(align,6),joint_gain_groups=support,
                      bonus=round(extra,8),status='hypothesis')
    return best


def project(traces, unit, headroom):
    """Price prefixes supportable by local memory, without authorizing a rollout.

    Condition every future edge on the entire action and open-check prefix.
    If a donor took a step that lacks independent support, its result is still
    in the historical report. The projected path stops and prices the unresolved
    tail. A later observed state must still pass the normal planner and host.
    """
    from feedback_planner import digest
    votes=defaultdict(lambda:defaultdict(list))
    def keys(seq):
        return [digest([(r['signature'],r['action']) for r in seq[:j+1]])
                for j in range(1,len(seq))]
    for seq in traces:
        for j,key in enumerate(keys(seq),1):
            row=seq[j]
            valid=(row['measurement']['keep'] and row['measurement']['benefit']>0
                   and not estimate(seq[:j+1],unit,headroom)['over'])
            votes[key][row['group']].append(valid)
    supported={key for key,groups in votes.items() if sum(all(v) for v in groups.values())>=2}
    prefixes={}
    blocked=set()
    observed=defaultdict(set)
    available=defaultdict(set)
    for seq in traces:
        first=seq[0]
        if first['measurement']['keep']:
            # A measured continuation that cannot clear the support gate
            # requires an agent decision. No observation is not a failure.
            if len(seq)>1 or first['measurement']['outcome']=='clear':
                observed[first['group']].add(first['proof'])
            if (first['measurement']['outcome']=='clear' or
                    (len(seq)>1 and keys(seq)[0] in supported and seq[1]['measurement']['keep']
                     and not estimate(seq[:2],unit,headroom)['over'])):
                available[first['group']].add(first['proof'])
        end=len(seq)
        for j,key in enumerate(keys(seq),1):
            if key not in supported:
                end=j
                blocked.add(key)
                break
        prefix=seq[:end]
        prefixes[tuple(r['proof'] for r in prefix)]=prefix
    gains=defaultdict(list)
    for prefix in prefixes.values():
        initial=estimate(prefix[:1],unit,headroom)
        final=estimate(prefix,unit,headroom)
        # The full reachable price below already includes the suffix.
        delta=max(0.,final['gain']-initial['gain']) if not final['over'] else 0.
        gains[prefix[0]['group']].append(delta)
    result=_summary(list(prefixes.values()),unit,headroom)
    # Count each IP once. Smooth a blocked branch with one neutral
    # observation. Unlike tail price, this measures evidence availability,
    # not time, and a repeated trajectory cannot amplify it.
    blocked_mass=sum(1-len(available[g])/len(roots) for g,roots in observed.items())
    result.update(marginal=round(mean(mean(v) for v in gains.values()),8),
                  continuation_groups=len(observed), blocked_mass=blocked_mass,
                  continuation_factor=1-blocked_mass/(1+len(observed)),
                  unsupported_suffixes=len(blocked))
    return result


def rerank(state, actions, facts, past, ranked, *, observation, remaining, headroom):
    from feedback_planner import digest
    if not remaining or not facts:
        return
    by_parent=defaultdict(list)
    for r in facts:
        by_parent[edge(r,'parent')].append(r)
    entry=[r for r in matches(state,facts,past) if r['action'] in actions]
    if not entry:
        return
    unit=median(r['wall_s'] for r in entry)
    for option in ranked:
        rows=[r for r in entry if r['action']==option['action']]
        if not rows or not option['sufficient']:
            continue
        traces=[chain for r in rows for chain in sequences(r,by_parent,actions,remaining)]
        projection=project(traces,unit,headroom)
        joint=_joint(state,observation,rows)
        option.update(sequence=_summary(traces,unit,headroom),reachable=projection,
                      joint=joint,prior_score=option['score'])
        # A simultaneous repair and a later repair can address the same
        # leftover check. Credit the larger opportunity, never sum them.
        extra=max(joint['bonus'] if joint else 0.,projection['marginal'])
        # Start with the unpriced first edge. Charge full trajectory time
        # once and attenuate all opportunities by the same evidence guards.
        benefit=min(1.,max(0.,option['sequence_gain'])+extra)*option['evidence_factor']
        cost=1+projection['completion_estimate_s']/unit
        option['score']=benefit/(cost*(1+projection['area_risk']))
    # Only compare continuation evidence when there is a genuine local
    # alternative. No change to eligibility or a final, single edit.
    paths=[x for x in ranked if 'reachable' in x]
    if remaining>1 and any(x['reachable']['continuation_groups']>=2 and
                           x['reachable']['blocked_mass']==0 for x in paths):
        for x in paths:
            x['before_continuation']=x['score']
            x['score']*=x['reachable']['continuation_factor']
    # Advice-only candidates retain their one-step scale. Never compare it
    # directly to the completion-adjusted score of an executable candidate.
    ranked.sort(key=lambda x:(x['same_state_failed'],not x['sufficient'],-x['score'],len(x['failures']),
                              -len(x['support']),digest(x['action'])))
