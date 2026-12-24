"""Small task-local feedback, captured before rollback and independently after recovery.

These observations never assert memory admission or full-task acceptance. The
captures distinguish completed signoff from an incomplete physical flow.
Unsupported observations remain UNKNOWN. No extra tool or provider call.
"""
import copy,hashlib,json,math,re
from pathlib import Path
import t2a_runtime as T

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
    if error != 'GRT-0116':
        return data
    before_error = log.rsplit('[ERROR GRT-0116]', 1)[0]
    _, marker, table = before_error.rpartition('[INFO GRT-0096] Final congestion report:')
    if not marker:
        return data
    rows = {}
    for line in table.splitlines():
        match = re.fullmatch(r'\s*(\w+)\s+(\d+)\s+(\d+)\s+[\d.]+%\s+'
                             r'(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s*', line)
        if not match:
            continue
        name, *values = match.groups()
        if name in rows:
            return data
        rows[name] = tuple(map(int, values))
        if name == 'Total':
            break
    total = rows.pop('Total', None)
    if (not total or not rows or total[0] <= 0 or total[4] <= 0
            or any(sum(row[k] for row in rows.values()) != total[k] for k in (0, 1, 4))):
        return data
    hottest = sorted(rows, key=lambda k: (-rows[k][4], k))[:3]
    data['routing_congestion'] = dict(capacity=total[0], demand=total[1], total_overflow=total[4],
        largest_layer_overflow={k:rows[k][4] for k in hottest if rows[k][4]})
    return data


def physical_failure_advice(current, previous=None):
    """One optional engineering hint, with no parameters or execution authority."""
    # https://openroad.readthedocs.io/en/latest/main/openroad/gpl/README.html
    # https://openroad.readthedocs.io/en/latest/main/openroad/grt/README.html#report-congestion
    if current.get('status') != 'MEASURED_NATIVE_FAILURE':
        return None
    error = current.get('error')
    if error == 'DPL-0036':
        return ('Check legal placement space after CTS additions. If GPL raised density to its uniform '
                'lower bound, a lower density request alone may be ineffective. Consider floorplan '
                'headroom within core/die caps; recheck placement and CTS.')
    if error != 'GRT-0116':
        return None
    note = ('Use measured total and per-layer overflow to distinguish area pressure from layer hotspots. '
            'Check effective floorplan and density before tuning. Never count remaining congestion as clearance.')
    if previous and previous.get('error') == 'GRT-0116' and previous.get('routing_congestion'):
        note += ' Compare the attempted overflow with the restored state before deciding on another edit.'
    return note


def read_bound_failure(project,proof):
    """Read an already bound proof, live or archived; never infer a run by time."""
    project=Path(project)
    try:
        if not proof or proof.get('status')!='KNOWN_INCOMPLETE':return unknown('no_bound_native_failure')
        run=Path(proof['run_dir']);run.resolve().relative_to((project/'backend').resolve())
        flow=(run/'flow.log').read_bytes();stages=(run/'stage_log.jsonl').read_bytes()
        effective=(run/'effective-config.json').read_bytes();cfg=json.loads(effective)
        if (sha(flow)!=proof['flow_log_sha256'] or sha(stages)!=proof['stage_log_sha256']
                or sha((project/'manifest.json').read_bytes())!=proof['manifest_sha256']
                or cfg.get('status')!='PASS' or cfg.get('errors')
                or cfg.get('project_config_sha256')!=proof['config_sha256']
                or cfg.get('manifest_sha256')!=proof['manifest_sha256']
                or cfg.get('run_dir')!=str(run)):
            return unknown('changed_or_unbound_artifact')
        rows=[json.loads(l) for l in stages.splitlines() if l.strip()]
        log=flow.decode(errors='replace')
        codes=re.findall(r'\[ERROR ([A-Z]+-\d+)\]',log)
        if not rows or rows[-1].get('status')!=2 or rows[-1].get('stage')!=proof['failed_stage'] or not codes or codes[-1]!=proof['error_code']:
            return unknown('failure_identity_mismatch')
        out={'status':'MEASURED_NATIVE_FAILURE','run':run.name,
             'stage':proof['failed_stage'],'error':proof['error_code']}
        if out['error'] in ('DPL-0036','GRT-0116'):
            out['utilization_pct']=(cfg.get('effective',{}).get('CORE_UTILIZATION') or {}).get('value','UNKNOWN')
            out.update(placement_routing_metrics(log,out['error']))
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
    try:
        proof=evidence['proof'];run=Path(proof['run_dir'])
        ownership=(run/'r2g_action.json').read_bytes()
        matches=[p for p in (Path(project)/'backend').glob('RUN_*/r2g_action.json')
                 if json.loads(p.read_text()).get('action_id')==action_id]
        if json.loads(ownership).get('action_id')!=action_id or len(matches)!=1:
            observed,evidence=unknown('ambiguous_or_wrong_action_owner')
        else:evidence['action_owner_sha256']=sha(ownership)
    except (OSError,ValueError,KeyError,TypeError):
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
