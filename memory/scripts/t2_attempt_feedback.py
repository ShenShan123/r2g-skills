"""Small task-local feedback, captured before rollback and independently after recovery.

These observations never assert memory admission or full-task acceptance. The
captures distinguish completed signoff from an incomplete physical flow.
Unsupported observations remain UNKNOWN. No extra tool or provider call.
"""
import copy,hashlib,json,math,re,sys
from pathlib import Path
import t2a_runtime as T

# Direct CLI entry points may have only memory/scripts on sys.path.
_memory = str(Path(__file__).resolve().parents[1])
if _memory not in sys.path:
    sys.path.insert(0, _memory)
from tehm.adapters.r2g_evidence import ROUTE_CONGESTION_CODES, native_congestion, native_failure_matches, native_placement_overflow

def sha(data):return hashlib.sha256(data).hexdigest()
def unknown(reason):return {'status':'UNKNOWN','reason':reason},{'reason':reason}


def placement_routing_metrics(log, error):
    """Summarize the pinned ORFS log format. Missing evidence is omitted."""
    data = {}
    # GPL may invoke the placer several times. A uniform density lower bound
    # from an earlier placement is not the final effective density.
    adjustments = re.findall(
        r'\[WARNING GPL-0302\] Target density ([\d.]+) is too low[^\n]*\n'
        r'\s*Automatically adjusting to uniform density ([\d.]+)\.', log)
    if adjustments:
        configured, floor = map(float, adjustments[-1])
        if 0 < configured < floor <= 1:
            data['last_density_adjustment'] = dict(requested=configured, uniform_lower_bound=floor)
    if error == 'GPL-0301':
        overflow = native_placement_overflow(log)
        if overflow:
            data['placement_overflow'] = overflow
    congestion = native_congestion(log, error)
    if congestion:
        data['routing_congestion'] = congestion
        data['routing_pass'] = 'incremental' if error == 'GRT-0232' else 'global'
    return data


def cts_legalization_metrics(log):
    """Identify which legalizer call failed in the pinned ORFS CTS sequence."""
    before, marker, _ = log.rpartition('[ERROR DPL-0036]')
    if not marker:
        return {}
    clock_commands = list(re.finditer(r'^clock_tree_synthesis(?: .*|)$', before, re.M))
    if not clock_commands:
        return {}
    cts = before[clock_commands[-1].end():]
    commands = list(re.finditer(r'^(detailed_placement|repair_timing)(?: (.*)|)$', cts, re.M))
    sequence = [cmd[1] for cmd in commands]
    if sequence == ['detailed_placement']:
        return {'cts_legalization':'after_clock_tree'}
    if sequence != ['detailed_placement','repair_timing','detailed_placement']:
        return {}
    out = {'cts_legalization':'after_timing_repair'}
    scope = re.search(r'(?:^|\s)-repair_tns\s+(\d+)(?:\s|$)', commands[1][2] or '')
    if scope and int(scope[1]) <= 100:
        out['cts_repair_tns_pct'] = int(scope[1])
    buffers = re.findall(r'^\[INFO RSZ-0040\] Inserted (\d+) buffers?\.', cts[commands[1].end():commands[2].start()], re.M)
    if len(buffers) == 1:
        out['cts_repair_inserted_buffers'] = int(buffers[0])
    return out


def route_fraction(log, effective, manifest):
    """Use the bound tool receipt, never the generic make default as capacity."""
    from engineer_executor import route_receipt, asap7_contract
    from engineer_orfs.prepare_overlay import STOCK_CAPACITY_BY_PLATFORM
    platform=manifest.get('platform')
    if (manifest.get('routing_policy')!='explicit-hook-v1' or
            (platform!='sky130hd' and not asap7_contract(manifest))):
        return None
    try:
        value=effective['ROUTING_LAYER_ADJUSTMENT']
        if value.get('origin') not in ('file','command line'):
            return None
        observed=route_receipt(log,value,platform=platform)
        fraction=float(STOCK_CAPACITY_BY_PLATFORM[platform] if observed is None else observed)
        return fraction if 0 <= fraction < 1 else None
    except (AttributeError,KeyError,TypeError,ValueError):
        return None


