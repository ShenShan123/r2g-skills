"""Portfolio follow-ups with a local gateway and synthetic checked execution records."""
import copy
import json
from types import SimpleNamespace

import pytest

from test_t2_agent_runtime import R, fake_runtime
import t2_agent_feedback as feedback


def trial(sequence, **changes):
    run = f'RUN_{sequence}'
    x = dict(status='RETAINED', flow_launched=True, flow_rc=0, rolled_back=False,
             step_assessment=dict(effect='setup_improved', remaining=['A6_setup']),
             attempt_observation=dict(status='MEASURED_SIGNOFF', run=run),
             verdict=dict(accepted=False, judged_run=run),
             partial_continuation=dict(post_run=run, retained=True, setup_advanced=True))
    x.update(changes)
    return dict(sequence=sequence, status=x['status'], execution=x)


def test_current_is_independent_of_inactive_trials():
    obs = dict(current_signoff=dict(status='FAIL', failed_checks=['A6_setup', 'A2_drc_full_deck'],
               timing_ns=dict(setup_wns=-0.25), unknown_checks=['A8_drv_limits']),
               task_quality_feedback=dict(status='PASS'))
    rows = [trial(1),
            trial(2, status='FAILED', rolled_back=True, step_assessment=dict(remaining=[])),
            trial(3, status='SYNTH_EQUIVALENT', rolled_back=True, flow_rc=77),
            trial(4, status='DUPLICATE_NOT_EXECUTED', rolled_back=True, flow_launched=False),
            trial(5, status='UNVERIFIED', rolled_back=True),
            trial(6, status='FAILED', rolled_back=True, step_assessment=dict(setup_effect='setup_unchanged'))]
    original = copy.deepcopy((obs, rows))
    assert feedback.summarize(obs, rows) == dict(
        current=dict(signoff='FAIL', failed_checks=['A6_setup', 'A2_drc_full_deck'],
                     unknown_checks=['A8_drv_limits'], setup_gap_ns=0.25, envelope='PASS'),
        retained_progress=[1], rolled_back=[2,3,5,6], same_synthesis=[3],
        not_executed=[4], unverified=[5], unchanged_setup=[6])
    assert (obs, rows) == original
    rows.append(dict(sequence=7, status='CATALOGUE_RETURNED', verdict={'accepted':False}))
    assert feedback.summarize({}, rows) == dict(catalogue_step=7,
        current=dict(signoff='UNKNOWN', envelope='UNKNOWN'))
    obs['current_physical_failure'] = dict(status='MEASURED_NATIVE_FAILURE', stage='cts', error='DPL-0036')
    assert feedback.summarize(obs, rows)['current'] == dict(signoff='UNKNOWN', stage='cts', physical_failure='DPL-0036')


@pytest.mark.parametrize('changes', [dict(flow_rc=2), dict(verdict=dict(judged_run='wrong')),
    dict(attempt_observation=dict(status='UNKNOWN')), dict(partial_continuation=dict(retained=True)),
    dict(rolled_back=True), dict(flow_launched=False)])
def test_no_false_progress(changes):
    assert 'retained_progress' not in feedback.summarize({}, [trial(1, **changes)])


def test_keep_checked_feedback_and_shorten_rejections_and_catalogue():
    row = trial(1)
    assert feedback.history_row(row) == R.F.history_row(row)
    for status in ('CATALOGUE_RETURNED', 'CONSTRAINT_REJECTION', 'REJECTED_DECISION'):
        row = dict(sequence=2, status=status, response='x'*4096, usage={'completion_tokens':100})
        if status == 'CONSTRAINT_REJECTION':
            row['execution'] = dict(flow_launched=False, status=status, rolled_back=True,
                violations=[dict(kind='out_of_range', knob='K', details='x'*4096)])
        elif status == 'CATALOGUE_RETURNED':
            row['verdict'] = dict(receipts='x'*4096)
        else:
            row['reason'] = 'malformed_json'
        short = json.dumps(feedback.history_row(row))
        assert len(short) < 200 and status in short
        assert len(json.dumps(R.F.history_row(row))) > 4096


