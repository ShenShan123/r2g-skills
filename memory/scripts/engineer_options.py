"""One actionable suggestion or one advisory, always re-bound to the active layout."""
import json
import math
from pathlib import Path
import re

from repair_context import capture, local_block, path_evidence
from skill_observation import text
import t2a_envelope as envelope
from t2_tehm_agent_memory import digest
from t2_tehm_effective_state import load_registry, resolve


CATALOG = Path(__file__).with_name('skill-catalog.json')


def _route_followup(current, transition):
    """Recommend a next check, never promote an inactive edit to a baseline."""
    if (not transition or transition.get('native_trial_verified') is not True
            or transition.get('rolled_back') is not True
            or transition.get('current_state_after_recovery') != current):
        return None
    trial = transition.get('attempt_result_before_rollback') or {}
    overflow = (trial.get('routing_congestion') or {}).get('total_overflow')
    if (trial.get('status') != 'MEASURED_NATIVE_FAILURE' or trial.get('stage')!='route'
            or not trial.get('run') or trial['run']==current.get('run')
            or type(overflow) is not int or overflow<=0
            or trial.get('error') not in ('GRT-0116','GRT-0232')):
        return None
    if current.get('stage')=='cts':
        return ('The rolled back trial reached routing. CTS still fails in the active state. Consider re-proposing its '
                'useful edits with congestion relief. Recheck CTS and routing from the earliest changed stage.')
    if current.get('error')=='GRT-0116' and trial['error']=='GRT-0232':
        return ('The rolled back trial reached incremental routing. Check overflow again after '
                'repair. If combining edits, reapply the needed changes and verify both passes.')
    return None


def physical_reference(current, manifest, transition=None):
    """Match a catalog reference to a measured native failure, without authorizing edits."""
    if current.get('status') != 'MEASURED_NATIVE_FAILURE':
        return None
    signature = f"{current.get('stage')}:{current.get('error')}"
    if signature == 'cts:DPL-0036':
        skill = {
            'after_clock_tree':'cts_clock_tree_legalization',
            'after_timing_repair':'cts_post_repair_legalization',
        }.get(current.get('cts_legalization'))
    elif signature in ('route:GRT-0116','route:GRT-0232'):
        overflow = (current.get('routing_congestion') or {}).get('total_overflow')
        if type(overflow) is not int or overflow <= 0:
            return None
        skill = 'routing_overflow_guided'
    else:
        return None
    catalog = json.loads(CATALOG.read_bytes())
    if not skill or manifest.get('platform') not in catalog['general_skill_platforms']:
        return None
    entry = next((x for x in catalog['skills'] if x['id']==skill and
                  signature in (x['signature'], *x.get('also_applies_to', ()))
                  and x['status']=='reference_only'), None)
    if entry is None:
        return None
    options = []
    allow = manifest.get('allowlist') or {}
    immutable = set((manifest.get('immutable') or {}).get('knobs') or [])
    guidance = entry['reference']
    followup = _route_followup(current, transition)
    if followup:
        guidance = followup
    if signature == 'route:GRT-0232':
        guidance += ' Inspect incremental routing after repair even if the earlier global pass had zero overflow.'
    density_adjusted = bool(current.get('last_density_adjustment'))
    if density_adjusted:
        guidance += ' A density request below the measured lower bound is clamped.'
    # Only a verified, rolled-back CTS trial can supply routing evidence
    # while the current design is still blocked in CTS.
    trial = signature.startswith('cts:') and bool(followup)
    routed = transition['attempt_result_before_rollback'] if trial else current
    knob = 'ROUTING_LAYER_ADJUSTMENT'
    fraction = routed.get('routing_capacity_reduction')
    limits = allow.get(knob) or {}
    low,high = limits.get('min'),limits.get('max')
    if (manifest.get('routing_policy') == 'explicit-hook-v1' and manifest.get('platform') == 'sky130hd'
            and routed.get('stage')=='route' and knob not in immutable
            and all(type(x) in (int,float) and math.isfinite(x) for x in (fraction,low,high))
            and 0 <= low < fraction <= high < 1):
        options.append(dict(key=knob,direction='decrease',rerun_from='floorplan'))
        where = 'Rolled-back trial' if trial else 'Active route'
        guidance += (f' {where} reserved {fraction:.1%} of capacity. A smaller reserve may ease overflow'
                     ' but risks detailed routing and DRC. Recheck both.')
    elif current.get('routing_hook_sourced') and fraction is None:
        guidance += ' Check the sourced FastRoute hook before proposing a capacity edit.'
    for option in entry['action']['options']:
        knob = option['key']
        if knob not in allow or knob in immutable:
            continue
        if knob == 'CORE_UTILIZATION':
            if current.get('fixed_floorplan') or current.get('utilization_pct') in (None,'','UNKNOWN'):
                continue
        if knob == 'TNS_END_PERCENT':
            if not current.get('cts_repair_inserted_buffers') or not current.get('cts_repair_tns_pct'):
                continue
        if knob == 'PLACE_DENSITY' and density_adjusted:
            continue
        if knob == 'GPL_ROUTABILITY_DRIVEN' and current.get('routability_driven') is not False:
            continue
        options.append(dict(key=knob,direction=option['direction'],
                            rerun_from=reference_stage(option['rerun_from'],{knob:None},manifest)))
    return dict(id=skill, authority='optional_reference', guidance=guidance,
                options=options, verify=entry['verify'][0], source_ids=entry['source_ids'])