def read_bound_failure(project,proof):
    """Read an already bound proof, live or archived; never infer a run by time."""
    project=Path(project)
    try:
        if not proof or proof.get('status')!='KNOWN_INCOMPLETE':return unknown('no_bound_native_failure')
        run=Path(proof['run_dir'])
        if not run.name.startswith('RUN_') or run.resolve() != (project/'backend').resolve()/run.name:
            return unknown('invalid_run_directory')
        flow=(run/'flow.log').read_bytes();stages=(run/'stage_log.jsonl').read_bytes()
        manifest=(project/'manifest.json').read_bytes()
        effective=(run/'effective-config.json').read_bytes();cfg=json.loads(effective)
        if (sha(flow)!=proof['flow_log_sha256'] or sha(stages)!=proof['stage_log_sha256']
                or ('effective_config_sha256' in proof and sha(effective)!=proof['effective_config_sha256'])
                or ('sdc_sha256' in proof and sha((project/'constraints/constraint.sdc').read_bytes())!=proof['sdc_sha256'])
                or sha(manifest)!=proof['manifest_sha256']
                or cfg.get('status')!='PASS' or cfg.get('errors')
                or cfg.get('project_config_sha256')!=proof['config_sha256']
                or cfg.get('manifest_sha256')!=proof['manifest_sha256']
                or cfg.get('run_dir')!=str(run)):
            return unknown('changed_or_unbound_artifact')
        rows=[json.loads(l) for l in stages.splitlines() if l.strip()]
        log=flow.decode(errors='replace')
        order=['synth','floorplan','place','cts','route','finish']
        names=[r['stage'] for r in rows]
        start=0 if proof.get('full_clean') else order.index(names[0])
        if (not rows or names!=order[start:start+len(names)]
                or any(type(r['status']) is not int or r.get('timeout') or r.get('budget_stop') for r in rows)
                or any(r['status']!=0 for r in rows[:-1]) or rows[-1]['status']!=2
                or names[-1]!=proof['failed_stage']
                or not native_failure_matches(names[-1],proof['error_code'],log)):
            return unknown('failure_identity_mismatch')
        out={'status':'MEASURED_NATIVE_FAILURE','run':run.name,
             'stage':proof['failed_stage'],'error':proof['error_code']}
        if out['error'] in ('DPL-0036','GPL-0301') or out['error'] in ROUTE_CONGESTION_CODES:
            eff=cfg.get('effective') or {}
            out['utilization_pct']=(eff.get('CORE_UTILIZATION') or {}).get('value','UNKNOWN')
            if json.loads(manifest).get('platform')=='asap7' and not (eff.get('PLACE_DENSITY_LB_ADDON') or {}).get('value'):
                density=eff.get('PLACE_DENSITY') or {}
                if density.get('origin') in ('file','command line'):
                    out['place_density']=density.get('value')
            out.update(placement_routing_metrics(log,out['error']))
            if any((eff.get(k) or {}).get('value') for k in ('DIE_AREA','CORE_AREA','FLOORPLAN_DEF','FOOTPRINT')):
                out['fixed_floorplan']=True
            if out['stage']=='cts' and out['error']=='DPL-0036':
                out.update(cts_legalization_metrics(log))
            if out['stage']=='route' and out['error'] in ROUTE_CONGESTION_CODES:
                placer=[l for l in log.splitlines() if l.startswith('global_placement ') and '-skip_io' not in l.split()]
                if placer:
                    out['routability_driven'] = '-routability_driven' in placer[-1].split()
                hooks=re.findall(r'^source\s+(\S*fastroute[^\s]*\.tcl)\s*$',log,re.M)
                if hooks:
                    out['routing_hook_sourced']=Path(hooks[-1]).name
                    if 'floorplan' in names:
                        fraction=route_fraction(log,eff,json.loads(manifest))
                        if fraction is not None:
                            out['routing_capacity_reduction']=fraction
        if proof['error_code']=='PDN-0185':
            matches=set(re.findall(r'\[ERROR PDN-0185\] Insufficient width \(([0-9.eE+-]+) um\).*?total strap width ([0-9.eE+-]+) um and offset ([0-9.eE+-]+) um',log))
            if len(matches)==1:
                w,s,o=map(float,next(iter(matches)))
                if all(math.isfinite(v) for v in [w,s,o]) and w>0 and s>0 and o>=0:
                    out['dimensions_um']={'width':w,'required_strap_width':s,'offset':o}
            out['utilization_pct']=(cfg.get('effective',{}).get('CORE_UTILIZATION') or {}).get('value','UNKNOWN')
        return out,{'proof':proof,'effective_config_sha256':sha(effective)}
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError):
        return unknown('evidence_unavailable')

