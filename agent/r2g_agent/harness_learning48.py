"""Causal, costed route scheduling. Votes cannot change signoff criteria."""
from __future__ import annotations
from . import rsi_evidence as ev

VERSION='route-learning-48.1'
METHODS=('fifo','fixed','recipe','calibrated')


def prefix(case,family,parent,record,action):
    """Visible to every policy before routing. No future STA, signoff or duration."""
    if (parent!=record['original'] or record['physical']!=parent or
            not action or action=='residual' or not record.get('cts_trials')):
        return None
    packet=record.get('rescue47') or record['cts_trials']
    trial=packet['trials'][action]
    p=parent['metrics']
    b,z=trial['before'],trial['after']
    estimate=record['estimated_route_and_drc_s']
    ev.check(ev.number(estimate) and estimate>0 and b['setup_tns']<z['setup_tns']<=0
             and p['setup_tns']<0 and not p['drc_violations'] and p['lvs']=='clean' and not p['hold_tns']
             and z['hold_tns']>=b['hold_tns'] and z['setup_wns']>=b['setup_wns']
             and trial['rc']==0,'invalid route profile')
    gain=1-z['setup_tns']/b['setup_tns']
    gap=abs(b['setup_tns']-p['setup_tns'])/abs(b['setup_tns'])
    return dict(case=case,family=family,sources=sorted(set(parent['rtl'].values())),
                parent=ev.digest(parent),action=action,program=trial['program'],probe=ev.digest(trial),
                gain=gain,estimate=estimate,risk=[gain<gap,z['setup_wns']<=p['setup_wns']],
                fallback='rescue47' in record)


def vote(row,history,method):
    ev.check(method in METHODS,'method')
    rate=row['gain']/row['estimate']
    if method in ('fixed','fifo'):
        used=[]
    else:
        feature='risk' if method=='calibrated' else 'program'
        used=[a for a in history if a['input'][feature]==row[feature]]
    n=len(used)
    chance=(1+sum(a['improved'] for a in used))/(2+n)
    price=(2+sum(a['seconds']/a['input']['estimate'] for a in used))/(2+n)
    return dict(priority=0. if method=='fifo' else chance*rate/price,success=chance,
                price_ratio=price,evidence=[a['proof'] for a in used])


def predict(row,history,method):
    """The previous wave is fixed. Unbought observations cannot affect this prediction."""
    families={row['family']}
    files=set(row['sources'])
    for a in history:
        x=a['input']
        ev.check(a['proof']==ev.digest({k:v for k,v in a.items() if k!='proof'})
                 and x['family'] not in families and not files.intersection(x['sources'])
                 and ev.number(a['seconds']) and 0<a['seconds']<=490 and type(a['improved']) is bool
                 and a['outcome'] in ('accepted','rejected','screened')
                 and a['improved']==(a['outcome']=='accepted'),'invalid or overlapping experience')
        families.add(x['family'])
        files.update(x['sources'])
    card=dict(version=VERSION,method=method,input=row,history=ev.digest(history),
              score=vote(row,history,method),production_authorized=False)
    return dict(card,proof=ev.digest(card))


def observation(row,status,seconds,result):
    ev.check(status in ('screened','rejected','accepted') and ev.number(seconds)
             and 0<seconds<=490 and ev.HEX.fullmatch(result),'incomplete evidence')
    item=dict(input=row,improved=status=='accepted',outcome=status,seconds=seconds,result=result)
    return dict(item,proof=ev.digest(item))


def select(cards,slots):
    ev.check(type(slots) is int and slots>=0,'bad route budget')
    if not cards:return []
    seen=set()
    families=set()
    sources=set()
    for x in cards:
        row=x['input']
        ev.check(x['version']==VERSION and x['method']==cards[0]['method']
                 and x['history']==cards[0]['history'] and x['proof']==ev.digest(
                     {k:v for k,v in x.items() if k!='proof'}) and row['case'] not in seen
                 and row['family'] not in families and not sources.intersection(row['sources']),
                 'mixed, duplicate, or altered decision')
        seen.add(row['case'])
        families.add(row['family'])
        sources.update(row['sources'])
    return [x['input']['case'] for x in sorted(cards,key=lambda x:-x['score']['priority'])[:slots]]
