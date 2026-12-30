"""Action-specific, paid feedback for R47. A CTS estimate never grants a signed win."""
from __future__ import annotations

from contextlib import closing
import json
import sqlite3
from pathlib import Path
from hashlib import sha256
from . import harness_rescue47 as rescue, rsi_evidence as ev

POLICY='r2g-47.1-ordered-probes'
WINDOW=32


def scope():
    files=('harness_rescue47','harness_experience47','harness_forge','harness_variants38',
           'harness_policy35','harness_timing36','harness_probe36','harness_closure37',
           'harness_pipeline33','harness_review38','harness_revision42','harness_reuse33',
           'harness_controller47','harness_memory40','harness_diagnosis33','pipeline','harness_promotion','harness_physical','harness_joint','rsi_evidence')
    return ev.digest(dict(policy=POLICY,rule=rescue.VERSION,
                          code={f:sha256(Path(__file__).with_name(f+'.py').read_bytes()).hexdigest()
                                for f in files}))


def _prefix(state):
    ev.check(set(state)=={'condition','version','options','family','sources','parent','receipt'}
             and state['condition'] in ('no_gain','tradeoff') and state['version']==rescue.VERSION
             and state['family'] and state['family'].strip().casefold()==state['family']
             and state['options'] and set(state['options'])<=set(rescue.ACTIONS)
             and len(state['options'])==len(set(state['options'].values()))
             and state['sources'] and state['sources']==sorted(set(state['sources']))
             and all(ev.HEX.fullmatch(x) for x in [state['parent'],state['receipt'],*state['sources'],
                                                   *state['options'].values()]), 'invalid decision prefix')


def recommend(state, previous, *, limit=2):
    """Give novel actions a chance after failures without buying more search slots.

    Scores are smoothed probabilities of a usable probe. Actual signed
    regressions override that proxy on future cases. Historical timing
    measurements only break ties, never change the physical checks.
    """
    _prefix(state)
    ev.check(type(limit) is int and 0<=limit<=rescue.RULE['cap'],'invalid optional slot limit')
    valid=[]
    families=set()
    sources=set()
    # Bound the evidence transmitted per decision. The journal keeps the full chain.
    for event in previous[-WINDOW:]:
        old=event['prefix']
        if (old['family'] in families or old['family']==state['family']
                or set(old['sources']).intersection(state['sources']) or sources.intersection(old['sources'])):
            continue
        valid.append(event)
        families.add(old['family'])
        sources.update(old['sources'])
    scores={}
    for name in state['options']:
        weight=won=cost=0.
        used=[]
        for event in valid:
            sample=event['paid'].get(name)
            if not sample:
                continue
            count=1. if event['prefix']['condition']==state['condition'] else .5
            effective=sample['eligible']
            if sample.get('screened'):
                effective=False
                count*=2.
            elif sample['signed'] is not None:
                effective=sample['signed']
                count*=2.
            weight+=count
            won+=count*effective
            cost+=sample['seconds']
            used.append(event['proof'])
        scores[name]=dict(rate=(won+1)/(weight+2),support=len(used),evidence=used,
                          mean_probe_s=cost/len(used) if used else None)
    order=sorted(scores,key=lambda k:(-scores[k]['rate'],scores[k]['mean_probe_s'] or 0.,
                                      rescue.ACTIONS.index(k)))
    return dict(policy=POLICY,order=order,buy=order[:limit],scores=scores,
                cap=limit,authority='additional_probes_only',production_authorized=False)


def validate(ticket,history,context):
    ev.check(ticket['context']==context and ticket['previous']==(history[-1]['proof'] if history else None)
             and ticket['proposal']==recommend(ticket['prefix'],history,limit=ticket['proposal']['cap'])
             and ev.digest({k:v for k,v in ticket.items() if k!='ticket'})==ticket['ticket'],
             'stale or altered prediction')


def decision(state,history,context,*,limit=2):
    card=dict(prefix=state,context=context,previous=history[-1]['proof'] if history else None,
              proposal=recommend(state,history,limit=limit))
    return dict(card,ticket=ev.digest(card))


