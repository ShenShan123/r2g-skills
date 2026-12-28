"""Counterexamples for competing local actions and cross-source advice."""
import pytest
from test_feedback_sequences import plan, start, edit
from test_feedback_planner import A
from feedback_engineering import suggestion, similarity, T, M, _value
from test_feedback_engineering import strength, choose


def test_downside_applies_to_joint_bonus_and_cost_is_priced_once():
    pool=[]
    for group in 'abcde':
        root=start(group)
        pool.append(edit(group,root,root,A,setup=50 if group in 'abc' else 110,count=4)[1])
    row=plan(pool)['ranking'][0]
    assert row['joint']['bonus']==pytest.approx(.3)
    # 3 positives vs 2 negatives. Retained gain = (1 + 1/3) / 2.
    # Negative trajectories still have two checks open. Mean tail = 1.4.
    assert row['score']==pytest.approx(((1+1/3)/2+.3)/5/3.4)


def test_equal_first_step_price_for_immediate_closure():
    pool=[edit(g,start(g),start(g),A,setup=0)[1] for g in 'ab']
    row=plan(pool)['ranking'][0]
    assert row['score']==pytest.approx(.5)


def test_small_positive_remains_eligible_and_not_rounded_to_zero():
    pool=[edit(g,start(g),start(g),A,setup=0)[1] for g in 'ab']
    for x in pool:
        x['demand']={k:1e-11 for k in x['demand']}
    row=plan(pool,observation={'status':'UNKNOWN'})['ranking'][0]
    assert row['sufficient'] and 0<row['score']<1e-9 and not row.get('omit_reason')


def test_missing_utilization_and_unreachable_action_do_not_win():
    a=dict(depth=.01,endpoints=1,spread=1,slew=0,utilization=.8)
    assert similarity(a,dict(a,utilization=None))<similarity(a,dict(a,utilization=.81))
    value,grade=_value(dict(steps=2,outcome='clear',seconds=2,gain=1,peak=0),.02,1,2)
    assert grade=='too_long' and value<=-1


def test_no_hint_for_omitted_action_and_risk_changes_ranking():
    def row(a,v,r):
        return dict(action=a,same_state_failed=False,sufficient=False,
                    engineering=dict(value=v,sources=3,risk_sources=r,clear_sources=2,unknown_sources=0))
    safe=row(M,.09,0)
    risky=row(T,.10,1)
    assert suggestion([risky,safe])['action']==M
    assert suggestion([dict(risky,omit_reason='no_repeat_evidence')]) is None
    assert suggestion([dict(safe,omit_reason='incidental_effect_only')]) is None
    assert suggestion([row(T,.1,0),row(M,.1,0)])==suggestion([row(M,.1,0),row(T,.1,0)])


def test_high_cost_repeated_step_is_not_implied_by_margin_advice():
    opts=strength()
    for row in opts['engineering']:
        row['pair'][1]['seconds']=500
    d=choose([],**opts)
    assert d['route']!='local'
    if 'hint' in d:
        assert not next(x for x in d['ranking'] if x['action']==d['hint']['action']).get('omit_reason')


def test_joint_unknown_does_not_reward_an_earlier_crash():
    from test_feedback_engineering import order_trial
    pool,opts=order_trial()
    for ex in opts['engineering']:
        for i,v in enumerate(ex['pair']):
            v.update(outcome='UNKNOWN',peak=None,gain=None,seconds=1+12*i)
    out=choose(pool,**opts)
    assert out['engineering']['contrast_range']==[0.,0.]
    assert all(v['engineering']['unknown_sources']==2 for v in out['ranking'])


def test_risky_advice_must_survive_omitting_one_origin():
    opts=strength()
    opts['engineering'][0]['pair'][1].update(outcome='regression')
    opts['engineering'][1]['pair'][1].update(seconds=.01)
    r=choose([],**opts)
    assert r['route']=='solve'


def test_continuation_when_losing_a_source_and_absent_followups():
    from test_feedback_sequences import chain
    from feedback_sequences import project
    a,b=chain('a'),chain('b')
    assert project([a,b],1,.1)['continuation_factor']==1
    one=project([a,b[:1]],1,.1)
    assert one['continuation_groups']==1
    assert one['continuation_factor']==.5
    assert project([a,a,b[:1]],1,.1)==one
    assert project([a[:1],b[:1]],1,.1)['continuation_factor']==1


def test_unstable_preference_cannot_recommend_a_risky_strong_edit():
    from test_feedback_engineering import example
    opts=strength()
    opts['engineering']=[example(opts['state'],i,g,[{'op':'slew','slew':10,'cap':0},T])
                         for i,g in enumerate('ab')]
    for row in opts['engineering']:
        row['pair'][0].update(outcome='partial',gain=.5)
    opts['engineering'][0]['pair'][1].update(outcome='UNKNOWN')
    opts['engineering'][1]['pair'][1].update(seconds=.1)
    assert choose([],**opts)['route']=='solve'
