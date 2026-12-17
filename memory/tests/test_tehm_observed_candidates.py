"""The Table 2 consumer can recover complete actions without an induced rule."""
import copy

import pytest

from test_t2_tehm_three_way import example


def setup_case():
    _, case = example()
    case['plan']['strategies'] = []
    case['plan']['tehm_v2']['decisions'] = []
    for entry in case['index']['entries']:
        entry['signature_type'] = 'drc'
    case['blocked'] = set()
    return case


def lookup(case, router=None, episode=()):
    from menu_memory import observed_plan
    from t2_tehm_flexible_policy import choose
    from tehm_v2.policy import MECHANISMS

    if router is None:
        router = {'negative_vetoes': [], 'integrity_errors': []}
    inputs = {k: case[k] for k in ('plan', 'situation', 'units', 'index', 'cfg', 'exclude_families')}
    plan = observed_plan(**inputs, router_applicability=router, episode=episode,
                         flags=dict.fromkeys(MECHANISMS, True))
    results = []
    for candidate in plan['strategies']:
        result = choose(**{**case, 'plan': {**plan, 'strategies': [candidate]}})
        if result['candidate'] is not None:
            results.append(result)
    return plan, results


def test_discover_and_qualify_without_a_rule():
    plan, results = lookup(setup_case())
    assert len(results) == 1
    trial, = plan['strategies']
    assert trial['config_edits'] == {'CORE_UTILIZATION': '17'}
    assert not trial.get('rule_id')
    assert results[0]['source_groups'] == ['independent-a', 'independent-b']
    assert results[0]['causal_authority_granted'] is False


def test_two_distinct_whole_actions_each_need_their_own_witnesses():
    case = setup_case()
    for unit, entry in zip(copy.deepcopy(case['units']), copy.deepcopy(case['index']['entries'])):
        unit['unit_id'] += '-other'
        unit['raw_row']['config_delta']['CORE_UTILIZATION'] = '14.0'
        unit['shared_label']['edits']['CORE_UTILIZATION'] = '14'
        entry.update(unit_id=unit['unit_id'], after=14)
        case['units'].append(unit)
        case['index']['entries'].append(entry)
    case['units'].append(copy.deepcopy(case['units'][0]))
    _, results = lookup(case)
    assert {float(r['candidate']['config_edits']['CORE_UTILIZATION']) for r in results} == {14, 17}
    assert all(len(r['witness_ids']) == 2 for r in results)


def test_selector_receives_actions_instead_of_duplicate_rule_ids():
    from menu_memory import MenuMemory

    same = {'source': 'tehm_rule', 'recheck': 'drc', 'rerun_from': 'floorplan'}
    candidates = [
        {**same, 'id': 'native', 'config_edits': {'CORE_UTILIZATION': '17'}},
        {**same, 'id': 'alias', 'config_edits': {'CORE_UTILIZATION': 17.0}},
        {**same, 'id': 'different', 'config_edits': {'CORE_UTILIZATION': '14'}},
    ]
    menu = MenuMemory.__new__(MenuMemory)
    menu.state_key = lambda: 'fixed'
    menu.cached = None
    events = {}
    menu.event = events.__setitem__

    class BoundPicker:
        last_native_decision = {'witness_ids': ['some verified units']}

        def native_action(self):
            menu.last_plan = {'strategies': candidates}
            return next((c for c in candidates if c['id'] == menu.forced), None)

    menu.base = BoundPicker()
    assert [c['id'] for c in menu.eligible_menu()] == ['native', 'different']
    assert events['qualified_selection_menu']['eligible_distinct_actions'] == 2


def test_bound_effective_precondition_is_also_used_to_find_conflicts():
    choose, case = example()
    case['cfg'] = {}
    case['effective_execution'] = {
        'values': {'CORE_UTILIZATION': {'value': '20', 'origin': 'file'}},
    }
    case['index']['entries'].append({**case['index']['entries'][0], 'unit_id': 'known-adverse',
                                    'after': 13.0, 'outcome': 'harm'})
    result = choose(**case)
    assert result['candidate'] is None
    assert result['reason'] == 'conflicting_or_incomplete_historical_evidence'
    assert 'known-adverse' in result['direction_evidence']['units']


@pytest.mark.parametrize('reason', [
    'source', 'precondition', 'unknown_rollback', 'partial', 'no_exact_binding',
    'coarse_adverse', 'native_veto', 'native_deferred', 'unknown_router', 'repeated',
    'different_platform', 'ambiguous_failure', 'incomplete_delta', 'foreign_edit',
])
def test_candidate_recovery_never_overrides_existing_gates(reason):
    case = setup_case()
    router = None
    episode = []
    if reason == 'source':
        case['exclude_families'].add('independent-a')
    elif reason == 'precondition':
        case['cfg']['CORE_UTILIZATION'] = '28'
    elif reason == 'unknown_rollback':
        case['units'][1]['shared_label']['rolled_back'] = {'status': 'UNKNOWN'}
    elif reason == 'partial':
        case['units'][1]['raw_row']['acceptance_result']['envelope']['status'] = 'UNKNOWN'
    elif reason == 'no_exact_binding':
        case['units'][1]['raw_row'].pop('post_run_tag')
    elif reason == 'coarse_adverse':
        case['index']['entries'].append({
            **case['index']['entries'][0], 'unit_id': 'negative', 'after': 13, 'outcome': 'harm',
        })
    elif reason == 'native_veto':
        router = {'negative_vetoes': ['no use'], 'integrity_errors': []}
    elif reason == 'unknown_router':
        router = {}
    elif reason == 'native_deferred':
        case['plan']['tehm_v2']['decisions'] = [{
            'id': 'prior_rule', 'memory': True, 'decision': 'kept', 'deferred': True,
        }]
    elif reason == 'repeated':
        from tehm_v2.policy import episode_rows
        episode = episode_rows([{'strategy': 'different-id', 'verdict': 'regression', 'rolled_back': True,
                                'config_delta': {'CORE_UTILIZATION': '17.0'},
                                'config_before': {'CORE_UTILIZATION': '20'}}])
    elif reason == 'different_platform':
        case['situation']['platform'] = 'nangate45'
    elif reason == 'ambiguous_failure':
        case['plan']['tehm_v2']['state']['failures'].append('setup')
    elif reason == 'incomplete_delta':
        case['units'][1]['shared_label']['edits']['PLACE_DENSITY'] = '.4'
    elif reason == 'foreign_edit':
        case['units'][1]['raw_row']['sdc_edits'] = {'clock': '10'}
    _, results = lookup(case, router, episode)
    assert not results
