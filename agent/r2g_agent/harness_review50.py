"""Bounded, read-only mediation between the normal repair and RSI.

Never promote an ECO from a pre-signoff estimate or an RKB side effect.
An unsafe intermediate must not become evidence for an unrelated release.
"""
from __future__ import annotations
import tempfile
from pathlib import Path
from . import (harness_joint42 as joint, harness_eco49 as eco, harness_macro45 as macro,
               harness_physical as ph,
               harness_pipeline33 as native,harness_branch50 as branch,
               harness_cycle50 as cycle, rsi_evidence as ev)
from .rsi_evidence import check


def before(task, detail, catalog):
    acq = detail.get('acquisition') or {}
    census = (detail.get('sizing') or {}).get('macros') or {}
    n = acq.get('macro_count',census.get('count',0 if detail.get('macros')==[] else None))
    if type(n) is int and n>0:
        audit = macro.route(dict(acq,macro_count=n,masters=acq.get('masters',census.get('masters'))),
                            catalog(),goal='full_signoff')
        return dict(kind='macro',advice=audit,auto_apply=False)
    if (type(n) is not int or n or task.platform!='asap7' or detail.get('restarts') or
            detail.get('resumed_after_start') or not (detail.get('signoff') or {}).get('drc_violations')):
        return None
    period = (task.pipe.store.job(task.jid)['spec'].get('params') or {}).get('period_ns')
    if not ev.number(period) or period<=0:
        return None
    snap = native.observe(task.path)
    m = snap['metrics']
    if not m['drc_violations'] or m['setup_tns']>=0 or m['hold_tns'] or m['lvs']!='clean':
        return None
    key = ev.digest([detail['top'],sorted(snap['rtl'].values())])
    family = task.host.sources.get(key)
    if not family:
        return None
    signed = branch._signed(task.path,snap,period*1000)
    # Ordinary RKB repairs replace reports in place. Keep the three original
    # SHA-bound summaries out of the live report and dataset directories.
    reports = task.path/'reports'
    raw = ph._read(reports/'signoff_manifest.json',m['report'])
    manifest = ph._json(raw)
    archive = task.path/'.rsi33'
    check(not archive.is_symlink(),'unsafe archive')
    archive.mkdir(mode=0o700,exist_ok=True)
    saved = Path(tempfile.mkdtemp(dir=archive,prefix='mixed-'))
    for name in ('drc.json','lvs.json'):
        (saved/name).write_bytes(ph._read(reports/name,manifest['reports'][name]['sha256']))
    (saved/'signoff_manifest.json').write_bytes(raw)
    return dict(kind='mixed',job=task.jid,family=family,original=snap,initial=signed,
                period_ps=period*1000,auto_apply=False)


def compare(store,record,new,proof,seconds):
    old=record['original']
    check(ev.number(seconds) and seconds>0 and proof['run']==new['run'] and
          proof['gds']==new['metrics']['gds'] and proof['rules']==334 and
          proof['lvs']=='CORRECT' and proof['drc']==0 and new['metrics']['drc_violations']==0 and
          old['metrics']['drc_violations']>0, 'missing mixed evidence')
    verdict=native.decide(old,old,new)
    family=record['family']
    item=dict(case=record['job'],family=family,original=old,physical=new,seconds=seconds,
              result=ev.digest([record,new,proof,seconds]))
    suggestion=joint.propose(old,new,remaining_s=490,macro_count=0)
    event=dict(kind='compare',item=item,verdict=verdict)
    with store.transaction(event) as (_,state):
        archive=state.setdefault('mixed',[])
        files=set(old['rtl'].values())
        if any(row['family']==family or files.intersection(row['original']['rtl'].values()) or
               row['case']==record['job'] for row in archive):
            event.update(result='repeat',proposal=None)
        else:
            proposal=eco.propose(old,archive,family=family)
            event.update(result='proposal' if proposal else 'recorded',proposal=proposal)
            archive.append(item)
    return dict(record,physical=new,final=proof,seconds=seconds,verdict=verdict,scope=store.scope,
                status=event['result'],receipt=item['result'],continuation=suggestion,
                proposal=event['proposal'])
