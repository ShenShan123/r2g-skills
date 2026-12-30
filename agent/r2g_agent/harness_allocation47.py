"""Offline development queue. Price expensive routes from paid CTS observations.

A queue entry has no final STA, signoff verdict, actual cost or reference label.
The caller supplies a metered, independently verified outcome only on purchase.
Only spare slots after the ordinary workflow may be allocated here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from . import harness_rescue47 as rescue, harness_experience47 as learn, rsi_evidence as ev

METHODS=('fifo','cheap','gain','gain_per_second','learned')
VERSION='r2g-spare-route-47.3'


@dataclass(frozen=True)
class Request:
    family: str
    sources: tuple[str, ...]
    action: str
    program: str
    parent: str
    cts_gain: float
    estimated_s: float
    proof: str


@dataclass(frozen=True)
class Outcome:
    request: Request
    wall_s: float
    cpu_s: float
    gain: float
    status: str
    proof: str


def request(state, parent, ordinary, actions, trials, estimate):
    learn._prefix(state)
    ev.check(ev.number(estimate) and estimate>0 and ev.digest(parent)==state['parent']
             and ev.digest(ordinary)==state['receipt'] and not ordinary['plan']['selection']
             and len(trials)<=rescue.RULE['cap'] and set(trials)<=state['options'].keys(),
             'unpaid observations or invalid route estimate')
    plan=rescue.rankable(parent,ordinary,actions,trials)
    a=plan['selection']
    if a is None:
        return None
    ev.check(a in (rescue.FULL,rescue.TIP) and trials[a]['program']==state['options'][a],
             'unsupported route')
    return Request(state['family'],tuple(state['sources']),a,trials[a]['program'],state['parent'],
                   plan['gain'],estimate,ev.digest([VERSION,state,trials,estimate]))


def prior(memory, families, sources):
    """Only accept physically measured entries from another family, in this exact scope."""
    if memory is None:
        return []
    ev.check(isinstance(memory,learn.Experience) and memory.context==learn.scope(),
             'mismatched price history')
    previous=[]
    for event in memory.read()[-learn.WINDOW:]:
        state=event['prefix']
        if (event['report'] is None or state['family'] in families or sources.intersection(state['sources'])):
            continue
        paid=event['paid'][event['selection']]
        previous.append(dict(program=paid['program'],successful=paid['signed'] is True,
                             ratio=paid['route_s']/paid['estimated_s'],proof=event['proof']))
    return previous


def score(row, history, method, previous=()):
    if method=='fifo':
        return 0.
    if method=='cheap':
        return 1/row.estimated_s
    if method=='gain':
        return row.cts_gain
    price=row.estimated_s
    probability=1.
    if method=='learned':
        # Laplace prior for route acceptance and two prior cost observations.
        # Calibration is action-specific and only sees previous, paid routes.
        same=[x for x in history if x.request.program==row.program]
        old=[p for p in previous if p['program']==row.program]
        support=2+len(same)+len(old)
        probability=(1+sum(x.status=='accepted' for x in same)+sum(p['successful'] for p in old))/support
        price*=(2+sum(x.wall_s/x.request.estimated_s for x in same)+sum(p['ratio'] for p in old))/support
    return probability*row.cts_gain/price


def allocate(queue, buy, *, method, slots, wall_budget, reserve, memory=None):
    """Choose first, commit the selection, then use its billed outcome to price the next slot."""
    ev.check(method in METHODS and type(slots) is int and slots>=0 and ev.number(wall_budget)
             and wall_budget>=0 and ev.number(reserve) and reserve>0, 'invalid queue budget')
    pending=list(queue)
    sources=set()
    families=set()
    for r in pending:
        ev.check(type(r) is Request and ev.number(r.estimated_s) and 0<r.estimated_s<=reserve
                 and ev.number(r.cts_gain) and 0<r.cts_gain<=1 and r.family and r.family not in families
                 and r.sources and not sources.intersection(r.sources)
                 and all(ev.HEX.fullmatch(h) for h in (*r.sources,r.proof,r.program,r.parent)),
                 'unqualified or repeated route request')
        families.add(r.family)
        sources.update(r.sources)
    previous=prior(memory,families,sources) if method=='learned' else []
    history=[]
    trace=[]
    while pending and len(history)<slots and wall_budget>=reserve:
        prices=[score(x,history,method,previous) for x in pending]
        idx=max(range(len(prices)),key=prices.__getitem__)
        record=dict(version=VERSION,method=method,training=previous,previous=trace[-1]['proof'] if trace else None,
                    remaining_s=wall_budget,candidates=[asdict(x) for x in pending],
                    priority=prices,index=idx)
        decision=ev.digest(record)
        selected=pending.pop(idx)
        observation=buy(selected,decision)
        ev.check(type(observation) is Outcome and observation.request==selected
                 and ev.number(observation.wall_s) and 0<observation.wall_s<=reserve
                 and ev.number(observation.cpu_s) and observation.cpu_s>0
                 and ev.number(observation.gain) and 0<=observation.gain<=1
                 and observation.status in ('screened','accepted','rejected','failed')
                 and (observation.status=='accepted')==(observation.gain>0)
                 and ev.HEX.fullmatch(observation.proof), 'wrong or unpaid physical result')
        history.append(observation)
        wall_budget-=observation.wall_s
        record.update(decision=decision,observed=asdict(observation))
        trace.append(dict(record,proof=ev.digest(record)))
        if observation.status=='failed':
            break
    return history,trace
