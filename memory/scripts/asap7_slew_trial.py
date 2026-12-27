"""ASAP7 DEV only. A state-dependent engineering trial, never a signoff verdict.

A verified slow-corner diagnosis is necessary but not sufficient. Reproduce the
failure at the editable checkpoint, then use the *same* analysis view for the
repair. The implementation corner, SDC and design manifest remain immutable.
The caller owns file verification, scratch execution and the cost ledger.
"""
from collections import Counter
from decimal import DecimalException
import hashlib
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
            and all(type(row.get(k)) in (int, float) and 0 <= row[k] < 1e9
                    for k in ('setup_ps', 'hold_ps'))
            and (not extracted or (row.get('coverage_warnings') == []
                 and type(row.get('partial')) is int and row['partial'] == 0)))


def allowed_margins(manifest):
    """Shared scratch action space. A legal margin alone never authorizes execution."""
    try:
        if (manifest['platform'] != 'asap7' or manifest['paper_data'] is not False
                or manifest['write_back'] is not False
                or any(manifest.get(k, False) is not False
                       for k in ('automatic_execution', 'formal_launch_allowed'))):
            raise ValueError('Expected an ASAP7 development manifest')
        period(manifest)  # validates executor version, primary VT, library model and BC
        config = manifest['initial_config']
        immutable = manifest['immutable']['knobs']
        if not isinstance(config, dict) or not isinstance(immutable, list) or KNOB in immutable or KNOB in config:
            raise ValueError('Margin immutable or already configured')
        expected = dict(PLATFORM='asap7', CORNER='BC', ASAP7_USE_VT='RVT', LIB_MODEL='NLDM')
        if any(config.get(k, v) != v for k, v in expected.items()):
            raise ValueError('Conflicting implementation settings')
        if 'schema' in manifest or 'require_execution_binding' in manifest:
            canonical = ''.join(f'export {k} = {v}\n' for k, v in sorted(config.items()))
            if (manifest['schema'] != 't2a-task-envelope-v1'
                    or manifest['require_execution_binding'] is not True
                    or manifest['routing_policy'] != 'explicit-hook-v1'
                    or not expected.keys() <= config.keys()
                    or not (expected.keys() | {'SDC_FILE', 'DESIGN_NAME'}) <= set(immutable)
                    or manifest['initial_config_sha256'] != hashlib.sha256(canonical.encode()).hexdigest()):
                raise ValueError('Inconsistent execution binding')
        rule = manifest['allowlist'][KNOB]
        values = rule['values']
        if (rule['type'] != 'enum' or not isinstance(values, list) or not values
                or not all(re.fullmatch('[1-9][0-9]?', s) for s in values)):
            raise ValueError('Invalid slew margins')
        return tuple(sorted(map(int, values)))
    except (KeyError, TypeError, AttributeError, DecimalException) as exc:
        raise ValueError('Invalid scratch manifest') from exc


def _probe_counts(probe, *, full_receipt):
    counts = probe['counts']
    if (not isinstance(counts, dict)
            or set(counts) - {'inspect_driver_and_load', 'inspect_distributed_load_and_route', 'UNKNOWN'}
            or any(type(v) is not int or v < 0 for v in counts.values())
            or counts.get('UNKNOWN', 0)):
        return 0
    if full_receipt or 'nets' in probe:
        nets = probe['nets']
        if (not isinstance(nets, list) or len({n['net'] for n in nets}) != len(nets)
                or Counter(n['priority'] for n in nets) != counts):
            return 0
    return counts.get('inspect_driver_and_load', 0)


