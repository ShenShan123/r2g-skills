"""Opt-in three-way consumption of independently verified procedural evidence.

This grants a checked *trial*, never causal/production authority or a prediction
of success. Direction-only matches remain advice. No design, action name or
repair parameter is prescribed here. Existing frozen policies are unchanged.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from experiment_paths import relocated

from t2_tehm_effective_state import load_registry as precondition_registry, resolve as resolve_preconditions

VERSION = 'tehm-three-way-evidence-gated-v1'
MIN_SOURCE_GROUPS = 2  # conservative versioned policy, not a measured optimum
OBSERVED_TRIAL_SOURCE = 'tehm_observed_trial'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def value(v):
    if isinstance(v, bool): return ('literal', str(v))
    try:
        n = float(v)
        if math.isfinite(n): return ('number', n)
    except (TypeError, ValueError):
        pass
    return ('literal', str(v))


def edits(raw):
    delta = raw.get('config_delta') or {}
    if isinstance(delta, str): delta = json.loads(delta)
    return {k: v.get('after') if isinstance(v, dict) else v for k, v in delta.items()}


def same_edits(a, b):
    return bool(a) and {k: value(v) for k, v in a.items()} == {k: value(v) for k, v in b.items()}


def trial_situation_fields(situation):
    fields = ['platform', 'check', 'die_mode', 'util_band', 'timeout']
    if situation.get('check') in ('drc', 'orfs_stage'):
        fields.append('violation_class')
    if situation.get('check') == 'orfs_stage':
        fields.append('error_code')
    return fields


def whole_task_config_witness(unit):
    """Read the verified label and raw action together before counting support."""
    lab, raw = unit.get('shared_label') or {}, unit.get('raw_row') or {}
    bound = lab.get('binding') or {}
    verdict = raw.get('acceptance_result') or {}
    acceptance = verdict.get('acceptance') or {}
    return bool(unit.get('source_eligible') is True and lab.get('admitted') is True
                and lab.get('outcome_class') == 'admitted_positive'
                and bound.get('pre') == bound.get('post') == 'KNOWN'
                and all(isinstance(raw.get(field),str) and raw[field].strip()
                        for field in ('pre_run_tag','post_run_tag'))
                and raw['pre_run_tag'] != raw['post_run_tag']
                and verdict.get('judged_run') == raw['post_run_tag']
                and verdict.get('final_layout') is True and not verdict.get('technical_signoff')
                and not verdict.get('verification_stop') and not verdict.get('continuation_only')
                and unit.get('episode_status') == 'ACCEPTED'
                and lab.get('rolled_back') == {'status': 'KNOWN', 'value': False}
                and raw.get('rolled_back') is False
                and not any(raw.get(k) for k in ('sdc_edits', 'sdc_delta', 'env_edits', 'env_flags'))
                and isinstance(lab.get('edits'), dict) and same_edits(edits(raw), lab['edits'])
                and verdict.get('accepted') is True and acceptance.get('accepted') is True
                and acceptance.get('failed') == [] and acceptance.get('unknown') == []
                and (verdict.get('envelope') or {}).get('status') == 'PASS')


def load_evidence(root, env):
    """Reuse the independent ann-v2 import authority, not a success-like counter.

    Every input and label is hash-bound. Missing/mutated proof is a technical
    error, not a reason to silently run without memory.
    """
    from tehm.shared_import import verified_label
    from t2_shared_history import tehm_view
    root = relocated(root)
    manifest = json.loads((root / 'shared/manifest.json').read_text())
    source = root / 'shared/shared_units.jsonl'
    if sha(source) != manifest['units_sha256']:
        raise ValueError('Three-way shared history hash changed')
    shared = [json.loads(s) for s in source.read_text().splitlines() if s.strip()]
    exclusion = json.loads((root / 'exclusions.json').read_text())
    ids = [u['unit_id'] for u in shared]
    if len(set(ids)) != len(ids) or set(ids) != set(exclusion['kept_unit_ids']):
        raise ValueError('Three-way exclusion/unit identity mismatch')
    if any(u.get('source_handoff_id') in exclusion['excluded_origins'] for u in shared):
        raise ValueError('Excluded source in three-way history')
    exported = [json.loads(s) for s in (root / 'tehm-import/source_export.jsonl').read_text().splitlines() if s.strip()]
    projected = {u['unit_id']: u for u in tehm_view(shared)}
    if (len(exported) != len(shared) or {u['unit_id'] for u in exported} != set(projected)):
        raise ValueError('Incomplete three-way import proof')
    for unit in exported:
        if {k: v for k, v in unit.items() if k != 'shared_evidence_proof'} != projected.get(unit['unit_id']):
            raise ValueError('Three-way import differs from shared history')
        verified_label(unit, resolve_input=relocated)
    policy_path = relocated(env['R2G_TEHM_V2_POLICY'])
    policy_bytes = policy_path.read_bytes()
    policy = json.loads(policy_bytes)
    index_bytes = relocated(policy['index']).read_bytes()
    index_sha = hashlib.sha256(index_bytes).hexdigest()
    if index_sha != policy['index_sha256']:
        raise ValueError('Three-way evidence index changed')
    index = json.loads(index_bytes)
    refs = {'shared_units_sha256': sha(source), 'index_sha256': index_sha,
            'policy_sha256': hashlib.sha256(policy_bytes).hexdigest(), 'exclusions_sha256': sha(root / 'exclusions.json'),
            'import_sha256': sha(root / 'tehm-import/source_export.jsonl')}
    return shared, index, {policy['task_ip_family']} if policy.get('task_ip_family') else set(), refs


def choose(*, plan, situation, cfg, units, index, exclude_families, used, effective_execution=None):
    """Only the producer's head can qualify; do not bypass its vetoes/ranking.

    Advice/abstention never removes an ordinary Agent tool or starts a flow.
    Local execution needs replicated full-task successes for the complete,
    exact action and edited-knob pre-state, not independent knob directions.
    Any matching adverse/uncertain outcome leaves the choice to the Agent.
    """
    candidates = plan.get('strategies') or []
    result = {'policy': VERSION, 'choice': 'experience_assisted_online' if candidates else 'no_experience_online',
              'reason': 'no_reliable_local_procedure', 'candidate': None, 'witness_ids': [],
              'causal_authority_granted': False, 'write_back': False,
              'minimum_source_groups': MIN_SOURCE_GROUPS}
    def abstain(reason):
        return {**result, 'reason': reason}
    if not candidates: return abstain('no_candidate')
    candidate = candidates[0]
    state = (plan.get('tehm_v2') or {}).get('state') or {}
    signature = state.get('signature')
    if not signature or state.get('timing_unconstrained') or state.get('failures') != [signature]:
        return abstain('unknown_unconstrained_or_multiple_failures')
    decision = next((d for d in (plan.get('tehm_v2') or {}).get('decisions', [])
                     if d.get('id') == candidate.get('id')), {})
    if decision.get('decision') != 'kept' or decision.get('deferred'):
        return abstain('native_policy_not_kept_or_deferred')
    if candidate.get('id') in used: return abstain('already_tried')
    action = candidate.get('config_edits') or {}
    if (not candidate.get('auto_apply') or not action or candidate.get('sdc_edits') or candidate.get('env_edits')
            or candidate.get('rerun_from') not in ('synth', 'floorplan', 'place', 'cts', 'route')):
        return abstain('not_a_bound_config_only_action')
    if candidate.get('recheck') != ('route' if situation.get('check') == 'orfs_stage' else situation.get('check')):
        return abstain('recheck_mismatch')
    fields = trial_situation_fields(situation)
    if any(situation.get(k) is None for k in fields): return abstain('unknown_applicability')
    registry = precondition_registry()
    preconditions = resolve_preconditions(cfg, action, registry, execution=effective_execution)
    result['preconditions'] = preconditions
    if any(v['status'] != 'KNOWN' for v in preconditions.values()):
        return abstain('unknown_action_precondition')
    before = {k: v['value'] for k, v in preconditions.items()}
    if all(value(before[k]) == value(v) for k, v in action.items()): return abstain('no_effect')
    # A direction-only negative may warn against exact replay. It never bans
    # the Agent from adapting that direction or choosing the public tool.
    from tehm_v2.policy import evidence_summary, moves
    profile = evidence_summary({**candidate, '_moves': moves(action, {**cfg, **before})},
                               index, signature, exclude_families)
    result['direction_evidence'] = profile
    if any(profile[k] for k in ('harm', 'ineffective', 'unconfirmed', 'partial')):
        return abstain('conflicting_or_incomplete_historical_evidence')
    groups, families, witnesses = set(), set(), []
    by_unit = {}
    for entry in index.get('entries', []):
        by_unit.setdefault(entry.get('unit_id'), []).append(entry)
    for unit in units:
        lab, raw = unit.get('shared_label') or {}, unit.get('raw_row') or {}
        if lab.get('signature') != signature: continue
        sit = raw.get('situation') or {}
        if any(sit.get(k) != situation[k] for k in fields): continue
        if raw.get('from_stage') != candidate['rerun_from'] or not same_edits(edits(raw), action): continue
        historical = resolve_preconditions(raw.get('config_before', {}), action, registry,
                                           historical_unit=unit)
        if any(historical[k]['status'] != 'KNOWN' or
               value(historical[k]['value']) != value(v) for k, v in before.items()): continue
        matching = by_unit.get(unit['unit_id'], [])
        if not matching or any(e.get('ip_family') in exclude_families for e in matching):
            continue
        identities = {(e.get('source_group'), e.get('ip_family')) for e in matching}
        if len(identities) != 1: continue
        group, family = next(iter(identities))
        if not group or not family or not unit.get('source_eligible'): continue
        if not whole_task_config_witness(unit):
            return {**abstain('matching_trial_not_verified_whole_task_success'),
                    'conflicting_exact_unit_id': unit['unit_id']}
        if (len(matching)!=len(action) or {e.get('knob') for e in matching}!=set(action)
                or any(e.get('signature')!=signature or e.get('outcome')!='admitted_positive'
                       or 'after' not in e or value(e['after'])!=value(action[e['knob']])
                       or (e['knob'] in (raw.get('config_before') or {})
                           and ('before' not in e or value(e['before'])!=value(raw['config_before'][e['knob']])))
                       for e in matching)):
            return {**abstain('conflicting_exact_action_index'), 'conflicting_exact_unit_id':unit['unit_id']}
        groups.add(group); families.add(family); witnesses.append(unit['unit_id'])
    if min(len(groups),len(families)) < MIN_SOURCE_GROUPS:
        return {**abstain('insufficient_independent_exact_action_support'),
                'witness_ids': sorted(set(witnesses)), 'source_groups': sorted(groups)}
    return {**result, 'choice': 'local_experience', 'reason': 'replicated_verified_procedure_trial',
            'candidate': candidate, 'witness_ids': sorted(set(witnesses)), 'source_groups': sorted(groups),
            'authority': 'verified procedural trial; NOT validated causal mechanism',
            'fresh_full_acceptance_required': True}
