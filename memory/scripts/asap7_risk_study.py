"""Offline origin-held-out kinematics for the sealed ASAP7 stage study.

No model calls, no EDA, no automatic authorization. The output must be a new
directory. Run with /opt/anaconda3/bin/python -B, which includes NumPy.
"""
import argparse
import csv
import math
from collections import Counter, defaultdict
from pathlib import Path

import asap7_engineering as E
import asap7_risk_physical as physical
import feedback_risk as risk
import feedback_coupling as paths
import feedback_planner as planner
from asap7_sta_audit import check, read, save, scalar, sha

ENVELOPE='b6a32e1651827043eb9aac9f856d7e9742a1a33f445420ec494498375756a19b'
SEALED='30f9daf16ee3f6ce2b41b4eae0a1f8e7356e6240ec1768ad90643b9c469249cc'
TIME=('depth','tns_per_endpoint','setup_count','slew_count')
CONTEXT=TIME+('overlap','area_headroom_pct','utilization')
ALL=CONTEXT+tuple(k for k in physical.FIELDS if k not in
                  ('violating_endpoint_fraction','slew_violations_per_total_net'))
ACTIONS=('S','T')
METRICS=('reject','delta_wns','delta_tns','slew_reduction','delta_area_pct','wall_s')


def observe(row, floor, cap):
    state=planner.read_state(row)
    check('SS.setup' in state['deficits'] and state['area_ok'],'not an eligible parent')
    trace=paths.observe(row['out'],row)
    w,t,n=state['deficits']['SS.setup']
    period=row['period_ps']
    x=dict(depth=w/period,tns_per_endpoint=t/(period*n),setup_count=n,
           slew_count=row['metrics']['SS']['slew'],
           area_headroom_pct=100*((floor-.5)*(1+cap)/(state['area']+.5)-1),
           utilization=trace.get('utilization'),overlap=planner.sequences.overlap(state,trace,'SS.slew'))
    x.update(physical.extract(row))
    check(all(v is None or planner.finite(v) for v in x.values()),'invalid measurement')
    return x


def response(before, after):
    """Score the attempted edit, never a substituted post-rollback state."""
    check(after['status'] in ('MEASURED','UNKNOWN'),'unexpected result')
    if after['status']=='UNKNOWN':
        return dict.fromkeys(METRICS)
    move=planner.transition(before,before,after)
    m,n=before['metrics']['SS'],after['metrics']['SS']
    p=before['period_ps']
    return dict(reject=int(not move['keep']),
                delta_wns=(n['setup_ps']-m['setup_ps'])/p,
                delta_tns=(n['setup_tns_ps']-m['setup_tns_ps'])/(p*m['setup_count']),
                slew_reduction=((m['slew']-n['slew'])/m['slew'] if m['slew'] else None),
                delta_area_pct=100*(n['rounded_area_um2']/m['rounded_area_um2']-1),
                wall_s=after['cost']['wall_s'])


def difference(a,b):
    return None if a is None or b is None else a-b


def measured(parent, child):
    check(parent['artifacts']['constraint.sdc']==child['artifacts']['constraint.sdc'],'constraint drift')
    return response(parent,child)


def order_targets(r,home,root,archive):
    y={}
    proofs={}
    for action,order in zip(ACTIONS,('ST','TS')):
        path=home/order
        if not path.is_dir() and r['group']=='P95':
            path=archive/'p90/unstarted95'/root['name']/order
        trial=E._trial(root,E.OPS[action],path/'first')
        y.update({action+'_'+k:v for k,v in measured(root,trial).items()})
        proofs[action]=dict(first=sha(path/'first/result.json'),status=trial['status'],cost=trial['cost'])
        retained=blocked=None
        if r[order]!='UNKNOWN':
            E._order(path,root,order,r)
            result=read(path/'order.json')
            check(planner.transition(root,root,trial)==result['first']
                  and r[order+'_reason']==result['reason'],'conflicting transition')
            retained=result['residual']['severity']
            # The failed edge and an ultimately successful compensation must
            # have distinct labels. Unobserved recovery stays unknown.
            blocked=int(not result['first']['keep'] and result['reason']=='no_isolated_grant')
            proofs[action]['order']=r[order+'_proof']
        y[action+'_abandoned']=blocked
        y[order+'_severity']=retained
    y['TS_minus_ST']=difference(y['TS_severity'],y['ST_severity'])
    return y,proofs


