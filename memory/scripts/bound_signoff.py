"""Read the measured state of a completed run, live or from a rollback snapshot."""
from hashlib import sha256
import json
from pathlib import Path

from skill_observation import TIMING_FIELDS, measured
from t2a_runtime import ACCEPTANCE_CHECKS
from t2a_envelope import area_metrics, check_area


def read_transition(project, verdict, *, snapshot=None, action_id=None, verify_drc=False):
    """Keep a measured area rejection visible even when the trial is rolled back."""
    try:
        return _read(Path(project).resolve(), verdict, snapshot, action_id, verify_drc)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        reason = str(exc) if type(exc) is ValueError else 'missing_or_invalid_signoff_evidence'
        return {'status': 'UNKNOWN', 'reason': reason}, {'reason': reason}


def _read_pending_recovery(project, verdict, turn, marker_bytes):
    """Only the recovery verifier may inspect this transaction before publication.

    Keep live strict-signoff and DRC binding. Neither a run tag nor an action
    ID supplied to the ordinary reader grants access to an unsafe workspace.
    """
    from continuity import recovery_id
    project=Path(project).resolve()
    marker=project/'reports/t2a-workspace-unsafe.json'
    old=project/'reports/t2a-rollback'/turn
    data=json.loads(marker_bytes)
    if (not verdict or not turn.startswith('turn-') or not turn[5:].isdigit()
            or old.resolve()!=old or not old.is_dir() or data.get('snapshot')!=str(old)
            or 'failed_recovery' in data or 'stopped_recovery' in data
            or marker.resolve()!=marker or marker.read_bytes()!=marker_bytes):
        raise ValueError('invalid_pending_recovery')
    return _read(project,verdict,None,recovery_id(project,turn),True,pending=marker_bytes)


