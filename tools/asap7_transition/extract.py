"""Bound pre-action observations and attempted changes. Never execute the toolchain."""
import csv
import sys
import json
import hashlib
from collections import Counter
from pathlib import Path

HERE=Path.cwd()
ROOT=Path(__file__).resolve().parents[2]
BASE=ROOT.parent
OLD=BASE/'checks/asap7-risk-20261228'
TRUTH=BASE/'checks/asap7-transition-20261228/truth/s_regressions.csv'
EVIDENCE=BASE/'runs/asap7-margin-20261228-r1'
FROZEN=BASE/'runs/asap7-ranking-20261228-r1/code/memory/scripts'
DIAGNOSTICS=ROOT/'memory/scripts'


def pinned(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise ValueError(f'unexpected archive revision: {path}')


# Only import the frozen reader that supplied the original measurements.
manifest=FROZEN.parents[2]/'snapshot.json'
pinned(manifest,'2db4cd6828fcd0efdec80e3a17cf9508c7f44e4b4f0c4f8c4140bad2b1192ebe')
pins=json.loads(manifest.read_bytes())['files']
for script in FROZEN.glob('*.py'):
    pinned(script,pins['memory/scripts/'+script.name])
for path,digest in pins.items():
    if path.startswith('memory/scripts/') and path.endswith('.py'):
        pinned(FROZEN.parents[2]/'code'/path,digest)
sys.path[:0]=[str(FROZEN),str(DIAGNOSTICS)]
from asap7_sta_audit import read,sha,save,check,scalar
import asap7_engineering as E
import feedback_compensation as comp
import feedback_planner as P
import feedback_coupling as paths
import asap7_risk_study as study
import feedback_risk as risk


def csvread(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def export(path,rows):
    with path.open('x',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows(rows)


def verify():
    pinned(TRUTH,'62f78744791a29fff032a0fdd900863ee57e22eec1289083c006649426730b20')
    for folder,digest in [
            (OLD/'diagnostic','9b51cb431aec887da8d52b9dd843e573c9e1ea7a560a34bce272542941efdc93'),
            (BASE/'checks/asap7-margin-20261228','d1804670da92c84433044522d85db6e598f0706d8a71e44321f2f0b37c020a6d'),
            (BASE/'checks/asap7-ranking-20261228','4d07a2dbf2acaa6408dd238f723f29fe91d9f1ba2059ad1897393d09250c5d2f')]:
        pinned(folder/'SHA256SUMS',digest)
        for line in (folder/'SHA256SUMS').read_text().splitlines():
            h,rel=line.split(None,1)
            check(sha(folder/rel)==h,'changed '+rel)
    for name,h in [('feedback_risk','547cc5b19d332c262eedbf2c5cffbed53fd36e8f228ca930e81ab5ac7b9079de'),
                   ('asap7_risk_physical','503a1274db4fa895b4628b80ed8e40a3f7cc4557945828baed35fbecda3faf34'),
                   ('asap7_risk_study','1a06106f68dfeab81b82a26c6f614efe7880c7a378bf68a83185eb268ca1d33b')]:
        check(sha(DIAGNOSTICS/(name+'.py'))==h,'changed diagnostics')
    check(comp.MAX_GROWTH==.05,'guard drift')


def values(pre,post):
    a,b=pre['metrics']['SS'],post['metrics']['SS']
    p=pre['period_ps']
    def reduction(k):
        return 1.-b[k]/a[k] if a[k] else None
    return dict(wns=(b['setup_ps']-a['setup_ps'])/p,
        tns=(b['setup_tns_ps']-a['setup_tns_ps'])/(a['setup_count']*p) if a['setup_count'] else None,
        count=reduction('setup_count'),slew=reduction('slew'),
        area=100*(b['rounded_area_um2']/a['rounded_area_um2']-1),
        seconds=post['cost']['wall_s'])


def parent_features(pre):
    home=Path(pre['out'])
    files=read(home/'inputs.json')['files']
    log,=[Path(k) for k in files if k.endswith('2_1_floorplan.log')]
    check(files[str(log)]==sha(log),'floorplan drift')
    floor=scalar(log.read_text(),r'^Design area (\d+) um\^2')
    if pre['metrics']['SS']['setup_count']:
        return study.observe(pre,floor,.55)
    m=pre['metrics']['SS']
    # No violated setup path sidecar. Never attach the first parent's graph here.
    features=dict.fromkeys(study.ALL)
    features.update(depth=0.,setup_count=0,slew_count=m['slew'],
        area_headroom_pct=100*((floor-.5)*1.55/(m['rounded_area_um2']+.5)-1),
        utilization=paths._utilization(home,pre,(home/'SS.log').read_text()))
    return features


def extract():
    verify()
    features={r['key']:r for r in csvread(OLD/'diagnostic/features.csv')}
    targets={r['key']:r for r in csvread(OLD/'diagnostic/targets.csv')}
    t=BASE/'checks/asap7-margin-20261228'
    ledger={r['item']:r for r in csvread(t/'ledger.csv')}
    data=[]
    for case in csvread(t/'orders.csv'):
        name,group=case['design_id'],case['group']
        if group not in ('P90','P95'):
            continue
        key='/'.join(('order',name,group,case['period_ps']))
        f=features[key]
        folder=(EVIDENCE/'p90' if group=='P90' else EVIDENCE)/name
        root=E._row(folder/'root',f['parent'])
        check(case['root_odb']==root['odb_sha256'] and root['period_ps']==int(case['period_ps']),'wrong state')
        x=parent_features(root)
        check(all((float(f[k]) if f[k] else None)==x[k] for k in study.ALL),'parent drift')
        for order in ('ST','TS'):
            path=folder/order
            if group=='P95' and not path.exists():
                path=EVIDENCE/'p90/unstarted95'/name/order
            keep=case[order]!='UNKNOWN'
            if keep:
                E._order(path,root,order,case)
            parent=root
            mode='initial'
            for i,step in enumerate(('first','second')):
                action=order[i]
                d=path/step
                label=str(d.relative_to(EVIDENCE))
                if label not in ledger:
                    check(i==1 and not (d/'result.json').exists(),'missing recorded attempt')
                    break
                check(parent['status']=='MEASURED','unbound parent')
                trial=E._trial(parent,E.OPS[action],d)
                check(trial['artifacts']['constraint.sdc']==root['artifacts']['constraint.sdc']
                      and trial['status']==ledger[label]['status']
                      and trial['cost']['wall_s']==float(ledger[label]['wall_s'])
                      and not trial['cost']['model_requests'],'receipt mismatch')
                row=dict(key=key,origin=f['fold'],source=f['origin'],order=order,step=i+1,
                    stage=order[:i+1],mode=mode,policy_reachable=(mode!='unapproved_probe'),
                    pre=sha(Path(parent['out'])/'result.json'),post=sha(d/'result.json'),
                    parent=parent['odb_sha256'],cost=trial['cost'],status=trial['status'],
                    x=x if i==0 else parent_features(parent),y={},final=case[order+'_reason'])
                data.append(row)
                if trial['status']!='MEASURED':
                    check(not keep,'missing observation')
                    break
                row['y']=values(parent,trial)
                row['new']=sorted(P.read_state(trial)['deficits'].keys()-P.read_state(parent)['deficits'].keys())
                if i==0:
                    meas=P.transition(root,root,trial)
                    row['reject']=int(not meas['keep'])
                    row['abandoned']=int(case[order+'_reason']=='no_isolated_grant') if keep else None
                    check(row['reject']==int(targets[key][action+'_reject']),'different rejection')
                    if not meas['keep']:
                        offer=comp.assess(root,root,trial,remaining=2,headroom=x['area_headroom_pct']/100,
                                          candidates=[E.OPS[order[1]]])
                        mode='isolation' if offer['eligible'] else 'unapproved_probe'
                        row['assessment']=offer['reason']
                        if keep:
                            check(offer['eligible'] == (row['abandoned']==0),'grant drift')
                    else:
                        mode='retained'
                parent=trial
    counts=Counter(r['stage'] for r in data)
    check(counts['S']==counts['T']==34,'cohort')
    return data


def run():
    rows=extract()
    print(Counter((r['stage'],r['mode'],r['status']) for r in rows))
    save(HERE/'attempts.json',rows)
    export(HERE/'attempts.csv',[dict({k:v for k,v in r.items() if k not in ('x','y','cost')},
               **r['y'],**{'cost_'+k:v for k,v in r['cost'].items()}) for r in rows])