def load(base):
    root=base/'runs'/(E.STUDY+'-r1')
    logs=base/'checks'/E.STUDY
    # Re-derive all closed and interrupted chains and third-step bindings.
    book=base/'runs/asap7-review-20261228-r1/engineering.json'
    check(sha(book)==SEALED,'index drift')
    # The registered live run additionally binds its own three target designs.
    evidence={k:v for k,v in read(book).items() if k not in ('targets','scope')}
    check(E.compile_study(base)==evidence,'study drift')
    manifest=base/'runs/asap7-u80-qual-20261226-r1/episodes/C00231/manifest.json'
    check(sha(manifest)==ENVELOPE,'changed envelope')
    cap=read(manifest)['area']['stdcell']['soft_rel_increase']
    owners={}
    audits={}
    for name in E.SELECTIONS:
        folder=base/'checks'/name/'inventory'
        for key,proj in read(folder/'selection.json')['projects'].items():
            check(key not in owners,'ambiguous project')
            owners[key]=E.identity(proj)
            audits[key]=folder/key/'audit.json'
    tokens=defaultdict(set)
    rows=[]
    def add(parent,kind,part,y,proof):
        n=parent['name']
        origin=owners[n]
        check(origin and origin['groups'] and origin['rtl'],'missing origin')
        tags=tokens[n]
        tags.update('repo:'+k for k in origin['groups'])
        tags.update('rtl:'+k for k in origin['rtl'])
        tags.update(('top:'+origin['top'],'ip:'+origin['design'],'layout:'+parent['odb_sha256']))
        audit=read(audits[n])
        log=Path(audit['floorplan_log'])
        check(sha(log)==audit['floorplan_sha256']==read(Path(parent['out'])/'inputs.json')['files'][str(log)],
              'floorplan drift')
        floor=scalar(log.read_text(),r'^Design area (\d+) um\^2')
        rows.append(dict(key='/'.join((kind,n,part,str(parent['period_ps']))),design=n,kind=kind,
                         fit=part!='midpoint',period_ps=parent['period_ps'],source=origin['groups'],
                         pre=sha(Path(parent['out'])/'result.json'),layout=parent['odb_sha256'],
                         x=observe(parent,floor,cap),y=y,proof=proof))
    for r in csv.DictReader((logs/'orders.csv').read_text().splitlines()):
        group=r['group']
        if group not in ('P90','P95','midpoint'):
            continue
        folder=root/{'P90':'p90','P95':'','midpoint':'boundary'}[group]/r['design_id']
        parent=E._row(folder/'root')
        check(parent['name']==r['design_id'] and parent['period_ps']==int(r['period_ps'])
              and parent['odb_sha256']==r['root_odb'],'wrong start')
        home=folder/'0' if group=='midpoint' else folder
        add(parent,'order',group,*order_targets(r,home,parent,root))
    pack=read(logs/'engineer-candidates.json')
    units={r['proof']:r for r in pack['repair_examples']}
    for item in pack['paired']:
        parent=E._row(Path(units[item['zero']]['parent']),item['pre'])
        y,proof={},{}
        for name, op in (('zero','T'),('two_hundred','M')):
            unit=units[item[name]]
            after=E._trial(parent,E.OPS[op],Path(unit['trial']),unit['proof'])
            y.update({op+'_'+k:v for k,v in measured(parent,after).items()})
            proof[op]=dict(hash=unit['proof'],status=after['status'],cost=after['cost'])
            severity=None
            if after['status']=='MEASURED':
                severity=planner.transition(parent,parent,after)['current']['severity']
            y[op+'_severity']=severity
        y['M_minus_T']=difference(y['M_severity'],y['T_severity'])
        add(parent,'margin',item['prefix'],y,proof)
    groups=risk.partitions(tokens)
    for r in rows:
        r['origin']=groups[r['design']]
    check(len(rows)==len({r['key'] for r in rows})==51,'incomplete cohort')
    return rows


def model_inputs(row):
    values={}
    for f in ALL:
        v=row['x'][f]
        if v is not None and f.endswith(('_count','fanout')):
            v=math.log1p(v)
        values[f]=v
    return values


def export(path, rows):
    with path.open('x',newline='') as out:
        writer=csv.DictWriter(out,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(base, out):
    out.mkdir(parents=True,exist_ok=False)
    rows=load(base)
    save(out/'evidence.json',rows)
    summary=[]
    predictions=[]
    for scope in ('order','margin-ST','margin-TS'):
        part=[r for r in rows if r['kind']=='order'] if scope=='order' else [
            r for r in rows if r['kind']=='margin' and r['key'].split('/')[2]==scope[-2:]]
        targets=sorted(part[0]['y'])
        for target in targets:
            contrast='_minus_' in target
            binary=target.endswith(('_abandoned','_reject'))
            variants={'timing':TIME,'context':CONTEXT,'all':ALL}
            if contrast or target.endswith(('_reject','_abandoned')):
                variants.update({field:(field,) for field in ALL})
            samples=[dict(key=r['key'],origin=r['origin'],fit=r['fit'],
                          x=model_inputs(r),value=r['y'][target]) for r in part]
            for label,features in variants.items():
                result=risk.evaluate(samples, features, binary=binary, intervals=contrast and label=='all')
                summary.append(dict(scope=scope,target=target,features=label,**risk.metrics(result,binary)))
                if label=='all':
                    predictions.extend(dict(scope=scope,target=target,**r) for r in result)
    export(out/'metrics.csv',summary)
    save(out/'predictions.json',predictions)
    save(out/'summary.json',dict(automatic_execution=False,paper_data=False,strict='UNKNOWN',
              model_requests=0,tokens=0,orfs_flows=0,write_back=False,
              starts=dict(Counter(r['kind'] for r in rows)),
              folds={g:sorted({r['design'] for r in rows if r['origin']==g}) for g in sorted({r['origin'] for r in rows})},
              model='Origin-balanced fixed ridge, fold-local mean imputation, log1p counts',
              fields=ALL,main=[r for r in summary if r['features']=='all']))
    print(out)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    run(args.workspace.resolve(),args.output.resolve())
