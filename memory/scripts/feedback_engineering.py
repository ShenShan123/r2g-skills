"""Stage-only paired comparisons. These examples never enter the witness pool."""
from collections import defaultdict
from statistics import mean
import math

from feedback_sequences import edge, overlap

S = dict(op='slew', slew=10, cap=0)
T = dict(op='setup', margin=0)
M = dict(op='setup', margin=200)
JOINT = {'SS.setup', 'SS.slew'}


def features(state, observation):
    from feedback_planner import digest
    wns, tns, endpoints = state['deficits']['SS.setup']
    util=None
    if (observation and observation.get('status')=='MEASURED'
            and observation.get('layout')==state['layout'] and observation.get('endpoints')==endpoints
            and digest([observation.get('binding'),state['layout']])==state['state']):
        value=observation.get('utilization')
        if isinstance(value,(float,int)) and 0<value<1:
            util=value
    # Use dimensionless slack depth and distribution, not a module name.
    return dict(depth=wns/state['period_ps'], endpoints=endpoints, utilization=util,
                spread=tns/(endpoints*wns), slew=state['deficits'].get('SS.slew', [0])[0],
                edge=overlap(state, observation, 'SS.slew') if 'SS.slew' in state['deficits'] else None)


def similarity(a, b):
    distance = sum(abs(math.log(a[k]/b[k])) for k in ('depth','endpoints','spread'))
    if a.get('utilization') is not None and b.get('utilization') is not None:
        # Relative spare placement area. Never substitute it for the area budget.
        distance += 2*abs(math.log((1-a['utilization'])/(1-b['utilization'])))
    else:
        # Missing placement evidence must not outrank a close measurement.
        distance += math.log(2.)
    if a['slew']:
        distance += abs(math.log(a['slew']/b['slew']))
        # Unobserved physical relationships are neither matches nor mismatches.
        if a['edge'] is not None and b['edge'] is not None:
            distance += 2*abs(a['edge']-b['edge'])
    return math.exp(-distance/2)


def _prefix(state, past):
    # Only use a physically continuous two-step trajectory. An isolated first
    # edit may occur only if the host attested the complete settlement.
    if len(past)!=2:
        return None
    first, last = past
    if (edge(first,'output')!=edge(last,'parent') or last['output']!=state['state']
            or last['output_odb']!=state['layout'] or last['initial'] or first.get('branch_only')
            or last['after_checks']!=state['deficits'] or not first['initial']
            or first['after_checks']!=last['before_checks'] or set(first['signature'])!=JOINT):
        return None
    if last.get('branch_only'):
        if not last.get('compensated'):
            return None
    elif not all(e['measurement']['keep'] for e in past):
        return None
    return [first['action'],last['action']]


def _value(trial, headroom, available, price):
    # Unknown is missing outcome information with a real execution cost.
    if trial['steps']>available:
        return -1., 'too_long'
    cost=trial['seconds']/(price+trial['seconds'])
    if trial['outcome']=='UNKNOWN':
        return -cost/2, 'unknown'
    if trial['outcome']=='regression' or trial['peak']>headroom:
        return -(1+cost)/2, 'risk'
    # Do not credit following steps as guaranteed local actions.
    # If there is no follow-up budget, a partial gain leaves unresolved work.
    benefit = 1. if trial['outcome']=='clear' else trial['gain']/(2+int(trial['steps']==available))
    return benefit*(1-cost), 'measured'


