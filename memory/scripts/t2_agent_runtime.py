"""Agent-first R2G host loop using existing checked tools and metered provider.

This is an opt-in runtime, separate from the historical deterministic-first loop.
Native memory adapters are injected; this file does not relabel generic retrieval
as ReMe or ReasoningBank. The first supported launch stage is the NB baseline.
"""
from __future__ import annotations
import json
import math
from pathlib import Path
import sys

import t2_agent_dispatch as D
import t2a_runtime as T
import t2a_envelope as E
import t2_agent_verdict as AV
from t2_agent_tools import PublicTools, valid_overrides
import t2_agent_journal as J
import t2_attempt_feedback as F
import t2_partial_progress as P


def instructions(H, platform, manifest):
    knobs=', '.join(H.executable_knobs(manifest))
    return (
        f'You are the physical-design repair agent for R2G/ORFS on {platform}. '
        'Decide your next tool operation from the current reports and prior tool results. '
        'There is no compulsory repair order. You have at most THREE total online model requests, '
        'including any memory helper requests. You may finish earlier. '
        'Return ONE JSON object with operation and arguments. Available operations:\n'
        '1. repair: {"operation":"repair","arguments":{"set":{"KNOB":"value"},'
        '"unset":[],"rerun_from":"synth|floorplan|place|cts|route",'
        '"rationale":"brief justification"}}. Applies your edit, runs the flow and strict checks; '
        'regressions or unverifiable edits are rolled back with charged recovery.\n'
        '2. catalogue: {"operation":"catalogue","arguments":{}}. Calls the public deterministic '
        'R2G repair loop, which may run MULTIPLE flows and checks; all costs count. '
        'Select it only if you want that automatic strategy sequence. No cross-task memory is used by this tool.\n'
        '3. tool: {"operation":"tool","arguments":{"tool_id":"an offered tool_id"}}. '
        'Select ONE action by tool_id from available_repair_actions in the current observation. '
        'The list may contain public R2G tools and matched engineering experience. Either source '
        'uses the same tool operation, task limits, full verification and rollback. Use only offered IDs. '
        'These descriptions do not guarantee success. Choosing a tool spends this model request, '
        'with no extra LLM call.\n'
        '4. stop: {"operation":"stop","arguments":{"reason":"brief reason"}}. '
        'Finishes with tool-based verification; your claim does not determine success.\n'
        f'Allowed edit knobs: {knobs}. RTL, SDC and clock are immutable. '
        'Respect the full task contract, area limits, knob units and bounds in the observation. '
        'CORE_UTILIZATION is a percentage; PLACE_DENSITY is a separate setting. '
        'Distinguish attempt_result_before_rollback from current_state_after_recovery; '
        'a restored value does not mean the attempted edit had no effect. '
        'Do not invent results or treat historical advice as current-task verification. '
        'Use current_signoff.failed_checks and current_signoff.timing_ns to identify unresolved checks. '
        'Target the measured bottleneck. worst_setup_path covers one path only. '
        'fa_sum_ns is part of logic_ns. A pre-mapped cell may survive logic remapping. '
        'Continue from current_signoff and the active config. RETAINED edits are already applied. '
        'A smaller passing Hold margin is not a Hold failure. Read rollback.reason separately from failed_checks. '
        'Rolled-back edits are inactive. For repropose_with_compensation_only, you may resubmit the useful '
        'edit WITH a compensating change in ONE repair, rerunning from the earliest affected stage. '
        'area_cut_pct_of_trial is the minimum reduction relative to that trial, not the initial area. '
        'Never repeat a rejected edit alone. References are optional. '
        'An option with a difference is an untested variant. If stopping, address its distinct change and risk. '
        'For manual edits and tools, consider post-edit area before choosing utilization. '
        'The area/configuration envelope is a separate check. If you stop with a failed or '
        'unknown check, give the unresolved check and why you cannot make further progress. '
)


def target_progress(pre,post,target):
    """Conservative observed progress; UNKNOWN is not unchanged or improved.

    This controls advice withdrawal only, not success, admission or execution
    permissions. It uses the same run-bound vectors as the regression checker.
    """
    import math
    key='orfs' if target=='orfs_stage' else target
    a=(pre.get('signals') or {}).get(key) or {}
    b=(post.get('signals') or {}).get(key) or {}
    result={'target':target,'pre':a,'post':b,'improved':None,'basis':'unmeasured'}
    if not a.get('fresh') or not b.get('fresh'):return result
    metric={'drc':'total_violations','route':'total_violations','lvs':'mismatch_count',
            'timing':'wns_ns'}.get(key)
    x,y=a.get(metric),b.get(metric)
    if (metric and all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
                       and abs(v)<1e30 for v in (x,y))):
        if key=='timing' and 'unconstrained' in (a.get('tier'),b.get('tier')):return result
        result.update(improved=y>x if key=='timing' else y<x,basis=metric)
    elif key=='orfs' and a.get('status') in ('fail','partial') and b.get('status') in ('complete','pass'):
        result.update(improved=True,basis='flow_completion')
    return result


def resolve_tool_id(name, menu):
    """Resolve only a current ID or an exact, unambiguous displayed name."""
    if not isinstance(name,str) or not name or name.strip()!=name:
        return None
    items=[a for a in menu if isinstance(a,dict)]
    matches=[a for a in items if a.get('tool_id')==name or
             ('@' not in name and name in (a.get('id'),a.get('strategy')))]
    if len(matches)!=1:
        return None
    ident=matches[0].get('tool_id')
    if not isinstance(ident,str) or not ident.strip() or sum(a.get('tool_id')==ident for a in items)!=1:
        return None
    return ident


