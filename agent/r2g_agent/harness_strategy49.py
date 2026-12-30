"""Costed research policies. No deployment privileges or signoff overrides."""
from __future__ import annotations
from math import log1p,exp,fsum
from . import rsi_evidence as ev

VERSION='r2g-49.1'
STRATA=('upper','one_layer','several_layers','few_errors','many_errors','hold_tight','hold_room','long_paths')
def ticket(tag,source,parent,calls):
    if parent is None:return None
    m=parent['metrics']
    ev.metrics(m)
    drc=m['drc_violations']
    if m['lvs']!='clean' or m['hold_tns'] or (not drc and not m['setup_tns']):return None
    charges=[x for x in calls if x['stage'] in ('flow','signoff')]
    ev.check(charges and charges[0]['stage']=='flow' and charges[-1]['stage']=='signoff'
             and all(x['wall']>0 for x in charges),'unpriced starting point')
    rules=sorted(k for k,v in m['drc_rules'].items() if v)
    layers=sorted(set(k.split('.')[0] for k in rules))
    upper=bool(layers) and set(layers)<=set(('M5','M6','M7'))
    severity=-m['setup_tns']/max(m['setup_violating_endpoints'],1)
    return dict(case=tag,family=source['family'],sources=sorted(set(parent['rtl'].values())),
        original=ev.digest(parent),cost=fsum(x['wall'] for x in charges),
        symptom='mixed' if drc and m['setup_tns'] else 'physical' if drc else 'timing',
        ceiling=(.45 if drc else 0)+(.55 if m['setup_tns'] else 0),
        count=drc,rules=rules,layers=layers,upper=upper,mechanism=parent['diagnosis']['mechanism'],
        severity=severity,wns=-m['setup_wns'],hold=m['hold_wns'],
        endpoints=m['setup_violating_endpoints'],area=m['area'])


def member(x,scope):
    if x is None or not x['upper']:return False
    return {'upper':True,'one_layer':len(x['layers'])==1,'several_layers':len(x['layers'])>1,
            'few_errors':x['count']<=2,'many_errors':x['count']>2,
            'hold_tight':x['hold']<1,'hold_room':x['hold']>=1,'long_paths':x['severity']>50}[scope]


def observation(x,decision,digest):
    ev.check(decision['verified'] and isinstance(decision['accepted'],bool) and ev.HEX.fullmatch(digest)
             and all(ev.number(decision[k]) and decision[k]>=0 for k in ('seconds','cpu','gain'))
             and decision['accepted']==(decision['gain']>0),'unverified payment')
    d=dict(input=x,hit=decision['accepted'],seconds=decision['seconds'],cpu=decision['cpu'],
           gain=decision['gain'],result=digest)
    return dict(d,proof=ev.digest(d))


def risk(x,memory):
    """Local success and cost estimates with smoothing for rare mechanisms."""
    seen={x['family']}
    files=set(x['sources'])
    selected=[]
    for row in memory:
        old=row['input']
        ev.check(row['proof']==ev.digest({k:v for k,v in row.items() if k!='proof'})
                and old['family'] not in seen and not files.intersection(old['sources']),
                'leaked family or altered observation')
        seen.add(old['family'])
        files.update(old['sources'])
        if old['symptom']!=x['symptom']:continue
        a=set(x['rules']);b=set(old['rules'])
        dist=(len(a^b)/max(1,len(a|b))+.6*(old['mechanism']!=x['mechanism'])
              +.4*abs(log1p(x['count'])-log1p(old['count']))
              +.45*abs(log1p(x['area'])-log1p(old['area']))
              +.35*abs(log1p(x['severity'])-log1p(old['severity']))
              +.6*((old['hold']<1)!=(x['hold']<1)))
        selected.append((dist,row))
    near=[(exp(-d),y) for d,y in sorted(selected,key=lambda z:z[0])[:5]]
    mass=fsum(w for w,_ in near)
    p=(1+fsum(w*r['hit'] for w,r in near))/(2+mass)
    ratio=(2+fsum(w*r['seconds']/r['input']['cost'] for w,r in near))/(2+mass)
    price=x['cost']*ratio
    return dict(probability=p,price=price,priority=p*x['ceiling']/price,
          neighbors=[r['proof'] for _,r in near],effective_mass=mass,
          stop=len(near)>=3 and mass>=1. and p<.35 and not any(r['hit'] for w,r in near[:3]))


def vote(x,model,has_recipe):
    if x is None:return None
    estimate=risk(x,model['memory'])
    rule=model['rule']
    use=bool(has_recipe and rule and member(x,rule['scope']))
    effective=estimate['priority']
    if use:effective*=rule['multiplier']
    card=dict(input=x,forecast=estimate,recipe=use,score=effective,
              fixed=x['ceiling']/x['cost'],version=VERSION,model=ev.digest(model),production=False)
    return dict(card,proof=ev.digest(card))


def select(votes,method,slots=4):
    """At most 'slots' decisions, ties in enrollment order."""
    ev.check(method in ('fixed','risk','adaptive','verified') and type(slots)==int and slots>=0,
             'invalid allocation')
    choices=[]
    ids=set()
    for v in votes:
        t=v['input']['case']
        ev.check(t not in ids and v['model']==votes[0]['model'] and v['proof']==ev.digest(
             {k:r for k,r in v.items() if k!='proof'}),'mixed or forged ranking')
        ids.add(t)
        use=method=='verified' and v['recipe']
        if method in ('adaptive','verified') and v['forecast']['stop'] and not use:continue
        score=v['fixed'] if method=='fixed' else v['score'] if use else v['forecast']['priority']
        choices.append((score,t,'eco' if use else 'default'))
    return {t:k for score,t,k in sorted(choices,key=lambda z:-z[0])[:slots]}
