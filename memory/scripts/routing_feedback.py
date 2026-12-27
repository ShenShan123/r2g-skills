"""Compare failed routing probes within one restored episode. Advice only."""
import hashlib
import json
import math
from pathlib import Path

from engineer_executor import VERSION, asap7_contract
from engineer_orfs.prepare_overlay import STOCK_CAPACITY_BY_PLATFORM
from t2_attempt_feedback import _native_attempt_summary, read_bound_failure
from t2a_envelope import effective_config


KNOB = 'ROUTING_LAYER_ADJUSTMENT'
PASSES = {'GRT-0116': 'global', 'GRT-0232': 'incremental'}


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _fraction(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1


def _point(row, sequence, manifest, live):
    x = row['execution']
    summary = _native_attempt_summary(x)
    if (not summary or summary.get('error') not in PASSES or not summary.get('total_overflow')
            or summary.get('routing_pass') != PASSES[summary['error']]
            or row['status'] != 'FAILED_NATIVE' or type(row['sequence']) is not int or row['sequence'] != sequence
            or x['sequence'] != sequence or x['rerun_from'] != 'floorplan'):
        return
    obs, evidence, verdict = x['attempt_observation'], x['attempt_evidence'], x['verdict']
    proof = evidence['proof']
    run = Path(proof['run_dir'])
    flow = verdict['native_failure_receipt']['flow_outcome']
    if (not run.name.startswith('RUN_') or run.parent != Path(live['run_dir']).parent
            or run.name != verdict['judged_run'] or run.parent.name != 'backend'
            or x['journal_ref']['action_id'] != f'agent:{run.parent.parent.name}#{sequence}'
            or flow['timeout'] is not False or flow['budget_stop'] is not False
            or verdict['accepted'] is not False or verdict['final_layout'] is not False
            or proof['manifest_sha256'] != live['manifest_sha256'] or proof['sdc_sha256'] != live['sdc_sha256']
            or evidence['effective_config_sha256'] != proof['effective_config_sha256']
            or _sha(verdict['final_config']) != proof['config_sha256']):
        return
    cfg = effective_config(verdict['final_config'])
    delta = x['effective_delta']
    # Only compare the same floorplan probe with an optional capacity edit.
    if (not delta.keys() <= {'CORE_UTILIZATION', KNOB} or not 0 < float(cfg['CORE_UTILIZATION']) <= 100
            or cfg != {**manifest['initial_config'], **delta}
            or cfg['CORE_UTILIZATION'] != obs['utilization_pct'] or obs.get('fixed_floorplan')):
        return
    reserve = obs['routing_capacity_reduction']
    capacity = obs['routing_congestion']['capacity']
    expected = cfg.get(KNOB, STOCK_CAPACITY_BY_PLATFORM[manifest['platform']])
    hook = 'r2g_fastroute.tcl' if KNOB in cfg else 'fastroute.tcl'
    if (obs.get('routing_hook_sourced') != hook or not _fraction(reserve) or float(expected) != reserve
            or type(capacity) is not int or capacity <= 0):
        return
    return dict(sequence=sequence, run=run.name, action_id=x['journal_ref']['action_id'],
                config_sha256=proof['config_sha256'], flow_log_sha256=proof['flow_log_sha256'],
                effective_config_sha256=proof['effective_config_sha256'],
                utilization_pct=obs['utilization_pct'], density_adjustment=obs.get('last_density_adjustment'),
                place_density=obs.get('place_density'), routability_driven=obs.get('routability_driven'),
                reduction=reserve, capacity=capacity, **summary)


def route_guidance(records, observation, manifest):
    """Match a full prefix of rolled-back trials to the verified initial inputs.

    The caller supplies the independently rebound live proof in _routing_proof.
    This private field and the returned ledger never belong in the prompt.
    """
    try:
        if len(records) < 2 or manifest['routing_policy'] != 'explicit-hook-v1':
            return
        if not ((manifest['platform'] == 'sky130hd' and manifest['engineer_executor'] == VERSION)
                or asap7_contract(manifest)):
            return
        limits = manifest['allowlist'][KNOB]
        low, high = limits['min'], limits['max']
        if (KNOB in manifest['immutable']['knobs'] or limits['type'] != 'number'
                or not (_fraction(low) and _fraction(high) and low < high)):
            return
        live = observation['_routing_proof']
        current = observation['current_physical_failure']
        transition = observation['last_execution_transition']
        if (transition.get('native_trial_verified') is not True or transition.get('rolled_back') is not True
                or transition['current_state_after_recovery'] != current
                or transition['attempt_result_before_rollback'] != records[-1]['execution']['attempt_observation']
                or current['status'] != 'MEASURED_NATIVE_FAILURE' or current['run'] != Path(live['run_dir']).name
                or current['error'] != live['error_code'] or current['stage'] != live['failed_stage']
                or live['status'] != 'KNOWN_INCOMPLETE' or live['full_clean'] is not True
                or live['config_sha256'] != manifest['initial_config_sha256']
                or live['manifest_sha256'] != _sha(json.dumps(manifest, sort_keys=True, indent=2)+'\n')
                or 'sha256:'+live['sdc_sha256'] != manifest['immutable']['files']['constraints/constraint.sdc']):
            return
        points = [_point(row, i, manifest, live) for i, row in enumerate(records, 1)]
        if (not all(points) or len({(p['error'], p['utilization_pct']) for p in points}) != 1
                or any(p[k] != points[0][k] for p in points for k in
                       ('density_adjustment','place_density','routability_driven'))
                or len({p['run'] for p in points} | {current['run']}) != len(points)+1
                or len({p['action_id'] for p in points}) != len(points)
                or not all(low <= p['reduction'] <= high for p in points)):
            return
        trial_util = points[0]['utilization_pct']
        if trial_util != manifest['initial_config'].get('CORE_UTILIZATION'):
            util = manifest['allowlist']['CORE_UTILIZATION']
            if (current.get('fixed_floorplan') or 'CORE_UTILIZATION' in manifest['immutable']['knobs']
                    or util['type'] != 'number' or not util['min'] <= float(trial_util) <= util['max']):
                return
        # Never extrapolate through a tie, a reversal, or conflicting capacity evidence.
        ordered = sorted(points, key=lambda p: p['reduction'])
        best = ordered[0]['reduction']
        helped = all(a['reduction'] < b['reduction'] and a['capacity'] > b['capacity']
                     and a['total_overflow'] < b['total_overflow'] for a,b in zip(ordered, ordered[1:]))
        if helped and best > low:
            advice = (f'Consider {trial_util}% utilization with reserve below {best:g} '
                      f'(minimum {low:g}) from floorplan. More capacity can increase DRC risk. '
                      'Recheck CTS, both routing passes and DRC.')
        elif helped:
            advice = 'Minimum reserve already failed. Reassess placement or stop if no other lever is viable.'
        else:
            advice = 'No consistent evidence for less reserve. Reassess congestion before another capacity-only edit.'
        guidance = dict(routing_pass=points[0]['routing_pass'], utilization_pct=points[0]['utilization_pct'],
                        observed_reduction_overflow=[[p['reduction'], p['total_overflow']] for p in points],
                        trend='lower_reduction_helped' if helped else 'UNKNOWN', advice=advice)
        ledger = dict(current_run=current['run'], restored_config_sha256=live['config_sha256'],
                      manifest_sha256=live['manifest_sha256'], points=points, trend=guidance['trend'],
                      automatic_execution=False, write_back=False)
        return dict(guidance=guidance, ledger=ledger)
    except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
        return None


def _reproduces(row):
    """A summary in the transcript cannot take the place of the source run."""
    try:
        trial = row['execution']
        evidence = trial['attempt_evidence']
        proof = evidence['proof']
        run = Path(proof['run_dir'])
        actual, binding = read_bound_failure(run.parent.parent, proof)
        path = run/'r2g_action.json'
        owner = path.read_bytes()
        tag = json.loads(owner)
        return (path.resolve()==path and hashlib.sha256(owner).hexdigest()==evidence['action_owner_sha256']
                and tag['action_id']==trial['journal_ref']['action_id'] and tag['run_tag']==run.name
                and actual==trial['attempt_observation']
                and binding['effective_config_sha256']==evidence['effective_config_sha256'])
    except (KeyError, TypeError, OSError, ValueError, AttributeError, RuntimeError):
        return False


def update_reference(note, records, observation, manifest, proof, emit):
    """Replace generic direction text in the one optional card. Never edit the tool menu."""
    if not note or not records or not proof:
        return note
    trend = route_guidance(records, dict(observation, _routing_proof=proof), manifest)
    if not trend:
        return note
    if not all(_reproduces(row) for row in records):
        emit('engineering_route_evidence_unavailable',
             dict(reason='trial_failed_revalidation', automatic_execution=False, write_back=False))
        return note
    guidance = trend['guidance']
    samples = guidance['observed_reduction_overflow']
    minimum = manifest['allowlist'][KNOB]['min']
    pursue = (guidance['trend']=='lower_reduction_helped' and min(r for r,_ in samples)>minimum)
    # An ambiguous trend or exhausted interval withdraws the reference, never a legal action.
    if pursue and not any(o['key']==KNOB and o['direction']=='decrease' for o in note['options']):
        return note
    options = [o for o in note['options'] if pursue or o['key']!=KNOB]
    current = observation['current_physical_failure']
    history = ', '.join(f"{p['reduction']:g}/{p['capacity']}/{p['total_overflow']}"
                        for p in trend['ledger']['points'])
    text = (f"Active {current['error']}. Trials rolled back. At {guidance['utilization_pct']}% utilization, "
            f"{guidance['routing_pass']} reserve fraction/capacity/overflow = {history}. "
            'Higher reserve removes capacity. ' + guidance['advice'])
    if current.get('last_density_adjustment'):
        text += ' Density below the live floor is clamped.'
    emit('engineering_route_evidence',dict(**trend['ledger'],pursue_lower_reserve=pursue,
                                            reference=note['id']))
    return dict(note, guidance=text, options=options)