def _read(project, verdict, snapshot, action_id, verify_drc=False, *, pending=None):
    if not snapshot and not verdict:
        raise ValueError('missing_current_verdict')
    root = Path(snapshot) if snapshot else project
    reports = root / 'reports'
    hashes = {}

    def load(path):
        data = path.read_bytes()
        hashes[path.name] = sha256(data).hexdigest()
        return json.loads(data)

    pointer = load(root / 'backend/.r2g_signoff_run')
    tag = pointer['run_tag']
    run = project / 'backend' / tag
    marker=project/'reports/t2a-workspace-unsafe.json'
    if pending is not None and marker.read_bytes()!=pending:
        raise ValueError('recovery_marker_changed')
    if (not tag.startswith('RUN_') or Path(tag).name != tag or run.resolve() != run
            or pointer['run_dir'] != str(run) or not run.is_dir()
            or (pending is None and marker.exists() and
                (not snapshot or root.resolve()==project or
                 (root/'backend/.r2g_signoff_run').resolve()==(project/'backend/.r2g_signoff_run').resolve()))):
        raise ValueError('invalid_current_run')
    if verdict is not None and (verdict.get('judged_run') != tag or not verdict.get('final_layout')
                                or verdict.get('technical_signoff')):
        raise ValueError('unverified_signoff')
    if action_id is not None:
        owner = load(run / 'r2g_action.json')
        matches = [p.parent for p in (project / 'backend').glob('RUN_*/r2g_action.json')
                   if json.loads(p.read_bytes()).get('action_id') == action_id]
        if owner['run_tag'] != tag or owner['action_id'] != action_id or matches != [run]:
            raise ValueError('ambiguous_or_wrong_action_owner')
    manifest = load(project / 'manifest.json')
    config = (root / 'constraints/config.mk').read_bytes()
    effective = load(run / 'effective-config.json')
    if (effective['status'] != 'PASS' or effective['errors'] or effective['run_dir'] != str(run)
            or effective['project_config_sha256'] != sha256(config).hexdigest()
            or effective['manifest_sha256'] != hashes['manifest.json']):
        raise ValueError('configuration_binding_failed')
    ppa = load(reports / 'ppa.json')
    timing = load(reports / 'timing_check.json')
    proof = timing['provenance']
    gate = load(reports / 'signoff_gate.json')
    binding = gate['checks']['report_binding']
    if (gate['mode'] != 'strict' or binding['status'] != 'bound'
            or binding['expected_run'] != tag or binding['reports']['ppa.json'] != tag
            or ppa['run_dir'] != str(run) or ppa['run_tag'] != tag or timing['run_tag'] != tag
            or proof['source'] != 'ppa_run_dir' or proof['run_tag'] != tag or proof['run_dir'] != str(run)
            or proof['ppa_sha256'] != hashes['ppa.json']):
        raise ValueError('unbound_timing_report')
    acceptance = load(reports / 'acceptance.json')
    checks = acceptance['checks']
    states = {name: row['result'] for name, row in checks.items()}
    failed = sorted(k for k, v in states.items() if v == 'fail')
    if (set(states) != set(ACCEPTANCE_CHECKS) or set(states.values()) - {'pass','fail'}
            or acceptance['unknown'] or sorted(acceptance['failed']) != failed
            or any(states[key] != 'pass' for key in
                   ('A1_flow_complete', 'A9_task_clock', 'A10_rcx', 'A11_provenance'))):
        raise ValueError('missing_or_unverified_checks')
    metrics = ppa['summary']['timing']
    if any(not measured(metrics.get(key)) for key in TIMING_FIELDS):
        raise ValueError('invalid_timing_metrics')
    for name in TIMING_FIELDS:
        if ('count' in name or 'violations' in name) and (
                metrics[name] < 0 or not float(metrics[name]).is_integer()):
            raise ValueError('invalid_violation_count')
    for check, keys in [('A6_setup', ('setup_wns', 'setup_tns')),
                        ('A7_hold', ('hold_wns', 'hold_tns')),
                        ('A8_drv_limits', ('max_slew_violations', 'max_cap_violations'))]:
        if any(checks[check]['detail'][key] != metrics[key] for key in keys):
            raise ValueError('acceptance_timing_mismatch')
    if (timing['wns_ns'] != metrics['setup_wns'] or timing['tns'] != metrics['setup_tns']
            or timing['clock_period_ns'] != manifest['expected_clock_period_ns']
            or timing['tier'] == 'unconstrained'):
        raise ValueError('wrong_clock_or_timing')
    if states['A7_hold'] == 'pass' and (metrics['hold_wns'] < 0 or metrics['hold_tns'] != 0
                                        or metrics['hold_violation_count'] != 0):
        raise ValueError('inconsistent_hold_pass')
    area = check_area(manifest, area_metrics(run))
    if area['unverified']:
        raise ValueError('unverified_area')
    if verdict is not None:
        if (verdict['acceptance']['checks'] != states or verdict['acceptance']['unknown']
                or sorted(verdict['acceptance']['failed']) != failed
                or verdict['envelope']['area']['metrics'] != area['metrics']
                or verdict['envelope']['status'] not in ('PASS','FAIL')):
            raise ValueError('verdict_binding_failed')
    if not snapshot:
        strict=load(reports / 'strict_signoff.json')
        if strict['run_tag']!=tag:
            raise ValueError('strict_signoff_run_mismatch')
    extra={}
    has_drc='A2_drc_full_deck' in failed
    if has_drc or verify_drc:
        drc=load(reports/'drc.json')
        classes={k:v['count'] for k,v in drc['categories'].items()}
        count=drc['total_violations']
        if (bool(classes)!=has_drc or any(type(n)!=int or n<=0 for n in classes.values())
                or type(count)!=int or sum(classes.values())!=count or drc['exit_code']!=0
                or drc['status']!=('fail' if has_drc else 'clean')
                or drc['drc_mode']!='full' or drc['run_tag']!=tag or drc['provenance']['run_dir']!=str(run)
                or binding['reports']['drc.json']!=tag or gate['blockers']!=(['drc'] if has_drc else [])
                or checks['A2_drc_full_deck']['detail']['violations']!=count
                or (not snapshot and strict['checks']['drc']!=drc)):
            raise ValueError('unbound_drc')
        from continuity import digest
        layout=run/'results/6_final.gds'
        if (Path(drc['gds_path'])!=layout or layout.resolve()!=layout
                or digest(layout)!=drc['gds_sha256'] or digest(Path(drc['deck_path']))!=drc['deck_sha256']):
            raise ValueError('unbound_drc_inputs')
        if has_drc:
            extra['drc_counts']=classes
        hashes['drc_deck']=drc['deck_sha256']
    out = {**extra,'status': 'MEASURED_SIGNOFF', 'run': tag, 'failed_checks': failed,
           'setup_wns': metrics['setup_wns'], 'setup_tns': metrics['setup_tns'],
           'setup_violations': metrics['setup_violation_count'],
           'hold_wns': metrics['hold_wns'], 'hold_check': states['A7_hold'],
           'hold_violations': metrics['hold_violation_count'],
           'area_violations': [{k: item[k] for k in ('metric', 'relative_change', 'cap')}
                               for item in area['violations']]}
    return out, {'run': tag, 'hashes': hashes, 'config_sha256': effective['project_config_sha256']}


