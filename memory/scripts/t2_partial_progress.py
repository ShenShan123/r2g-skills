"""Select a verified intermediate state for continuing the current task."""
import json
import math

from t2a_runtime import ACCEPTANCE_CHECKS

VERSION = 'tehm-verified-partial-progress-v1'
RESIDUAL_CHECKS = {'A6_setup', 'A7_hold', 'A8_drv_limits'}
TARGET_CHECKS = {
    'drc': {'A2_drc_full_deck'}, 'route': {'A4_route'}, 'lvs': {'A3_lvs'},
    'timing': RESIDUAL_CHECKS, 'orfs_stage': {'A1_flow_complete'},
}
TIMING_METRICS = ('setup_wns', 'setup_tns', 'hold_wns', 'hold_tns')
DRV_METRICS = ('max_cap_violations', 'max_slew_violations')


def retained(result):
    receipt = result.get('partial_continuation') or {}
    return (receipt.get('policy') in (VERSION, 'engineering-short-card-progress-v2', 'engineering-short-card-progress-v3', 'engineering-short-card-progress-v4')
            and receipt.get('retained') is True and not result.get('rolled_back'))


def timing_only_caveat(gate):
    return (gate.get('mode') == 'strict' and gate.get('status') == 'pass_with_caveats'
            and gate.get('blockers') == [] and gate.get('caveats') == ['timing=violated'])


def measured_state(project, vector, verdict):
    """Read metrics only when both signoff and PPA identify the captured run."""
    acceptance = verdict.get('acceptance') or {}
    checks = acceptance.get('checks') or {}
    tag = (vector.get('layout') or {}).get('run_tag')
    if (not tag or tag != verdict.get('judged_run') or not verdict.get('final_layout')
            or acceptance.get('unknown')
            or set(checks) != set(ACCEPTANCE_CHECKS)
            or any(value not in ('pass', 'fail') for value in checks.values())
            or checks['A11_provenance'] != 'pass'
            or not (vector.get('signals', {}).get('timing') or {}).get('fresh')):
        return None
    try:
        ppa = json.loads((project / 'reports/ppa.json').read_text())
        strict = json.loads((project / 'reports/strict_signoff.json').read_text())
        if ppa.get('run_tag') != tag or strict.get('run_tag') != tag:
            return None
        timing = ppa['summary']['timing']
        values = {key: timing.get(key) for key in (*TIMING_METRICS, *DRV_METRICS)}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if any(type(value) not in (float, int) or not math.isfinite(value) or abs(value) >= 1e30
           for value in values.values()):
        return None
    if any(values[key] < 0 or values[key] != int(values[key]) for key in DRV_METRICS):
        return None
    signoff = strict.get('checks') or {}
    return {'run_tag': tag, 'checks': checks, 'timing': values,
            'timing_only_caveat': timing_only_caveat(signoff.get('signoff_gate') or {})
            and all((signoff.get(key) or {}).get('status') == status for key, status in
                    (('drc', 'clean'), ('lvs', 'clean'), ('rcx', 'complete'), ('route', 'clean')))}


def decide(before, after, *, rc, comparison, progress, verdict):
    """Keep a strictly better checked failure set without spending safety margin."""
    def refused(reason):
        return {'policy': VERSION, 'retained': False, 'reason': reason}

    signoff_rc = verdict.get('signoff_rc')
    measured_timing_stop = signoff_rc == 1 and after and after.get('timing_only_caveat') is True
    if (rc != 0 or (signoff_rc != 0 and not measured_timing_stop) or comparison.get('regressions')
            or comparison.get('unknowns') or (verdict.get('envelope') or {}).get('status') != 'PASS'):
        return refused('hard_guard')
    if not before or not after or before['run_tag'] == after['run_tag']:
        return refused('unbound_or_unmeasured_state')
    prior_failures = {key for key, result in before['checks'].items() if result == 'fail'}
    remaining = {key for key, result in after['checks'].items() if result == 'fail'}
    cleared = prior_failures - remaining
    if (not remaining or not remaining < prior_failures or remaining - RESIDUAL_CHECKS
            or progress.get('improved') is not True
            or not (cleared & TARGET_CHECKS.get(progress.get('target'), set()))):
        return refused('target_not_cleared_or_residual_unchanged')
    delta = {key: after['timing'][key] - before['timing'][key]
             for key in (*TIMING_METRICS, *DRV_METRICS)}
    # The first ablation allows no measured degradation beyond floating-point
    # roundoff. Any engineering trade-off needs its own registered policy.
    deteriorated = sorted(key for key, change in delta.items()
                          if (key in TIMING_METRICS and change < -1e-9)
                          or (key in DRV_METRICS and change > 0))
    return {'policy': VERSION, 'retained': not deteriorated,
            'reason': 'timing_or_drv_deteriorated' if deteriorated else 'verified_partial_progress',
            'pre_run': before['run_tag'], 'post_run': after['run_tag'],
            'cleared_checks': sorted(cleared), 'remaining_checks': sorted(remaining),
            'timing_and_drv_delta': delta, 'deteriorated_metrics': deteriorated}
