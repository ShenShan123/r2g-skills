"""Pre-action, strictly held-out numeric envelope diagnostic. No authorization."""
from math import isclose
from responses import VIEWS, to_samples
from extract import TRUTH, HERE, OLD, risk, study, read, check, csvread, export, comp

TARGETS=('wns','tns','count','area','slew')

def breach(x,p):
    scores={'wns':-p['wns']/x['depth']-comp.MAX_GROWTH,
            'tns':-p['tns']/x['tns_per_endpoint']-comp.MAX_GROWTH,
            'count':-p['count']-comp.MAX_GROWTH,
            'area':(p['area']-x['area_headroom_pct'])/100}
    k=max(scores,key=scores.get)
    return scores[k],k,int(scores[k]>0 or scores['area']>=0)

def truth(t):
    return int(t.get('assessment')=='excessive_setup_loss')

def direct(data,fields,prior):
    b=[dict(key=r['key'],origin=r['origin'],fit=True,value=r['abandoned'] if prior else truth(r),
            x=study.model_inputs(r)) for r in data]
    return {a['key']:a['prediction'] for a in risk.evaluate(b,fields,binary=True)}

def predict(data,view,omitted='',cached=None):
    fields=VIEWS[view]
    b0=direct(data,fields,True)
    b1=direct(data,fields,False)
    if cached is None:
        raw={(a['key'],target):a for target in TARGETS for a in risk.evaluate(to_samples(data,target),fields)}
    else:
        raw={(a['key'],a['target']):a for a in cached if a['stage']=='S' and a['view']==view}
    results=[]
    for r in data:
        key=r['key']
        row={t:raw[key,t] for t in TARGETS}
        point={t:float(row[t]['prediction']) for t in TARGETS}
        sc,k,label=breach(r['x'],point)
        actual,dim,y=breach(r['x'],r['y'])
        check(y==truth(r) and r['y']['slew']==1.,'raw gate')
        check(r['abandoned'] is None or r['abandoned']==y,'terminal')
        extra={}
        if cached is not None:
            check(all(r['origin'] not in v['train_origins'].split('|') for v in row.values()),'leak')
            good={t:float(row[t]['low' if t=='area' else 'high']) for t in TARGETS}
            bad={t:float(row[t]['high' if t=='area' else 'low']) for t in TARGETS}
            a,_,u=breach(r['x'],good)
            z,_,v=breach(r['x'],bad)
            check(a<=sc<=z,'point interval mismatch')
            extra=dict(lower=a,upper=z,envelope='exceeds' if u else 'inside' if not v else 'uncertain',
            pred_slew_reduction=point['slew'],observed_slew_reduction=r['y']['slew'],
            predicted_wns_growth=-point['wns']/r['x']['depth'],
            predicted_tns_growth=-point['tns']/r['x']['tns_per_endpoint'],
            predicted_count_growth=-point['count'],predicted_area_growth_pct=point['area'])
        results.append(dict(view=view,omit=omitted,key=key,origin=r['origin'],regression=r['reject'],
                  exceeded=y,terminal_known=int(r['abandoned'] is not None),observed_excess=actual,
                  observed_driver=dim,score=sc,predicted_driver=k,predicted_exceed=label,
                  direct_old=b0[key],direct_gate=b1[key],**extra))
    return results

def auc(rows,k):
    pairs=[(a[k],b[k]) for a in rows for b in rows if a['exceeded'] and not b['exceeded']]
    return sum((u>v)+.5*(u==v) for u,v in pairs)/len(pairs) if pairs else None

def metric(rows,which):
    rows=[r for r in rows if (which.startswith('all') or r['regression']) and
          (which.endswith('gate') or r['terminal_known'])]
    sums=[sum(r['exceeded']==a and r['predicted_exceed']==b for r in rows)
                for a,b in [(1,1),(0,1),(1,0),(0,0)]]
    return dict(view=rows[0]['view'],omit=rows[0]['omit'],sample=which,n=len(rows),
                origins=len(set(r['origin'] for r in rows)),events=sum(r['exceeded'] for r in rows),
                event_origins=len(set(r['origin'] for r in rows if r['exceeded'])),
                auc_old=auc(rows,'direct_old'),auc_gate=auc(rows,'direct_gate'),auc_score=auc(rows,'score'),
                **dict(zip(['TP','FP','FN','TN'],sums)),
                **({k:sum(r['envelope']==k for r in rows) for k in ('inside','uncertain','exceeds')}
                       if 'envelope' in rows[0] else {}))

def run():
    data=[r for r in read(HERE/'attempts.json') if r['stage']=='S' and r['status']=='MEASURED']
    prior={r['key']:float(r['prediction']) for r in csvread(OLD/'diagnostic/predictions.csv')
                 if r['task']=='S_abandoned' and r['fit']=='True'}
    ref={r['s_receipt']:r for r in csvread(TRUTH) if r['cohort']=='planned'}
    check(len(data)==32 and {r['post'] for r in data if r['reject']}==set(ref),'sample')
    for r in data:
        if r['reject']:
            a=ref[r['post']]
            check(a['isolation_reason']==r['assessment'] and (a['isolated_grant']=='False')==bool(truth(r)),'gate')
    held=csvread(HERE/'oof.csv')
    allrows=[]; metrics=[]; sensitivity=[]
    for view in VIEWS:
        result=predict(data,view,cached=held)
        if view=='all':
            check(all(isclose(a['direct_old'],prior[a['key']],abs_tol=1.e-11) for a in result),'old mismatch')
        allrows.extend(result)
        for scope in ['reg_gate','reg_known','all_known','all_gate']:
            metrics.append(metric(result,scope))
        for origin in sorted({d['origin'] for d in data}):
            rows=predict([r for r in data if r['origin']!=origin],view,origin)
            sensitivity.append(metric(rows,'reg_gate'))
    export(HERE/'envelope.csv',allrows)
    export(HERE/'auc.csv',metrics)
    export(HERE/'sensitivity.csv',sensitivity)
    for a in metrics:
        print(a['view'],a['sample'],*(round(a[f],4) for f in ('auc_old','auc_gate','auc_score')),
              *(a[f] for f in ('TP','FP','FN','TN','inside','uncertain','exceeds')))

if __name__=='__main__':
    run()
