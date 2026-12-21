"""Rejected changes are trial evidence, never generic execution rights."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from portfolio_card import GoalDelegation, parse_goal, eligible_for_goal
from repair_planning import plan
from engineer_executor import audit


def rejection():
    return dict(flow_launched=True, flow_rc=0, rolled_back=True,
        verdict=dict(accepted=False,judged_run='post'),
        step_assessment=dict(effect='new_failure',delta=dict(
            setup_wns=.1,setup_tns=5,setup_violations=-3)),
        journal_ref=dict(action_id='owned'),attempt_evidence=dict(run='post'),
        attempt_observation=dict(run='post',status='MEASURED_SIGNOFF',hold_check='pass',
            failed_checks=['A6_setup','A8_drv_limits'],area_violations=[]))


def test_explicit_adaptive_permission():
    for n in (False, 0, 1, 3, 10, 11):
        raw=json.dumps(dict(operation='repair',arguments=dict(
            local_goal='setup_then_compensate',local_trials=n)))
        assert bool(parse_goal(raw)[1]) == (n in (1,3,10))


def test_new_goal_does_not_expand_old_consent():
    for goal in ('setup_then_area','setup_progress','area_recovery',None,'setup_then_compensate'):
        d=GoalDelegation(SimpleNamespace(event=lambda *args:None))
        d.goal='setup_progress'
        d.pending=2
        d.cross=goal=='setup_then_area'
        d.adaptive=goal=='setup_then_compensate'
        d.advance(dict(execution=rejection(),sequence=2))
        if d.adaptive:
            assert d.goal=='drv_recovery' and d.parent=='post'
        else:
            assert d.goal!='drv_recovery'


@pytest.mark.parametrize('key',['bad_owner','bad_slack','extra_failure','unknown_hold','no_rollback'])
def test_new_goal_cannot_follow_unproved_progress(key):
    x=rejection()
    if key=='bad_owner':x['attempt_evidence']['run']='wrong'
    if key=='bad_slack':x['step_assessment']['delta']['setup_tns']=0
    if key=='extra_failure':x['attempt_observation']['failed_checks'].append('A7_hold')
    if key=='unknown_hold':x['attempt_observation']['hold_check']='unknown'
    if key=='no_rollback':x['rolled_back']=None
    d=GoalDelegation(SimpleNamespace(event=lambda *args:None))
    d.pending=1
    d.adaptive=True
    d.goal='setup_progress'
    d.advance(dict(sequence=2,execution=x))
    assert not d.pending


def test_recheck_residual_logic_after_sum_disappears():
    ctx=dict(setup=True,deficit_ns=1.2,facts=dict(fa_sum_arcs=0,logic_ns=3.5))
    o=dict(id='early',proposed_operation=dict(arguments=dict(set={'ENABLE_PLACE_REPAIR_TIMING':'1'})))
    result=plan(ctx,[o],5,adaptive=True)
    assert result['optional_arguments']['local_goal']=='setup_then_compensate'
    assert 'if_drv_rejected' in result and 'sum_path_proxy_only' not in result


def test_route_flags_must_be_delivered(tmp_path):
    cfg={'R2G_ROUTE_SLEW_MARGIN':'10','R2G_ROUTE_CAP_MARGIN':'20'}
    path=tmp_path/'5_1_grt.log'
    path.write_text('repair_design -verbose -slew_margin 10\n')
    with pytest.raises(ValueError):audit('route',cfg,tmp_path,tmp_path)
    path.write_text('repair_design -verbose -slew_margin 10 -cap_margin 20\n')
    assert audit('route',cfg,tmp_path,tmp_path)['R2G_ROUTE_CAP_MARGIN']=='20'


def test_stage_area_budget_and_margin():
    from residual_trials import timing_scope, route_margin
    phases=dict(first_excess='cts',limit=90,series=dict(
        detailedplace=dict(area=80),finish=dict(area=105)))
    assert timing_scope(phases,100)==40
    assert timing_scope(phases,50)==20
    phases['first_excess']='floorplan'
    assert timing_scope(phases,100) is None
    assert route_margin([10,20,40],0)==10
    assert route_margin([10,20,40],10)==20
    assert route_margin([10,20,40],40) is None


def test_residual_is_bound_to_parent_and_goal_only():
    bound=dict(residual=dict(goal='drv_recovery',gain_ns=.1),trial_run='post',
               proof={'input':'hash'},current='abc',restoration={'pre_run':'before'})
    option=dict(_binding=bound,run_tag='current')
    assert eligible_for_goal(option,'drv_recovery','post')
    assert not eligible_for_goal(option,'drv_recovery','another')
    assert not eligible_for_goal(option,'setup_progress','current')
    assert not eligible_for_goal(option,'area_recovery','post')
    bound['proof']={}
    assert not eligible_for_goal(option,'drv_recovery','post')


def test_scope_reduction_requires_logged_command(tmp_path):
    path=tmp_path/'4_1_cts.log'
    cfg={'TNS_END_PERCENT':'27'}
    prefix='R2G_CTS_INPUT 3_5_place_dp '+'a'*64+'\n'
    path.write_text(prefix+'repair_timing -repair_tns 100 -verbose\n')
    with pytest.raises(ValueError,match='Repair argument mismatch'):
        audit('cts',cfg,tmp_path,tmp_path)
    path.write_text(prefix+'repair_timing -repair_tns 27 -verbose\n')
    assert audit('cts',cfg,tmp_path,tmp_path)['TNS_END_PERCENT']=='27'


def test_a_parent_gain_does_not_erase_alternatives():
    from repair_planning import order
    ordinary={'id':'early'}
    correction={'id':'drv','_binding':{'residual':{'gain_ns':.2}}}
    rows=[(ordinary,.5,'trial'),(correction,.1,'trial')]
    assert order({},[ordinary],rows,None)==[ordinary,correction]
    rows[1]=(correction,0,'trial')
    assert order({},[ordinary],rows,None)==[ordinary]


def test_no_grant_from_withdrawn_rejection():
    from residual_trials import goal_for
    x=rejection()
    assert goal_for(x)=='drv_recovery'
    x['attempt_observation']['area_violations']=[dict(metric='stdcell')]
    assert goal_for(x) is None
    x['attempt_observation']['failed_checks']=['A6_setup']
    x['trial_phases']={'first_excess':'cts'}
    assert goal_for(x)=='area_recovery'
    x['attempt_observation']['area_violations'].append(dict(metric='die'))
    assert goal_for(x) is None
