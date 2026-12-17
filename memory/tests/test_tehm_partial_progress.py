import json
from types import SimpleNamespace
import sys

import pytest

from test_t2_agent_runtime import fake_runtime, R
import t2_partial_progress as P
from t2_tehm_flexible_memory import FlexibleMemory


def state(tag, failures, **timing):
    return {'run_tag': tag, 'checks': {key: 'fail' if key in failures else 'pass'
            for key in P.ACCEPTANCE_CHECKS}, 'timing': {
                'setup_wns': -0.3, 'setup_tns': -2, 'hold_wns': 0.1, 'hold_tns': 0,
                'max_cap_violations': 0, 'max_slew_violations': 0, **timing}}


@pytest.mark.parametrize('post_failures,kwargs,options,reason', [
    ({'A6_setup'}, {}, {}, 'verified_partial_progress'),
    ({'A6_setup'}, {'setup_wns': -0.31}, {}, 'timing_or_drv_deteriorated'),
    ({'A6_setup'}, {'setup_tns': -2.1}, {}, 'timing_or_drv_deteriorated'),
    ({'A6_setup'}, {'max_slew_violations': 1}, {}, 'timing_or_drv_deteriorated'),
    ({'A6_setup'}, {}, {'rc': 124}, 'hard_guard'),
    ({'A6_setup'}, {}, {'comparison': {'regressions': ['route']}}, 'hard_guard'),
    ({'A6_setup'}, {}, {'comparison': {'unknowns': ['setup']}}, 'hard_guard'),
    ({'A6_setup'}, {}, {'verdict': {'signoff_rc': 0, 'envelope': {'status': 'FAIL'}}}, 'hard_guard'),
    ({'A5_antenna', 'A6_setup'}, {}, {}, 'target_not_cleared_or_residual_unchanged'),
    ({'A2_drc_full_deck', 'A6_setup'}, {}, {}, 'target_not_cleared_or_residual_unchanged'),
    ({'A6_setup'}, {}, {'progress': {'target': 'drc', 'improved': None}},
     'target_not_cleared_or_residual_unchanged'),
])
def test_partial_progress_requires_checked_improvement(post_failures, kwargs, options, reason):
    before = state('pre', {'A2_drc_full_deck', 'A6_setup'})
    after = state('post', post_failures, **kwargs)
    inputs = {'rc': 0, 'comparison': {}, 'progress': {'target': 'drc', 'improved': True},
              'verdict': {'signoff_rc': 0, 'envelope': {'status': 'PASS'}}, **options}
    result = P.decide(before, after, **inputs)
    assert result['reason'] == reason
    assert result['retained'] == (reason == 'verified_partial_progress')


def test_binding_and_numeric_evidence_are_required(tmp_path):
    s = state('post', {'A6_setup'})
    verdict = {'judged_run': 'post', 'final_layout': True, 'acceptance': {'checks': s['checks']}}
    vector = {'layout': {'run_tag': 'post'}, 'signals': {'timing': {'fresh': True}}}
    reports = tmp_path / 'reports'
    reports.mkdir()
    def write(report, tag, timing):
        (reports / report).write_text(json.dumps({'run_tag': tag, 'summary': {'timing': timing}}))
    write('ppa.json', 'post', s['timing'])
    write('strict_signoff.json', 'pre', {})
    assert P.measured_state(tmp_path, vector, verdict) is None
    write('strict_signoff.json', 'post', {})
    assert P.measured_state(tmp_path, vector, verdict) == {**s, 'timing_only_caveat': False}
    write('ppa.json', 'post', {**s['timing'], 'setup_wns': 1e39})
    assert P.measured_state(tmp_path, vector, verdict) is None


def test_only_verified_timing_caveat_can_explain_checker_exit_one():
    before = state('pre', {'A2_drc_full_deck', 'A6_setup'})
    after = state('post', {'A6_setup'})
    inputs = {'rc': 0, 'comparison': {}, 'progress': {'target': 'drc', 'improved': True},
              'verdict': {'signoff_rc': 1, 'envelope': {'status': 'PASS'}}}
    assert not P.decide(before, after, **inputs)['retained']
    gate = {'mode': 'strict', 'status': 'pass_with_caveats',
            'blockers': [], 'caveats': ['timing=violated']}
    assert P.timing_only_caveat(gate)
    assert not P.timing_only_caveat({**gate, 'caveats': ['timing=violated', 'antenna=unknown']})
    assert P.decide(before, {**after, 'timing_only_caveat': True}, **inputs)['retained']


