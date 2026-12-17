"""Constructed policy counterexamples, not measured repair evidence."""
from dataclasses import replace
import pytest
from tehm.retrieval.adaptive_route import Metric,Profile,State,route,dominates


def metric(value,unit='fraction',scope='matched_source_DEV',**kw):
    return Metric(value,value,unit,scope,('synthetic_contract_fixture',),True,'whole_task',**kw)


def profile(name,gain,cost,cheap=0):
    costs={k:metric(cost,unit=k) for k in ['online_tokens','flows','wall_s','area_growth']}
    return Profile(name,True,metric(gain),costs,'same_family',cheap)


def test_higher_gain_is_not_discarded_just_because_it_costs_more():
    a,b=profile('cheap',.2,1,10),profile('high_gain',.9,4,1)
    r=route([a,b],State(('one_failure',)))
    assert r.mode=='DECISION' and set(r.frontier_ids)=={'cheap','high_gain'}
    assert 'high_gain' in r.protected_ids and set(r.ordered_ids)=={'cheap','high_gain'}


def test_clear_gain_and_cost_dominance_can_choose_without_model():
    a,b=profile('best',.9,1,0),profile('worse',.2,4,10)
    r=route([a,b],State(('one',)))
    assert r.mode=='LOCAL' and r.selected_id=='best'
    assert 'worse' in r.ordered_ids  # ordering is not deletion


@pytest.mark.parametrize('missing',['gain','flows','area_growth'])
def test_unknown_is_not_zero_and_cannot_be_dominated(missing):
    a,b=profile('a',.9,1,10),profile('b',.2,4,1)
    if missing=='gain':b=replace(b,gain=None)
    else:b=replace(b,costs={k:v for k,v in b.costs.items() if k!=missing})
    assert not dominates(a,b,('online_tokens','flows','wall_s','area_growth'))
    r=route([a,b],State(('one',)));assert r.mode=='DECISION' and 'b' in r.frontier_ids


@pytest.mark.parametrize('field,value',[('evidence_level','step_clear'),('verified',False),('evidence_refs',()),('comparison_scope','')])
def test_step_effect_or_unverified_metric_is_not_whole_task_gain(field,value):
    m=replace(metric(.9),**{field:value});assert not m.known()
    p=Profile('p',True,m,{},'same',1)
    r=route([p,Profile('q',True,None,{},'same',2)],State(('one',)))
    assert set(r.unknown_gain_ids)=={'p','q'} and set(r.frontier_ids)=={'p','q'}


def test_incompatible_units_or_context_do_not_create_dominance():
    a,b=profile('a',.9,1),profile('b',.2,4)
    for gain in [replace(b.gain,unit='count'),replace(b.gain,comparison_scope='different_model_budget')]:
        assert not dominates(a,replace(b,gain=gain),('flows',))
        assert route([a,replace(b,gain=gain)],State(('one',))).mode=='DECISION'


@pytest.mark.parametrize('state',[State(('setup','drv')),State(('one',),1),State(('one',),0,True)])
def test_real_difficulty_escalates_before_local_execution(state):
    r=route([Profile('p',True,None,{},'same',1)],state)
    assert r.mode=='DECISION' and r.selected_id is None


def test_no_skill_goes_to_repair_solver_even_for_hard_large_design():
    r=route([],State(('setup','drv'),3,True,1000000))
    assert r.mode=='BASE' and 'ordinary_solver' in r.reason


def test_design_size_alone_does_not_trigger_model():
    p=[Profile('a',True,None,{},'same',10),Profile('b',True,None,{},'same',1)]
    small=route(p,State(('one',),design_cells=10));large=route(p,State(('one',),design_cells=1000000))
    assert small==large and small.mode=='LOCAL' and small.provisional
    assert set(small.frontier_ids)=={'a','b'} and set(small.unknown_gain_ids)=={'a','b'}


def test_different_families_escalate_even_if_one_cheap_score_is_larger():
    p=[Profile('a',True,None,{},'routing',10),Profile('b',True,None,{},'sizing',1)]
    assert route(p,State(('one',))).mode=='DECISION'


@pytest.mark.parametrize('score',[None,float('nan'),float('inf'),True])
def test_unknown_cheap_estimate_is_not_a_free_or_optimal_action(score):
    p=[Profile('a',True,None,{},'same',score),Profile('b',True,None,{},'same',1)]
    assert route(p,State(('one',))).mode=='DECISION'


def test_last_call_kept_for_solving_and_no_repeat_selector():
    p=[Profile('a',True,None,{},'one',1),Profile('b',True,None,{},'two',2)]
    assert route(p,State(('one',)),online_remaining=1).mode=='BASE'
    assert route(p,State(('one',)),selector_spent=True).mode=='BASE'


@pytest.mark.parametrize('qualification',[False,None,'UNKNOWN',1])
def test_no_qualification_promotion(qualification):
    assert route([Profile('a',qualification)],State()).mode=='BASE'


def test_duplicate_action_id_is_technical_error():
    with pytest.raises(ValueError):route([Profile('a',True),Profile('a',True)],State())


@pytest.mark.parametrize('allowance',[-1,4,None,True,1.5])
def test_invalid_budget_state_never_becomes_a_local_or_remote_permission(allowance):
    with pytest.raises(ValueError):route([Profile('a',True)],State(),online_remaining=allowance)
