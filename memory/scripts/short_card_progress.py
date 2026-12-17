"""Retain verified, task-local setup progress from an engineering reference."""
from hashlib import sha256
import json

from skill_observation import current_run
import t2_partial_progress as P

VERSION = 'engineering-short-card-progress-v4'
PROTECTED_CHECKS = {'A1_flow_complete', 'A9_task_clock', 'A10_rcx', 'A11_provenance'}


def bind_timing(project, vector, verdict):
    """The timing receipt binds the PPA bytes, even after identical rewrites."""
    try:
        run = current_run(project, verdict)
        reports = project / 'reports'
        ppa_bytes = (reports / 'ppa.json').read_bytes()
        ppa = json.loads(ppa_bytes)
        receipt = json.loads((reports / 'timing_check.json').read_bytes())
        provenance = receipt['provenance']
        if (run is None or verdict.get('technical_signoff')
                or any(tag != run.name for tag in (
                    ppa['run_tag'], receipt['run_tag'], provenance['run_tag'],
                    vector['layout']['run_tag']))
                or ppa['run_dir'] != str(run) or provenance['run_dir'] != str(run)
                or provenance['source'] != 'ppa_run_dir'
                or provenance['ppa_sha256'] != sha256(ppa_bytes).hexdigest()
                or receipt['wns_ns'] != ppa['summary']['timing']['setup_wns']):
            return vector
        signals = vector['signals']
        return {**vector, 'signals': {**signals, 'timing': {**signals['timing'], 'fresh': True}}}
    except (OSError, ValueError, TypeError, KeyError):
        return vector


def measured_state(project, vector, verdict):
    if (verdict.get('envelope') or {}).get('status') != 'PASS':
        return None
    bound = bind_timing(project, vector, verdict)
    if bound is vector:
        return None
    state=P.measured_state(project,bound,verdict)
    if state and state['checks'].get('A2_drc_full_deck')=='fail':
        from bound_signoff import read_transition
        obs,_=read_transition(project,verdict)
        if not obs.get('drc_counts'):
            return None
        state['drc_counts']=obs['drc_counts']
    if state and (project/'reports/ppa.json').is_file():
        state['setup_count']=json.loads((project/'reports/ppa.json').read_bytes())['summary']['timing'].get('setup_violation_count')
    return state


def decide(before, after, *, rc, comparison, progress, verdict):
    """Keep only checked progress against the active setup and DRC residuals."""
    def refused(reason):
        return {'policy': VERSION, 'retained': False, 'reason': reason}

    if (verdict.get('envelope') or {}).get('area',{}).get('violations'):
        return refused('area_limit_exceeded')
    if (rc != 0 or verdict.get('technical_signoff') or comparison['regressions']
            or comparison['unknowns'] or (verdict.get('envelope') or {}).get('status') != 'PASS'):
        return refused('hard_guard')
    if not before or not after or before['run_tag'] == after['run_tag']:
        return refused('unbound_or_unmeasured_state')
    prior = {key for key, status in before['checks'].items() if status == 'fail'}
    remaining = {key for key, status in after['checks'].items() if status == 'fail'}
    if not remaining or remaining - prior or (remaining | prior) & PROTECTED_CHECKS:
        return refused('new_or_unverified_failure')
    timing_decline = (verdict.get('signoff_rc') == verdict.get('verification_stop') == 1
                      and after['timing_only_caveat'] and remaining <= P.RESIDUAL_CHECKS)
    drc='A2_drc_full_deck'
    mixed=drc in prior
    drc_advanced=False
    if mixed:
        if (prior - {drc,'A6_setup'} or not before.get('drc_counts')
                or (drc in remaining and not after.get('drc_counts'))):
            return refused('unverified_drc')
        counts=after.get('drc_counts',{})
        if any(n>before['drc_counts'].get(k,0) for k,n in counts.items()):
            return refused('drc_class_worsened')
        if any(type(x.get('setup_count'))!=int or x['setup_count']<0 for x in (before,after)):
            return refused('setup_count_unknown')
        if after['setup_count']>before['setup_count']:
            return refused('setup_count_worsened')
        drc_advanced=sum(counts.values())<sum(before['drc_counts'].values())
    measured_drc=(mixed and drc in remaining and
                  verdict.get('signoff_rc')==verdict.get('verification_stop')==1)
    if verdict.get('signoff_rc') != 0 and not (timing_decline or measured_drc):
        return refused('signoff_not_verified')
    delta = {key: after['timing'][key] - before['timing'][key] for key in before['timing']}
    # Hold is a constraint, not a second optimization target when it is
    # already closed. Do not spend a failed, missing or unmeasured margin.
    hold_ok = all(s['checks'].get('A7_hold') == 'pass'
                  and s['timing'].get('hold_tns') == 0
                  and s['timing'].get('hold_wns', -1) >= 0 for s in (before, after))
    deteriorated = sorted(key for key, change in delta.items()
                          if (key in P.TIMING_METRICS and change < -1e-9
                              and not (key == 'hold_wns' and hold_ok))
                          or (key in P.DRV_METRICS and change > 0))
    margin = {}
    if hold_ok and delta['hold_wns'] < -1e-9:
        margin['hold_margin_ns'] = [s['timing']['hold_wns'] for s in (before, after)]
    improved = ('A6_setup' in prior and ('A6_setup' not in remaining
                or delta['setup_wns'] > 1e-9 or delta['setup_tns'] > 1e-9))
    setup_advanced=improved
    improved=improved or drc_advanced
    return {'policy': VERSION, 'retained': improved and not deteriorated,
            'setup_advanced':setup_advanced,'drc_advanced':drc_advanced,
            'reason': ('timing_or_drv_deteriorated' if deteriorated else
                       'verified_partial_progress' if improved else 'setup_not_improved'),
            'pre_run': before['run_tag'], 'post_run': after['run_tag'],
            'cleared_checks': sorted(prior - remaining), 'remaining_checks': sorted(remaining),
            'timing_and_drv_delta': delta, 'deteriorated_metrics': deteriorated, **margin}
