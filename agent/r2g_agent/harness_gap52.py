"""Candidate-specific experiment. Never release or modify a live action policy.

Derive a routing-only revision from repeated signed timing losses. For a
remaining gate-only cluster, a separate test changes just the padding width
of the previously tested setup alternative. Evidence from these two
mechanisms is never pooled.
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import time
import uuid

from . import (harness_alternative52 as alt, harness_forge as forge,
               harness_portfolio52 as p, rsi_evidence as ev)
from .rsi_evidence import check

EVEN='export R2G_GAP_MODE = even\n'
ONE='export R2G_GAP_MODE = one\n'


def mechanism(original, signed):
    if not original['metrics']['drc_rules'].get('GATE.S.3'):
        return None
    d = p.compare(original, original, signed)
    m = signed['metrics']
    if (not m['drc_violations'] and not d['accepted']
            and any(x.startswith(('setup_', 'hold_')) for x in d['risks'])):
        return 'one'
    if set(m['drc_rules'])=={'GATE.S.3'}:
        return 'pad2'
    return None


def induce(rows):
    """Only signed, measured physical candidates can motivate this change."""
    families,used,refs=set(),set(),[]
    for row in rows:
        a,b=row['parent'],row['physical']
        check(b['proof']==ev.digest({k:v for k,v in b.items() if k!='proof'}) and b['verified']
              and b['parent']==ev.digest(a) and not b['reuse'] and b['audit']['ok'] and
              b['candidate_audit']['ok'] and b['cpu']>0 and b['signed']['rules']==334
              and b['decision']==p.compare(a,a,b['checkpoint'])
              and b['family'].casefold() not in families and not used.intersection(a['rtl'].values())
              and mechanism(a,b['checkpoint'])=='one' and b['config'].count(EVEN)==1,
              'expected independent signed timing losses')
        families.add(b['family'].casefold())
        used.update(a['rtl'].values())
        refs.append(b['proof'])
    check(len(families)>=2, 'insufficient support')
    data=dict(version='52.2',evidence=sorted(refs),families=sorted(families),rtl=sorted(used),
              key='R2G_GAP_MODE',before='even',after='one',restart='route',published=False,
              hook=p.PIN[p.GAP],requires='signed_gate_clean_timing_regression')
    return dict(data,proof=ev.digest(data))


def anchor(path, parent, top):
    """For the route-only variant pin all pre-route work to the parent CTS."""
    env=p.native._resume(path,parent,'light')
    check(env=={'FROM_STAGE':'route'} and re.fullmatch(r'[A-Za-z0-9_]+',top)
          and re.fullmatch(r'[A-Za-z0-9_-]+',path.name), 'unavailable CTS')
    make=path/'.rsi33'/('gap52-'+uuid.uuid4().hex)
    with make.open('x') as f:f.write(p.branch._ANCHOR)
    make.chmod(0o700)
    r=path/'backend'/parent['run']/'results'
    check(os.environ.get('R2G_ORFS_AUDIT_FILE'),'missing audit')
    env.update(R2G_ORFS_REAL_MAKE=str(make),RSI50_TOP=top,RSI50_VARIANT=path.name,
               RSI50_ODB=p.cache.file_digest(r/'4_cts.odb'),RSI50_SDC=p.cache.file_digest(r/'4_cts.sdc'))
    return env


def verify(parent, child):
    meta=p.ph._json(p.ph._read(child/'resume_meta.json'))
    check(meta['enforced'] is True and meta['from_stage']=='route' and
          meta['reused_stages']==['synth','floorplan','place','cts'], 'wrong resume')
    for k,a in zip(meta['reused_stages'],('1_synth','2_floorplan','3_place','4_cts')):
        row=meta['parent_lineage'][k]
        check(row['verified'] is True and row['source']=='recorded' and row['artifact']==a+'.odb'
            and row['parent_sha256']==row['sha256']==p.cache.file_digest(parent/'results'/(a+'.odb'))
            ==p.cache.file_digest(child/'results'/(a+'.odb')), 'unverified stage')
    for a in ('4_cts.sdc','1_2_yosys.v'):
        check(p.cache.file_digest(parent/'results'/a)==p.cache.file_digest(child/'results'/a),
              'changed source or constraints')
    log=p.ph._read(child/'flow.log')
    lines=re.findall(rb'^R2G_GAP_CLOSE mode=(\w+) pad=(\d+) gaps_fixed=(\d+) cells_moved=(\d+)',log,re.M)
    check(len(lines)==1 and lines[0][:2]==(b'one',b'0') and b'R2G_ECO_BEGIN' not in log,'wrong gap variant')
    return dict(fixed=int(lines[0][2]),moved=int(lines[0][3]))


def run(pipe,jid,top,origin,pr,original,target,kind,deadline,result):
    p.native.site()
    p.native.check_environment()
    path=Path(pr['path'])
    parent=pr['checkpoint']
    signed=p.branch._signed(path,parent,125)
    check(pr['config']==(path/'constraints/config.mk').read_text() and
          pr['config'].count(EVEN)==1 and kind==mechanism(original,parent)
          and p.materialize((origin/'constraints/config.mk').read_text().replace(str(origin),str(path)),
                            original['metrics'])==pr['config'], 'unexpected treatment')
    result.update(kind=kind,physical=pr['proof'])
    from contextlib import nullcontext
    with (p.native.reversible(path) if kind=='one' else nullcontext()):
        if kind=='one':
            branch=path
            before=set((path/'backend').glob('RUN_*'))
            cfg=pr['config'].replace(EVEN,ONE)
            env=anchor(path,parent,top)
            p.native.isolate_signoff(path)
        else:
            check(kind=='pad2', 'unknown revision')
            branch=target
            before=set()
            env={}
            hook=forge.tcl(forge.build([['setup',1,1]]))
            alt.policy.require_timing_edit('PRE_GLOBAL_ROUTE_TCL',p.branch.HOOK,hook=hook)
            base=p.clone(origin,target,original)
            cfg=alt.pad_config(base,target,hook).replace('PLACEMENT = 1\n','PLACEMENT = 2\n')
            check('CELL_PAD_IN_SITES_DETAIL_PLACEMENT = 2\n' in cfg and 'R2G_GAP_MODE' not in cfg,
                  'conflicting padding')
            (target/'constraints'/p.branch.HOOK).write_text(hook)
        (branch/'constraints/config.mk').write_text(cfg)
        result.update(config=cfg,path=str(branch))
        p.invoke(pipe,jid,top,branch,deadline,'repair',env)
        folder,=set((branch/'backend').glob('RUN_*'))-before
        if kind=='one':
            result['diff']=verify(path/'backend'/parent['run'],folder)
        else:
            raw=p.ph._read(folder/'flow.log')
            check(raw.count(b'R2G_ECO_BEGIN')==raw.count(b'R2G_ECO_END')==1
                  and b'R2G_GAP_CLOSE' not in raw, 'unexpected gap intervention')
        result['screen']=p.native._screen_timing(folder,original,original)
        p.invoke(pipe,jid,top,branch,deadline,'signoff')
        snap=p.native.observe(branch)
        proof=p.branch._signed(branch,snap,125)
        check(snap['run']==folder.name and proof['edges_ps']==signed['edges_ps']
              and (branch/'constraints/config.mk').read_text()==cfg, 'wrong receipt')
        decision=p.compare(original,original,snap)
        audit=p.crosscheck(pipe,jid,top,branch,snap,deadline)
        result.update(checkpoint=snap,signed=proof,decision=decision,candidate_audit=audit)
        check(audit['ok'] and time.monotonic()<=deadline,'recheck or time')
    check(p.native.observe(path)==parent and p.native.observe(origin)==original, 'failed custody')
    result.update(verified=True,restored=True)