@pytest.mark.parametrize('arm,tracked,portfolio,enabled', [
    ('TM0', True, 'portfolio-v14', True), ('TM0', True, 'portfolio-v5', True),
    ('NB', True, None, False), ('RECIPE', True, None, False),
    ('TM0', True, None, False), ('TM0', False, 'portfolio-v14', False)])
def test_host_preserves_menu_and_request_budget(tmp_path, monkeypatch, arm, tracked, portfolio, enabled):
    request = json.dumps(dict(operation='tool', arguments=dict(tool_id='stale')))
    host, env, calls, _ = fake_runtime(tmp_path, monkeypatch, [request])
    if tracked:
        env['R2G_INCREMENTAL_SIGNOFF'] = '1'
    menu = [dict(tool_id='live', source='public_r2g')]
    monkeypatch.setattr(R, 'PublicTools', lambda *a: SimpleNamespace(discover=lambda: menu, offered={}))
    monkeypatch.setattr(R, 'execute_candidate', lambda *a, **k: pytest.fail('stale tool launched'))
    def context(observation, gateway):
        assert 'repair_progress' not in observation
        return ''
    memory = None if arm == 'NB' else SimpleNamespace(agent_context=context, portfolio_policy=portfolio)
    result = R.run(host, tmp_path, arm, env, 'unused', dict(accepted=False), None, memory)
    assert result['stop_reason'] == 'online_allowance_spent'
    assert len(calls) == len(result['decisions']) == 3
    for i, messages in enumerate(calls):
        current = json.loads(messages[-1]['content'].removeprefix('Current evidence:\n'))
        assert current['online_requests_remaining'] == 3-i
        assert current['available_repair_actions'] == menu
        assert result['decisions'][i]['reason'] == 'tool_id_not_offered_for_current_state'
        if enabled and i:
            assert current['repair_progress']['not_executed'] == list(range(1,i+1))
            assert 'response' not in json.loads(messages[-2]['content'])
        else:
            assert 'repair_progress' not in current


def test_native_progress_then_online_rollback_uses_recovered_signoff(tmp_path, monkeypatch):
    import skill_observation
    repair = dict(operation='repair', arguments=dict(set={'CORE_UTILIZATION':'50'}, rerun_from='floorplan'))
    stop = dict(operation='stop', arguments=dict(reason='test'))
    host, env, calls, _ = fake_runtime(tmp_path, monkeypatch, [json.dumps(repair), json.dumps(stop)])
    env.update(R2G_INCREMENTAL_SIGNOFF='1', R2G_RUN_BOUND_SIGNOFF='1')
    native = iter([dict(id='local'), None, None])
    memory = SimpleNamespace(portfolio_policy='portfolio-v14', native_action=lambda: next(native),
                             native_outcome=lambda *a: None, agent_context=lambda *a: '')
    rollback = trial(2, status='FAILED', rolled_back=True, partial_continuation=dict(retained=False),
                     step_assessment=dict(effect='area_rejected', remaining=[]))
    results = iter([trial(1)['execution'], rollback['execution']])
    monkeypatch.setattr(R, 'execute_candidate', lambda *a, **k: next(results))
    monkeypatch.setattr(R.F, 'feedback', lambda *a: (None, None))
    def add(h, p, env, manifest, last, obs, records):
        assert last['judged_run'] == 'RUN_1'
        obs['current_signoff'] = dict(status='FAIL', run_tag='RUN_1', failed_checks=['A6_setup'],
                                      timing_ns=dict(setup_wns=-.4))
    monkeypatch.setattr(skill_observation, 'add_observation', add)
    result = R.run(host, tmp_path, 'TM0', env, 'unused', dict(accepted=False), None, memory)
    assert len(calls) == 2 and len(result['decisions']) == 3
    assert result['last']['judged_run'] == 'RUN_1' and not result['last']['accepted']
    data = json.loads(calls[-1][-1]['content'].removeprefix('Current evidence:\n'))
    assert data['repair_progress'] == dict(retained_progress=[1], rolled_back=[2],
        current=dict(signoff='FAIL', envelope='UNKNOWN', failed_checks=['A6_setup'], setup_gap_ns=.4))
