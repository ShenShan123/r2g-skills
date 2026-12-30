"""A development-only repair budget, upstream of any CTS or routing trial.

The host supplies a signed, read-only parent and already metered nominal
implementation time. Historical receipts contain only prior purchases.
No model gets to edit the acceptance criteria or alter a delivery.
"""
from __future__ import annotations
from . import rsi_evidence as ev

VERSION='r2g-48.2-entry'
METHODS=('fifo','fixed','calibrated')


def request(case,family,parent,calls):
    if parent is None:
        return None
    metrics=parent['metrics']
    ev.metrics(metrics)
    drc=metrics['drc_violations']>0
    timing=metrics['setup_tns']<0
    if metrics['lvs']!='clean' or metrics['hold_tns']!=0 or not (timing or drc):
        return None
    seen=[]
    for c in calls:
        if c['stage'] in ('flow','signoff'):
            seen.append(c)
        if c['stage']=='signoff':
            break
    ev.check(seen and seen[0]['stage']=='flow' and seen[-1]['stage']=='signoff'
             and all(ev.number(c['wall']) and c['wall']>0 for c in seen),'missing initial price')
    return dict(case=case,family=family,sources=sorted(set(parent['rtl'].values())),
                original=ev.digest(parent),price=sum(c['wall'] for c in seen),
                ceiling=(.45 if drc else 0)+(.55 if timing else 0),
                symptom='mixed' if drc and timing else 'physical' if drc else 'timing')


def label(ticket,*,improved,seconds,result):
    ev.check(type(improved) is bool and ev.number(seconds) and 0<=seconds<=1500 and
             ev.HEX.fullmatch(result),'incomplete repair payment')
    body=dict(version=VERSION,input=ticket,improved=improved,seconds=seconds,result=result)
    return dict(body,proof=ev.digest(body))


def predict(ticket,history,method):
    ev.check(method in METHODS and (not history or method=='calibrated'),'unexpected policy')
    families={ticket['family']}
    sources=set(ticket['sources'])
    same=[]
    for row in history:
        x=row['input']
        ev.check(row==label(x,improved=row['improved'],seconds=row['seconds'],result=row['result'])
                 and x['family'] not in families and not sources.intersection(x['sources']),
                 'duplicate or altered history')
        families.add(x['family'])
        sources.update(x['sources'])
        if x['symptom']==ticket['symptom']:
            same.append(row)
    n=len(same)
    p=(1+sum(x['improved'] for x in same))/(2+n)
    cost=(2+sum(x['seconds']/x['input']['price'] for x in same))/(2+n)
    rate=0. if method=='fifo' else p*ticket['ceiling']/(ticket['price']*cost)
    item=dict(version=VERSION,method=method,input=ticket,previous=ev.digest(history),
              matched=[x['proof'] for x in same],probability=p,price_ratio=cost,
              rating=rate,production_authorized=False)
    return dict(item,proof=ev.digest(item))


def choose(votes,slots=2):
    ev.check(type(slots) is int and slots>=0,'invalid repair budget')
    families=set()
    sources=set()
    for row in votes:
        ticket=row['input']
        ev.check(row['version']==VERSION and row['method']==votes[0]['method']
                 and row['previous']==votes[0]['previous'] and ticket['family'] not in families
                 and not sources.intersection(ticket['sources']) and ev.number(row['rating'])
                 and row['proof']==ev.digest({k:v for k,v in row.items() if k!='proof'}),'bad batch')
        families.add(ticket['family'])
        sources.update(ticket['sources'])
    return [x['input']['case'] for x in sorted(votes,key=lambda v:-v['rating'])[:slots]]
