"""Single-attempt coverage interpolation for the isolated R51 GRT test.

This controller consumes prior ON head-to-heads only. Trial actions remain
provisional until validated by the tool. Nothing here grants signoff.
"""
from math import fsum,log,exp
from . import harness_early51 as early
from .rsi_evidence import check,digest,number

VERSION='r51.4-grt-coverage-asap7-rvt-ff-125ps'


def lesson(label,arm):
    check(arm['side']==label['side']=='ON' and len(arm['trials'])==len(arm['calls'])
          and early.evidence(label['case'],'ON',arm['trials'])==label,'bad ON record')
    obs={}
    for sample,call in zip(arm['trials'],arm['calls']):
        check(sample['action']==call['action'] and number(call['cpu']) and call['cpu']>0,
              'bad command cost')
        if sample['risks']==['unmeasured']:continue
        check(call['measured'] and call['rc']==0 and not call['err']
              and number(sample['gain']) and 0<=sample['gain']<=1,'unverified estimate')
        if sample['action'] in (early.NARROW,early.WIDE):
            key=str(sample['action'][1])
            check(key not in obs,'invalid replicate')
            obs[key]=dict(gain=sample['gain'],cpu=call['cpu'])
    data=dict(label=label,obs=obs,version=VERSION)
    return dict(data,proof=digest(data))


def candidate(case,history):
    early.prior(case,[r['label'] for r in history])
    votes=[]
    for row in history:
        check(row['version']==VERSION and row['proof']==digest({k:v for k,v in row.items() if k!='proof'}),
              'unbound GRT costs')
        obs=row['obs']
        if set(obs)!={'1','50'}:continue
        a,b=(obs[k]['gain']/obs[k]['cpu'] for k in ('1','50'))
        d=early.distance(case,row['label']['case'])
        if d>3.5 or a+b==0:continue
        votes.append(dict(distance=d,proof=row['proof'],preference=(a-b)/(a+b)))
    near=sorted(votes,key=lambda v:(v['distance'],v['proof']))[:5]
    # Each family contributes at most one vote in [-1,1], with one neutral
    # pseudo-observation. Interpolate on a log scale only towards a narrower
    # repair if its local gain per CPU is better. Never exceed the 50% anchor.
    support=fsum(1/(1+v['distance']) for v in near)
    score=fsum(v['preference']/(1+v['distance']) for v in near)/(1+support)
    shrink=max(0.,score) if len(near)>=2 else 0.
    pct=round(exp((1-shrink)*log(50.)))
    return dict(action=[1,pct],reason='interpolate' if pct!=50 else 'anchor',
                score=score,refs=near,history=digest(history),version=VERSION)
