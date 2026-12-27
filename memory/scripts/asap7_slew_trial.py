"""ASAP7 DEV only. A state-dependent engineering trial, never a signoff verdict.

A verified slow-corner diagnosis is necessary but not sufficient. Reproduce the
failure at the editable checkpoint, then use the *same* analysis view for the
repair. The implementation corner, SDC and design manifest remain immutable.
The caller owns file verification, scratch execution and the cost ledger.
"""
import math
import re

from engineer_executor import period

KNOB = 'R2G_ROUTE_SLEW_MARGIN'
REFERENCE = 'https://openroad.readthedocs.io/en/latest/main/openroad/rsz/README.html#repair-design'


def _decision(next_step, reason, **data):
    return dict(next_step=next_step, reason=reason, source=REFERENCE,
                automatic_execution=False, formal_launch_allowed=False,
                write_back=False, paper_data=False, **data)


def _safe(row, *, extracted=False):
    keys = ('cap', 'setup_count', 'hold_count') if extracted else ('cap', 'setup', 'hold')
    return (isinstance(row, dict) and type(row.get('slew')) is int and row['slew'] >= 0
            and all(type(row.get(k)) is int and row[k] == 0 for k in keys)
            and all(type(row.get(k)) in (int, float) and math.isfinite(row[k])
                    and 0 <= row[k] < 1e9 for k in ('setup_ps', 'hold_ps'))
            and (not extracted or (row.get('coverage_warnings') == []
                 and type(row.get('partial')) is int and row['partial'] == 0)))


def propose(manifest, probe, checkpoint, *, scratch, live_corner, binding, attempted=()):
    """Requires an independently checked pin probe and a same-input global route measurement."""
    if scratch is not True or live_corner != 'SS':
        return _decision('hold', 'diagnosis_and_edit_view_must_match')
    try:
        input_digest = binding['input_sha256']
        if (manifest['platform'] != 'asap7' or manifest['paper_data'] is not False
                or manifest['write_back'] is not False or probe['status'] != 'MEASURED'
                or probe['design'] != manifest['task'] or probe['rc'] != 0
                or probe['evidence']['run_tag'] != binding['run_tag']
                or probe['evidence']['hashes']['constraint.sdc'] != binding['sdc_sha256']
                or probe['evidence']['plan_sha256'] != binding['plan_sha256']
                or probe['evidence']['case'] != 'orfs20'
                or probe['evidence']['corner'] != live_corner
                or probe['evidence']['period_ps'] != int(period(manifest))
                or not re.fullmatch('RUN_[A-Za-z0-9_-]+', binding['run_tag'])
                or not all(re.fullmatch('[0-9a-f]{64}', binding[k])
                           for k in ('input_sha256', 'sdc_sha256', 'plan_sha256'))):
            return _decision('hold', 'unbound_diagnosis')
        evidence = probe['counts']
        drivers = evidence.get('inspect_driver_and_load', 0)
        if type(drivers) is not int or drivers <= 0 or evidence.get('UNKNOWN', 0):
            return _decision('diagnose_route', 'inspect_sinks_before_driver_action')
        if not _safe(checkpoint) or checkpoint['slew'] == 0:
            return _decision('diagnose', 'isolated_slew_not_reproduced')
        rule = manifest['allowlist'][KNOB]
        if (KNOB in manifest['immutable']['knobs'] or rule['type'] != 'enum'
                or not isinstance(rule['values'], list)
                or not all(re.fullmatch('[1-9][0-9]?', s) for s in rule['values'])):
            return _decision('hold', 'no_bound_margin')
        # Start at the stock action. An existing override needs an actual
        # execution receipt and a separately evaluated continuation.
        if KNOB in manifest['initial_config']:
            return _decision('diagnose', 'check_existing_override')
        margin = min(map(int, rule['values']))
        trial_id = f'{input_digest}/{live_corner}/{KNOB}/{margin}'
        if trial_id in attempted:
            return _decision('review', 'already_tried_on_this_state')
        return _decision('scratch_trial', 'reproduced_slew_and_driver_load_evidence',
                         trial_id=trial_id, corner=live_corner, margin=margin,
                         slew=checkpoint['slew'], drivers=drivers)
    except (KeyError, ValueError, TypeError, AttributeError):
        return _decision('hold', 'invalid_trial_evidence')


def follow_up(before, after, *, placement_and_incremental_route, area_in_scope):
    """Never request a detailed route to discover a regression already visible at GRT."""
    if (placement_and_incremental_route is not True or area_in_scope is not True
            or not _safe(before) or not _safe(after)):
        return _decision('restore_and_review', 'missing_check_or_side_effect')
    if after['slew'] >= before['slew']:
        return _decision('restore_and_review', 'no_progress_switch_direction')
    if after['slew']:
        return _decision('diagnose_remaining_nets', 'partial_gain_rebind_before_continuing')
    return _decision('verify_route_rcx_both_views', 'estimated_slew_cleared')


def assess(reference, trial, *, controls_matched):
    """GRT and SPEF counts have different denominators. Compare like with like."""
    if controls_matched is not True:
        return _decision('hold', 'unmatched_control')
    for bundle in (reference, trial):
        if (not isinstance(bundle, dict) or type(bundle.get('router_errors')) is not int
                or bundle['router_errors'] != 0
                or not all(_safe(bundle.get(k), extracted=True) for k in ('SS', 'FF'))):
            return _decision('review', 'incomplete_or_other_violation')
    if trial['FF']['slew'] or reference['FF']['slew']:
        return _decision('review', 'multiple_views_require_review')
    original, remaining = reference['SS']['slew'], trial['SS']['slew']
    if not original or remaining >= original:
        return _decision('review', 'benefit_did_not_survive_routing')
    return _decision('diagnose_remaining_nets' if remaining else 'stop_slew_trials',
                     'extracted_partial' if remaining else 'extracted_clear',
                     residual=remaining/original, area_and_signoff_review_required=True)