def propose(manifest, probe, checkpoint, *, scratch, live_corner, binding, attempted=()):
    """Requires an independently checked pin probe and a same-input global route measurement."""
    if scratch is not True or live_corner != 'SS':
        return _decision('hold', 'diagnosis_and_edit_view_must_match')
    try:
        input_digest = binding['input_sha256']
        full = manifest.get('require_execution_binding') is True
        if (manifest['platform'] != 'asap7' or manifest['paper_data'] is not False
                or manifest['write_back'] is not False or probe['status'] != 'MEASURED'
                or any(probe.get(k, full) is not False for k in
                       ('formal_launch_allowed', 'write_back', 'automatic_execution', 'paper_data'))
                or probe['design'] != manifest['task'] or type(probe['rc']) is not int or probe['rc'] != 0
                or probe['evidence']['run_tag'] != binding['run_tag']
                or probe['evidence']['hashes']['constraint.sdc'] != binding['sdc_sha256']
                or probe['evidence']['plan_sha256'] != binding['plan_sha256']
                or probe['evidence']['case'] != 'orfs20'
                or probe['evidence']['corner'] != live_corner
                or type(probe['evidence']['period_ps']) is not int
                or probe['evidence']['period_ps'] != int(period(manifest))
                or not re.fullmatch('RUN_[A-Za-z0-9_-]+', binding['run_tag'])
                or not all(re.fullmatch('[0-9a-f]{64}', binding[k])
                           for k in ('input_sha256', 'sdc_sha256', 'plan_sha256'))):
            return _decision('hold', 'unbound_diagnosis')
        drivers = _probe_counts(probe, full_receipt=full)
        if not drivers:
            return _decision('diagnose_route', 'inspect_sinks_before_driver_action')
        if not _safe(checkpoint) or checkpoint['slew'] == 0:
            return _decision('diagnose', 'isolated_slew_not_reproduced')
        # Start at the stock action. An existing override needs an actual
        # execution receipt and a separately evaluated continuation.
        if KNOB in manifest['initial_config']:
            return _decision('diagnose', 'check_existing_override')
        try:
            margin = min(allowed_margins(manifest))
        except ValueError:
            return _decision('hold', 'no_bound_margin')
        trial_id = f'{input_digest}/{live_corner}/{KNOB}/{margin}'
        if trial_id in attempted:
            return _decision('review', 'already_tried_on_this_state')
        return _decision('scratch_trial', 'reproduced_slew_and_driver_load_evidence',
                         trial_id=trial_id, corner=live_corner, margin=margin,
                         slew=checkpoint['slew'], drivers=drivers)
    except (KeyError, ValueError, TypeError, AttributeError, DecimalException):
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


def _checked_bundle(coverage):
    # An unused driver need not be annotated. Its identity and connectivity
    # have to be verified separately for each physical implementation.
    total = coverage['total']
    routing = coverage['routing']
    area = routing['rounded_area_um2']
    if (type(total) is not int or total < 0
            or any(type(coverage[k]) is not int or coverage[k] != 0
                   for k in ('partial', 'other_loads', 'wire_count'))
            or type(area) not in (int, float) or not 0 < area < 1e9
            or not all(re.fullmatch('[0-9a-f]{64}', routing['sha'][filename])
                       for filename in ('routed.odb', 'routed.spef'))):
        raise ValueError('Incomplete extraction or unexplained driver')
    bundle = {'router_errors': routing['router_errors']}
    interfaces = set()
    for corner in ('SS', 'FF'):
        row = coverage['metrics'][corner]
        if (not _safe(row, extracted=True)
                or type(row['unannotated']) is not int or row['unannotated'] != total
                or any(type(row[k]) not in (int, float) or row[k] != 0
                       for k in ('setup_tns_ps', 'hold_tns_ps'))):
            raise ValueError('Inconsistent STA or annotation')
        ports = (row['inputs'], row['outputs'], row['async_pins'])
        groups = (row['rr_ps'], row['ir_ps'], row['ro_ps'], row['io_ps'])
        if (any(type(v) is not int or v < 0 for v in ports)
                or not ports[0] or not ports[1] or groups[0] is None
                or any(type(v) not in (int, float) or not 0 <= v < 1e9
                       for v in groups if v is not None)):
            raise ValueError('Incomplete interface or path groups')
        interfaces.add((ports, tuple(v is not None for v in groups)))
        bundle[corner] = row
    return bundle, interfaces


def assess_verified(reference, trial, *, controls_matched):
    """Compare two per-arm connectivity audits with their FF/SS STA results.

    The caller verifies all hashes and scripts against the files, confirms
    identical unannotated pin names across corners within each arm, and
    checks those pins against the routed ODB and SPEF before setting the flag.
    Neither arm supplies the other arm's annotation denominator.
    """
    if controls_matched is not True:
        return _decision('hold', 'unmatched_control')
    try:
        before, src = _checked_bundle(reference)
        after, dst = _checked_bundle(trial)
    except (KeyError, TypeError, ValueError):
        return _decision('review', 'incomplete_extraction_or_coverage')
    if len(src | dst) != 1:
        return _decision('review', 'interface_or_path_groups_changed')
    return assess(before, after, controls_matched=True)
