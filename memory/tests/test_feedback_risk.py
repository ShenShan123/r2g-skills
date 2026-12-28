"""Regression tests for the offline risk screen. No RTL files required."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import feedback_risk as risk
import asap7_risk_study as study


def sample(name,x,y,origin=None,fit=True):
    return dict(key=name,origin=origin or name,x={'a':x,'b':None},value=y,fit=fit)


def test_transitive_split_and_no_empty_origin():
    edges={'a':{'rtl:1'},'b':{'repo:2'},'c':{'rtl:1','repo:2'},'d':{'repo:4'}}
    assert risk.partitions(edges)==dict(a='a',b='a',c='a',d='d')
    with pytest.raises(ValueError):
        risk.partitions({'a':set()})


def test_whole_origin_and_exploration_excluded_before_transforms():
    data=[sample('a1',2,1,'a'),sample('a2',20,0,'a'),sample('b',3,0),
          sample('c',7,1),sample('post',99,1,fit=False)]
    def target():
        return next(r for r in risk.evaluate(data,['a'],binary=True) if r['key']=='a1')
    before=target()
    assert before['train_origins']==['b','c']
    assert before['constant']==.5 and before['event_origins']==1
    for i in (1,4):
        data[i].update(x={'a':-1.e12},value=1-data[i]['value'])
    assert target()==before


def test_unknown_is_not_a_control():
    data=[sample('a',1,1),sample('b',2,0),sample('c',3,None)]
    result=risk.evaluate(data,['a'],binary=True)
    assert result[0]['prediction'] is None and result[1]['prediction'] is None
    assert result[2]['prediction'] is not None
    m=risk.metrics(result,True)
    assert m['states']==2 and not m['scored'] and m['events']==1


def test_imputation_uses_training_means_and_equal_origins():
    train=[sample('a1',0,1,'a'),sample('a2',0,1,'a'),sample('b',10,0)]
    test=[sample('d',None,1),sample('e',5,0)]
    scores,avg=risk._predict(train,test,['a','b'],True)
    assert scores==pytest.approx([.5,.5]) and avg==.5
    assert risk.balanced(['a','a','b'],[1.,1.,0.])==.5
    assert risk._predict(train,[sample('d',1e10,None)],['a'],True)[0]==[0.]


def test_no_label_leakage_into_outer_intervals():
    data=[sample(str(i),i,i/9) for i in range(11)]
    def first():
        return risk.evaluate(data,['a'],intervals=True)[0]
    a=first()
    data[0]['value']=1.e5
    b=first()
    for k in ('low','high','prediction','constant'):
        assert a[k]==b[k]
    assert a['low']<a['high']
    with pytest.raises(ValueError):
        risk.deletion_intervals(data,data[:1],['a'])


def test_sparse_intervals_abstain_even_with_many_sibling_states():
    train=[sample(str(i),i,i%3,str(i%8)) for i in range(72)]
    assert risk.deletion_intervals(train,[sample('x',3,5)],['a'])==[(None,None)]
    with pytest.raises(ValueError):
        risk.evaluate(train,['a'],binary=True,intervals=True)


def test_holdout_error_uses_group_maximum():
    train=[sample(str(i),0,0.) for i in range(9)]+[sample('z',0,2.,'8')]
    assert risk.deletion_intervals(train,[sample('x',0,0.)],['a'])==[(-2.,2.)]


def test_bad_inputs_rejected():
    with pytest.raises(ValueError):
        risk.evaluate([sample('x',1,0),sample('x',2,1)],['a'])
    with pytest.raises(ValueError):
        risk._predict([sample('x',1,5)], [sample('t',1,1)], ['a'], True)


def test_unknown_has_no_attempted_delta():
    assert set(study.response({},dict(status='UNKNOWN')).values())=={None}
    assert study.difference(0.,None) is None and study.difference(0.,2.)==-2.


def test_attempted_regression_not_replaced_by_recovered_layout(monkeypatch):
    monkeypatch.setattr(study.planner,'transition',lambda *_: dict(keep=False))
    def row(wns,tns,slew,area):
        return dict(status='MEASURED',period_ps=1000,cost=dict(wall_s=7.),
                    metrics={'SS':dict(setup_ps=wns,setup_tns_ps=tns,setup_count=2,
                                       slew=slew,rounded_area_um2=area)})
    raw=study.response(row(-4.,-7.,5,100),row(-6.,-11.,0,103))
    assert raw==pytest.approx(dict(reject=1,delta_wns=-.002,delta_tns=-.002,
                                    slew_reduction=1.,delta_area_pct=3.,wall_s=7.))
    assert study.response(row(-4.,-7.,0,100),row(-6.,-11.,0,103))['slew_reduction'] is None


def test_features_never_see_labels_and_counts_logged():
    x=dict.fromkeys(study.ALL)
    x.update(setup_count=10,slew_count=0,critical_max_fanout=5)
    v=study.model_inputs(dict(x=x,y=dict(S_reject=1),key='IP'))
    assert set(v)==set(study.ALL) and v['setup_count']==pytest.approx(2.397895)
    assert v['critical_max_fanout']==pytest.approx(1.7917595)
    assert v['depth'] is None and 'IP' not in v