def capture(project,env):
    try:proof=T.partial_execution_proof(Path(project),env=env)
    except (OSError,ValueError,KeyError,TypeError):return unknown('proof_unavailable')
    return read_bound_failure(project,proof)

def record_attempt(project,env,row,*,action_id):
    verdict = row.get('verdict') or {}
    if env.get('R2G_INCREMENTAL_SIGNOFF') == '1' and verdict.get('final_layout'):
        from bound_signoff import read_transition
        observed, evidence = read_transition(project, verdict, action_id=action_id)
        row.update(attempt_observation=observed, attempt_evidence=evidence)
        return
    observed,evidence=capture(project,env)
    if observed['status']=='UNKNOWN':
        row.update(attempt_observation=observed,attempt_evidence=evidence)
        return
    try:
        proof=evidence['proof'];run=Path(proof['run_dir'])
        ownership=(run/'r2g_action.json').read_bytes()
        matches=[p for p in (Path(project)/'backend').glob('RUN_*/r2g_action.json')
                 if json.loads(p.read_text()).get('action_id')==action_id]
        owner=json.loads(ownership)
        if (not isinstance(action_id,str) or not action_id.strip() or owner.get('action_id')!=action_id
                or owner.get('run_tag',run.name)!=run.name or len(matches)!=1
                or matches[0].parent.resolve()!=run.resolve()):
            observed,evidence=unknown('ambiguous_or_wrong_action_owner')
        else:evidence['action_owner_sha256']=sha(ownership)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        observed,evidence=unknown('action_owner_unavailable')
    row['attempt_observation']=observed
    row['attempt_evidence']=evidence

def transition_view(execution,current):
    result={'attempt_result_before_rollback':execution['attempt_observation'],
            'rolled_back':execution.get('rolled_back'),
            ('current_state_after_recovery' if execution.get('rolled_back') is True else 'current_state_after_execution'):current,
            'interpretation':'A restored current value is not the attempted result. UNKNOWN is not unchanged.'}
    from adaptive_repair import timing_view
    view=timing_view(execution,current)
    if view:
        result['setup_trajectory_ns']=view
        result['interpretation']='WNS values are absolute ns. Closer to zero from below is better. Only active or recovered results persist.'
    return result

def feedback(project,env,records,current_verdict=None):
    for row in reversed(records):
        # A later multi-step catalogue execution supersedes earlier candidate
        # evidence; do not mislabel that old candidate as the latest transition.
        if row.get('status')=='CATALOGUE_RETURNED':return None,None
        execution=row.get('execution') or {}
        if execution.get('status')=='SYNTH_EQUIVALENT':
            return None,None
        if execution.get('flow_launched') and 'attempt_observation' in execution:
            if current_verdict and current_verdict.get('final_layout'):
                from bound_signoff import read_transition
                current,evidence=read_transition(project,current_verdict)
            else:
                current,evidence=capture(project,env)
            public=transition_view(execution,current)
            if (_native_attempt_summary(execution) and current.get('status')=='MEASURED_NATIVE_FAILURE'
                    and current_verdict and current_verdict.get('execution_recovery')=='PARTIAL_VERIFIED'
                    and current_verdict.get('continuation_only') is True
                    and not current_verdict.get('accepted')
                    and current.get('run')!=execution['attempt_observation'].get('run')):
                public['native_trial_verified']=True
            return public,{'sequence':row.get('sequence'),'attempt':execution.get('attempt_evidence'),
                           'current':evidence}
    return None,None

