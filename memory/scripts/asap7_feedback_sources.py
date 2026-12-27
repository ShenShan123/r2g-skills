"""Crossed engineering probes. Measured GRT effects only, no execution authority."""
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import asap7_threeway_backend as E
from asap7_sta_audit import check, sha, read, save
from asap7_pressure_paths import envelope, saved_case
from asap7_incremental_dev import identity
from asap7_threeway_dev import validate

OUT=E.root/'donors'
OPS={'slew':{'op':'slew','slew':10,'cap':0},'setup':{'op':'setup','margin':0}}


def roster():
    pressure=E.base/'runs/asap7-u80-allpaths-20261226-r2/screen/result.json'
    raw=read(pressure)
    ids=identity()
    check(raw['source_hash']==sha(E.screen/'result.json') and
          raw['source_plan_hash']==sha(E.screen/'plan.json'),'stale timing data')
    tasks={}
    for n in E.designs:
        ref=saved_case(E.screen,E.p,n,'orfs20','SS',5000)
        ps=envelope(5000,ref['measurement'])['stress_ps']
        check(ps==raw['limits'][n]['stress_ps'],'unregistered condition')
        sdc=[]
        for c in ('SS','FF'):
            item,=[r for r in raw['rows'] if (r['design'],r['case'],r['corner'])==(n,'stress',c)]
            folder=Path(item['origin'])
            record=saved_case(folder,E.p,n,'stress',c,ps)
            check(record=={k:v for k,v in item.items() if k!='origin'},'pressure receipt mismatch')
            sdc.append(folder/n/('stress-'+c)/'constraint.sdc')
        check(sha(sdc[0])==sha(sdc[1]),'cross-corner SDC mismatch')
        path=E.inputs(n)['odb']
        tasks[n]=dict(group=ids[n],sdc=str(sdc[0]),sdc_hash=sha(sdc[0]),period_ps=ps,
                      odb=str(path),odb_hash=sha(path))
    return tasks


def needed(row,key):
    if key=='slew':
        return any(m['slew']>0 or m['cap']>0 for m in row['metrics'].values())
    return any(m['setup_ps']<0 for m in row['metrics'].values())


def prepare():
    reg=dict(snapshot=validate(),tasks=roster(),actions=OPS,orders=[list(OPS),list(OPS)[::-1]],
             scope='Measured GRT responses under fixed stress including both orders. No live writes.',
             model_requests=0,paper_data=False,formal_launch_allowed=False,strict='UNKNOWN',
             issue='Attempt the next action if its target remains and placement and area checks pass. '
                   'Isolated branches only. A branch probe is not a retained edit.')
    OUT.mkdir()
    save(OUT/'registration.json',reg)
    (OUT/'sha256').write_text(sha(OUT/'registration.json')+'\n')


def run(n):
    import asap7_feedback_eda as eda
    reg=read(OUT/'registration.json')
    check(sha(OUT/'registration.json')==(OUT/'sha256').read_text().strip()
          and validate()==reg['snapshot'] and roster()==reg['tasks'] and OPS==reg['actions'],'drift')
    d=OUT/n
    d.mkdir()
    ctx=eda.prepare(n,Path(reg['tasks'][n]['sdc']))
    check(ctx.period_ps==reg['tasks'][n]['period_ps'],'SDC period changed')
    root=eda.step(ctx,d/'start')
    results=[]
    try:
        check(root['status']=='MEASURED','unverified first observation')
        for order in reg['orders']:
            parent=root
            steps=[]
            for key in order:
                if not needed(parent,key):
                    break
                tag='-'.join(steps+[key])
                trial=eda.step(ctx,d/tag,action=OPS[key],parent=parent)
                results.append(dict(parent='-'.join(steps) or 'start',trial=tag,action=OPS[key],
                                    status=trial['status'],receipt=sha(d/tag/'result.json')))
                if trial['status']!='MEASURED' or not trial['area_ok'] or not trial['placement_ok']:
                    break
                steps.append(key)
                parent=trial
    finally:
        save(d/'index.json',dict(name=n,group=reg['tasks'][n]['group'],base=sha(d/'start/result.json'),
             transitions=results,root_odb=reg['tasks'][n]['odb_hash'],strict='UNKNOWN'))
    print(n,results,flush=True)
    return int(any(r['status']!='MEASURED' for r in results))


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['collect']:
        prepare()
        def call(n):
            with (OUT/(n+'.log')).open('x') as f:
                return subprocess.run([sys.executable,'-B',__file__,n],cwd=OUT,
                                      stdout=f,stderr=subprocess.STDOUT).returncode
        with ThreadPoolExecutor(3) as workers:
            codes=list(workers.map(call,E.designs))
        print(codes)
        sys.exit(int(any(codes)))
    elif len(sys.argv)==2 and sys.argv[1] in E.designs:
        sys.exit(run(sys.argv[1]))
    else:
        raise SystemExit('collect')