def rank(state, ranked, examples, past, observation, headroom, remaining):
    """Attach relative preferences to the original menu, never change admission."""
    if not examples or not remaining:
        return None
    keys = set(state['deficits'])
    if keys==JOINT and not past and remaining>=2:
        prefix, pair = [], [S,T]
    elif keys=={'SS.setup'} and state['deficits']['SS.setup'][0]<=.01*state['period_ps']:
        prefix, pair = _prefix(state,past), [T,M]
        if prefix not in ([S,T],[T,S]):
            return None
    else:
        return None
    choices = [next((r for r in ranked if r['action']==a),None) for a in pair]
    if any(x is None for x in choices):
        return None
    live = features(state,observation)
    sources = defaultdict(list)
    for example in examples:
        if example['prefix']!=prefix:
            continue
        weight = similarity(live, example['features'])
        trials = example['pair']
        price = mean(x['seconds'] for x in trials)
        values = [(*_value(x,headroom,remaining,price),x['outcome']=='clear') for x in trials]
        if all(status=='unknown' for _,status,_ in values):
            # A shorter crash does not make one ordering better. Keep both
            # unknowns and the common mean cost in the paired comparison.
            penalty=mean(v for v,_,_ in values)
            values=[(penalty,'unknown',False)]*2
        sources[example['cluster']].append((weight,values,example['proof']))
    if not sources:
        return None
    # One contribution per origin. Shrink sparse, weak or conflicting data
    # toward neutral. Cost and outcome are compared on the same parent only.
    weights = [mean(w for w,_,_ in rows) for rows in sources.values()]
    mass = sum(weights)
    contrasts=[mean(w*(v[0][0]-v[1][0]) for w,v,_ in rows) for rows in sources.values()]
    full=sum(contrasts)/(1+mass)
    # Autonomous reordering uses only the part of the contrast that survives
    # removing any single origin. A conflicting source leaves the prior intact.
    bounds=[full]+[(sum(contrasts)-c)/(1+mass-w) for c,w in zip(contrasts,weights)]
    robust=max(0.,min(bounds)) if full>=0 else min(0.,max(bounds))
    for i,x in enumerate(choices):
        score = sum(mean(w*v[i][0] for w,v,_ in rows) for rows in sources.values())/(1+mass)
        negatives = sum(any(v[i][1]=='risk' for _,v,_ in rows)
                        for rows in sources.values())
        unknown = sum(any(v[i][1]=='unknown' for _,v,_ in rows) for rows in sources.values())
        clears = sum(any(v[i][1]=='measured' and v[i][2] for _,v,_ in rows) for rows in sources.values())
        x['engineering'] = dict(value=round(score,8), sources=len(sources), risk_sources=negatives,
                                unknown_sources=unknown,clear_sources=clears,prior=x['score'],advisory_only=True)
    for x,delta in zip(choices,(robust,-robust)):
        x['engineering']['local_adjustment']=round(delta,8)
        if x['sufficient'] and x['score']>0:
            x['score']*=math.exp(delta)
    from feedback_planner import digest
    ranked.sort(key=lambda x:(x['same_state_failed'],not x['sufficient'],-x['score'],
                              len(x['failures']),-len(x['support']),digest(x['action'])))
    return dict(features=live,prefix=prefix,contrast_range=[min(bounds),max(bounds)],
                evidence=[dict(weight=round(w,8),proof=h) for g in sorted(sources) for w,_,h in sources[g]])


def reference_value(e):
    """Prefer independently cleared, lower-risk evidence for optional advice."""
    if not e or e['sources']<2 or not e['clear_sources'] or e['value']<=0:
        return 0.
    # A clear already contributes to value. Do not let raw counts swamp
    # context similarity a second time.
    return e['value']/(1+(e['risk_sources']+.5*e['unknown_sources'])/e['sources'])


def suggestion(ranked):
    # The host may send one short reference, never an automatic trial.
    options=[]
    for x in ranked:
        e=x.get('engineering')
        if (x['action']['op']=='setup' and not x['same_state_failed']
                and not x.get('omit_reason') and reference_value(e)>0):
            options.append(x)
    if not options:
        return None
    x=max(options,key=lambda c:(bool(c.get('sufficient')),reference_value(c['engineering']),
                                -c['action']['margin']))
    e=x['engineering']
    # Unstable, risky advice is optional. Do not redirect the agent to a
    # weaker option merely because the preferred one cannot be recommended.
    if (e['unknown_sources'] or e['risk_sources']) and e.get('local_adjustment',0)<=0:
        return None
    return dict(action=x['action'],stage_only=True,clear_sources=e['clear_sources'],
                risk_sources=e['risk_sources'],unknown_sources=e['unknown_sources'],sources=e['sources'])
