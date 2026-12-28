"""Offline ranking, scope and authority boundaries."""
from copy import deepcopy
import json

import pytest

from test_feedback_planner import p, choose, state, fact, SCOPE
from test_feedback_sequences import start, edit, observation
from feedback_engineering import S,T,M,features,similarity
import asap7_engineering as bank
import asap7_feedback_dev as host


def example(live, win=1, group='a', prefix=None, obs=None):
    def trial(i):
        good=(i==win)
        return dict(outcome='clear' if good else 'regression',gain=int(good),
                    peak=.01,steps=1,seconds=1)
    return dict(cluster=group,proof=p.digest([group,win]),prefix=prefix or [],
                features=features(live,obs),pair=[trial(0),trial(1)])


def order_trial():
    live=p.read_state(start())
    pool=[fact(g,a,start=dict(setup=100,count=4,slew=2),setup=0,slew=0)
          for g in ('a','b') for a in (S,T)]
    return pool,dict(actions=[S,T],state=live,local_left=3,
                     engineering=[example(live,1,g) for g in ('a','b')])


def test_switch_first_step_preserves_original_witnesses():
    pool,opt=order_trial()
    base=choose(pool,**dict(opt,engineering=[]))
    for index in (0,1):
        opt['engineering']=[example(opt['state'],index,g) for g in 'ab']
        decision=choose(pool,**opt)
        assert decision['route']=='local' and decision['action']==[S,T][index]
        for row in decision['ranking']:
            old=next(x for x in base['ranking'] if row['action']==x['action'])
            assert all(row[k]==old[k] for k in ('exact','sufficient','support','failures'))
    assert choose(pool,authorize=lambda *_:False,**opt)['route']!='local'
    assert choose([],**opt)['route']=='solve'
    assert choose(pool[:2],**opt)['route']!='local'


@pytest.mark.parametrize('arm',['RECIPE','R2G'])
def test_other_arms_do_not_consume_the_view(arm):
    pool,opt=order_trial()
    assert choose(pool,arm=arm,**opt)==choose(pool,arm=arm,**dict(opt,engineering=[]))


def strength():
    root=start()
    child,first=edit('target',root,root,S,setup=50)
    final,second=edit('target',root,child,T,setup=4)
    current=p.read_state(final)
    return dict(state=current,past=[first,second],actions=[S,T,M],local_left=1,
                engineering=[example(current,1,g,[S,T]) for g in 'ab'])


def test_strength_is_short_advice_only_and_no_implicit_online_request():
    opts=strength()
    reply=choose([],**opts)
    assert reply['route']=='assisted' and reply['hint']['action']==M
    assert all(not x['sufficient'] for x in reply['ranking'])
    cold=choose([],online_left=0,**opts)
    assert cold['route']=='stop' and cold['engineering']['unissued_reference']==reply['hint']
    rendered=json.loads(host.messages(state('a'),[],reply,1)[1]['content'])
    assert rendered['optional_reference']==reply['hint'] and 'evidence' not in rendered
    assert len(json.dumps(reply['hint']))<160


@pytest.mark.parametrize('change',['wrong_parent','unsettled','large','new_fault','wrong_order','stale','missing_menu'])
def test_scope_fails_closed(change):
    o=strength()
    if change=='wrong_parent':o['past'][1]['parent']='elsewhere'
    if change=='unsettled':o['past'][1]['branch_only']=True
    if change=='large':o['state']['deficits']['SS.setup'][0]=15
    if change=='new_fault':o['state']['deficits']['FF.hold']=[1,1,1]
    if change=='wrong_order':o['past'][1]['action']=S
    if change=='stale':o['state']['state']='other'
    if change=='missing_menu':o['actions']=[S,T]
    assert choose([],**o)['route']=='solve'


def test_risk_and_price_change_preference_without_negative_promotion():
    o=strength()
    for r in o['engineering']:
        r['pair'][0]=dict(r['pair'][1],seconds=5)
    assert choose([],**o)['hint']['action']==M
    for r in o['engineering']:r['pair'][1]['peak']=.2
    assert choose([],**o)['hint']['action']==T
    for r in o['engineering']:r['pair'][0]['outcome']='UNKNOWN'
    assert choose([],**o)['route']=='solve'


def test_endpoint_depth_and_overlap_affect_transfer_without_assuming_missing_is_zero():
    root=start()
    a=features(p.read_state(root),observation(root))
    assert a['edge']==1
    assert similarity(a,a)>similarity(a,dict(a,edge=0))
    assert similarity(a,a)>similarity(a,dict(a,endpoints=5))
    assert similarity(a,a)>similarity(a,dict(a,depth=.01))
    unknown=features(p.read_state(root),observation(root,layout='wrong',edge='UNKNOWN'))
    assert unknown['edge'] is None
    assert similarity(a,unknown)==similarity(dict(a,edge=0),unknown)
    assert features(p.read_state(start('different')),observation(root))['edge'] is None


