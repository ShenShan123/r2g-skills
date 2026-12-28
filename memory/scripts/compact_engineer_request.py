"""Portfolio v6 request view. Never mutate the ledger, live menu or full transcript."""
import json
import math
import re

PAIRED_PROMPT = 'compact-contract-v1'


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate keys are not unambiguous evidence')
    return fields


def _measured_native_failure(result):
    if (result.get('status') != 'FAILED_NATIVE' or result.get('rolled_back') is not True
            or (result.get('rollback') or {}).get('flow_rc') != 2):
        return False
    trial = result.get('attempt_result_before_rollback') or {}
    if trial.get('stage')=='cts' and trial.get('error')=='DPL-0036':
        return trial.get('cts_legalization') in ('after_clock_tree','after_timing_repair')
    overflow=trial.get('total_overflow')
    return (trial.get('stage')=='route' and trial.get('error') in ('GRT-0116','GRT-0232')
            and type(overflow) is int and overflow>0)


def instructions(platform):
    # The public task contract is the single source for knob names, bounds and units.
    # The caller appends the actual tool override and delegation rules only when live.
    return (
        f'Choose the next R2G/ORFS repair on {platform}. THREE total online requests including helpers. '
        'Any order, early stop allowed. Return ONE JSON object. Examples:\n'
        '{"operation":"repair","arguments":{"set":{"KNOB":"value"},"unset":[],'
        '"rerun_from":"synth|floorplan|place|cts|route","rationale":"brief"}}\n'
        '{"operation":"tool","arguments":{"tool_id":"one current available_repair_actions ID"}}\n'
        '{"operation":"catalogue","arguments":{}}\n'
        '{"operation":"stop","arguments":{"reason":"unresolved checks, why no viable change"}}\n'
        'Public and optional engineering tools use this request only. Catalogue runs deterministic R2G '
        'without cross-task memory and may cost multiple flows. Strict checks decide success. '
        'Regressions and unverified edits roll back. All attempts and recovery cost resources. '
        'Obey task_contract, edit only allowlist minus immutable_knobs. Never change RTL, SDC or clock. '
        'Check area caps independently. CORE_UTILIZATION (%) differs from PLACE_DENSITY. '
        'Use current_signoff and active config including RETAINED changes. A rolled-back attempt is inactive. '
        'Read rollback.reason separately from failed checks. Do not retry rejected edits alone. '
        'For compensation combine edits in one repair from the earliest affected stage. '
        'area_cut_pct_of_trial uses the trial area. A passing hold margin is valid. '
        'On one worst path fa_sum_ns is part of logic_ns. Pre-mapped cells may survive ABC. '
        'References and variants are optional and unverified here. Never invent outcomes.'
    )


def _duplicate_request(request, feedback):
    """A plain repair may be elided only if the measured feedback fully identifies it."""
    if request.get('role') != 'assistant' or feedback.get('role') != 'user':
        return False
    try:
        decision = json.loads(request['content'], object_pairs_hook=_unique)
        result = json.loads(feedback['content'], object_pairs_hook=_unique)['execution']
        args = decision['arguments']
        return (decision['operation'] == 'repair'
                and set(decision) == {'operation', 'arguments'}
                and set(args) <= {'set', 'unset', 'rerun_from', 'rationale'}
                and result['flow_launched'] is True and type(result['rolled_back']) is bool
                and (result['status'] in ('RETAINED', 'FAILED', 'REGRESSION')
                     or _measured_native_failure(result))
                and bool(result['step_assessment'])
                and (not result['rolled_back'] or bool(result['rollback']['reason']))
                and args['rerun_from'] == result['rerun_from']
                and args.get('set', {}) == result['edit']
                and args.get('unset', []) == result['unset'])
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _redundant_areas(observation):
    """Only omit repeated PASS details when all three areas are reconstructible."""
    try:
        feedback = observation['task_quality_feedback']
        if (feedback['status'] != 'PASS' or feedback['reason'] is not None
                or feedback['violations'] != [] or feedback['unverified_area'] != []):
            return False
        summary = observation['area_budget']
        areas = feedback['area']
        if set(areas) != {'stdcell', 'core', 'die'}:
            return False
        for name, area in areas.items():
            ref, final, cap = area['ref'], area['final'], area['cap']
            contract = observation['task_contract']['area'][name]
            if (set(area) != {'ref', 'final', 'cap', 'relative_change'}
                    or not all(type(n) in (int, float) and math.isfinite(n) for n in (ref, final, cap))
                    or min(ref, final) <= 0 or cap < 0 or final > ref*(1+cap)
                    or area['relative_change'] != final/ref-1
                    or ref != contract['ref'] or cap != contract['max_rel_increase']
                    or summary[name]['active_um2'] != final
                    or summary[name]['initial_um2'] != ref
                    or summary[name]['cap_um2'] != round(ref*(1+cap), 2)):
                return False
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def delegation_help(left):
    """v14 only. The runtime still appends offer-specific override instructions."""
    return (
        f' Optional tool/repair arguments.local_trials=N (integer 0..{left}, default 0=no grant) '
        'authorizes up to N subsequent trials even after last request. Direct engineering shares cap. '
        'EDA cost only. Verify, rollback regressions, rerank, stop if none fit. '
        'For N>0 arguments.local_goal may be area_recovery, setup_progress, drv_recovery '
        '(DRV compensation only), setup_then_area (N=2, one setup after retained progress, '
        'then compensate only timing gain rejected for cell area. Direct rejection allows compensation only), '
        'or setup_then_compensate (setup after retained progress or targeted retry of measured '
        'gain rejected for cell area/final DRV). Avoid unrelated edits. '
        'used_growth_pct spent, left_um2 remaining, donor growth vs initial floorplan.'
    )


