import json
from pathlib import Path
from types import SimpleNamespace as NS
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from portfolio_card import GoalDelegation, PortfolioCard, parse_goal, CROSS_GOAL
from engineer_delegation import unpack


def test_only_explicit_two_trial_consent():
    for n in (None,True,0,1,2,3,11):
        data=json.dumps(dict(operation='repair',arguments=dict(local_trials=n,local_goal=CROSS_GOAL)))
        payload,goal=parse_goal(data)
        assert (goal==CROSS_GOAL)==(n==2)
        if goal:
            assert unpack(payload)[1]==2


def result(reject):
    run='try' if reject else 'live'
    return dict(flow_launched=True,flow_rc=0,rolled_back=reject,status='FAILED' if reject else 'RETAINED',
        attempt_observation=dict(run=run,status='MEASURED_SIGNOFF',hold_check='pass',
          failed_checks=['A6_setup'],area_violations=[dict(metric='stdcell')] if reject else []),
        trial_phases={'limit':100} if reject else None,journal_ref={'action_id':'agent:3'},
        verdict=dict(judged_run=run,accepted=False),attempt_evidence=dict(run=run),
        step_assessment=dict(effect='area_rejected',delta=dict(setup_wns=1,setup_tns=2,setup_violations=-1)),
        partial_continuation=dict(retained=not reject,post_run=run,setup_advanced=True))


def budget(goal=CROSS_GOAL,n=2,initial_reject=False):
    events=[]
    b=GoalDelegation(NS(event=lambda *args:events.append(args),base=NS(repair_context={})))
    b.observe_online(dict(sequence=1,decision=dict(operation='repair'),local_goal=goal,
                           execution=result(initial_reject)),n,None)
    return b,events


def test_switch_consumes_only_remaining_authority():
    b,events=budget()
    assert b.goal=='setup_progress' and b.pending==2
    b.pending-=1
    b.charge(2,'delegated_local')
    row=dict(sequence=2,execution=result(True))
    b.advance(row)
    assert (row['local_goal'],b.goal,b.pending,b.parent,b.used)==('setup_progress','area_recovery',1,'try',1)
    assert events[-1][0]=='engineering_goal_transition'
    assert budget(initial_reject=True)[0].pending==1


@pytest.mark.parametrize('damage',['unverified','misbound','worse','extra_failure','unretained','unknown'])
def test_switch_fails_closed(damage):
    b,_=budget()
    b.pending=1
    x=result(True)
    if damage=='unverified':x['attempt_observation']['status']='UNKNOWN'
    if damage=='misbound':x['attempt_evidence']['run']='other'
    if damage=='worse':x['step_assessment']['delta']['setup_tns']=-1
    if damage=='extra_failure':x['attempt_observation']['failed_checks'].append('A8_drv_limits')
    if damage=='unretained':x['rolled_back']=False
    if damage=='unknown':x['rolled_back']=None
    b.advance(dict(sequence=2,execution=x))
    assert not b.pending


def test_existing_grants_cannot_be_widened():
    for goal,n in [('setup_progress',2),(None,1),(CROSS_GOAL,1),(None,0)]:
        b,events=budget(goal,n)
        if b.pending:b.pending-=1
        b.advance(dict(sequence=2,execution=result(True)))
        assert b.goal!='area_recovery' and not any(k=='engineering_goal_transition' for k,_ in events)


def test_exposure_tracks_both_slots_without_granting_credit():
    events=[]
    m=PortfolioCard.__new__(PortfolioCard)
    m.offers={k:dict(token=k,card=dict(id=k,proposed_operation=dict(arguments=dict(set={k:'1'}))))
              for k in ('a','b')}
    m.event=lambda _,x:events.append(x)
    m.log_choices(dict(sequence=2,decision=dict(operation='repair',arguments=dict(set={'b':'1'}))),None)
    assert [x['choice'] for x in events]==['not_selected','matching_edit']
    assert all(x['causal_use']=='UNKNOWN' for x in events)
