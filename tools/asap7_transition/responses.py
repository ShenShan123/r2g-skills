"""Leave one origin out. Never uses a predicted parent for the second action."""
from collections import Counter
from statistics import mean
from math import isclose
from extract import HERE,OLD,read,check,risk,study,export,csvread

VIEWS={'all':study.ALL,'context':study.CONTEXT,'lean':(
    'depth','overlap','critical_max_fanout','peak_slew_excess_ratio','area_headroom_pct','utilization')}
OUTCOMES=('wns','tns','count','slew','area','seconds')


def weighted_median(train):
    sizes=Counter(t['origin'] for t in train)
    mass=0.
    # A flat interval of optimal medians is resolved at the lower endpoint,
    # consistent with the archived sanity report.
    for r in sorted(train,key=lambda t:t['value']):
        mass+=1/sizes[r['origin']]
        if mass+1e-10>=len(sizes)/2:
            return r['value']
    raise ValueError('no weighted median')


def to_samples(part,target):
    return [dict(key=t['key'],origin=t['origin'],value=t['y'][target],fit=True,x=study.model_inputs(t))
            for t in part if t['y'].get(target) is not None]


def evaluate(part,target,fields):
    train=to_samples(part,target)
    if not train:
        return []
    points=risk.evaluate(train,fields,intervals=True)
    for p in points:
        check(p['origin'] not in p['train_origins'] and p['prediction'] is not None,'unsupported')
        sources=[x for x in train if x['origin']!=p['origin']]
        p['median']=weighted_median(sources)
        p['zero']=0.
        t=next(r for r in part if r['key']==p['key'])
        if target in ('slew','count'):
            p['clear']=1.
        if target=='tns':
            p['clear']=t['x']['tns_per_endpoint']
        if target=='wns' and t['x']['setup_count']>0:
            p['clear']=t['x']['depth']
        p['train_origins']='|'.join(p['train_origins'])
    return points


def summary(rows):
    def error(k):
        return risk.balanced([r['origin'] for r in rows],[abs(p['value']-p[k]) for p in rows])
    errors={k:error(k) for k in ('constant','median','zero','clear','prediction')
            if all(k in x for x in rows)}
    best=min(('constant','median','zero'),key=errors.get)
    stronger=min([best]+(['clear'] if 'clear' in errors else []),key=errors.get)
    def skill(k):
        return 1-errors['prediction']/errors[k] if errors[k]>1e-12 else None
    finite=[r for r in rows if r['low'] is not None]
    return dict(n=len(rows),origins=len(set(p['origin'] for p in rows)),
            distinct=len(set(p['value'] for p in rows)),**errors,best=best,skill=skill(best),
            strongest=stronger,skill_plus=skill(stronger),finite=len(finite),
            covered=sum(p['low']<=p['value']<=p['high'] for p in finite),
            excludes_zero=sum(p['low']>0 or p['high']<0 for p in finite))


def run():
    data=read(HERE/'attempts.json')
    records=[]
    verification=[]
    for stage in ('S','T','ST','TS'):
        part=[r for r in data if r['stage']==stage and r['policy_reachable']]
        for target in OUTCOMES:
            for view,fields in VIEWS.items():
                rows=evaluate(part,target,fields)
                if not rows:
                    continue
                label=dict(stage=stage,target=target,view=view)
                records.extend({**label,**r} for r in rows)
                verification.append(dict(**label,**summary(rows)))
    baseline=read(OLD/'diagnostic/sanity.json')
    metrics=read(OLD/'diagnostic/summary.json')
    for r in verification:
        if r['stage']=='S' and r['target'] in ('tns','wns','area','seconds') and r['view']=='all':
            k={'tns':'S_delta_tns','wns':'S_delta_wns','area':'S_delta_area_pct','seconds':'S_wall_s'}[r['target']]
            check(all(isclose(baseline[k][f+'_MAE'],r[f if f!='model' else 'prediction'],abs_tol=1e-12)
                      for f in ('median','zero','model')) and isclose(r['constant'],metrics[k]['baseline']),'base drift')
    export(HERE/'responses.csv',verification)
    export(HERE/'oof.csv',records)
    for r in verification:
        if r['view']=='all':
            f={z['view']:round(z['prediction'],6) for z in verification if z['target']==r['target'] and z['stage']==r['stage']}
            print(r['stage'],r['target'],r['n'],r['origins'],r['best'],round(r[r['best']],6),r['strongest'],round(r[r['strongest']],6),f)


if __name__=='__main__':
    run()