def rollback_feedback(x):
    """Keep only checked, task-local facts. A rejected edit never becomes active."""
    v=x.get('verdict') or {}
    envelope=v.get('envelope') or {}
    partial=x.get('partial_continuation') or {}
    obs=x.get('attempt_observation') or {}
    comparison=x.get('comparison') or {}
    report={'reason':partial.get('reason') or x.get('reason') or x['status']}
    for key in ('regressions','unknowns'):
        if comparison.get(key):
            report[key]=comparison[key]
    if x.get('flow_rc'):
        report['flow_rc']=x['flow_rc']
    if obs.get('status')=='UNKNOWN':
        report['evidence']=obs.get('reason','UNKNOWN')
    if envelope.get('reason'):
        report['envelope']=envelope['reason']
    violations=(envelope.get('config') or {}).get('violations') or []
    if violations:
        report['config']=[{k:e[k] for k in ('kind','knob') if k in e} for e in violations]
    if partial.get('deteriorated_metrics'):
        delta=partial.get('timing_and_drv_delta') or {}
        report['declined']={k:round(delta[k],9) for k in partial['deteriorated_metrics'] if k in delta}
    if obs.get('status')!='MEASURED_SIGNOFF':
        return report
    # A compensating proposal must go through the normal editor and a fresh
    # signoff. Never resume a rejected layout or infer success from slack alone.
    cuts={a['metric']:round(100*(a['relative_change']-a['cap'])/(1+a['relative_change']),3)
          for a in obs.get('area_violations',[]) if a['relative_change']>a['cap']>=0}
    if cuts:
        report['area_cut_pct_of_trial']=cuts
        metrics=(envelope.get('area') or {}).get('metrics') or {}
        fixed={}
        for name in sorted(cuts):
            row=metrics.get(name) or {}
            ref,cap,used=[row.get(k) for k in ('ref','cap','final')]
            if not all(type(n) in (int,float) and math.isfinite(n) for n in (ref,cap,used)):
                continue
            limit=ref*(1+cap)
            if ref>0 and cap>=0 and used>limit:
                fixed[name]=dict(limit=round(limit,3),trial=round(used,3),excess=round(used-limit,3))
                report.setdefault('final_over_limit_pct',{})[name]=round(100*(used/limit-1),2)
        if fixed:
            if 'stdcell' in fixed:
                fixed['constraint']='Lower CORE_UTILIZATION may enlarge core/die and add taps. It cannot raise the fixed stdcell limit. Reduce cell area itself.'
            report['fixed_area_um2']=fixed
        if x.get('trial_phases'):
            from trial_phases import compact
            report['trial_stage']=compact(x['trial_phases'])
    gain=x.get('prior_timing_delta') or {}
    # A remaining DRC class needs both measured histograms. Never infer
    # unchanged wiring from an aggregate decrease.
    same_or_better=x.get('joint_drc_nonworse') is True and bool(obs.get('drc_counts'))
    remaining=obs.get('failed_checks')
    eligible=remaining in ([],['A6_setup']) or (
        same_or_better and remaining in (['A2_drc_full_deck'],['A2_drc_full_deck','A6_setup']))
    if (cuts and report['reason']=='area_limit_exceeded' and x.get('status')=='FAILED'
            and x.get('flow_rc')==0 and not comparison.get('regressions') and not comparison.get('unknowns')
            and not v.get('technical_signoff') and (envelope.get('config') or {}).get('ok') is True
            and envelope.get('status')=='FAIL' and not envelope.get('intermediate_violations')
            and eligible and obs.get('hold_check')=='pass'
            and gain.get('setup_wns',0)>0 and gain.get('setup_tns',0)>0):
        report['reuse']='repropose_with_compensation_only'
    return report