def feedback(ticket,parent,ordinary,programs,trials,*,signed_record=None,legacy=False,reference=False):
    from . import harness_review38 as review, harness_timing36 as timing
    pre=ticket['prefix']
    ev.check(ev.digest(parent)==pre['parent'] and ev.digest(ordinary)==pre['receipt']
             and pre['options']=={k:timing.digest(v) for k,v in programs.items()}
             and set(trials)==set(ticket['proposal']['buy']),'unbought information or changed task')
    plan=rescue.rankable(parent,ordinary,programs,trials)
    chosen=plan['selection']
    verified=None
    screened=False
    if signed_record is not None:
        from . import harness_joint as joint
        ref=signed_record['rescue47']
        ev.check(chosen and signed_record['original']==parent==signed_record['physical']
                 and signed_record['refinement']==chosen and signed_record['cts_trials']==ordinary
                 and ref['trials'][chosen]==trials[chosen] and
                 (reference or (ref['ticket']==ticket and ref['trials']==trials)),
                 'wrong physical result')
        selected=review.selected(signed_record)
        outcome=signed_record['timing_outcome']
        ev.check(outcome in ('screened','accepted','rejected'),'unobserved physical attempt')
        if outcome=='screened' and not legacy:
            screen=signed_record['timing_screen']
            obs=screen['observed']
            risks=sorted(set(joint.timing_risks(parent['metrics'],obs))) or timing.routed_risks(
                parent['metrics'],parent['metrics'],obs)
            ev.check(risks and risks==screen['risks']==signed_record['decision']['risks'],
                     'budget stop or unverified screen is not a failed repair')
            screened=True
        else:
            verified=selected!=parent
            if not legacy:
                ev.check(signed_record['candidate']['sta']==signed_record['timing_screen']['sta']
                         and not signed_record['timing_screen']['risks'], 'unverified signed candidate')
    paid={k:dict(seconds=t['seconds'],program=t['program'],eligible=k in plan['eligible'],
                 signed=verified if k==chosen else None,receipt=ev.digest(t)) for k,t in trials.items()}
    if signed_record is not None and not legacy:
        seconds=signed_record['seconds']
        gain=signed_record['decision']['gain']
        ev.check(ev.number(seconds) and seconds>0 and ev.number(gain) and gain>=0,
                 'unpriced physical attempt')
        paid[chosen]['route_s']=seconds
        paid[chosen]['gain']=gain
        if not reference:
            estimated=signed_record['estimated_route_and_drc_s']
            ev.check(ev.number(estimated) and estimated>0, 'missing prior cost estimate')
            paid[chosen]['estimated_s']=estimated
    if screened:
        paid[chosen]['screened']=True
    body=dict(ticket,paid=paid,selection=chosen,
              report=ev.digest(signed_record) if signed_record is not None else None)
    if reference:
        ev.check(not legacy and signed_record is not None,'missing replay evidence')
        body['replay']=True
    return dict(body,proof=ev.digest(body))


def verify_event(row,history,context):
    validate({k:row[k] for k in ('prefix','context','previous','proposal','ticket')},history,context)
    ev.check(row['proof']==ev.digest({k:v for k,v in row.items() if k!='proof'})
             and set(row['paid'])==set(row['proposal']['buy']) and row['paid']
             and (bool(row['selection'])==any(x['eligible'] for x in row['paid'].values()))
             and (row['selection'] is None or row['paid'][row['selection']]['eligible'])
             and bool(row['report'])==any(t.get('screened') or t['signed'] is not None for t in row['paid'].values())
             and (row['report'] is None or ev.HEX.fullmatch(row['report']))
             and all(t['program']==row['prefix']['options'][k] and ev.HEX.fullmatch(t['receipt'])
                     and type(t['eligible']) is bool and ev.number(t['seconds']) and t['seconds']>0
                     and ('screened' not in t or (t['screened'] is True and t['signed'] is None
                          and k==row['selection'] and t['eligible']))
                     and (t['signed'] is None or (type(t['signed']) is bool and k==row['selection']
                          and t['eligible'] and row['report'] and ev.HEX.fullmatch(row['report'])))
                     for k,t in row['paid'].items()),'invalid feedback')


