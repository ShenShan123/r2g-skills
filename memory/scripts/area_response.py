"""Episode-local scheduling evidence. No success labels or execution grants."""
from engineering_pack import number


def placement_opportunity(budget, timing_driven, keep):
    """Discount observed GPL growth by downstream growth, once."""
    if not budget or timing_driven!='1' or keep not in ('',None):
        return 0.
    keys=('gross','excess','base_headroom','usable_proxy','downstream_growth')
    if not all(number(budget.get(k)) for k in keys):
        return 0.
    if (budget['base_headroom']<=0 or budget['excess']<=0 or
            not 0<budget['usable_proxy']<=budget['gross'] or budget['downstream_growth']<0):
        return 0.
    return min(1.,budget['usable_proxy']/budget['excess'])


def response(current, previous):
    """Compare only one-axis moves on identical pre-CTS inputs.

    A secant extrapolation to the last positive endpoint percentage is a
    scheduling proxy, never a physical bound. A poor projection returns
    control to the model instead of spending another delegated trial.
    """
    keys=('state','controls','netlist','placement','limit')
    if not all(current.get(k) for k in keys):
        return
    matches=[]
    for past in previous:
        if (past['step']>=current['step'] or past['run']==current['run']
                or any(past.get(k)!=current[k] for k in keys)
                or not all(number(p[k]) for p in (past,current) for k in ('scope','excess'))
                or min(past['excess'],current['excess'])<=0
                or not 1<=current['scope']<past['scope']<=100):
            continue
        matches.append(past)
    if not matches:
        return
    prior=max(matches,key=lambda x:x['step'])
    saved=prior['excess']-current['excess']
    gap=current['excess']
    proxy=max(0.,saved)*(current['scope']-1)/(prior['scope']-current['scope'])
    return dict(prior_run=prior['run'],prior_pct=prior['scope'],trial_pct=current['scope'],
                saved_um2=round(saved,2),remaining_um2=round(gap,2),
                extrapolated_um2=round(proxy,2),coverage=min(1.,proxy/gap),review_only=proxy<gap)


def placement_response(current, previous):
    """Only a matched GPL contrast is a measurement. A new scope is an analogy."""
    keys=('state','floorplan','netlist','common','limit')
    if not all(current.get(k) for k in keys) or current.get('keep')!='default':
        return
    eligible=[p for p in previous if p['step']<current['step'] and p['run']!=current['run']
              and all(p.get(k)==current[k] for k in keys) and number(p.get('scope'))]
    pairs=[(a,b) for a in eligible for b in eligible
           if a['keep']=='default' and b['keep']=='defer' and a['run']!=b['run']
           and a['step']<b['step'] and a['scope']==b['scope']]
    for a,b in sorted(pairs,key=lambda pair:pair[1]['step'],reverse=True):
        series=a['stages']
        if (not {'globalplace','cts','finish'}<=series.keys() or series.keys()!=b['stages'].keys()
                or not all(number(p[k]) for p in (a,b) for k in ('wns','tns'))
                or not all(len(v)==2 and all(number(n) for n in v)
                           for p in (a,b) for v in p['stages'].values())):
            continue
        delta={k:dict(area_um2=round(b['stages'][k][0]-v[0],3),
                      setup_ns=round(b['stages'][k][1]-v[1],6)) for k,v in series.items()}
        gross=-delta['globalplace']['area_um2']
        saved=-delta['finish']['area_um2']
        gap=current['stages']['finish'][0]-current['limit']
        if gap<=0:
            continue
        coverage=min(1.,max(0.,saved)/gap)
        regression=b['wns']<a['wns'] and b['tns']<a['tns']
        # Changed endpoint scope weakens the analogy. No veto or grant.
        relevance=1/(1+abs(current['scope']-a['scope'])/100)
        weight=1/(1+relevance*((1-coverage)+int(regression)))
        return dict(control=a['run'],trial=b['run'],scope=a['scope'],target_scope=current['scope'],
                    deltas=delta,saved_um2=saved,rebound_um2=round(gross-saved,3),
                    gap_um2=round(gap,3),coverage=coverage,weight=round(weight,5),
                    setup_worsened=regression,review_only=saved<=0 and regression)
