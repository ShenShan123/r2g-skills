"""Independent, fail-closed checks for paid first-signoff research trials."""
from __future__ import annotations
from . import (harness_joint as joint, harness_portfolio52 as port,
               harness_recheck52 as sta, rsi_evidence as ev)
from .rsi_evidence import check


def sealed(r):
    check(r['proof']==ev.digest({k:v for k,v in r.items() if k!='proof'}),'receipt digest mismatch')


def signed(snap, proof, audit, *, period_ps=125):
    m=snap['metrics']
    ev.metrics(m)
    check(proof['gds']==m['gds'] and proof['report']==m['report'] and
          proof['run']==snap['run'] and proof['lvs']=='CORRECT' and proof['drc']==m['drc_violations']
          and proof['rules'] in ((333,334) if m['drc_violations'] else (334,))
          and period_ps in proof['edges_ps'], 'unauthenticated signoff')
    check(audit['ok'] is True and not audit['error'] and audit['rc']==0 and audit['run']==snap['run']
          and audit['source']==ev.digest(snap) and audit['inputs']['sdc']==snap['applied']
          and audit['inputs']['spef']==snap['spef'] and audit['expected']=={k:m[k] for k in sta.FIELDS}
          and sta.compare(m,audit['observed'])==(audit['delta'],[]) and not audit['risks'],
          'STA audit did not match')


def costs(calls,cpu,seconds):
    check(ev.number(cpu) and ev.number(seconds) and cpu>=0 and seconds>0 and
          len({r['key'] for r in calls})==len(calls) and
          all(ev.number(r['cpu']) and r['cpu']>=0 and ev.number(r['seconds']) and r['seconds']>0
              for r in calls) and sum(r['cpu'] for r in calls)<=cpu+.01
          and sum(r['seconds'] for r in calls)<=seconds+.01, 'missing or inconsistent cost')


def physical(original, r, *, period_ps=125):
    sealed(r)
    check(r['verified'] and not r['error'] and r['wall']<=5400 and r['parent']==ev.digest(original)
          and r['plan']==port.targets(original['metrics']), 'invalid shared repair')
    costs(r['calls'],r['cpu'],r['wall'])
    signed(original,r['before'],r['audit'],period_ps=period_ps)
    p=r['checkpoint']
    if r['reuse']:
        check(p==original and not p['metrics']['drc_violations'], 'invalid reuse')
    else:
        signed(p,r['signed'],r['candidate_audit'],period_ps=period_ps)
        check(r['screen']['sta']==p['sta'] and r['screen']['run']==p['run']
              and all(p['metrics'][k]==v for k,v in r['screen']['observed'].items())
              and r['decision']==port.compare(original,original,p)
              and r['signed']['edges_ps']==r['before']['edges_ps'],'physical decision mismatch')
    check([x['command'] for x in r['calls']]==(['openroad'] if r['reuse'] else
          ['openroad','run_orfs.sh','run_signoff.sh','openroad']) and
          all(x['rc']==0 for x in r['calls']), 'incomplete implementation')


def trial(original, current, ticket, arm):
    """Re-derive a decision from an audited arm, independently of the controller flag."""
    x=arm['trial']
    check(not arm['error'] and 0<arm['seconds']<=arm['limit_s']<=5400-ticket['spent']+.001,
          'unpriced, failed or late arm')
    costs(arm['commands'],arm['cpu'],arm['seconds'])
    ids=[r['key'] for r in arm['commands']]
    probes=arm['probes']
    check(len(set(v['command_id'] for v in probes.values()))==len(probes)
          and set(ids[:len(probes)])=={v['command_id'] for v in probes.values()} and
          all(z['command']=='openroad' and z['rc']==v['rc']
              for v in probes.values() for z in [arm['commands'][ids.index(v['command_id'])]]),
          'unmatched probes')
    calls=arm['commands'][len(probes):]
    if not x:
        check(not calls and arm['plan']['selected'] is None,'unexecuted action')
        return
    sealed(x)
    check(not x['error'] and x['restored'] and x['ticket']==ev.digest(ticket)
          and x['action']==arm['plan']['selected'] and x['seconds']<=arm['seconds'],
          'invalid trial receipt')
    incumbent=current if ticket['kept'] else original
    screen=x['screen']
    obs=screen['observed']
    risks=sorted(set(k for a in (original,incumbent) for k in joint.timing_risks(a['metrics'],obs)))
    check(screen['risks']==risks and ev.HEX.fullmatch(screen['sta'])
          and screen['run'] not in (current['run'],original['run']), 'invalid negative evidence')
    if x['verified']:
        a=x['candidate']
        signed(a,x['signed'],x['audit'])
        verdict=port.compare(original,incumbent,a)
        check(a['run']==screen['run'] and a['sta']==screen['sta']
              and all(a['metrics'][k]==v for k,v in obs.items()) and
              verdict==x['decision'] and all(x[k]==v for k,v in verdict.items())
              and not x['screened'],'unconfirmed decision')
        expected=['run_orfs.sh','run_signoff.sh','openroad']
    else:
        check(x['screened'] and risks and x['risks']==risks and not x['accepted'] and not x['gain']
              and not x['audit_requested'],'unsupported early stop')
        expected=['run_orfs.sh']
    check([r['command'] for r in calls]==expected and all(r['rc']==0 for r in calls),
          'unmatched trial operations')