class Experience:
    """A scoped development queue. One ordered writer, no database lock during EDA."""
    def __init__(self,path):
        self.path=Path(path)
        self.context=scope()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, context TEXT NOT NULL, '
                       'ticket TEXT UNIQUE NOT NULL, proof TEXT NOT NULL, payload TEXT NOT NULL)')

    def _current(self, row):
        ev.check('replay' not in row, 'replay must stay offline')
        if row['report'] is not None:
            entry=row['paid'][row['selection']]
            ev.check(ev.number(entry.get('route_s')) and entry['route_s']>0
                     and ev.number(entry.get('estimated_s')) and entry['estimated_s']>0
                     and ev.number(entry.get('gain')) and entry['gain']>=0
                     and (entry['gain']>0)==(entry['signed'] is True),
                     'unpriced or inconsistent result')

    def read(self,db=None):
        if db is None:
            with closing(sqlite3.connect(self.path)) as conn:
                return self.read(conn)
        records=[]
        for ticket,proof,data in db.execute('SELECT ticket,proof,payload FROM history WHERE context=? ORDER BY id',
                                            (self.context,)):
            row=json.loads(data)
            ev.check(row['ticket']==ticket and row['proof']==proof,'corrupt memory index')
            self._current(row)
            verify_event(row,records,self.context)
            records.append(row)
        return records

    def plan(self,state,*,limit=2):
        return decision(state,self.read(),self.context,limit=limit)

    def append(self,event):
        self._current(event)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            records=self.read(db)
            old=next((r for r in records if r['ticket']==event['ticket']),None)
            if old:
                ev.check(old==event,'conflicting feedback')
                return False
            verify_event(event,records,self.context)
            ev.check(not any(r['prefix']['family']==event['prefix']['family'] or
                       set(r['prefix']['sources']).intersection(event['prefix']['sources'])
                       for r in records), 'duplicate family or RTL in feedback')
            db.execute('INSERT INTO history(context,ticket,proof,payload) VALUES (?,?,?,?)',
                       (self.context,event['ticket'],event['proof'],json.dumps(event,allow_nan=False,sort_keys=True)))
        return True


def budget(state, history, estimate):
    """Reserve real route time, never less than the host's estimate.

    Screened jobs never entered signoff and therefore set no estimate for it.
    Maxima over the latest five distinct signed references are guard bands,
    not a promise of completion or a learned relaxation of the deadline.
    """
    _prefix(state)
    ev.check(ev.number(estimate) and estimate>0, 'missing route estimate')
    paid=[]
    families={state['family']}
    sources=set(state['sources'])
    for old in reversed(history):
        pre=old['prefix']
        entry=old['paid'].get(old['selection'],{})
        if (pre['family'] in families or sources.intersection(pre['sources'])
                or entry.get('signed') is None or entry['program'] not in state['options'].values()):
            continue
        ev.check(ev.number(entry.get('route_s')) and entry['route_s']>0, 'missing signed route cost')
        families.add(pre['family'])
        sources.update(pre['sources'])
        paid.append((entry['route_s'],old['proof']))
        if len(paid)==5:
            break
    high=max([estimate]+[x[0] for x in paid])
    return dict(nominal_s=estimate,route_s=high,reserve_s=1.1*high+30,
                evidence=[x[1] for x in paid],production_authorized=False)


def propose(history):
    """Group costly proxy misses across families. Emit one shadow proposal, never edit a live skill."""
    from . import harness_memory40 as memory
    groups={}
    for event in history:
        chosen=event['selection']
        sample=event['paid'].get(chosen,{})
        if not sample.get('route_s'):
            continue
        key=sample['program']
        label='positive' if sample['signed'] else 'negative'
        group=groups.setdefault(key,dict(scope=event['context'],stage='route',
                 mechanism=chosen,symptom='cts_gain_not_retained',size='unknown',voters={}))
        ev.check(group['scope']==event['context'], 'cross-version proposal')
        votes=group['voters'].setdefault(event['prefix']['family'],dict(positive=[],negative=[]))
        votes[label].append(event['proof'])
    result=[]
    for code,group in sorted(groups.items()):
        if sum(bool(v['negative']) for v in group['voters'].values())<2:
            continue
        card=memory.propose(group,layer='scheduler',edit='ordered_spare_routes',
                beneficiary='baseline_no_safe_gain',exceptions='keep_verified_and_residual',
                expected='same_safe_gain_lower_route_cpu_and_wall',
                controls=['fifo','gain_per_second','tip_first_stop'],stop='missed_accepted_repair',
                cap_s=0)
        result.append(dict(card=card,program=code,admission=memory.admit(card)))
    return result
