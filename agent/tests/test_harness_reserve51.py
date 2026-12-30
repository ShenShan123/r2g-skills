from r2g_agent import harness_reserve51 as r
import pytest


def item(i,**edits):
    data=dict(scope=r.digest('common'),family=str(i),identity=r.digest(i),cells=7000,
              implementation_s=600.,signoff_s=240.,left_s=500.)
    return r.inputs(**dict(data,**edits))


def label(i):
    return r.observe(item(i,left_s=750),elapsed=750.,deadline=True,delivered=False,receipt=r.digest(['bill',i]))


def test_advice_cannot_reject_or_count_an_unpaid_tail():
    history=list(map(label,range(4)))
    assert not r.advise(item(9),history[:2])['risk']
    y=r.advise(item(9),history[:3])
    assert y['risk'] and y['advisory_only']
    assert not r.advise(item(9,left_s=900.),history)['risk']
    assert not r.advise(item(9,cells=300),history)['risk']
    fit=r.observe(item(8),elapsed=400.,deadline=False,delivered=True,receipt=r.digest(['bill',8]))
    assert not r.advise(item(9),history+[fit])['risk']


@pytest.mark.parametrize('edit',['duplicate','tamper','current','receipt','scope','deadline'])
def test_reject_incompatible_observations(edit):
    first=label(1)
    with pytest.raises(ValueError):
        if edit=='deadline':r.observe(item(2),elapsed=100.,deadline=True,delivered=False,receipt=r.digest(1))
        if edit=='current':r.advise(item(1),[first])
        if edit=='duplicate':r.advise(item(2),[first,first])
        if edit=='tamper':r.advise(item(2),[dict(first,deadline=False)])
        if edit=='scope':r.advise(item(2,scope=r.digest('other')),[first])
        if edit=='receipt':
            other=r.observe(item(3),elapsed=800.,deadline=True,delivered=False,receipt=first['receipt'])
            r.advise(item(2),[first,other])
