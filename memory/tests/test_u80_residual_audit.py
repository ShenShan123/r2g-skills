import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import u80_residual_audit as audit
from t2a_runtime import ACCEPTANCE_CHECKS


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return audit.digest(path)


def make_pair(root):
    jobs = [dict(id=i, name=i+'--'+a, label=a) for i in audit.cohort.AREA_PAIR_IDS for a in audit.ARMS]
    reg = dict(cohort=audit.cohort.AREA_PAIR, initial_core_utilization_pct=80, jobs=jobs,
               pairing_policy='effective-inputs-and-floorplan-v1', receipt_policy=audit.cohort.RECEIPTS,
               residual_metric=audit.repair_residual.VERSION)
    (root/'registration.sha256').write_text(write(root/'registration.json', reg))
    for job in jobs[:2]:
        name = job['name']
        project = root/'episodes'/name
        tag = 'RUN_final'
        passed = job['label'] == 'TEHM'
        tokens = 12 if passed else 20
        flow = dict(type='flow_run', component='catalogue', run_tag=tag,
                    run_dir=str(project/'backend'/tag), rc=0)
        events = [dict(type='budget_charge', resource='flows'), flow,
                  dict(type='llm_request', usage_reported=dict(prompt_tokens=tokens, completion_tokens=1))]
        ledger = root/'ledgers'/(name+'.jsonl')
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(''.join(json.dumps(e)+'\n' for e in events))
        checks = dict.fromkeys(ACCEPTANCE_CHECKS, 'pass')
        if not passed:
            checks['A6_setup'] = 'fail'
        failed = [] if passed else ['A6_setup']
        obs = dict(status='MEASURED_SIGNOFF', run=tag, failed_checks=failed, area_violations=[],
                   setup_wns=0.1 if passed else -0.7, setup_violations=len(failed))
        reports = project/'reports'
        files = {'ppa.json': dict(run_tag=tag, run_dir=flow['run_dir'], summary=dict(timing=dict(
                        setup_wns=obs['setup_wns'], setup_violation_count=len(failed)))),
                 'acceptance.json': dict(accepted=passed, failed=failed, unknown=[], checks={k: dict(result=v) for k, v in checks.items()}),
                 'strict_signoff.json': dict(run_tag=tag)}
        proof = dict(run=tag, hashes={k: write(reports/k, v) for k, v in files.items()})
        area = dict(core=20, die=22, stdcell=15)
        final = dict(judged_run=tag, final_layout=True, accepted=passed, envelope=dict(status='PASS'),
                     acceptance=dict(checks=checks, unknown=[], accepted=passed, failed=failed))
        row = dict(job, project=str(project), ended=1, pair_ready=True, ledger=str(ledger),
                   ledger_sha256=audit.digest(ledger), accounting=dict(passed=True),
                   costs=dict(known_tokens=tokens+1, flows=1, requests=1, unknown_requests=0, tool_calls=0),
                   starting_signature=dict(error='DPL-0036'), fresh_area=area,
                   starting_inputs=dict(fresh_area=area, inputs_sha256='same'),
                   status='ACCEPTED' if passed else 'NOT_ACCEPTED', final=final,
                   final_proof=proof, final_observation=obs)
        row['repair_residual'] = audit.repair_residual.measure(row, obs['setup_wns'])
        write(root/'receipts'/(name+'.json'), row)


def test_verified_pair_with_native_start_and_missing_episodes(tmp_path):
    make_pair(tmp_path)
    result = audit.audit(tmp_path)
    assert result['matched_n'] == 1 and result['residual_pairs'] == 0
    assert result['paired_TEHM_minus_NB'] == dict(known_tokens=-8, flows=0, requests=0, strict_passes=1)
    assert result['paired_totals']['NB']['mean_residual'] is None
    assert result['all_statuses']['NB']['PENDING'] == 2
    nb = result['designs']['C00231']['NB']
    assert nb['residual']['status'] == 'UNKNOWN'
    assert nb['terminal']['setup_wns_ns'] == -0.7 and nb['terminal']['setup_deficit_ns'] == 0.7
    assert nb['terminal']['setup_violations'] == 1