def _wire_rule(rule):
    """Shorten known schemas only. Preserve knob names, exact values and extra constraints."""
    if isinstance(rule, dict):
        if rule.get('type') == 'enum' and set(rule) == {'type', 'values'}:
            return {'enum': rule['values']}
        if rule.get('type') == 'number' and set(rule) == {'type', 'min', 'max'}:
            return {'number_min_max': [rule['min'], rule['max']]}
    return rule


def _wire_feedback(message):
    # Only reformat host-generated feedback. Keep malformed requests and exact
    # numeric lexemes, including any future higher-precision measurements.
    if message.get('role') == 'user':
        content = message.get('content')
        try:
            row = json.loads(content, object_pairs_hook=_unique)
            if isinstance(row, dict) and 'execution' in row and json.dumps(row) == content:
                return dict(message, content=json.dumps(row, separators=(',', ':')))
        except (TypeError, ValueError, RecursionError):
            pass
    return message


_SKIPPED_LAYER = ('[WARNING DRT-0349] LEF58_ENCLOSURE with no CUTCLASS is not supported. '
                  'Skipping for layer ')


def _wire_warnings(lines):
    """Group only adjacent identical DRT warnings, retaining ordered layers and multiplicity."""
    out = []
    layers = []
    for line in lines:
        if isinstance(line, str) and line.startswith(_SKIPPED_LAYER):
            layer = line[len(_SKIPPED_LAYER):]
            if re.fullmatch('[A-Za-z0-9_]+', layer):
                layers.append(layer)
                if len(layers) == 1:
                    out.append(line)
                else:
                    out[-1] = {'warning_per_layer': _SKIPPED_LAYER, 'layers': layers}
                continue
        layers = []
        out.append(line)
    return out


def messages(platform, observation, transcript, context, *, bound_routing=False, economy=False):
    public = dict(observation)
    system = instructions(platform)
    if bound_routing:
        knobs = public.get('config_knobs')
        if isinstance(knobs,dict) and 'VERILOG_INCLUDE_DIRS' not in (public.get('task_contract') or {}).get('allowlist',{}):
            public['config_knobs'] = {k:v for k,v in knobs.items() if k!='VERILOG_INCLUDE_DIRS'}
        state = public.get('current_physical_failure')
        if state and state.get('status')=='MEASURED_NATIVE_FAILURE':
            prior = public.get('last_execution_transition') or {}
            if prior.get('rolled_back') is True and prior.get('current_state_after_recovery')==state:
                public['last_execution_transition']=dict(prior,current_state_after_recovery='see current_physical_failure')
            from engineer_orfs.prepare_overlay import STOCK_CAPACITY_BY_PLATFORM
            stock = STOCK_CAPACITY_BY_PLATFORM[platform]
            system += (' Density floor depends on geometry. PLACE_DENSITY_LB_ADDON overrides PLACE_DENSITY.'
                       f' ROUTING_LAYER_ADJUSTMENT reduces global capacity (fraction, stock {stock}, restart floorplan).')

    if _redundant_areas(public):
        public['task_quality_feedback'] = {key: value for key, value in
                                           public['task_quality_feedback'].items() if key != 'area'}
    history = [message for i, message in enumerate(transcript)
               if i+1 == len(transcript) or not _duplicate_request(message, transcript[i+1])]
    if economy:
        contract = public.get('task_contract')
        if isinstance(contract, dict) and isinstance(contract.get('allowlist'), dict):
            public['task_contract'] = dict(contract, allowlist={
                name: _wire_rule(rule) for name, rule in contract['allowlist'].items()})
        if isinstance(public.get('tool_messages'), list):
            public['tool_messages'] = _wire_warnings(public['tool_messages'])
        history = [_wire_feedback(row) for row in history]
    content = 'Current evidence:\n'+json.dumps(public, sort_keys=True, separators=(',', ':'))
    if context:
        content += '\nSelected historical memory:\n'+context
    return [{'role':'system', 'content':system}, *history, {'role':'user', 'content':content}]
