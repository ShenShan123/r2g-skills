import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from portfolio_card import eligible_for_goal
from trial_selection import factors


def card(relevance=1.,manual=False):
    return dict(id='compensate_area',pack='pack',proposed_operation=dict(arguments=dict(
        set={'ADDER_MAP_FILE':'','TNS_END_PERCENT':'7'},rerun_from='synth')),
        _binding=dict(state='layout',trial_run='post',proof={'a':'b'},current='cfg',
                      restoration={'pre':'run'},residual=dict(
                          goal='area_recovery',gain_ns=2.,excess_fraction=.06,
                          coverage=relevance,review_only=manual)))


def test_low_leverage_reduces_priority_but_preserves_agent_choice():
    ctx=dict(deficit_ns=2.5)
    poor=card(.02,True)
    assert 0<factors(poor,ctx)['score']<factors(card(),ctx)['score']
    assert not eligible_for_goal(poor,'area_recovery','post')
    assert eligible_for_goal(card(),'area_recovery','post')


def point(scope,excess,step=1,**overrides):
    return dict(dict(scope=scope,excess=excess,step=step,state='active',limit=1000,
                     controls={'MAPPING':'on'},netlist='net',placement='dp',run=str(step)),**overrides)


def test_weak_response_measured_at_same_input():
    from area_response import response
    data=response(point(30,99,2),[point(100,100)])
    assert data['saved_um2']==1 and data['remaining_um2']==99
    assert data['review_only'] and data['coverage']<.01
    strong=response(point(80,25,2),[point(100,100)])
    assert not strong['review_only'] and strong['coverage']==1
    worse=response(point(30,110,2),[point(100,100)])
    assert worse['saved_um2']==-10 and worse['review_only']


@pytest.mark.parametrize('changed',[dict(placement=None),dict(state='other'),dict(netlist='other'),
    dict(controls={'MAPPING':'changed'}),dict(limit=999),dict(step=4),dict(scope=20)])
def test_no_cross_context_comparison(changed):
    from area_response import response
    assert response(point(30,99,2),[{**point(100,100),**changed}]) is None


def test_unknown_or_inactive_placement_is_not_admitted():
    from area_response import placement_opportunity
    budget=dict(usable_proxy=9,base_headroom=10,gross=18,excess=12,downstream_growth=18)
    assert placement_opportunity(budget,'1','')>0
    for invalid in (dict(usable_proxy=0),dict(base_headroom=-1),dict(gross=None)):
        assert placement_opportunity({**budget,**invalid},'1','')==0
    assert not placement_opportunity(budget,'0','')
    assert not placement_opportunity(budget,'1','0.0')


def test_declined_automation_is_audited_separately():
    from experience_audit import Round
    opt=card(.01,True)
    ledger=Round(3,'run')
    ledger.rank([(opt,.2,'trial')],[],[],'area_recovery',
                lambda o:eligible_for_goal(o,'area_recovery','post'))
    assert ledger.engineer(opt)['filter']=='weak_area_response_needs_review'


def test_response_not_a_claim_in_agent_plan():
    from repair_planning import plan
    opt=card(.01,True)
    opt['_binding']['residual'].update(lever='endpoints',response=dict(prior_run='test',coverage=.01))
    decision=plan(dict(setup=True,deficit_ns=2.5),[opt],4,adaptive=True)
    assert decision['rejected_trial']['review_only']
    assert 'response' not in decision['rejected_trial']
    assert 'coverage' not in decision['rejected_trial']


def test_projection_is_not_transferable_across_layouts():
    from area_response import response
    assert response(point(20,50,4),[point(50,55,2,placement='different'),point(80,51,1)])['prior_run']=='1'
    assert response(point(20,50,4,netlist=None),[point(80,51,1,netlist=None)]) is None