@pytest.mark.parametrize('failure', ['technical', 'running', 'ledger', 'input', 'rollback', 'timing',
                                     'missing_tool_count', 'inconsistent_tool_count'])
def test_exclude_unverified_or_unmatched(tmp_path, failure):
    make_pair(tmp_path)
    path = tmp_path/'receipts/C00231--TEHM.json'
    row = audit.read(path)
    if failure == 'technical':
        row['status'] = 'TECHNICAL_STOP'
    elif failure == 'running':
        row.pop('ended')
        row['status'] = 'RUNNING'
    elif failure == 'input':
        row['starting_inputs']['inputs_sha256'] = 'other'
    elif failure == 'ledger':
        row['costs']['known_tokens'] += 1
    elif failure == 'missing_tool_count':
        del row['costs']['tool_calls']
    elif failure == 'inconsistent_tool_count':
        row['costs']['tool_calls'] += 1
    elif failure == 'timing':
        row['final_observation']['setup_wns'] = 1.2
    else:
        ledger = Path(row['ledger'])
        ledger.write_text(ledger.read_text().replace('catalogue', 'rollback_recovery'))
        row['ledger_sha256'] = audit.digest(ledger)
    write(path, row)
    result = audit.audit(tmp_path)
    assert result['matched_n'] == 0 and result['paired_totals']['NB']['known_tokens'] is None
    if failure != 'input':
        assert result['designs']['C00231']['TEHM']['strict_pass'] is None


def test_bound_route_failure(tmp_path):
    run = tmp_path/'backend/RUN_failed'
    run.mkdir(parents=True)
    (run/'flow.log').write_text('[INFO GRT-0096] Final congestion report:\n'
        'met2 40 42 105% 1 / 1 / 2\nTotal 40 42 105% 1 / 1 / 2\n[ERROR GRT-0116] congestion\n')
    flow = dict(type='flow_run', component='rollback_recovery', run_dir=str(run), run_tag=run.name, rc=2)
    proof = dict(status='KNOWN_INCOMPLETE', failed_stage='route', error_code='GRT-0116',
                 run_dir=str(run), flow_log_sha256=audit.digest(run/'flow.log'),
                 stage_log_sha256=write(run/'stage_log.jsonl', dict(stage='route', status=2)))
    receipt = dict(schema='agent-native-infeasibility-v1', proof=proof, flow_outcome=flow,
                   accounting=dict(passed=True))
    final = dict(accepted=False, judged_run=run.name, final_layout=False, native_failure_receipt=receipt)
    result = audit.terminal(tmp_path, dict(status='NOT_ACCEPTED', final=final), [flow])
    assert result['total_overflow'] == 2 and result['restored'] is True
    assert result['stage'] == 'route' and 'setup_wns_ns' not in result


def test_only_paired_measured_fractions_contribute(tmp_path):
    make_pair(tmp_path)
    for path in (tmp_path/'receipts').glob('*.json'):
        row = audit.read(path)
        row['initial'] = dict(judged_run='RUN_initial')
        row['qualification_observation'] = dict(run_tag='RUN_initial', status='FAIL', unknown_checks=[],
            failed_checks=['A6_setup'], timing_ns=dict(setup_wns=-1))
        row['final']['envelope']['area'] = dict(violations=[], unverified=[])
        row['repair_residual'] = audit.repair_residual.measure(row, row['final_observation']['setup_wns'])
        write(path, row)
    result = audit.audit(tmp_path)
    assert result['residual_pairs'] == 1
    assert result['paired_totals']['TEHM']['mean_residual'] == 0
    assert result['paired_totals']['NB']['mean_residual'] == 1
    row['repair_residual']['fraction'] = 0.5
    write(path, row)
    result = audit.audit(tmp_path)
    assert result['matched_n'] == 1 and result['residual_pairs'] == 0
    assert result['paired_totals']['TEHM']['mean_residual'] is None