def _setup_change(before, after):
    fields = ('setup_wns', 'setup_tns', 'setup_violations')
    if not all(measured(state.get(k)) for state in (before, after) for k in fields):
        return {'setup_effect': 'unknown'}
    delta = {key: round(after[key] - before[key], 9)
             for key in ('setup_wns', 'setup_tns', 'setup_violations')}
    gains = [delta['setup_wns'], delta['setup_tns'], -delta['setup_violations']]
    if delta['setup_wns'] < 0 and delta['setup_tns'] < 0:
        # Fewer failing paths cannot compensate for both slack metrics worsening.
        effect = 'setup_worse'
    elif max(gains) <= 0:
        effect = 'setup_worse' if min(gains) < 0 else 'setup_unchanged'
    elif min(gains) < 0:
        effect = 'mixed_setup'
    else:
        effect = 'setup_improved'
    return {'setup_effect': effect, 'delta': delta}


def assess(before, after):
    """Keep the independent signals even when another check forces a rollback."""
    if any(state.get('status') != 'MEASURED_SIGNOFF' for state in (before, after)):
        return {'effect': 'unknown'}
    remaining = set(after['failed_checks'])
    prior = set(before['failed_checks'])
    result = {'remaining': sorted(remaining), 'cleared': sorted(prior - remaining)}
    if 'A6_setup' in prior:
        result.update(_setup_change(before, after))

    drc = 'A2_drc_full_deck'
    if drc in prior:
        a = before.get('drc_counts') or {}
        b = after.get('drc_counts') or {}
        if a and (b or drc not in remaining):
            result['drc_delta'] = {k: b.get(k, 0) - a.get(k, 0) for k in sorted(set(a) | set(b))}

    if after['area_violations']:
        return {**result, 'effect': 'area_rejected', 'limits': after['area_violations']}
    if remaining - prior:
        return {**result, 'effect': 'new_failure'}
    if drc in prior:
        if 'drc_delta' not in result:
            return {**result, 'effect': 'unknown'}
        if any(n > 0 for n in result['drc_delta'].values()):
            return {**result, 'effect': 'drc_class_worsened'}
    if prior - remaining:
        # A mixed observation is descriptive. Retention still uses the full guard.
        mixed = result.get('setup_effect') in ('mixed_setup', 'setup_worse', 'unknown')
        return {**result, 'effect': 'mixed_checks' if mixed else 'checks_cleared'}
    if drc in prior:
        return {**result, 'effect': 'joint_residual'}
    if prior == {'A6_setup'}:
        return {**result, 'effect': result['setup_effect']}
    return {**result, 'effect': 'unresolved'}
