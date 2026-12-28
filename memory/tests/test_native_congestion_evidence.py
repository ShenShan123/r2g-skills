"""Offline regressions for ORFS setup repair followed by incremental congestion."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import t2_attempt_feedback as feedback
from tehm.adapters import r2g_evidence as evidence


CLEAN = """global_route -verbose
[INFO GRT-0096] Final congestion report:
Layer Resource Demand Usage (%) Max H / Max V / Total Congestion
met1 120 50 41.67% 0 / 0 / 0
Total 120 50 41.67% 0 / 0 / 0
"""
INCREMENTAL = """repair_timing -repair_tns 100
global_route -start_incremental
detailed_placement
global_route -end_incremental -congestion_report_file reports/congestion_post_repair_timing.rpt
"""
OVERFLOW = """[INFO GRT-0096] Final congestion report:
Layer Resource Demand Usage (%) Max H / Max V / Total Congestion
li1 0 0 0.00% 0 / 0 / 0
met1 100 90 90.00% 0 / 1 / 4
met2 20 15 75.00% 1 / 1 / 3
Total 120 105 87.50% 1 / 2 / 7
"""
ABORT = """[ERROR GRT-0232] Routing congestion too high. Check the congestion heatmap in the GUI.
ERROR: Stage 'route' failed (exit code 2) after 197s
"""
LOG = CLEAN + INCREMENTAL + OVERFLOW + ABORT


def bound(tmp_path, log=LOG, *, stage='route', code='GRT-0232', prefix=()):
    run = tmp_path/'backend'/'RUN_1'
    run.mkdir(parents=True)
    raw = b'{}'
    (tmp_path/'manifest.json').write_bytes(raw)
    manifest = hashlib.sha256(raw).hexdigest()
    flow = log.encode()
    (run/'flow.log').write_bytes(flow)
    stages = b''.join((json.dumps({'stage': name, 'status': rc})+'\n').encode()
                      for name, rc in (*prefix, (stage, 2)))
    (run/'stage_log.jsonl').write_bytes(stages)
    cfg = json.dumps({'status':'PASS', 'run_dir':str(run), 'manifest_sha256':manifest,
                      'project_config_sha256':'trial-hash',
                      'effective':{'CORE_UTILIZATION':{'value':'65'}}}).encode()
    (run/'effective-config.json').write_bytes(cfg)
    return {'status':'KNOWN_INCOMPLETE', 'run_dir':str(run), 'failed_stage':stage, 'error_code':code,
            'flow_log_sha256':hashlib.sha256(flow).hexdigest(),
            'stage_log_sha256':hashlib.sha256(stages).hexdigest(),
            'effective_config_sha256':hashlib.sha256(cfg).hexdigest(),
            'manifest_sha256':manifest, 'config_sha256':'trial-hash'}


def test_incremental_congestion_uses_the_last_table_without_changing_the_signature(tmp_path):
    proof = bound(tmp_path, prefix=[('place', 0), ('cts', 0)])
    obs, receipt = feedback.read_bound_failure(tmp_path, proof)
    assert obs['status'] == 'MEASURED_NATIVE_FAILURE'
    assert obs['error'] == 'GRT-0232' and obs['utilization_pct'] == '65'
    assert obs['routing_congestion'] == dict(capacity=120, demand=105, total_overflow=7,
                                             largest_layer_overflow={'met1':4,'met2':3})
    assert obs['routing_pass'] == 'incremental'
    assert receipt['proof'] == proof


@pytest.mark.parametrize('log', [
    INCREMENTAL + ABORT,                              # no final report
    OVERFLOW + INCREMENTAL + ABORT,                   # an earlier run's positive report
    LOG.replace('1 / 2 / 7', '2 / 2 / 7'),           # conflict in the horizontal totals
    LOG.replace('1 / 2 / 7', '1 / 2 / 8'),
    LOG.replace(OVERFLOW, CLEAN),                     # zero final overflow
    '[ERROR GRT-0246] Missing model\n' + LOG,         # tool failure
    LOG + 'Segmentation fault (core dumped)\n',
    LOG.replace("Stage 'route'", "Stage 'cts'"),
    LOG.replace('exit code 2', 'exit code 124'),
    LOG.replace('global_route -end_incremental', 'global_route -verbose'),
])
def test_incremental_congestion_needs_consistent_native_evidence(tmp_path, log):
    proof = bound(tmp_path, log)
    obs, _ = feedback.read_bound_failure(tmp_path, proof)
    assert obs['status'] == 'UNKNOWN' and 'routing_congestion' not in obs


@pytest.mark.parametrize('code,stage', [
    ('GRT-0116', 'cts'), ('GRT-0232', 'place'), ('DPL-0036', 'synth'), ('GRT-0246','route'),
])
def test_conflicting_or_unknown_error_stage(tmp_path, code, stage):
    proof = bound(tmp_path, LOG.replace('GRT-0232', code).replace("'route'", repr(stage)),
                  stage=stage, code=code)
    assert feedback.read_bound_failure(tmp_path, proof)[0]['status'] == 'UNKNOWN'


@pytest.mark.parametrize('prefix', [[('place',124),('cts',0)], [('floorplan',0)], [('route',0)]])
def test_native_failure_requires_unbroken_stage_prefix(tmp_path, prefix):
    proof = bound(tmp_path, prefix=prefix)
    assert feedback.read_bound_failure(tmp_path, proof)[0]['status'] == 'UNKNOWN'


def test_changed_effective_value_is_not_current_evidence(tmp_path):
    proof = bound(tmp_path)
    path = Path(proof['run_dir'])/'effective-config.json'
    path.write_text(path.read_text().replace('"65"', '"85"'))
    assert feedback.read_bound_failure(tmp_path, proof)[0]['status'] == 'UNKNOWN'


@pytest.mark.parametrize('case', ['no_proof', 'missing_id', 'wrong_tag', 'wrong_owner'])
def test_keep_missing_proof_distinct_from_failed_action_ownership(tmp_path, monkeypatch, case):
    proof = bound(tmp_path)
    run = Path(proof['run_dir'])
    action = None if case=='missing_id' else 'agent#1'
    (run/'r2g_action.json').write_text(json.dumps({
        'action_id':'agent#2' if case=='wrong_owner' else action,
        'run_tag':'RUN_other' if case=='wrong_tag' else run.name}))
    monkeypatch.setattr(feedback.T, 'partial_execution_proof',
                        lambda *a, **kw: None if case=='no_proof' else proof)
    row = {}
    feedback.record_attempt(tmp_path, {}, row, action_id=action)
    assert row['attempt_observation']['status'] == 'UNKNOWN'
    if case=='no_proof':
        assert row['attempt_observation']['reason'] == 'no_bound_native_failure'


@pytest.mark.parametrize('fault', [{'rc':124}, {'timeout':True}, {'stage':'place'},
                                   {'run':None}, {'budget_stop':True}, {'diag_error':True}])
def test_legacy_row_does_not_promote_inconsistent_diagnosis(fault):
    diag = dict(rc=2, run='RUN_new', stage='route', error_code='GRT-0116')
    row = {'verdict':'rerun_failed_rc2', 'rerun_failure':{**diag, **fault}}
    assert evidence.rerun_failure_attribution(row)['attribution'] == 'unknown'


@pytest.mark.parametrize('cts', [False, True])
def test_history_distinguishes_rolled_back_trial_from_current_state(tmp_path, cts):
    proof = bound(tmp_path, 'clock_tree_synthesis\ndetailed_placement\n'
                  '[ERROR DPL-0036] Detailed placement failed inside DPL.\n',
                  stage='cts', code='DPL-0036') if cts else bound(tmp_path)
    obs, ev = feedback.read_bound_failure(tmp_path, proof)
    receipt = dict(proof=proof, accounting={'passed':True},
                   flow_outcome={'run_dir':proof['run_dir'], 'rc':2, 'timeout':False})
    execution = dict(status='FAILED_NATIVE', rolled_back=True, flow_launched=True, flow_rc=2,
                     attempt_observation=obs, attempt_evidence=dict(ev, action_owner_sha256='hash'),
                     step_assessment={'effect':'unknown'}, verdict={'native_failure_receipt':receipt})
    row = dict(sequence=1, execution=execution)
    summary = feedback.history_row(row)['execution']
    expected = (dict(stage='cts', error='DPL-0036', cts_legalization='after_clock_tree') if cts else
                dict(stage='route', error='GRT-0232', total_overflow=7, routing_pass='incremental'))
    assert summary['rolled_back'] is True
    assert summary['attempt_result_before_rollback'] == expected
    assert 'attempt_evidence' not in summary and 'attempt_observation' not in summary
    for invalid in (dict(rolled_back=False), dict(attempt_evidence=ev),
                    dict(attempt_observation={**obs, 'run':'RUN_stale'}),
                    dict(status='UNVERIFIED'), dict(flow_rc=124), dict(verdict={})):
        changed = dict(row, execution={**execution, **invalid})
        assert 'attempt_result_before_rollback' not in feedback.history_row(changed)['execution']


def test_legacy_code_can_never_make_new_incremental_diagnosis_by_itself():
    row = {'verdict':'rerun_failed_rc2',
           'rerun_failure':dict(rc=2, run='RUN_new', stage='route', error_code='GRT-0232')}
    assert evidence.rerun_failure_attribution(row)['attribution'] == 'unknown'


def test_runtime_proof_and_feedback_require_same_unmodified_evidence(tmp_path):
    from test_t2a_partial_restoration import partial_task
    (tmp_path/'constraints').mkdir()
    (tmp_path/'constraints/config.mk').write_text('export CORE_UTILIZATION = 60\n')
    env = partial_task(tmp_path)
    run = tmp_path/'backend'/'RUN_00'
    (run/'stage_log.jsonl').write_text('{"stage":"route","status":2}\n')
    (run/'flow.log').write_text(LOG)
    proof = feedback.T.partial_execution_proof(tmp_path, run, env)
    assert proof and proof['error_code']=='GRT-0232'
    assert proof['effective_config_sha256']==hashlib.sha256((run/'effective-config.json').read_bytes()).hexdigest()
    assert feedback.read_bound_failure(tmp_path, proof)[0]['routing_congestion']['total_overflow']==7
    (run/'flow.log').write_text(INCREMENTAL + ABORT)
    assert feedback.T.partial_execution_proof(tmp_path, run, env) is None
    (run/'flow.log').write_text(LOG)
    (tmp_path/'constraints/constraint.sdc').write_text('set clk_period 8\n')
    assert feedback.read_bound_failure(tmp_path, proof)[0]['status']=='UNKNOWN'
