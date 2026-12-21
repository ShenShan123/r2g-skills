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