def _native_attempt_summary(execution):
    """Keep a measured failure visible after later attempts replace the transition."""
    obs = execution.get('attempt_observation') or {}
    evidence = execution.get('attempt_evidence') or {}
    proof = evidence.get('proof') or {}
    receipt = (execution.get('verdict') or {}).get('native_failure_receipt') or {}
    flow = receipt.get('flow_outcome') or {}
    if (execution.get('status') != 'FAILED_NATIVE' or execution.get('rolled_back') is not True
            or execution.get('flow_launched') is not True or execution.get('flow_rc') != 2
            or obs.get('status') != 'MEASURED_NATIVE_FAILURE' or not evidence.get('action_owner_sha256')
            or proof.get('status') != 'KNOWN_INCOMPLETE' or not proof.get('run_dir')
            or receipt.get('proof') != proof or (receipt.get('accounting') or {}).get('passed') is not True
            or flow.get('run_dir') != proof['run_dir'] or flow.get('rc') != 2
            or flow.get('timeout') or flow.get('budget_stop')
            or obs.get('run') != Path(proof['run_dir']).name
            or not obs.get('stage') or obs['stage'] != proof.get('failed_stage')
            or not obs.get('error') or obs['error'] != proof.get('error_code')):
        return None
    result = {'stage':obs['stage'], 'error':obs['error']}
    if obs['stage']=='route' and obs['error'] in ROUTE_CONGESTION_CODES:
        overflow = (obs.get('routing_congestion') or {}).get('total_overflow')
        if type(overflow) is int and overflow>0:
            result['total_overflow'] = overflow
        if obs.get('routing_pass') in ('global','incremental'):
            result['routing_pass'] = obs['routing_pass']
    if (obs['stage']=='cts' and obs['error']=='DPL-0036'
            and obs.get('cts_legalization') in ('after_clock_tree','after_timing_repair')):
        result['cts_legalization'] = obs['cts_legalization']
    return result


def history_row(row):
    # Latest measured transition appears once in the next observation. Full
    # artifacts/proofs remain in the journal/ledger, not duplicated in prompts.
    compact=copy.deepcopy(row)
    execution=compact.get('execution') or {}
    if execution.get('status')=='SYNTH_EQUIVALENT':
        return {'sequence':row['sequence'],'execution':{k:execution[k] for k in
                ('status','reason','effective_delta','rolled_back','flow_launched')}}
    execution.pop('attempt_observation',None);execution.pop('attempt_evidence',None)
    partial=execution.get('partial_continuation')
    if partial:
        keys=('retained','reason','cleared_checks','remaining_checks','deteriorated_metrics','hold_margin_ns')
        execution['partial_continuation']={key:partial[key] for key in keys if key in partial}
        if partial.get('retained') and 'setup_wns' in partial.get('timing_and_drv_delta',{}):
            execution['partial_continuation']['setup_wns_delta_ns']=partial['timing_and_drv_delta']['setup_wns']
    if execution and execution.get('step_assessment'):
        # Keep full configurations, paths and receipts in the ledger. The model
        # gets the changed knobs, the judgment and the observed residual.
        applied = execution.get('applied') or {}
        summary = {key: execution[key] for key in ('status','rolled_back','flow_launched',
                   'step_assessment','partial_continuation','prior_timing_delta') if key in execution}
        native = _native_attempt_summary(row['execution'])
        if native:
            summary['attempt_result_before_rollback'] = native
        from adaptive_repair import timing_view
        view=timing_view(row['execution'])
        if view:
            summary.pop('prior_timing_delta',None)
            summary['step_assessment'].pop('delta',None)
            summary['setup_wns_ns']=view
            if 'partial_continuation' in summary:
                summary['partial_continuation'].pop('setup_wns_delta_ns',None)
        edits = applied.get('config_edits') or applied.get('set') or {}
        summary['edit'] = {k:v for k,v in edits.items() if v!='<unset>'}
        summary['unset'] = list(applied.get('unset') or []) + [k for k,v in edits.items() if v=='<unset>']
        if execution.get('rerun_from'):
            summary['rerun_from']=execution['rerun_from']
        if execution.get('rolled_back'):
            summary['rollback']=rollback_feedback(row['execution'])
            # Only the receipt needs the full policy detail.
            summary.pop('partial_continuation',None)
        return {'sequence': row['sequence'], 'execution': summary}
    return compact