def test_flexible_memory_records_a_retained_step_without_withdrawing_it(tmp_path, monkeypatch):
    _, _, _, events = fake_runtime(tmp_path, monkeypatch, ['invalid'])
    memory = object.__new__(FlexibleMemory)
    memory.H, memory.project = None, tmp_path
    memory.used, memory.native_failures, memory.blocked_families = [], 0, set()
    memory.execution_policy, memory.local_selection = 'fixture', {'family_id': 'drc_family'}
    memory.native_outcome({'id': 'drc_memory'}, {'rolled_back': False, 'status': 'RETAINED',
        'verdict': {'accepted': False}, 'partial_continuation': {'policy': P.VERSION, 'retained': True}})
    assert memory.used == ['drc_memory']
    assert memory.native_failures == 0 and not memory.blocked_families
    assert [kind for kind, _ in events] == ['memory_procedure_consumption']


def test_agent_sees_remaining_checks_without_the_archival_evidence():
    decision = {'policy': P.VERSION, 'retained': True, 'reason': 'verified_partial_progress',
                'cleared_checks': ['A2_drc_full_deck'], 'remaining_checks': ['A6_setup'],
                'timing_and_drv_delta': {'setup_wns': 0.1}, 'pre_run': 'pre', 'post_run': 'post'}
    raw = {'execution': {'partial_continuation': decision}}
    partial = R.F.history_row(raw)['execution']['partial_continuation']
    expected = {k: decision[k] for k in ('retained', 'reason', 'cleared_checks', 'remaining_checks')}
    assert partial == {**expected, 'setup_wns_delta_ns': 0.1}
    assert raw['execution']['partial_continuation']['timing_and_drv_delta'] == {'setup_wns': 0.1}


@pytest.mark.parametrize('report_tag,legacy,wns,detail_wns,expected', [
    ('run', 'physical', -0.12, -0.12, 'timing'),
    ('stale', 'physical', -0.12, -0.12, 'physical'),
    ('run', 'drc', -0.12, -0.12, 'drc'),
    ('run', 'physical', 1e39, 1e39, 'physical'),
    ('run', 'physical', -0.12, -0.08, 'physical'),
])
def test_task_diagnosis_exposes_only_fresh_measured_setup(tmp_path, report_tag, legacy, wns,
                                                       detail_wns, expected):
    (tmp_path/'backend/RUN_run').mkdir(parents=True)
    reports = tmp_path/'reports'
    reports.mkdir()
    (reports/'strict_signoff.json').write_text(json.dumps({'run_tag': 'RUN_' + report_tag}))
    (reports/'ppa.json').write_text(json.dumps({'run_tag': 'RUN_run', 'summary': {
        'timing': {'setup_wns': wns, 'setup_tns': -0.3}}}))
    checks = {k: {'result': 'pass'} for k in P.ACCEPTANCE_CHECKS}
    checks['A6_setup'] = {'result': 'fail', 'detail': {'setup_wns': detail_wns, 'setup_tns': -0.3}}
    (reports/'acceptance.json').write_text(json.dumps({'checks': checks, 'unknown': []}))
    host = SimpleNamespace(_task_failure=lambda p: (legacy, 'legacy', 1))
    assert R.AV.task_failure(host, tmp_path)[0] == expected


@pytest.mark.parametrize('enabled,setup_wns,retained', [(False, -0.3, False),
    (True, -0.3, True), (True, -0.32, False)])
def test_executor_keeps_only_eligible_partial_state(tmp_path, monkeypatch, enabled, setup_wns, retained):
    config = tmp_path / 'constraints/config.mk'
    config.parent.mkdir()
    config.write_text('')
    before = state('pre', {'A2_drc_full_deck', 'A6_setup'})
    after = state('post', {'A6_setup'}, setup_wns=setup_wns)
    captures = iter({'signals': {'drc': {'fresh': True, 'total_violations': count}}}
                    for count in (4, 0))
    monkeypatch.setitem(sys.modules, 'result_vector', SimpleNamespace(
        capture=lambda p: next(captures), compare=lambda *a: {'regressions': [], 'unknowns': []}))
    monkeypatch.setattr(P, 'measured_state', lambda p, v, verdict: verdict['measured'])
    for module, name, method in ((R.T, 'snapshot_state', lambda *a, **k: tmp_path),
        (R.T, 'candidate_execution_identity', lambda *a: None),
        (R.J, 'begin', lambda *a: {'action_id': 'fixture#1'}),
        (R.J, 'finish', lambda *a: None), (R.F, 'record_attempt', lambda *a, **k: None),
        (R.E, 'check_config', lambda *a, **k: {'ok': True}),
        (R.AV, 'attach_failure', lambda p, e, verdict: verdict)):
        monkeypatch.setattr(module, name, method)
    restored = []
    monkeypatch.setattr(R.T, 'restore', lambda *a, **k: restored.append(k['execution_changed']))
    post = {'accepted': False, 'signoff_rc': 0, 'envelope': {'status': 'PASS'}, 'measured': after}
    host = SimpleNamespace(SKILL=tmp_path, FLOW=tmp_path, CFG={'platform': 'sky130hd'},
        _task_failure=lambda p: ('drc', 'm3.2', 4), run=lambda *a: 0, final_verdict=lambda *a: post)
    row = R.execute_candidate(host, tmp_path, {}, {}, '{}', {}, 1, {},
        native_apply=lambda: ('floorplan', {}), require_full_acceptance=True,
        partial_progress_from={'measured': before} if enabled else None)
    assert row['rolled_back'] is not retained
    assert restored == ([] if retained else [True])
    assert row['verdict']['accepted'] is False


