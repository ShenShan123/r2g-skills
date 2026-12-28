"""Versioned, candidate-independent reference selection.

Historical values are observations, never an inferred parameter formula. The
Agent can adapt a complete action using the current reports and common tools.
Direct local trials retain the separately verified procedural execution gate.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json

from t2_tehm_execution_policy import OBSERVED_TRIAL_SOURCE, choose as exact_choose, edits, same_edits, value
from tehm_v2.policy import moves

VERSION = 'tehm-flexible-reference-v2'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def family_id(signature, stage, action, before):
    """A task-local withdrawal key, independent of design names and numeric targets."""
    return digest([signature, stage, sorted((k, v[2]) for k, v in moves(action, before).items())])


def choose(*, plan, situation, cfg, units, index, exclude_families, used, blocked, effective_execution=None):
    """Look through retained memory candidates in native order; never auto-run catalogue.

    An executable candidate still needs the existing exact complete-action
    evidence. Lack of that authority does not block reference retrieval.
    """
    attempts = []
    signature = (plan.get('tehm_v2') or {}).get('state', {}).get('signature')
    for candidate in plan.get('strategies') or []:
        if candidate.get('source') not in ('tehm_rule', 'tehm_compose', OBSERVED_TRIAL_SOURCE):
            continue
        fid = family_id(signature, candidate.get('rerun_from'), candidate.get('config_edits'), cfg)
        if fid in blocked:
            attempts.append({'id': candidate['id'], 'reason': 'withdrawn_after_task_feedback'})
            continue
        decision = exact_choose(plan={**plan, 'strategies': [candidate]}, situation=situation,
            cfg=cfg, units=units, index=index, exclude_families=exclude_families, used=used,
            **({'effective_execution': effective_execution} if effective_execution is not None else {}))
        attempts.append({'id': candidate['id'], 'reason': decision['reason'],
                         **{key: decision[key] for key in ('witness_ids', 'source_groups',
                            'direction_evidence', 'conflicting_exact_unit_id') if key in decision}})
        if decision.get('candidate') is not None:
            return {**decision, 'policy': VERSION, 'family_id': fid, 'examined': attempts}
    return {'policy': VERSION, 'choice': 'reference_check_required', 'candidate': None,
            'reason': 'no_verified_local_binding', 'examined': attempts,
            'causal_authority_granted': False, 'write_back': False}


def references(*, plan, situation, cfg, units, index, exclude_families, manifest, blocked):
    """One bounded card from independently bound, source-isolated history.

    The signature and tool environment must match. Numeric initial values and
    utilization bands are displayed as differences, not assumed invariants.
    No interpolation, new action, binding formula, or causal claim is generated.
    """
    state = (plan.get('tehm_v2') or {}).get('state') or {}
    signature = state.get('signature')
    if not signature or signature not in (state.get('failures') or []):
        return []
    fields = ['platform', 'check', 'die_mode', 'timeout']
    if situation.get('check') in ('orfs_stage', 'drc'):
        fields.append('violation_class')
    if situation.get('check') == 'orfs_stage':
        fields.append('error_code')
    if any(situation.get(k) is None for k in fields):
        return []
    allowed = set(manifest.get('allowlist') or {}) - set((manifest.get('immutable') or {}).get('knobs') or [])
    by_unit = {}
    for entry in index.get('entries') or []:
        # Keep all rows until the complete action has passed identity checks.
        # Filtering one knob first could conceal a contradictory or excluded row.
        by_unit.setdefault(entry.get('unit_id'), []).append(entry)
    buckets = {}; seen = set()
    outcomes = {'admitted_positive', 'harm', 'improved', 'cleared_new_failure', 'no_change',
                'cleared_unconfirmed', 'tool_no_op'}
    for unit in units:
        uid = unit['unit_id']
        if uid in seen:
            continue
        seen.add(uid)
        raw, label = unit.get('raw_row') or {}, unit.get('shared_label') or {}
        binding = label.get('binding') or {}
        pre, post = raw.get('pre_run_tag'), raw.get('post_run_tag')
        if (unit.get('source_eligible') is not True or label.get('signature') != signature
                or binding.get('pre') != 'KNOWN' or binding.get('post') != 'KNOWN'
                or not all(isinstance(tag, str) and tag.strip() for tag in (pre, post))
                or pre == post):
            continue
        source_situation = raw.get('situation') or {}
        if any(source_situation.get(k) != situation[k] for k in fields):
            continue
        entries = by_unit.get(uid) or []
        if any(e.get('signature') != signature or e.get('ip_family') in exclude_families for e in entries):
            continue
        identities = {(e.get('source_group'), e.get('ip_family')) for e in entries}
        if len(identities) != 1 or not all(next(iter(identities))):
            continue
        outcome = label.get('outcome_class')
        indexed_outcome = 'no_change' if outcome == 'tool_no_op' else outcome
        if outcome not in outcomes or {e.get('outcome') for e in entries} != {indexed_outcome}:
            continue
        # No positive-like label may contradict its admission or rollback source.
        if outcome == 'admitted_positive' and not (
                label.get('admitted') is True and raw.get('rolled_back') is False
                and label.get('rolled_back') == {'status': 'KNOWN', 'value': False}):
            continue
        action = edits(raw); before = raw.get('config_before') or {}
        if (not isinstance(label.get('edits'), dict) or not same_edits(action, label['edits'])
                or not set(action) <= allowed or len(entries) != len(action)
                or {e.get('knob') for e in entries} != set(action)
                or raw.get('from_stage') not in ('synth', 'floorplan', 'place', 'cts', 'route')):
            continue
        actual_moves = moves(action, before)
        if any('before' not in e or 'after' not in e
               or e.get('direction') != actual_moves[e['knob']][2]
               or value(e.get('before')) != value(actual_moves[e['knob']][0])
               or value(e.get('after')) != value(actual_moves[e['knob']][1])
               for e in entries):
            continue
        fid = family_id(signature, raw['from_stage'], action, before)
        if fid in blocked:
            continue
        group, family = next(iter(identities))
        buckets.setdefault(fid, []).append({'unit_id': uid, 'source_group': group,
            'ip_family': family, 'outcome': outcome, 'before': {k: before.get(k) for k in action},
            'after': action, 'rerun_from': raw['from_stage'],
            'rolled_back': label.get('rolled_back') or {'status': 'UNKNOWN'},
            'context_differences': {k: {'historical': source_situation.get(k), 'current': situation.get(k)}
                for k in ['util_band'] if source_situation.get(k) != situation.get(k)}})
    cards = []
    for fid, examples in buckets.items():
        counts = dict(Counter(e['outcome'] for e in examples))
        # Pure unconfirmed/no-effect history supplies no repair recommendation.
        useful = sum(counts.get(k, 0) for k in ('admitted_positive', 'improved', 'harm', 'cleared_new_failure'))
        if not useful:
            continue
        positive_groups = sorted({e['source_group'] for e in examples if e['outcome'] == 'admitted_positive'})
        ids = sorted(e['unit_id'] for e in examples)
        first = examples[0]; keys = sorted(first['after'])
        # Prefer one positive and one adverse example, otherwise different sources.
        ordered = sorted(examples, key=lambda e: (e['outcome'] != 'admitted_positive', e['source_group'], e['unit_id']))
        shown = [ordered[0]]
        rest = sorted(ordered[1:], key=lambda e: (e['outcome'] == shown[0]['outcome'],
                      e['source_group'] == shown[0]['source_group'], e['unit_id']))
        if rest:
            shown.append(rest[0])
        cards.append({'kind': 'bound_historical_reference', 'family_id': fid, 'signature': signature,
            'rerun_from': first['rerun_from'], 'knobs': keys,
            'directions': {k: v[2] for k, v in moves(first['after'], first['before']).items()},
            'current_values': {k: cfg.get(k) for k in keys}, 'outcomes': counts,
            'positive_source_groups': positive_groups, 'examples': shown,
            'source_units_count': len(ids), 'source_unit_ids': ids[:8], 'source_unit_ids_sha256': digest(ids),
            'parameter_guidance': 'Historical whole-action examples are observations, not a parameter formula. '
                'Use current reports and constraints to adapt parameters or choose another action. '
                'Do not combine independent examples as if the combination was verified.',
            'execution_authority': False, 'causal_authority_granted': False, 'current_task_success': 'UNKNOWN'})
    cards.sort(key=lambda c: (-len(c['positive_source_groups']),
        c['outcomes'].get('harm', 0), -c['outcomes'].get('improved', 0), c['family_id']))
    # Keep conflicting direction evidence visible without merging it into a plan.
    for card in cards:
        card['other_direction_outcomes'] = [
            {'directions': other['directions'], 'outcomes': other['outcomes'],
             'source_unit_ids_sha256': other['source_unit_ids_sha256']}
            for other in cards if other['knobs'] == card['knobs']
            and other['rerun_from'] == card['rerun_from'] and other['directions'] != card['directions']]
        if len(json.dumps(card, sort_keys=True).encode()) <= 8000:
            return [card]
    return []
