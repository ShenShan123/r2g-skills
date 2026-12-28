"""Independent checks of the offline fold, physical guard and error scale."""
from extract import TRUTH, HERE, OLD, check, csvread, read, risk, export, save
from math import isclose
from statistics import median
from collections import Counter

def rank_auc(samples,field):
    ranks=sorted(float(a[field]) for a in samples)
    pos=[float(a[field]) for a in samples if int(a['exceeded'])]
    n=len(pos)
    s=sum(ranks.index(u)+(ranks.count(u)+1)/2 for u in pos)
    return (s-n*(n+1)/2)/(n*(len(samples)-n))

def run():
    data=read(HERE/'attempts.json')
    sums=csvread(HERE/'responses.csv')
    oof=csvread(HERE/'oof.csv')
    env=csvread(HERE/'envelope.csv')
    truth=csvread(TRUTH)
    truth={r['s_receipt']:r for r in truth if r['cohort']=='planned'}
    for t in sums:
        rows=[a for a in oof if all(a[k]==t[k] for k in ('view','stage','target'))]
        groups={a['origin'] for a in rows}
        check(len(rows)==len(set(a['key'] for a in rows))==int(t['n']),'duplicate')
        check(all(set(a['train_origins'].split('|'))==groups-{a['origin']} for a in rows),'fold mismatch')
        for metric in ('constant','median','zero','prediction','clear'):
            if not t[metric]: continue
            m=risk.balanced([a['origin'] for a in rows],[abs(float(a['value'])-float(a[metric])) for a in rows])
            check(isclose(m,float(t[metric]),abs_tol=1.e-12),'MAE')
    for t in csvread(HERE/'auc.csv'):
        rows=[a for a in env if a['view']==t['view']
              and (t['sample'].startswith('all') or int(a['regression']))
              and (t['sample'].endswith('gate') or int(a['terminal_known']))]
        for col,field in [('direct_old','auc_old'),('direct_gate','auc_gate'),('score','auc_score')]:
            check(isclose(float(t[field]),rank_auc(rows,col)),'rank check')
    idx={(t['stage'],t['key']):t for t in data}
    rows=[]
    for e in env:
        if e['view']!='all': continue
        r=idx['S',e['key']]
        x=r['x']
        item=dict(key=r['key'],origin=r['origin'],regression=r['reject'],truth=e['exceeded'],
                  forecast=e['predicted_exceed'],interval=e['envelope'])
        a=truth.get(r['post'])
        for name,target,gate in [('wns','abs_wns_ps_growth_pct',x['depth']),
                                 ('tns','abs_tns_ps_growth_pct',x['tns_per_endpoint']),
                                 ('count','setup_endpoints_growth_pct',1)]:
            obs=-r['y'][name]/gate
            pred=float(e['predicted_'+name+'_growth'])
            if a:
                check(isclose(float(a[target])/100,obs,abs_tol=1.e-10),'physical discrepancy')
            item[name+'_observed_pct']=100*obs
            item[name+'_pred_pct']=100*pred
            item[name+'_error_in_5pct_windows']=abs(pred-obs)/.05
        if a:
            check(int(e['exceeded'])==int(a['max_5pct_pass']=='False'),'wrong side')
            item['subsequent']=a['settlement']
        rows.append(item)
    export(HERE/'physical_errors.csv',rows)
    report={}
    for label,sub in [('regression',[r for r in rows if r['regression']]),('all',rows)]:
        for field in ('wns','tns','count'):
            v=[a[field+'_error_in_5pct_windows'] for a in sub]
            report[label+'_'+field]=dict(n=len(v),median_error_windows=median(v),error_gt_window=sum(k>1 for k in v))
    for stage in ('S','T','ST','TS','GRT_diagnostic'):
        sub=[r for r in data if (stage==r['stage'] and r['policy_reachable']) or
                                 (stage=='GRT_diagnostic' and not r['policy_reachable'])]
        report[stage]=dict(attempts=len(sub),measured=sum(r['status']=='MEASURED' for r in sub),
            origins=len({r['origin'] for r in sub}),cost={k:sum(r['cost'][k] for r in sub) for k in sub[0]['cost']})
    report['n_scored']=len(oof)
    report['all_source_checks']='pass'
    report['order_exploratory_only']=read(OLD/'diagnostic/sanity.json')['TS_minus_ST']
    save(HERE/'checks.json',report)
    print(report)

if __name__=='__main__':
    run()