def reference_stage(stage, edits, manifest):
    """Use the executor's actual restart only for its registered task."""
    from engineer_executor import VERSION, restart
    if (not isinstance(manifest, dict) or manifest.get('engineer_executor') != VERSION
            or stage not in ('synth', 'floorplan', 'place', 'cts', 'route', 'finish') or not edits):
        return stage
    return restart(stage, {'set': edits})


def reference_option(option, manifest):
    """Bind the displayed restart before ranking, filtering and hashing the card."""
    operation = option.get('proposed_operation') or {}
    args = operation.get('arguments') or {}
    stage = reference_stage(args.get('rerun_from'), args.get('set'), manifest)
    if stage == args.get('rerun_from') or args.get('unset'):
        return option
    return dict(option, proposed_operation=dict(operation, arguments=dict(args, rerun_from=stage)))


def key(stage, edits, *, manifest=None):
    stage = reference_stage(stage, edits, manifest)
    return digest([stage, {k: str(v) for k, v in edits.items()}])


def history_signal(history, limit, deficit):
    """Discount a measured historical lower gain by strict donor support once."""
    def number(v):
        return type(v) in (int,float) and math.isfinite(v)
    donors=history.get('independent_donor_designs')
    passed=history.get('strict_pass')
    gains=history.get('setup_wns_gain_ns_range')
    growth=history.get('stdcell_growth_pct_vs_initial_floorplan_range')
    cap=limit.get('max_rel_increase')
    if cap is None:
        cap=limit.get('soft_rel_increase')
    if (type(donors)!=int or type(passed)!=int or not 0<passed<=donors
            or not number(deficit) or deficit<=0
            or limit.get('ref_stage')!='initial_2_1_floorplan' or not number(cap) or cap<0
            or any(not isinstance(v,(list,tuple)) or len(v)!=2 or not all(map(number,v))
                   or v[0]>v[1] for v in (gains,growth)) or gains[0]<=0):
        return 0.,0.,0.
    peak=growth[-1]/100
    risk=max(0.,1-cap/peak) if peak>0 else 0.
    return passed/donors, min(1.,gains[0]/deficit), risk


def active_area_script(run,values,proof):
    from engineer_executor import audit
    try:
        cfg={k:v['value'] for k,v in values.items()}
        if (run/'resume_meta.json').is_file():
            prior = proof.get('inherited_synth')
            return bool(prior and prior['receipt']['abc_script'] == 'abc_area.script')
        return audit('synth',cfg,run/'logs',run/'objects')['abc_script']=='abc_area.script'
    except (OSError, KeyError, ValueError):
        return False


