"""All four synchronous path classes on the benchmark-only 20 percent IO profile.

Both thresholds are predictions from unchanged layouts. Replay both corners,
require actual slack signs, and never use this analysis to start paired runs.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import math
from pathlib import Path

from asap7_sta_audit import check, isolated, measure, read, save, sha, overlay, parse, tcl

SLOPES={'rr':1,'ir':0.8,'ro':0.8,'io':0.6}


def envelope(period,stats):
    check(period==5000 and stats['rr_ps'] is not None,'Missing U80 reference')
    values={k:stats[k+'_ps'] for k in SLOPES if stats[k+'_ps'] is not None}
    check(all(math.isfinite(v) and abs(v)<1e9 for v in values.values()),'Unmeasured path')
    check(abs(min(values.values())-stats['setup_ps'])<0.02,'Path groups do not explain setup WNS')
    bounds={k:Decimal(period)-Decimal(str(v))/Decimal(str(SLOPES[k])) for k,v in values.items()}
    key=max(bounds,key=bounds.get)
    t=bounds[key]
    stress,control=math.floor(t*Decimal('0.95')),math.ceil(t*Decimal('1.05'))
    check(0<stress<control,'Invalid clock pair')
    return dict(minimum_ps=float(t),limiting_class=key,bounds_ps={k:float(v) for k,v in bounds.items()},
                stress_ps=stress,control_ps=control)


def verified(src):
    p=read(src/'plan.json')
    data=read(src/'result.json')
    check(p['schema']=='asap7-postroute-screen-1' and p['io_contract']=='BENCHMARK_ONLY' and
          p['formal_launch_allowed'] is False and data['input_hashes_verified'] is True and
          all(x['complete'] for x in data['screen'].values()),'Incomplete or incompatible input')
    check(all(sha(Path(f))==h for f,h in p['pins'].items()),'Changed input')
    # Do not silently change the measurement program between pressure screens.
    check(sha(Path(__file__).with_name('asap7_sta_audit.py'))==
          sha(src.parent/'code/memory/scripts/asap7_sta_audit.py'),'Changed STA program')
    for row in data['rows']:
        loc=src/row['design']/(row['case']+'-'+row['corner'])
        check(row['status']=='MEASURED' and row==read(loc/'receipt.json') and
              all(sha(loc/f)==h for f,h in row['hashes'].items()),'Changed reference')
    return p,data['rows']


def check_prediction(references,row):
    # The pressure period comes from SS, but a change in period preserves
    # the original offsets of each corner, not those of the limiting corner.
    params=references[row['design'],row['corner']]
    model=envelope(5000,params)['bounds_ps']
    m=row['measurement']
    check(all((m[k+'_ps'] is not None)==(k in model) for k in SLOPES),'Group set changed')
    error=max(abs(m[k+'_ps']-SLOPES[k]*(row['period_ps']-v)) for k,v in model.items())
    check(error<0.1,'Group prediction error over 0.1 ps')
    return error


def saved_case(previous,plan,name,kind,corner,period):
    path=previous/name/(kind+'-'+corner)
    row=read(path/'receipt.json')
    job=plan['jobs'][name]
    check((row['design'],row['case'],row['corner'],row['period_ps'])==(name,kind,corner,period)
          and row['profile']=='orfs20' and row['rc']==0 and row['status']=='MEASURED'
          and row['model_requests']==row['tokens']==row['orfs_flows']==0
          and row['openroad_invocations']==1 and row['formal_launch_allowed'] is False,
          'Incompatible existing measurement')
    check(row['hashes']=={k:sha(path/k) for k in ['constraint.sdc','measure.tcl','sta.log']},
          'Changed measurement files')
    expected=overlay(Path(job['sdc']).read_text(),job['top'],job['port'],period,'orfs20')
    check((path/'constraint.sdc').read_text()==expected and
          (path/'measure.tcl').read_text()==tcl(job,plan['libraries'][corner])
          and parse((path/'sta.log').read_text(),'orfs20')==row['measurement'],'Replay mismatch')
    return row


def main(src,dst,previous=None):
    plan,old=verified(src)
    reference={r['design']:r for r in old if r['case']=='orfs20' and r['corner']=='SS'}
    check(set(reference)==set(plan['jobs']),'Missing slow reference')
    limits={n:envelope(r['period_ps'],r['measurement']) for n,r in reference.items()}
    dst.mkdir(parents=True,exist_ok=False)
    meta=dict(source=str(src),source_hash=sha(src/'result.json'),slopes=SLOPES,
              limits=limits,formal_launch_allowed=False,paper_data=False,
              source_plan_hash=sha(src/'plan.json'),program_sha256=sha(Path(__file__)))
    if previous is not None:
        prior=read(previous/'pressure-plan.json')
        check(all(v==prior[k] for k,v in meta.items() if k!='program_sha256'),
              'Original data or pressure rule changed')
        meta.update(reconciled_from=str(previous),prior_plan_sha256=sha(previous/'pressure-plan.json'))
    save(dst/'pressure-plan.json',meta)
    jobs=[(n,k,c,limits[n][k+'_ps']) for n in limits for k in ('control','stress') for c in ('FF','SS')]
    reused=[]
    calls=[]
    for n,k,c,t in jobs:
        prev,=[r for r in old if (r['design'],r['case'],r['corner'])==(n,k,c)]
        check(prev['profile']=='orfs20','Incorrect IO policy')
        if prev['period_ps']==t:
            reused.append(dict(prev,origin=str(src)))
        else:
            calls.append((n,k,c,t))
    if previous is not None:
        fresh=[saved_case(previous,plan,*args) for args in calls]
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            fresh=list(pool.map(lambda x:measure(dst,plan,*x),calls))
    verified(src)
    check(sha(src/'result.json')==meta['source_hash'] and sha(src/'plan.json')==meta['source_plan_hash'],
          'Source changed during replay')
    rows=reused+[dict(x,origin=str(previous or dst)) for x in fresh]
    corner_base={(r['design'],r['corner']):r['measurement'] for r in old if r['case']=='orfs20'}
    errors=[]
    audit={}
    for name in limits:
        for r in rows:
            if r['design']!=name or r['status']!='MEASURED':
                continue
            errors.append(check_prediction(corner_base,r))
        x={(r['case'],r['corner']):r['measurement'] for r in rows
           if r['design']==name and r['status']=='MEASURED'}
        check(len(x)==4,'Missing replay')
        a,b,c,d=x['control','FF'],x['control','SS'],x['stress','SS'],x['stress','FF']
        contrast=(all(i['setup_ps']>=0 and not i['setup_count'] for i in (a,b,d)) and
                  c['setup_ps']<0 and c['setup_count']>0 and
                  all(i['hold_ps']>=0 and not i['hold_count'] for i in (a,b,c,d)))
        audit[name]=dict(verified_setup_flip=contrast,isolated_setup=isolated(a,b,c,d),
                         slow_control_slew=b['slew'],slow_stress_slew=c['slew'])
    save(dst/'result.json',dict(**meta,rows=rows,audit=audit,orfs_flows=0,model_requests=0,tokens=0,
                                max_error_ps=max(errors),reconciliation_calls=0 if previous else None,
                                extra_invocations=len(fresh),reused=len(reused),extra_seconds=sum(
                                    r['seconds'] for r in fresh)))
    print(audit)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('source',type=Path)
    ap.add_argument('destination',type=Path)
    ap.add_argument('--reconcile',type=Path,help='Verify a completed measurement set without launching tools')
    args=ap.parse_args()
    main(args.source.absolute(),args.destination.absolute(),args.reconcile.absolute() if args.reconcile else None)