def test_opt_in_continues_on_retained_state_with_same_gateway(tmp_path, monkeypatch):
    decision = json.dumps({'operation': 'repair', 'arguments': {
        'set': {'CORE_UTILIZATION': '14'}, 'rerun_from': 'floorplan'}})
    h, env, requests, _ = fake_runtime(tmp_path, monkeypatch, [decision])
    initial = {'accepted': False}
    intermediate = {'accepted': False, 'judged_run': 'drc_clean'}
    class Memory:
        partial_progress_policy = P.VERSION
        require_native_acceptance = True
        used = False
        def native_action(self):
            return None if self.used else {'id': 'memory_fix'}
        def native_outcome(self, action, row):
            self.used = True
        def agent_context(self, observation, gateway):
            assert self.used
            return ''
    def execute(*args, **options):
        if options.get('native_apply'):
            assert options['require_full_acceptance'] and options['partial_progress_from'] is initial
            return {'status': 'RETAINED', 'rolled_back': False, 'verdict': intermediate,
                    'partial_continuation': {'retained': True}}
        return {'status': 'RETAINED', 'rolled_back': False, 'verdict': {'accepted': True}}
    monkeypatch.setattr(R, 'execute_candidate', execute)
    result = R.run(h, tmp_path, 'TM0', env, 'unused', initial, lambda p: None, Memory())
    assert len(requests) == 1
    assert [row['status'] for row in result['decisions']] == ['RETAINED', 'RETAINED']
    assert result['last']['accepted']


def test_unavailable_public_tool_is_not_advertised(tmp_path, monkeypatch):
    from t2_agent_tools import PublicTools
    constraints = tmp_path/'constraints'
    constraints.mkdir()
    (constraints/'config.mk').write_text('')
    host = SimpleNamespace(SKILL=R.Path(__file__).resolve().parents[2]/'r2g-skills/signoff-loop',
                           _task_failure=lambda p: ('timing','setup',1))
    tools = PublicTools(host,tmp_path,{})
    common = {'auto_apply': True, 'recheck':'timing', 'rerun_from': 'floorplan',
              'requires_ab_promotion': True, 'config_edits': {'SETUP_SLACK_MARGIN': '0.2'}}
    monkeypatch.setattr(tools,'_query',lambda check: {'lifecycle_gate_ok':True,'strategies':[
        {**common,'id':'unpromoted'}, {**common,'id':'promoted','lifecycle_status':'promoted'}]})
    monkeypatch.setattr(R.T,'event',lambda *args: None)
    assert [tool['strategy'] for tool in tools.discover()] == ['promoted']


def test_continuation_does_not_repeat_a_paid_refused_tool(tmp_path, monkeypatch):
    h,env,calls,_ = fake_runtime(tmp_path,monkeypatch,['invalid'])
    gateway = R.D.OnlineGateway
    def partly_used(*args):
        g = gateway(*args)
        g.sent = 1
        return g
    monkeypatch.setattr(R.D,'OnlineGateway',partly_used)
    response = json.dumps({'operation':'tool','arguments':{'tool_id':'lifecycle_blocked'}})
    prior = {'sequence':1,'status':'REJECTED_DECISION','reason':'advertised_tool_lifecycle_blocked',
             'response':response}
    out = R.run(h,tmp_path,'NB',env,'unused',{'accepted':False},lambda p:None,prior_refused_tool=prior)
    assert len(calls) == 2
    assert [row['sequence'] for row in out['decisions']] == [1, 2, 3]
    assert any(m['content']==response for m in calls[0])
