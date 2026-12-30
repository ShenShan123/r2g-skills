import pytest
from r2g_agent import (harness_revision42 as v, harness_closure37 as old,
                       harness_panel45 as panel, harness_mechanism42 as m, rsi_evidence as ev)


def ordinary():
    return dict(plan=dict(reason='no_safe_estimated_gain',selection=None),denied=[],
                trials={'light':dict(rc=0,before=dict(hold_tns=0,hold_wns=0,setup_tns=-6))})


def test_do_not_displace_a_residual_route(monkeypatch):
    x=ordinary()
    monkeypatch.setattr(old,'select',lambda *a:'residual')
    assert not v.allow_fallback(None,None,x,incumbent=None)
    monkeypatch.setattr(old,'select',lambda *a:None)
    assert v.allow_fallback(None,None,x,incumbent=None)
    assert not v.allow_fallback(None,None,x,incumbent='light')
    x['plan']['selection']='adaptive'
    assert not v.allow_fallback(None,None,x,incumbent=None)


def test_only_after_complete_estimates_and_safe_hold():
    x=ordinary()
    assert not v.request_extra(dict(x,denied=['sizing']))
    x['trials']['light']['before']['hold_tns']=-1
    assert not v.request_extra(x)
    x['trials']['light']['rc']=124
    x['trials']['light']['before']['hold_tns']=0
    assert not v.request_extra(x)


def test_simplify_only_exact_tie():
    a,b=m.PREFIX+'A',m.PREFIX+'BA'
    p=dict(selection=b,eligible={a:.1,b:.2})
    assert v.tie_break(p)==p
    p['eligible'][a]=.2
    assert v.tie_break(p)['selection']==a and p['selection']==b


def test_no_uncorroborated_revision():
    x=v.learn({},enrollment={},expected=ev.digest({}))
    with pytest.raises(ValueError):v.verify(x,x['version'])
    with pytest.raises(ValueError):v.learn({'x':[]},enrollment={},expected=ev.digest({}))


def example(c):
    return dict(family=c,design=c+'__test',top='test',period=3,hashes=[ev.digest(c)],split='selection')


@pytest.mark.parametrize('change', ['family','hashes','split','period','excluded','historic'])
def test_enrollment_splits(change):
    a=example('a')
    h=dict(example('h'),split='holdout')
    ids=dict(selection=['a'],holdout=['h'])
    pool={'a':a,'h':h}
    assert panel.enroll(ids,pool,excluded=[])['attempts']==2
    if change in ('family','hashes','split'):h[change]=a[change]
    if change=='period':a['period']=0
    with pytest.raises(ValueError):
        panel.enroll(ids,pool,excluded=['H'] if change=='excluded' else [],
                     history=[a] if change=='historic' else [])


def test_incomplete_panel_cannot_advance():
    result=panel.group([],['test'])
    assert result['missing']==['test'] and not result['eligible_for_review']
