"""Synthetic two-corner observations. No EDA or model calls."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import feedback_planner as p

A = dict(op='size', amount=1)
B = dict(op='buffer', amount=2)
SCOPE = 'dev'


def state(name, *, setup=10, tns=None, count=None, hold=0, slew=0, cap=0, area=100,
          parent=None, action=A, wall=1, **changes):
    def view(s, h):
        return dict(setup_ps=-s, setup_tns_ps=-(tns if s and tns is not None else s*2),
                    setup_count=(count if s and count is not None else int(s>0)),
                    hold_ps=-h, hold_tns_ps=-h, hold_count=int(h>0),
                    slew=0, cap=0, rounded_area_um2=area)
    row = dict(binding='fixed', odb_sha256=p.digest(name), status='MEASURED',
               placement_ok=True, area_ok=True, period_ps=1000, action=action,
               cost=dict(wall_s=wall), parent_sha256=parent and parent['odb_sha256'],
               metrics=dict(SS=dict(view(setup,0), slew=slew), FF=dict(view(0,hold), cap=cap)))
    return dict(row, **changes)


def fact(group, action=A, *, start=None, **kw):
    parent = state(group, **(start or {}))
    trial = state([group,action,kw], parent=parent, action=action, **kw)
    return p.make_fact(group, SCOPE, parent, parent, trial, p.digest(trial))


def choose(pool, **kw):
    opts = dict(group='target', scope=SCOPE, arm='TEHM', state=p.read_state(state('target')),
                actions=[A,B], past=[], headroom=.1, online_left=1, local_left=1,
                authorize=lambda action, current: True)
    return p.decide(pool=pool, **dict(opts, **kw))


def test_multiple_checks_and_fixed_denominator_after_rollback():
    base = state('base', hold=4, slew=3, cap=2)
    first = state('first', setup=5, cap=2, parent=base)
    kept = p.transition(base, base, first)
    assert kept['outcome']=='partial' and kept['keep']
    assert kept['cleared']==['FF.hold','SS.slew']
    assert kept['current']['fraction']==.5 and kept['current']['severity'] < .5
    for kwargs in [dict(hold=1),dict(slew=1),dict(area_ok=False)]:
        attempt = state('trial', setup=0, parent=first, **kwargs)
        result = p.transition(base, first, attempt)
        assert result['outcome']=='regression' and not result['keep']
        assert result['current']==kept['current'] and result['attempted']!=result['current']
    clear = state('clear', setup=0, parent=first)
    assert p.transition(base, first, clear)['outcome']=='clear'
    assert choose([], state=p.read_state(clear))['reason']=='stage_clear'
    with pytest.raises(ValueError):
        p.transition(base, first, dict(clear, parent_sha256=base['odb_sha256']))


def test_tradeoff_never_relaxes_worst_slack():
    base = state('start', count=4, tns=40)
    pre = state('pre', setup=8, count=3, tns=30, parent=base)
    post = state('post', setup=4, count=4, tns=16, parent=pre)
    result = p.transition(base, pre, post)
    assert result['outcome']=='partial_tradeoff' and result['compensation']==['SS.setup']
    bad = state('bad', setup=9, count=1, tns=9, parent=pre)
    result = p.transition(base, pre, bad)
    assert result['benefit']>0 and not result['keep'] and not result['compensation']


@pytest.mark.parametrize('field,value', [('setup_tns_ps',0),('setup_count',0),('cap',True),
    ('slew',-1),('rounded_area_um2',101),('hold_ps',float('nan')),('setup_ps',-1e30)])
def test_reject_missing_or_inconsistent_evidence(field,value):
    row = state('bad')
    row['metrics']['SS'][field] = value
    with pytest.raises(ValueError):
        p.read_state(row)


def test_bad_evidence_and_authority_are_rejected():
    row = state('a')
    for change in [dict(status='UNKNOWN'), dict(placement_ok=False), dict(odb_sha256=''),
                   dict(metrics=dict(SS=row['metrics']['SS'])),dict(period_ps=True)]:
        with pytest.raises(ValueError):
            p.read_state(dict(row, **change))
    for wall in (0, -1, True):
        with pytest.raises(ValueError):
            fact('a', wall=wall)
    f = fact('a', setup=0)
    for bad in (dict(execution_authority=True),dict(proof=''),dict(gain_by_check={})):
        with pytest.raises(ValueError):
            choose([f,dict(f,**bad)])


def test_only_distinct_exact_sources_can_reach_the_local_gate():
    f = fact('one', setup=0)
    assert f['strict']=='UNKNOWN' and f['execution_authority'] is False
    pool = [f, f, fact('target',setup=0), dict(fact('other',setup=0),scope='elsewhere')]
    result = choose(pool)
    assert result['route']=='assisted' and result['hint']['independent_gains']==1
    assert choose([fact(g,setup=0,start=dict(hold=3)) for g in 'ab'])['route']!='local'
    pool.append(fact('two',setup=0))
    assert choose(pool)['route']=='local'
    assert choose(pool, arm='R2G')['route']=='solve'
    assert choose(pool, authorize=lambda *a: False)['route']=='assisted'
    assert choose(pool, actions=[B])['route']=='solve'
    assert choose(pool, local_left=0, online_left=0)['reason']=='online_limit'


def test_cost_and_fresh_feedback_change_selection_without_hiding_options():
    pool = [fact(g,a,setup=0,wall=wall) for g in 'ab' for a,wall in [(A,10),(B,1)]]
    assert choose(pool)['action']==B
    assert choose(pool, arm='RECIPE')['action']==A
    failed = fact('target', B)
    assert failed['measurement']['outcome']=='no_progress'
    retried = choose(pool, past=[failed])
    assert retried['action']==A and len(retried['ranking'])==2
    assert retried['ranking'][1]['same_state_failed']
    assert choose(pool, past=[failed], actions=[B])['route']=='solve'


def test_forecast_is_linked_and_never_an_executable_choice():
    pool = []
    for g in 'ab':
        source = state(g)
        middle = state(g+'1',setup=4,parent=source)
        end = state(g+'2',setup=0,parent=middle,action=B)
        pool.extend([p.make_fact(g,SCOPE,source,source,middle,p.digest(middle)),
                     p.make_fact(g,SCOPE,source,middle,end,p.digest(end))])
    result = choose(pool, actions=[A])
    assert result['action']==A and result['ranking'][0]['forecast']==B
    assert choose(pool[:-1],actions=[A])['ranking'][0]['forecast'] is None
    assert choose(pool,actions=[A],authorize=lambda a,s:a==B)['route']!='local'


def test_bad_area_cannot_be_clear_and_allowances_must_be_counts():
    with pytest.raises(ValueError):
        choose([],state=p.read_state(state('invalid',setup=0,area_ok=False)))
    for bad in [dict(local_left=True),dict(local_left=1.5),dict(online_left=-1),dict(online_left=4)]:
        with pytest.raises(ValueError):
            choose([],**bad)


def test_reject_renamed_sources_and_use_conservative_repeat_cost():
    f = fact('one', setup=0)
    other = fact('two', setup=0)
    repeat = dict(f, proof=p.digest('second receipt'), wall_s=12)
    for pair in [[f,repeat],[repeat,f]]:
        assert p.witnesses(pair,'target',SCOPE)==[repeat]
    for bad in [dict(other,proof=f['proof']),dict(f,group='other',proof='another'),
                dict(repeat,area_growth=.3),dict(repeat,demand={}),dict(f,wall_s=20)]:
        with pytest.raises(ValueError):
            choose([f,bad])


def test_explicit_authority_required():
    pool = [fact(g,setup=0) for g in 'ab']
    for arm in ['RECIPE','TEHM']:
        for answer in [False,None,1,'UNKNOWN',{'allowed':False}]:
            result = choose(pool,arm=arm,authorize=lambda a,s:answer)
            assert result['route']!='local'


def test_layout_copy_cannot_supply_a_second_source_or_self_evidence():
    first=fact('other',setup=0)
    alias=dict(first,group='duplicate',parent='new_binding',output='new_output',proof='new_proof')
    with pytest.raises(ValueError,match='layout has two sources'):
        choose([first,alias])
    target=state('target')
    copied=dict(first,parent_odb=target['odb_sha256'])
    assert choose([copied,fact('independent',setup=0)])['route']=='assisted'
    assert choose([copied])['route']=='solve'


def test_no_action_endorsement_on_conflicting_multi_fault_gains():
    opts=dict(state=p.read_state(state('target',slew=10)),actions=[B])
    good=fact('first',B,start={'slew':10},setup=0,slew=0)
    bad=fact('second',B,start={'slew':10},setup=11,slew=0)
    warn=choose([good,bad],**opts)
    assert warn['route']=='assisted'
    assert warn['hint']==dict(protect=['SS.setup'],historical_tradeoff=['SS.slew'])
    assert 'action' not in warn['hint'] and warn['ranking'][0]['action']==B
    # If the endangered check has cleared, discard the old warning, not the tool.
    changed=choose([good,bad],state=p.read_state(state('target',setup=0,slew=10)))
    assert 'protect' not in changed.get('hint',{})
    # A second clean independent witness can reverse the decision.
    better=fact('third',B,start={'slew':10},setup=0,slew=0)
    assert choose([good,bad,better],**opts)['route']=='local'
    assert choose([good,bad],arm='RECIPE',**opts)['route']=='solve'
    assert choose([good,bad],online_left=0,**opts)['route']=='stop'