REFERENCE_HELP = (
    ' Engineer tool_id applies the full edit. Optional tool arguments.overrides={KNOB:value} changes it. '
    'Independent repair inherits nothing. Set repair arguments.decline_tool_id to dismiss this offer.')


def read_decision_json(content):
    """Check original provider text before extracting a goal, permission or edit.

    Parsing and reserializing once with last-key-wins semantics could turn a
    refusal into consent before the executor gets a chance to validate it.
    """
    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('Duplicate decision field')
        return obj

    def finite_number(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError('Non-finite decision number')
        return value

    try:
        return json.loads(content, object_pairs_hook=unique_object,
                          parse_constant=finite_number, parse_float=finite_number)
    except RecursionError as exc:
        raise ValueError('Decision nesting is too deep') from exc


def decode(content, *, reference=False):
    try:
        value=read_decision_json(content)
    except (ValueError,TypeError):
        return None,'malformed_json'
    if not isinstance(value,dict):return None,'decision_must_be_a_JSON_object'
    if value.get('type')=='json_object':value={k:v for k,v in value.items() if k!='type'}
    if set(value)!={'operation','arguments'}:
        return None,'invalid_top_level_fields: expected operation,arguments; unexpected='+','.join(sorted(set(value)-{'operation','arguments'}))
    op,args=value['operation'],value['arguments']
    if op not in ('repair','catalogue','stop','tool') or not isinstance(args,dict):
        return None,'unknown_tool_or_arguments'
    if op=='catalogue' and args:
        return None,'catalogue_takes_no_arguments'
    if op=='stop' and (set(args)!={'reason'} or not isinstance(args['reason'],str)):
        return None,'malformed_stop'
    if op=='tool':
        unknown=set(args)-{'tool_id','rationale'}
        if reference:
            unknown.discard('overrides')
        if unknown:
            return None,'unexpected_tool_arguments: '+','.join(sorted(unknown))
        if not isinstance(args.get('tool_id'),str) or not args['tool_id'].strip():
            return None,'tool_id must be a non-empty string from available_repair_actions'
        if 'rationale' in args and not isinstance(args['rationale'],str):
            return None,'tool rationale must be a string or omitted'
        value['arguments']={'tool_id':args['tool_id']}
        if 'overrides' in args:
            changes=args['overrides']
            if not valid_overrides(changes):
                return None,'invalid_reference_overrides'
            value['arguments']['overrides']=changes
    if op=='repair':
        unknown=set(args)-{'set','unset','rerun_from','rationale'}
        if reference and 'decline_tool_id' in args:
            unknown.discard('decline_tool_id')
            if not isinstance(args['decline_tool_id'],str) or not args['decline_tool_id']:
                return None,'invalid_decline_tool_id'
        if unknown:return None,'unknown_repair_fields:'+','.join(sorted(unknown))
        if (not isinstance(args.get('set',{}),dict) or not isinstance(args.get('unset',[]),list)
                or args.get('rerun_from') not in ('synth','floorplan','place','cts','route')):
            return None,'repair_requires_set_object_unset_array_and_valid_rerun_from'
    return value,None


def execute_candidate(H,project,env,manifest,content,usage,sequence,failed_executions,
                      native_apply=None,component=None,require_full_acceptance=False,
                      partial_progress_from=None,partial_policy=P,current_verdict=None,forecast_context=None,area_history=None,execution_book=None,
                      evidence_verdict=None):
    """Same knob, full-check, rollback and recovery boundaries as strict_turns."""
    sys.path.insert(0,str(H.SKILL/'knowledge'))
    import result_vector as V
    check,_,_=AV.task_failure(H,project)
    state=T.snapshot_state(project,sequence,env=env)
    pre=V.capture(project)
    tracked = env.get('R2G_INCREMENTAL_SIGNOFF') == '1'
    if tracked:
        from bound_signoff import read_transition, assess
        from short_card_progress import bind_timing as bind_verified_timing
        previous, prior_proof = read_transition(project,current_verdict)
        if previous['status']=='MEASURED_SIGNOFF':
            pre=bind_verified_timing(project,pre,current_verdict)
            if set(previous['failed_checks']) & {'A6_setup','A2_drc_full_deck'}:
                # Identical residual policy for direct, public, reference and native trials.
                import short_card_progress
                require_full_acceptance=True
                partial_progress_from=current_verdict
                partial_policy=short_card_progress
    bind_timing=getattr(partial_policy,'bind_timing',None)
    if bind_timing is not None:
        pre=bind_timing(project,pre,partial_progress_from)
    before=(partial_policy.measured_state(project,pre,partial_progress_from)
            if partial_progress_from is not None else None)
    component=component or ('memory' if native_apply else 'llm_repair')
    entry=J.begin(H,project,sequence,component,content)
    if tracked and current_verdict and current_verdict.get('final_layout'):
        entry['pre_run_tag']=previous.get('run')
    capture_from = current_verdict if tracked else evidence_verdict
    if capture_from and capture_from.get('final_layout'):
        from agent_prestate import capture
        entry['pre_execution_receipt']=capture(project,entry,capture_from)
    original_cfg=E.effective_config((project/'constraints/config.mk').read_text()) if tracked else None
    if native_apply:
        try:stage,applied=native_apply()
        except Exception:
            T.restore(project,state)
            raise
    else:stage,applied=H.apply_llm(project,content,turn=usage.get('repair_turn_id'),manifest=manifest)
    row={'sequence':sequence,'turn':sequence,'repair_turn_id':usage.get('repair_turn_id'),'usage':usage,
         'proposal':content,'flow_launched':False,'rolled_back':False}
    if stage is None:
        return {**row,'status':'REJECTED_PROPOSAL','reason':applied}
    new_cfg=E.effective_config((project/'constraints/config.mk').read_text())
    if original_cfg is not None:
        row['effective_delta']={k:new_cfg.get(k,'<unset>') for k in sorted(original_cfg.keys()|new_cfg.keys())
                                if original_cfg.get(k)!=new_cfg.get(k)}
    allowed=E.check_config(manifest,new_cfg,
                           project=project,env=env)
    if (row.get('effective_delta',{}).get('R2G_PIN_AVOID')=='1' and
            (not (forecast_context or {}).get('pin_conflict')
             or forecast_context['proof']['run']!=previous['run'])):
        T.restore(project,state)
        return {**row,'status':'CONSTRAINT_REJECTION','rolled_back':True,
                'violations':[dict(kind='unbound_pin_geometry')]}
    if not allowed['ok']:
        T.restore(project,state)
        return {**row,'status':'CONSTRAINT_REJECTION','rolled_back':True,'violations':allowed['violations']}
    if manifest.get('engineer_executor') and isinstance(applied,dict):
        from engineer_executor import restart
        actual=restart(stage,applied,new_cfg)
        if actual!=stage:
            row['requested_stage']=stage
            applied={**applied,'rerun_from':actual}
            stage=actual
    if forecast_context and isinstance(applied,dict) and not applied.get('unset'):
        from repair_context import area_forecast
        forecast=area_forecast(forecast_context,current_verdict,applied.get('set') or applied.get('config_edits'))
        if area_history is not None:
            from adaptive_repair import mixed_risk
            edits=row.get('effective_delta') or applied.get('set') or applied.get('config_edits') or {}
            forecast=mixed_risk(forecast_context,current_verdict,edits,area_history) or forecast
        if forecast:
            row['area_forecast']=forecast
            if area_history is not None:
                T.event(H,project,'preflight_area_risk',{'sequence':sequence,'forecast':forecast,'binding':forecast_context.get('proof',{}).get('run')})
    if execution_book and tracked and not (applied or {}).get('unset'):
        # Check the actual post-edit configuration and corrected restart before launching.
        hit=execution_book.match(stage,row.get('effective_delta'),baseline=original_cfg)
        if hit and {**original_cfg,**row['effective_delta']}==new_cfg:
            T.restore(project,state)
            T.event(H,project,'effective_duplicate_skipped',dict(sequence=sequence,**hit))
            return {**row,'status':'DUPLICATE_NOT_EXECUTED','rolled_back':True,
                    'duplicate_of':hit['prior_sequence'],'reason':'same_GIA_execution_ABC_AREA_inactive',
                    'execution_evidence':hit}
    identity=T.candidate_execution_identity(manifest,state,project,stage,pre)
    if identity is not None and identity in failed_executions:
        T.restore(project,state)
        return {**row,'status':'DUPLICATE_NOT_EXECUTED','rolled_back':True,
                'duplicate_of':failed_executions[identity]}
    flow_env={**env,'R2G_BUDGET_COMPONENT':component,'FROM_STAGE':stage,'R2G_ACTION_ID':entry['action_id']}
    flow_env.pop('R2G_SYNTH_PARENT',None)
    if (tracked and stage=='synth' and manifest.get('engineer_executor')
            and previous.get('status')=='MEASURED_SIGNOFF' and previous.get('failed_checks')
            and set(row['effective_delta'])=={'ABC_CLOCK_PERIOD_IN_PS'}
            and current_verdict and current_verdict.get('final_layout') and not current_verdict.get('accepted')):
        flow_env['R2G_SYNTH_PARENT']=previous['run']
    rc=H.run(['bash',H.FLOW/'run_orfs.sh',project,H.CFG['platform']],flow_env,project/'eval_arm.log',28800)
    row.update(flow_launched=rc!=75,flow_rc=rc,applied=applied)
    if tracked:
        row['rerun_from']=stage
    if rc==77:
        from synth_guard import receipt, INVALID
        try:
            tag=receipt(project,entry['action_id'],flow_env['R2G_SYNTH_PARENT'])
        except INVALID as error:
            T.restore(project,state,execution_changed=True)
            raise D.IntegrityStop('Missing or stale synthesis match') from error
        row.update(status='SYNTH_EQUIVALENT',rolled_back=True,synthesis_run=tag,
                   reason='Identical netlist, SDC and physical inputs. Downstream skipped. Prior state restored.')
        J.finish(project,entry,row,stage,component)
        T.restore(project,state)
        if read_transition(project,current_verdict)!=(previous,prior_proof):
            raise D.IntegrityStop('Prior signoff changed during synthesis check')
        T.event(H,project,'synthesis_equivalent',dict(run=tag,prior=previous['run'],sequence=sequence))
        return row
    if rc in (75,76,-9,124,137):
        row.update(status='SAFETY_OR_ACCOUNTING_STOP',rolled_back=True)
        J.finish(project,entry,row,stage,component)
        T.restore(project,state,execution_changed=rc!=75)
        T.event(H,project,'repair_candidate',{**row,'status':'SAFETY_OR_ACCOUNTING_STOP','rolled_back':True})
        raise D.IntegrityStop('Candidate tool was technically terminated')
    H.run(['python3',H.SKILL/'scripts/extract/extract_ppa.py',project,project/'reports/ppa.json'],
          env,project/'eval_arm.log',600)
    verdict=H.final_verdict(project,{**env,'R2G_VERIFICATION_PURPOSE':'repair'},project/'eval_arm.log')
    verdict=AV.attach_failure(project,env,verdict)
    known_native=bool(verdict.get('native_failure_receipt'))
    post=V.capture(project)
    row['verdict']=verdict
    F.record_attempt(project,env,row,action_id=entry['action_id'])
    if tracked:
        attempted=row['attempt_observation']
        if attempted['status']=='MEASURED_SIGNOFF':
            post=bind_verified_timing(project,post,verdict)
        row['step_assessment']=assess(previous,attempted)
        if previous.get('status')=='MEASURED_SIGNOFF':
            row['pre_setup_wns_ns']=previous.get('setup_wns')
            if prior_proof.get('config_sha256'):
                row['pre_config_sha256']=prior_proof['config_sha256']
        if previous.get('drc_counts') and attempted.get('drc_counts'):
            row['joint_drc_nonworse']=all(n<=previous['drc_counts'].get(rule,0)
                for rule,n in attempted['drc_counts'].items())
        # Compensation requires its own timing record even on a mixed verdict.
        change = row['step_assessment'].get('delta')
        if change and attempted.get('area_violations'):
            row['prior_timing_delta'] = {k: change[k] for k in ('setup_wns', 'setup_tns')}
    if bind_timing is not None:
        post=bind_timing(project,post,verdict)
    comparison=V.compare(pre,post,check)
    unverified=not known_native and bool(comparison['unknowns'] or (verdict.get('acceptance') or {}).get('unknown')
                    or (verdict.get('envelope') or {}).get('status')=='UNVERIFIED')
    if tracked and ((verdict.get('final_layout') and attempted['status']!='MEASURED_SIGNOFF')
                    or (current_verdict and current_verdict.get('final_layout') and
                        previous['status']!='MEASURED_SIGNOFF')):
        unverified=True
    if tracked and row['step_assessment']['effect'] in ('new_failure','setup_worse','drc_class_worsened'):
        comparison['regressions'].append(row['step_assessment']['effect'])
        comparison['gate']='regression'
    progress=target_progress(pre,post,check)
    partial_retained=False
    if partial_progress_from is not None and require_full_acceptance and not verdict.get('accepted'):
        partial=partial_policy.decide(before,partial_policy.measured_state(project,post,verdict),
                                      rc=rc,comparison=comparison,progress=progress,verdict=verdict)
        row['partial_continuation']=partial
        partial_retained=partial['retained']
    reject=bool(rc or comparison['regressions'] or unverified or (verdict.get('envelope') or {}).get('status')=='FAIL'
                or (require_full_acceptance and not (verdict.get('accepted') or partial_retained)))
    row.update(comparison=comparison,target_progress=progress,verdict=verdict,status='FAILED_NATIVE' if known_native else 'UNVERIFIED' if unverified else
               'REGRESSION' if comparison['regressions'] else 'FAILED' if reject else 'RETAINED')
    row['rolled_back']=reject
    if tracked and env.get('R2G_VERIFY_RESTORED_LAYOUT')=='1' and not unverified:
        from stage_priority import contrast
        feedback=contrast(project,previous,current_verdict,attempted,verdict)
        row['stage_feedback']=feedback
        T.event(H,project,'engineering_stage_feedback',dict(sequence=sequence,rolled_back=reject,
                forecast=row.get('area_forecast'),feedback=feedback))
    if tracked and reject and row.get('prior_timing_delta') and attempted.get('area_violations'):
        from trial_phases import measure
        phases=measure(project,row)
        if phases:
            row.update(pre_config_sha256=prior_proof['config_sha256'], trial_phases=phases)
    J.finish(project,entry,row,stage,component)
    if identity is not None and rc==0 and reject and not unverified and T.terminal_status(verdict)=='NOT_ACCEPTED':
        failed_executions[identity]=sequence
    if reject:
        T.restore(project,state,execution_changed=True)
        row['rolled_back']=True
    return row


def _check_native_state(project, env, proof):
    """Rebind the latest live run, including inputs, before a request or an edit."""
    live = T.partial_execution_proof(project,env=env,full_clean=proof.get('full_clean',False))
    if not live or live != proof:
        raise D.IntegrityStop('Active physical failure evidence changed')


def run(H,project,arm,env,key,initial,mark_engineer_restore,memory=None,*,prior_refused_tool=None):
    args=(H,project,arm,env,key,initial,mark_engineer_restore,memory,prior_refused_tool)
    if arm!='TM0' or not getattr(memory,'portfolio_policy',None):
        return _run(*args)
    from experience_audit import watch, VERSION as audit_version
    with watch(lambda kind,data:T.event(H,Path(project),kind,data)) as audit:
        report=_run(*args,audit=audit)
        report['experience_audit']=audit_version
        return report


def _run(H,project,arm,env,key,initial,mark_engineer_restore,memory,prior_refused_tool,audit=None):
    if arm not in D.ARMS:
        raise ValueError('Unregistered arm')
    if arm!='NB' and memory is None:
        raise D.IntegrityStop('Memory arm has no native policy adapter')
    from t2_tehm_local_capacity import VERSION as LOW_OVERHEAD_VERSION
    logic_policy=getattr(memory,'logic_only_policy',None) if arm=='TM0' else None
    if logic_policy is not None and logic_policy!=LOW_OVERHEAD_VERSION:
        raise D.IntegrityStop('Unregistered low-overhead prompt policy')
    cold_parity=logic_policy==LOW_OVERHEAD_VERSION
    paired_prompt=env.get('R2G_PAIRED_PROMPT')
    if paired_prompt is not None:
        from compact_engineer_request import PAIRED_PROMPT
        if paired_prompt!=PAIRED_PROMPT or arm not in ('NB','TM0'):
            raise D.IntegrityStop('Unregistered paired prompt')
    project=Path(project)
    manifest=json.loads(Path(env['R2G_TASK_MANIFEST']).read_text())
    gateway=D.OnlineGateway(H,project,key)
    public_tools=PublicTools(H,project,env)
    last_path=None
    transcript=[];records=[];last=initial;failed={};memory_exposed=False
    if prior_refused_tool is not None:
        # An already charged provider decision can stop before the tool ever
        # edits the project. The operator must bind the original receipt/ledger.
        decision,error=decode(prior_refused_tool.get('response'))
        if (arm!='NB' or gateway.remaining()!=2 or error or decision['operation']!='tool'
                or prior_refused_tool.get('sequence')!=1 or prior_refused_tool.get('execution')
                or prior_refused_tool.get('status')!='REJECTED_DECISION'
                or prior_refused_tool.get('reason')!='advertised_tool_lifecycle_blocked'):
            raise D.IntegrityStop('Invalid previously charged tool refusal')
        records.append(prior_refused_tool)
        transcript.extend([{'role':'assistant','content':prior_refused_tool['response']},
                           {'role':'user','content':json.dumps(F.history_row(prior_refused_tool),sort_keys=True)}])
    stop_reason='initially_accepted' if initial.get('accepted') else None
    generation_limit = getattr(memory, 'repair_request_limit', None) if memory is not None else None
    if generation_limit is not None and (type(generation_limit) is not int or generation_limit != 2):
        raise D.IntegrityStop('Unregistered matched repair-generation limit')
    delegation = getattr(memory,'engineering_delegation',None) if arm=='TM0' else None
    if delegation:
        from engineer_delegation import instruction, unpack
    portfolio_feedback = (arm == 'TM0' and env.get('R2G_INCREMENTAL_SIGNOFF') == '1'
                          and bool(getattr(memory, 'portfolio_policy', None)))
    if portfolio_feedback:
        from t2_agent_feedback import history_row, summarize
    else:
        history_row = F.history_row
    generation_requests = 0
    while not last.get('accepted'):
        recovered=T.recover_execution(H,project,env)
        if recovered is not None:
            if not T.repair_continuation_verified(recovered):
                raise D.IntegrityStop('Recovery is not verified')
            last=recovered
            if last.get('accepted'):stop_reason='accepted_after_recovery';break
        tracked = env.get('R2G_INCREMENTAL_SIGNOFF') == '1'
        step_inputs = {'current_verdict': last} if tracked else {}
        if not tracked and last.get('final_layout') and last.get('judged_run'):
            step_inputs['evidence_verdict'] = last
        if generation_limit is not None and generation_requests >= generation_limit:
            stop_reason = 'registered_repair_request_cap_reached'
            break
        if audit:
            audit.begin(len(records)+1,last)
        # Bind one observation before any local/selector/online consumer.
        repair_state=changed_path=None
        if tracked and last.get('final_layout'):
            from repair_context import capture
            from repair_context import path_change
            repair_state=capture(project,last)
            step_inputs['forecast_context']=repair_state
            changed_path=path_change(last_path,repair_state)
            if (repair_state.get('path') or {}).get('family'):
                last_path=repair_state
            T.event(H,project,'shared_repair_context',{'facts':repair_state['facts'],'binding':repair_state['proof']})
        if memory is not None:
            if hasattr(memory,'observe_current'):
                memory.observe_current(last)
            if hasattr(memory,'bind_repair_context'):
                memory.bind_repair_context(repair_state,last)
                if repair_state and getattr(memory,'dynamic_policy',None):
                    step_inputs['area_history']=memory.area_trials
                    if vars(memory).get('execution_book'):
                        step_inputs['execution_book']=memory.execution_book
        # Opt-in finite-choice selector; shares the episode's exact same gateway.
        if memory is not None and hasattr(memory, 'prepare_choice'):
            memory.prepare_choice(gateway)
        # Optional native deterministic reuse. Never insert the public catalogue.
        # The selected candidate is re-bound by its native executor before edits;
        # it receives the SAME verification/rollback boundary as model edits.
        if memory is not None and hasattr(memory,'native_action'):
            action=memory.native_action()
            if delegation and action is not None:
                delegation.cancel('native_route_selected')
            if action is not None:
                memory_exposed=True
                sequence=len(records)+1
                if hasattr(memory,'reserve_native'):
                    memory.reserve_native(sequence,action)
                trial_options=({'require_full_acceptance':True}
                               if getattr(memory,'require_native_acceptance',False) else {})
                if arm=='TM0' and getattr(memory,'partial_progress_policy',None)==P.VERSION:
                    if gateway.remaining()>0:
                        trial_options['partial_progress_from']=last
                if tracked and getattr(memory,'reference_progress_policy',None) and (
                        'A6_setup' in (last.get('acceptance') or {}).get('failed', [])):
                    trial_options.update(require_full_acceptance=True,partial_progress_from=last,
                                         partial_policy=memory.reference_progress_policy)
                result=execute_candidate(H,project,env,manifest,json.dumps(action),{},sequence,failed,
                                         native_apply=lambda:memory.apply_native(action),**step_inputs,**trial_options)
                memory.native_outcome(action,result)
                T.event(H,project,'memory_local_generation_bypass',{
                    'candidate':action['id'],'generation_requests_for_this_trial':0,
                    'online_requests_before':3-gateway.remaining(),
                    'flow_launched':result.get('flow_launched',False),
                    'rolled_back':result.get('rolled_back'),
                    'strict_accepted':bool((result.get('verdict') or {}).get('accepted')),
                    'status':result.get('status'),
                    'paired_requests_saved':'UNMEASURED; compare the registered control',
                    'cost_journal_ref':result.get('journal_ref')})
                row={'sequence':sequence,'status':result['status'],'native_memory':action,'execution':result}
                T.event(H,project,'repair_route',{'choice':'local_experience','arm':arm,
                    'candidate':action['id'],'model_requests_used':3-gateway.remaining(),
                    'evidence_authority':'native_candidate_gates; fresh target verification required'})
                if audit:audit.end(row)
                records.append(row);T.event(H,project,'memory_candidate',row)
                if not result['rolled_back'] and result.get('verdict'):last=result['verdict']
                transcript.append({'role':'user','content':json.dumps(history_row(row),sort_keys=True)})
                continue
        if delegation and delegation.pending:
            local=delegation.trial(execute_candidate,H,project,env,manifest,last,repair_state,len(records)+1,failed)
            if local:
                if audit:audit.end(local)
                records.append(local)
                T.event(H,project,'engineering_local_candidate',local)
                x=local['execution']
                if not x['rolled_back'] and x.get('verdict'):last=x['verdict']
                # Keep the evidence in the ledger and only compact feedback in conversation.
                transcript.append({'role':'user','content':json.dumps(history_row(local),sort_keys=True)})
                continue
        if gateway.remaining()==0:
            if audit:audit.abort_scan()
            stop_reason='online_allowance_spent';break
        observation=H.observation(project)
        if repair_state is not None:
            from repair_context import enrich
            enrich(observation,repair_state)
            if changed_path:
                observation['worst_path_change']=changed_path
        transition,transition_audit=F.feedback(project,env,records,last) if tracked else F.feedback(project,env,records)
        if transition is not None:
            observation['last_execution_transition']=transition
            T.event(H,project,'task_execution_transition',{'feedback':transition,'evidence':transition_audit})
        native_proof=last.get('partial_execution') or (last.get('native_failure_receipt') or {}).get('proof')
        observation.pop('engineering_physical_reference',None)
        observation.pop('current_physical_failure',None)
        if tracked and native_proof:
            _check_native_state(project,env,native_proof)
            physical,evidence=F.read_bound_failure(project,native_proof)
            if physical.get('status')=='MEASURED_NATIVE_FAILURE' and physical.get('error') in ('DPL-0036','GRT-0116','GRT-0232','GPL-0301'):
                observation['current_physical_failure']=physical
                T.event(H,project,'physical_failure_feedback',{'observation':physical,'evidence':evidence,
                        'automatic_execution':False})
        observation['task_contract']=T.public_task_contract(manifest)
        if tracked and (last.get('acceptance') or {}).get('failed') and 'A2_drc_full_deck' in last['acceptance']['failed']:
            observation['joint_repair']='Improve DRC or setup without worsening any DRC class, timing or limits. Recheck both.'
        observation['available_repair_actions']=[{**a,'source':'public_r2g'} for a in public_tools.discover()]
        if repair_state is not None:
            from repair_context import annotate_public_tools,area_preview
            preview=area_preview(repair_state,last)
            if preview:
                risks={str(a['set']['CORE_UTILIZATION']):a['core_area_risk']['estimated_growth_pct']
                       for a in observation['available_repair_actions'] if a.get('core_area_risk')}
                if risks:
                    preview['over_cap_targets_pct_to_growth_pct_including_manual_edits']=risks
                observation['utilization_area_preview']=preview
            annotate_public_tools(observation['available_repair_actions'],repair_state,last)
        if tracked:
            # A rejected trial can be the newest directory after rollback.
            # Use the envelope of the verified active state, not that directory.
            observation.pop('task_quality_feedback',None)
            if last.get('envelope') and last.get('judged_run'):
                from skill_observation import current_run
                if current_run(project,last):
                    observation['task_quality_feedback']=T.envelope_feedback(last['envelope'])
        else:
            runs=sorted((project/'backend').glob('RUN_*'))
            if runs:observation['task_quality_feedback']=T.envelope_feedback(E.envelope(manifest,project,runs[-1],env))
        observation['online_requests_remaining']=gateway.remaining()
        if env.get('R2G_RUN_BOUND_SIGNOFF')=='1':
            from skill_observation import add_observation
            add_observation(H,project,env,manifest,last,observation,records)
        if generation_limit is not None:
            observation['registered_repair_requests_remaining'] = generation_limit - generation_requests
        context=''
        if memory is not None:
            # The method must implement this policy boundary. An old PromptMemory
            # or a stub is intentionally not accepted as a complete native adapter.
            try:
                if (tracked and arm=='TM0' and native_proof and
                        getattr(memory,'route_history_enabled',False) is True):
                    context=memory.agent_context(observation,gateway,records=tuple(records))
                else:
                    context=memory.agent_context(observation,gateway)
            except D.OnlineAllowanceSpent:
                if audit:audit.end(interruption='online_allowance_spent')
                stop_reason='online_allowance_spent';break
            exposed=bool(context or getattr(memory,'offer',None) or observation.get('engineering_physical_reference')
                         or observation.get('public_engineering_reference'))
            if arm=='TM0' and (exposed or memory_exposed or not cold_parity):
                observation['experience_mode']='experience_assisted' if exposed else 'no_experience'
                if not exposed:
                    observation['experience_instruction']=(
                        'Solve independently from current reports and task-local feedback. '
                        'Do not persist with prior cross-task advice. All common tools remain available.')
        else:
            exposed=False
        # Summarize only after tool selection and binding, on follow-up requests.
        if portfolio_feedback and records:
            observation['repair_progress'] = summarize(observation, records)
        if arm=='TM0' and cold_parity:
            T.event(H,project,'memory_prompt_mode',{
                'version':LOW_OVERHEAD_VERSION,
                'mode':'experience_assisted' if exposed else 'withdrawn_after_exposure' if memory_exposed else
                       'task_feedback_only' if portfolio_feedback and records else 'baseline_equivalent',
                'current_context_present':exposed,'prior_memory_exposure':memory_exposed,
                'extra_model_requests':0})
        if exposed:memory_exposed=True
        economy = arm=='TM0' and getattr(memory,'portfolio_policy',None)=='portfolio-v14'
        if economy or paired_prompt or (arm=='TM0' and getattr(memory,'portfolio_policy',None) in (
                'portfolio-v6','portfolio-v7','portfolio-v8','portfolio-v9','portfolio-v10','portfolio-v11','portfolio-v12','portfolio-v13')):
            from compact_engineer_request import messages as compact_messages
            messages=compact_messages(H.CFG['platform'],observation,transcript,context,economy=economy,
                bound_routing=bool(paired_prompt and manifest.get('routing_policy')=='explicit-hook-v1'
                                   and env.get('R2G_ROUTE_POLICY')=='explicit-hook-v1'))
        else:
            messages=[{'role':'system','content':instructions(H,H.CFG['platform'],manifest)},*transcript,
                      {'role':'user','content':'Current evidence:\n'+json.dumps(observation,sort_keys=True,separators=(',',':'))+
                       ('\nSelected historical memory:\n'+context if context else '')}]
        stdcell=manifest.get('area',{}).get('stdcell',{})
        if stdcell.get('max_rel_increase') is None and 'soft_rel_increase' in stdcell:
            messages[0]['content'] += (' Standard-cell area has no hard growth cap. Its soft growth target is '
                f"{100*stdcell['soft_rel_increase']:g}% relative to initial floorplan; minimize area while "
                'closing signoff. Exceeding this target alone is permissible. Core/die caps and all signoff checks remain mandatory.')
        reference = bool(getattr(memory,'parameterized_reference',False) and getattr(memory,'offer',None))
        # No consent API or cross-task instructions on an independent turn.
        can_delegate = bool(delegation and delegation.left and
                            (reference or not getattr(memory,'dynamic_policy',None)))
        if can_delegate and economy:
            from compact_engineer_request import delegation_help
            messages[0]['content']+=delegation_help(delegation.left)
        elif can_delegate:
            messages[0]['content']+=instruction(delegation.left)
            if getattr(memory,'portfolio_policy',None):
                from portfolio_card import HELP
                messages[0]['content']+=HELP
        if reference:
            messages[0]['content'] += REFERENCE_HELP
        if generation_limit is not None:
            messages[0]['content'] += (' This registered DEV comparison permits at most TWO repair-generation requests, '
                'including malformed or stop responses. A helper decision, if any, is an additional charged request '
                'within the THREE total online requests. Read registered_repair_requests_remaining.')
        sequence=len(records)+1
        T.event(H,project,'repair_route',{'choice':'online_llm','arm':arm,
            'reason':'agent chooses next operation; historical advice is optional and adaptable',
            'experience_present':exposed,
            'requests_remaining':gateway.remaining()})
        try:
            if arm=='ADAMEM':
                # Native three-stage decision, using exactly the SAME gateway.
                # All other arms retain the existing single-decision boundary.
                content,usage=memory.decide(messages,gateway,project/f'agent-decision-{sequence}')
            else:
                generation_requests += 1
                content,usage=gateway.call(messages,project/f'agent-decision-{sequence}',
                                           purpose='planning',candidate_generating=True)
        except D.OnlineAllowanceSpent:
            if audit:audit.end(interruption='online_allowance_spent')
            stop_reason='online_allowance_spent';break
        if memory is not None and hasattr(memory,'consume'):
            memory.consume(messages,project/f'agent-decision-{sequence}')
            if audit:audit.step.consumed=True
        offered=memory.offer if delegation else None
        goal=None
        payload=content
        if can_delegate and getattr(memory,'portfolio_policy',None):
            from portfolio_card import parse_goal
            payload,goal=parse_goal(content)
        payload,consent=unpack(payload) if can_delegate else (content,0)
        decision,error=decode(payload,reference=reference)
        if tracked and native_proof and not error and decision['operation']!='stop':
            _check_native_state(project,env,native_proof)
        if not error and repair_state and repair_state['proof'].get('run') and decision['operation']!='stop':
            if capture(project,last)!=repair_state:
                raise D.IntegrityStop('Active repair evidence changed during model request')
        row={'sequence':sequence,'usage':usage,'response':content,'decision':decision}
        if not error and decision['operation']=='tool':
            requested=decision['arguments']['tool_id']
            resolved=resolve_tool_id(requested,observation['available_repair_actions'])
            if resolved is None:
                error='tool_id_not_offered_for_current_state'
            elif resolved!=requested:
                row['tool_resolution']={'requested':requested,'tool_id':resolved,'basis':'unique_current_menu_name'}
                decision['arguments']['tool_id']=resolved
                T.event(H,project,'tool_name_resolved',{'sequence':sequence,**row['tool_resolution']})
        if not error and reference and getattr(memory,'portfolio_policy',None):
            offered=memory.focus(decision)
            if goal:row['local_goal']=goal
        if not error and reference:
            args=decision['arguments']
            if 'overrides' in args and not memory.has_reference_tool(args['tool_id']):
                error='overrides_require_current_engineering_reference'
            if 'decline_tool_id' in args:
                declined=resolve_tool_id(args['decline_tool_id'],observation['available_repair_actions'])
                if declined and declined in getattr(memory,'offers',{}):
                    memory.offer=memory.offers[declined]
                if not declined or not memory.has_reference_tool(declined):
                    error='decline_requires_current_engineering_reference'
                else:
                    memory.decline_reference(declined,sequence)
                    row['declined_tool_id']=declined
                    if getattr(memory,'portfolio_policy',None):
                        row['declined_identity']=memory.offers[declined]['identity']
                        if offered and offered['tool_id']!=declined:memory.offer=offered
                    del args['decline_tool_id']
        if reference and getattr(memory,'portfolio_policy',None) in ('portfolio-v7','portfolio-v8','portfolio-v9','portfolio-v10','portfolio-v11','portfolio-v12','portfolio-v13','portfolio-v14') and hasattr(memory,'log_choices'):
            memory.log_choices(row,error)
        transcript.append({'role':'assistant','content':content})
        if error:
            row.update(status='REJECTED_DECISION',reason=error)
        elif decision['operation']=='stop':
            row.update(status='AGENT_STOP',reason=decision['arguments']['reason'])
            if audit:audit.end(row)
            records.append(row);T.event(H,project,'agent_decision',row)
            stop_reason='agent_stop';break
        elif decision['operation']=='catalogue':
            T.event(H,project,'repair_route',{'choice':'deterministic_tool','arm':arm,'tool':'catalogue'})
            T.event(H,project,'agent_tool_selected',{'sequence':sequence,'tool':'catalogue','arm':arm})
            clean=dict(env)
            for name in ('TEHM_DB','TEHM_ARTIFACTS_ROOT','R2G_RECIPE_FILE','R2G_TEHM_V2_POLICY','R2G_TEHM_PRIORITY_FILE'):
                clean.pop(name,None)
            clean.update(R2G_MEMORY_BACKEND='none',R2G_BUDGET_COMPONENT='catalogue',
                         R2G_ENGINEER_TIMEOUT_S='28800')
            sys.path.insert(0,str(H.SKILL/'knowledge'))
            import result_vector as V
            pre=V.capture(project);target=AV.task_failure(H,project)[0]
            last=H.run_engineer(project,'NB',clean)
            if last.get('loop_rc') in (75,76,-9,124,137):
                T.event(H,project,'agent_tool_technical_stop',{'tool':'catalogue','loop_rc':last['loop_rc']})
                raise D.IntegrityStop('Catalogue tool exceeded a safety/accounting boundary')
            T.raise_on_technical_failure(project)
            mark_engineer_restore(project)
            restored=T.recover_execution(H,project,clean)
            if restored is not None:
                if not T.repair_continuation_verified(restored):raise D.IntegrityStop('Catalogue recovery unverified')
                last=restored
            row.update(status='CATALOGUE_RETURNED',verdict=last,
                       target_progress=target_progress(pre,V.capture(project),target))
        elif decision['operation']=='tool':
            ident=decision['arguments']['tool_id']
            if (memory is not None and hasattr(memory,'has_reference_tool')
                    and memory.has_reference_tool(ident)):
                T.event(H,project,'repair_route',{'choice':'experience_assisted_online',
                    'arm':arm,'tool':ident,'strict_checked_trial':True})
                policy=getattr(memory,'reference_progress_policy',None)
                continuation=({'partial_progress_from':last,'partial_policy':policy} if policy else {})
                def apply_reference():
                    changes=decision['arguments'].get('overrides')
                    if changes is None:
                        return memory.apply_reference_tool(ident)
                    return memory.apply_reference_tool(ident,changes,usage.get('repair_turn_id'))
                result=execute_candidate(H,project,env,manifest,json.dumps(decision['arguments']),usage,
                    sequence,failed,native_apply=apply_reference,
                    component='memory',require_full_acceptance=True,**continuation,**step_inputs)
                T.event(H,project,'repair_candidate',result)
                row.update(status=result['status'],execution=result)
                if not result['rolled_back'] and result.get('verdict'):last=result['verdict']
            elif ident not in public_tools.offered:
                row.update(status='REJECTED_DECISION',reason='tool_id_not_offered_for_current_state')
            else:
                T.event(H,project,'repair_route',{'choice':'deterministic_tool','arm':arm,'tool':ident})
                result=execute_candidate(H,project,env,manifest,json.dumps(decision['arguments']),usage,
                    sequence,failed,native_apply=lambda:public_tools.apply(ident),component='catalogue',**step_inputs)
                T.event(H,project,'repair_candidate',result)
                row.update(status=result['status'],execution=result)
                if not result['rolled_back'] and result.get('verdict'):last=result['verdict']
        else:
            T.event(H,project,'agent_tool_selected',{'sequence':sequence,'tool':'repair','arm':arm})
            if memory is not None and hasattr(memory,'uses_offer') and memory.uses_offer(decision):
                step_inputs.update(partial_policy=memory.reference_progress_policy,partial_progress_from=last,
                                   require_full_acceptance=True)
            result=execute_candidate(H,project,env,manifest,json.dumps(decision['arguments']),usage,sequence,failed,
                                     **step_inputs)
            T.event(H,project,'repair_candidate',result)
            row.update(status=result['status'],execution=result)
            if not result['rolled_back'] and result.get('verdict'):last=result['verdict']
        if delegation:
            delegation.observe_online(row,consent,offered)
        if memory is not None and hasattr(memory,'observe_decision'):
            memory.observe_decision(row)
        if audit:audit.end(row)
        records.append(row);T.event(H,project,'agent_decision',row)
        # Preserve task-local feedback; no external-memory writeback occurs here.
        transcript.append({'role':'user','content':json.dumps(history_row(row),sort_keys=True)})
    return {'decisions':records,'stop_reason':stop_reason or 'accepted','last':last,
            'scheduler':D.VERSION,'online_request_cap':3}
