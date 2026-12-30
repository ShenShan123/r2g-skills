"""Earlier, read-only cost advice for a mixed physical repair.

Only compare the same platform, stage, cap and tool policy. Treat interruption
as a lower bound on cost. This module cannot block a repair or change its cap.
"""
from math import log
from .rsi_evidence import check,number,digest,HEX


def inputs(*, scope,family,identity,cells,implementation_s,signoff_s,left_s):
    check(type(cells) is int and cells>0 and type(family) is str and family.strip()
          and all(number(s) and s>0 for s in (implementation_s,signoff_s,left_s))
          and all(isinstance(k,str) and HEX.fullmatch(k) for k in (scope,identity)),
          "bad pre-repair data")
    return dict(scope=scope,family=family,identity=identity,cells=cells,
                implementation_s=implementation_s,signoff_s=signoff_s,left_s=left_s)


def observe(x,*,elapsed,deadline,delivered,receipt):
    inputs(**x)
    check(type(deadline) is bool and type(delivered) is bool and not (deadline and delivered)
          and number(elapsed) and elapsed>0 and HEX.fullmatch(receipt)
          and (not deadline or elapsed+5>=x['left_s']), "bad repair charge")
    data=dict(input=x,elapsed=elapsed,deadline=deadline,delivered=delivered,receipt=receipt)
    return dict(data,proof=digest(data))


def advise(x,history):
    """Require three costly precedents, no nearby completion within budget.
    Unobserved tail time on interrupted jobs is not imputed.
    """
    inputs(**x)
    seen=[{x['family']},{x['identity']},set()]
    rate=x['implementation_s']+x['signoff_s']
    matched=[]
    for r in history:
        old=r['input']
        check(r==observe(old,elapsed=r['elapsed'],deadline=r['deadline'],delivered=r['delivered'],
                         receipt=r['receipt']) and old['scope']==x['scope'],'non-comparable history')
        for ids,key in zip(seen,(old['family'],old['identity'],r['receipt'])):
            check(key not in ids,'overlapping cost observation')
            ids.add(key)
        price=old['implementation_s']+old['signoff_s']
        dist=abs(log(x['cells']/old['cells']))+abs(log(rate/price))
        if dist<=log(4):
            matched.append((dist,r['receipt'],r,price))
    neighbors=[]
    for dist,_,r,price in sorted(matched)[:5]:
        # Shrink extrapolation across sizes. A timeout can warn only when
        # the already-paid part alone would exhaust this design's window.
        scaled=r['elapsed']*max(.5,min(2.,rate/price))
        neighbors.append(dict(proof=r['proof'],scaled_observed_s=scaled,censored=r['deadline'],
                              fits=scaled<=x['left_s'],delivered=r['delivered']))
    risky=sum(not r['fits'] for r in neighbors)>=3 and not any(
        r['fits'] and not r['censored'] for r in neighbors)
    return dict(advisory_only=True,risk=risky,neighbors=neighbors,
                reason='three_expensive_precedents' if risky else 'insufficient_evidence',
                recommendation='price_shorter_scoped_action' if risky else 'keep_current_plan')