def candidates(project, manifest, verdict, *, snapshot=None, history=None):
    """Apply the catalog preconditions independently of the history admission gate."""
    project = Path(project)
    root = Path(snapshot) if snapshot else project
    ctx = capture(project, verdict, snapshot=snapshot)
    path = ctx.get('path')
    proof = ctx['proof']
    if not path or manifest['platform'] != 'sky130hd' or verdict['envelope']['status'] != 'PASS':
        return
    run = project / 'backend' / proof['run']
    config = envelope.effective_config((root/'constraints/config.mk').read_text())
    effective = run/'effective-config.json'
    current = {'path': str(effective), 'values': json.loads(effective.read_bytes())['effective'],
               'sha256': proof['hashes']['effective-config.json']}
    registry = load_registry()
    scripts = Path(registry['variables_file']).parent
    synth = text(run/'logs/1_2_yosys.log')
    for entry in json.loads(CATALOG.read_text())['skills']:
        if (entry['status'] != 'reference_only' or entry['signature'] != 'setup'
                or entry.get('platform',manifest['platform']) != manifest['platform']):
            continue
        skill = entry['id']
        action = entry['action']
        base = {'id': skill, 'source_ids': entry['source_ids'], 'risk': entry['risk'],
                'authority': 'optional_reference', 'run_tag': proof['run']}
        # Bounded path exposure is an opportunity proxy, not predicted slack.
        deficit = ctx['deficit_ns']
        exposure = max(0, path['logic_delay_ns'] - path['sum_delay_ns'])
        support = gain = risk = 0.
        if skill == 'sky130hd_adder_mapping':
            exposure = path['sum_delay_ns']
            support,gain,risk = history_signal(history or {},manifest['area']['stdcell'],deficit)
        base['_rank'] = {'coverage': min(1.,exposure/deficit), 'support':support,
                         'historical_gain':gain,'area_risk':risk,'local_gain':0.}
        if skill == 'cts_setup_resizer':
            value = current['values'].get('SETUP_SLACK_MARGIN', {})
            margin = value.get('value')
            allowed = (manifest['allowlist'].get('SETUP_SLACK_MARGIN') or {}).get('values', [])
            cts = text(run/'logs/4_1_cts.log')
            if (path['clock_tree_in_path'] and value.get('origin') in ('file','command line')
                    and margin is not None and re.search(r'^repair_timing .*?-setup_margin '
                            + re.escape(margin) + r'(\s|$)', cts, re.M)
                    and any(float(x) > float(margin) and envelope.check_config(manifest,
                                {**config, 'SETUP_SLACK_MARGIN':x}, project=project)['ok'] for x in allowed)):
                base['_rank']['coverage'] = min(1.,(max(map(float,allowed))-float(margin))/deficit)
                yield {**base, 'current_match': 'CTS ran repair_timing with SETUP_SLACK_MARGIN=' + margin,
                       'guidance': entry['reference'], 'verified_success_on_target': False}
            continue
        if skill not in ('sky130hd_adder_mapping', 'abc_speed_mapping'):
            continue
        changes = {k: str(v) for k, v in action['config_edits'].items()}
        if not envelope.check_config(manifest, {**config, **changes}, project=project)['ok']:
            continue
        if skill == 'sky130hd_adder_mapping':
            if ctx['facts'].get('abc_inherited')=='UNKNOWN':
                continue
            active = resolve(config, changes, registry, execution=current)['ADDER_MAP_FILE']
            if (active['status'] != 'KNOWN' or active['value'] != registry['literal_file_knobs']['ADDER_MAP_FILE']['path']
                    or 'Executing EXTRACT_FA pass' not in synth or path['sum_arcs'] < 2):
                continue
            match = f"Failing setup path has {path['sum_arcs']} full-adder SUM arcs with the platform map enabled."
        else:
            abc = current['values'].get('ABC_AREA', {})
            if (abc.get('origin') not in ('command line','file') or abc.get('value') != '1'
                    or not (scripts/'abc_speed.script').is_file()
                    or 'Using ABC area script.' not in synth
                    or (not active_area_script(run,current['values'],proof) if manifest.get('engineer_executor')
                        else f"abc -script {scripts}/abc_area.script " not in synth)
                    or path['logic_delay_ns'] < ctx['deficit_ns']):
                continue
            if local_block(ctx, changes):
                # Do not package a weak standalone option as a one-click tool.
                # The agent still has the same public edit space.
                yield {**base, 'current_match': 'Non-SUM logic delay is below the setup deficit.',
                       'advisory_move': key(action['rerun_from'],changes),
                       'guidance': 'ABC runs after adder mapping. A speed-only switch may leave the SUM chain. '
                                   'Consider a structural change within the area cap or a different action.',
                       'verified_success_on_target': False}
                continue
            match = (f"ABC used the area script. Failing path has about {path['logic_delay_ns']} ns "
                     "of logic cell delay. The speed script is an alternative synthesis trial.")
        args = {'set': changes, 'unset': [], 'rerun_from': action['rerun_from'], 'rationale': entry['reference']}
        yield {**base, 'current_match': match, 'proposed_operation': {'operation': 'repair', 'arguments': args}}


def priority(option):
    """Order evidence-backed trials. Exposure alone contributes no benefit."""
    r = option.get('_rank', {})
    def fraction(k):
        v=r.get(k,0.)
        return v if type(v) in (int,float) and 0<=v<=1 else 0.
    # Compensation has a measured local gain for its parent, not for the combination.
    evidence=max(fraction('local_gain'),fraction('support')*fraction('historical_gain'))
    risk=r.get('area_risk')
    if type(risk) not in (float,int) or not 0<=risk<=1:
        return 0.
    penalty=option.get('mixed_area_risk',{}).get('soft_penalty',0.)
    return evidence * fraction('coverage') * (1-risk) / (1+option.get('_preflight_count',0)+penalty)


def select_next(options, tried, shown, *, log=None):
    eligible = []
    for option in options:
        args = option.get('proposed_operation', {}).get('arguments')
        if args and key(args['rerun_from'], args['set']) in tried:
            continue
        if not args and (option['id'] in shown or option.get('advisory_move') in tried):
            continue
        eligible.append(option)
    # Tie breaks cannot introduce an order-dependent penalty.
    eligible.sort(key=lambda o:(-priority(o),
                                'proposed_operation' not in o, o['id'], digest(o)))
    if log is not None:
        log([{'id':o['id'], 'score':priority(o), 'factors':o.get('_rank',{}),
              'evidence_backed':priority(o)>0} for o in eligible])
    return eligible[0] if eligible and priority(eligible[0])>0 else None