def test_one_origin_cannot_overturn_local_priority():
    pool,o=order_trial()
    prior=choose(pool,**dict(o,engineering=[]))
    o['engineering']=o['engineering'][:1]*5
    result=choose(pool,**o)
    assert result['action']==prior['action']
    assert all(r['engineering']['local_adjustment']==0 for r in result['ranking'])


def test_same_group_duplicates_do_not_multiply_support():
    pool,o=order_trial()
    a=choose(pool,**o)['ranking']
    o['engineering']+=deepcopy(o['engineering'])
    assert choose(pool,**o)['ranking']==a


def test_source_exclusion_with_renamed_ip_and_missing_ownership():
    a=dict(top='a',design='a',rtl=['x'],groups=['vendor'])
    b=dict(top='b',design='b',rtl=['y'],groups=['other'])
    assert bank.independent(a,b)
    for field in a:
        assert not bank.independent(a,dict(b,**{field:a[field]}))
    assert not bank.independent(None,b)
    assert not bank.independent(a,dict(b,groups=[]))
    ex=dict(owner=a,layout='layout')
    index=dict(source=bank.PACK,pairs=bank.PAIRS,examples=[ex],execution_authority=False)
    assert bank.view(index,b,'layout')==[]
    assert bank.view(index,b,'different')==[ex]
    with pytest.raises(ValueError):bank.view(dict(index,execution_authority=True),b,'different')


def test_unknown_cost_is_separate_from_observed_harm():
    o=strength()
    o['engineering'][0]['pair'][1]['outcome']='UNKNOWN'
    reply=choose([],**o)
    assert reply['hint']['unknown_sources']==1 and reply['hint']['risk_sources']==0
    o['engineering'][0]['pair'][1]['outcome']='regression'
    assert choose([],**o)['route']=='solve'


def test_pressure_and_distinct_physical_contexts_choose_different_intensities():
    # Use T then S to isolate pressure from the additional repeat gate.
    o=strength()
    root=start()
    mid,first=edit('target',root,root,T,setup=50,slew=2)
    last,second=edit('target',root,mid,S,setup=4)
    current=o['state']=p.read_state(last)
    o['past']=[first,second]
    # Two independent observations per regime so removing one origin
    # cannot reverse the recommendation.
    o['engineering']=[example(current,i%2,g,[T,S]) for i,g in enumerate('abcd')]
    for r,u in zip(o['engineering'],(.95,.8,.95,.8)):
        r['features']['utilization']=u
    for u,wanted in ((.95,T),(.8,M)):
        obs=dict(observation(last),utilization=u)
        assert choose([],observation=obs,**o)['hint']['action']==wanted
        assert features(current,dict(obs,binding='stale'))['utilization'] is None


def test_disputed_repeat_is_omitted_even_under_similar_pressure():
    o=strength()
    o['engineering']=[example(o['state'],i,g,[S,T]) for i,g in enumerate('ab')]
    for r,u in zip(o['engineering'],(.95,.8)):
        r['features']['utilization']=u
    root=start()
    mid,_=edit('target',root,root,S,setup=50)
    last,_=edit('target',root,mid,T,setup=4)
    result=choose([],observation=dict(observation(last),utilization=.95),**o)
    assert result['route']=='solve'
    assert next(r for r in result['ranking'] if r['action']==T)['omit_reason']=='no_repeat_evidence'


def test_prefix_rejects_detached_layout_and_source():
    for field in ('parent_odb','output_odb','scope','group'):
        o=strength()
        o['past'][1][field]='different'
        assert choose([],**o)['route']=='solve'


def test_utilization_needs_matching_logs_and_area(tmp_path):
    from hashlib import sha256
    from feedback_coupling import _utilization
    msg='Design area 364 um^2 81% utilization.\n'
    f=tmp_path/'FF.log'
    f.write_text(msg)
    row=dict(artifacts={'FF.log':sha256(msg.encode()).hexdigest()},
             metrics={key:dict(rounded_area_um2=364) for key in ['SS','FF']})
    assert _utilization(tmp_path,row,msg)==.81
    assert _utilization(tmp_path,row,msg.replace('81','80')) is None
    row['metrics']['SS']['rounded_area_um2']=365
    assert _utilization(tmp_path,row,msg) is None
    row['metrics']['SS']['rounded_area_um2']=364
    f.write_text(msg+'modified')
    assert _utilization(tmp_path,row,msg) is None
