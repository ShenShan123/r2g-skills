"""Offline checks of single-use, reversible setup compensation."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import feedback_compensation as gate
import feedback_planner as p

SLEW = dict(op='slew', slew=10, cap=0)
SETUP = dict(op='setup', margin=0)
OPTIONS = dict(remaining=1, headroom=.10, candidates=[SETUP])


def row(label, parent=None, action=None, *, area=100, slew=0, w=0, t=0, n=0):
    def view():
        return dict(setup_ps=0, setup_tns_ps=0, setup_count=0, hold_ps=3,
                    hold_tns_ps=0, hold_count=0, slew=0, cap=0, rounded_area_um2=area)
    return dict(status='MEASURED', placement_ok=True, area_ok=True, strict='UNKNOWN',
                odb_sha256=p.digest(label), binding='scene', period_ps=1000, action=action,
                parent_sha256=parent and parent['odb_sha256'],
                metrics={'FF':view(), 'SS':dict(view(),slew=slew,setup_ps=-w,
                                                setup_tns_ps=-t, setup_count=n)})


def branch(**opts):
    root = row('base',slew=20,w=100,t=1000,n=20)
    trial = row('trial',root,SLEW,**dict(dict(area=101,w=101,t=999,n=20),**opts))
    follow = row('follow',trial,SETUP,area=103)
    return root,trial,follow


def test_reversible_regression_one_followup_no_writes():
    root,trial,follow = branch()
    before = deepcopy((root,trial,follow))
    assert not p.transition(root,root,trial)['keep']
    offer = gate.assess(root,root,trial,**OPTIONS)
    assert offer['eligible'] and offer['action']==SETUP and not offer['execution_authority']
    result = gate.settle(root,root,trial,follow,offer)
    assert result['keep'] and result['measurement']['outcome']=='clear'
    assert result['measurement']['area_delta']==3
    assert result['measurement']['cleared']==['SS.setup','SS.slew']
    assert before==(root,trial,follow)


@pytest.mark.parametrize('opts',[
    dict(remaining=0),dict(remaining=True),dict(candidates=[]),dict(candidates=[SLEW]),
    dict(candidates=[dict(SETUP,margin=False)]),dict(candidates=[dict(SETUP,tcl='bad')]),
    dict(headroom=.01),dict(headroom=-.1),dict(headroom=float('nan')),dict(headroom=True)])
def test_no_budget_or_authorized_action(opts):
    root,trial,_ = branch()
    result = gate.assess(root,root,trial,**dict(OPTIONS,**opts))
    assert not result['eligible'] and result['action'] is None


@pytest.mark.parametrize('opts',[dict(w=106),dict(t=1051),dict(n=22),dict(slew=1),
                                 dict(w=99),dict(area=112)])
def test_no_broad_exception(opts):
    root,trial,_ = branch(**opts)
    assert not gate.assess(root,root,trial,**OPTIONS)['eligible']


@pytest.mark.parametrize('field,value',[('status','UNKNOWN'),('placement_ok',False),
    ('area_ok',False),('period_ps',800),('binding','other'),('parent_sha256','wrong')])
def test_invalid_evidence(field,value):
    root,trial,follow = branch()
    offer = gate.assess(root,root,trial,**OPTIONS)
    assert not gate.assess(root,root,dict(trial,**{field:value}),**OPTIONS)['eligible']
    assert not gate.settle(root,root,trial,dict(follow,**{field:value}),offer)['keep']


def test_no_new_fault_or_unmatched_corner():
    root,trial,follow = branch()
    offer = gate.assess(root,root,trial,**OPTIONS)
    for target in (trial,follow):
        for edit in [dict(cap=1),dict(hold_ps=-1,hold_count=1,hold_tns_ps=-1),
                     dict(setup_ps=-1,setup_count=1,setup_tns_ps=-1)]:
            bad = deepcopy(target)
            bad['metrics']['FF'].update(edit)
            if target is trial:
                assert not gate.assess(root,root,bad,**OPTIONS)['eligible']
            else:
                assert not gate.settle(root,root,trial,bad,offer)['keep']


def test_final_compare_against_retained_parent_not_origin_or_temporary_trial():
    root,trial,_ = branch()
    origin = row('earlier',slew=60,w=150,t=1200,n=30)
    root.update(parent_sha256=origin['odb_sha256'])
    offer = gate.assess(origin,root,trial,**OPTIONS)
    assert offer['eligible']
    for opt in [dict(w=100.5,t=900,n=18),dict(w=90,t=1001,n=18),
                dict(w=90,t=999,n=21),dict(slew=1),dict(area=111)]:
        final = row('last',trial,SETUP,**opt)
        assert not gate.settle(origin,root,trial,final,offer)['keep']
    good = row('good',trial,SETUP,w=90,t=900,n=18)
    out = gate.settle(origin,root,trial,good,offer)
    assert out['keep'] and out['measurement']['outcome']=='partial'
    assert out['measurement']['current']==p.residual(p.read_state(origin),p.read_state(good))


def test_followup_bound_to_exact_branch_and_offer():
    root,trial,follow = branch()
    offer = gate.assess(root,root,trial,**OPTIONS)
    for bad in [None,{},dict(offer,eligible=False),dict(offer,remaining=2),
                dict(offer,action=dict(SETUP,margin=200))]:
        assert not gate.settle(root,root,trial,follow,bad)['keep']
    for change in [dict(action=dict(SETUP,margin=200)),dict(action=dict(SETUP,margin=False)),
                   dict(odb_sha256=trial['odb_sha256']),dict(parent_sha256=root['odb_sha256'])]:
        assert not gate.settle(root,root,trial,dict(follow,**change),offer)['keep']
    trial['metrics']['SS']['setup_ps']=-102
    assert not gate.settle(root,root,trial,follow,offer)['keep']


def test_exact_boundary_and_authorized_menu_preference():
    root,trial,_ = branch(w=105,t=1050,n=21)
    high = dict(SETUP,margin=200)
    for menu, expected in [([high],high),([high,SETUP],SETUP)]:
        offer = gate.assess(root,root,trial,remaining=2,headroom=.1,candidates=menu)
        assert offer['eligible'] and offer['action']==expected
        final = row('last',trial,expected,area=110)
        assert gate.settle(root,root,trial,final,offer)['keep']


def test_relative_loss_bound_does_not_override_fixed_denominator_benefit():
    root,trial,_ = branch(w=105,t=1050,n=21)
    origin = row('origin',slew=10000,w=100,t=1000,n=20)
    assert p.transition(origin,root,trial)['benefit'] < 0
    assert not gate.assess(origin,root,trial,**OPTIONS)['eligible']


def test_compound_does_not_use_temporary_state_as_acceptance_baseline():
    root,trial,_ = branch(w=104,t=200,n=2)
    offer = gate.assess(root,root,trial,**OPTIONS)
    compensated = row('last',trial,SETUP,w=97,t=900,n=18)
    assert not p.transition(root,trial,compensated)['keep']
    result = gate.settle(root,root,trial,compensated,offer)
    assert result['keep'] and result['measurement']['worsened']==[]


def test_non_setup_loss_and_restored_electrical_fault_require_rollback():
    root,trial,follow = branch()
    root['metrics']['FF'].update(hold_ps=-1,hold_count=1,hold_tns_ps=-1)
    trial['metrics']['FF'].update(hold_ps=-2,hold_count=1,hold_tns_ps=-2)
    assert not gate.assess(root,root,trial,**OPTIONS)['eligible']
    trial['metrics']['FF'].update(hold_ps=-1,hold_count=1,hold_tns_ps=-1)
    root['metrics']['SS'].update(slew=0,cap=8)
    offer = gate.assess(root,root,trial,**OPTIONS)
    assert offer['eligible']
    follow['metrics']['SS']['cap']=1
    result = gate.settle(root,root,trial,follow,offer)
    assert not result['keep'] and result['reason']=='new_or_reopened_fault'
    assert result['measurement']['current']==p.residual(p.read_state(root),p.read_state(root))
