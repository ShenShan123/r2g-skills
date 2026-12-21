"""Decision-local observations only. No calls to providers, EDA, or memory writers."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

VERSION = 'tehm-omissions-v1'
ACTIVE = ContextVar('tehm_omissions', default=None)
current = ACTIVE.get


def move(stage, edits):
    if not stage or not edits:
        return None
    from engineer_options import key
    return key(stage, edits)


def operation(option):
    args = (option.get('proposed_operation') or {}).get('arguments') or {}
    return move(args.get('rerun_from'), args.get('set'))


class Round:
    def __init__(self, sequence, run):
        self.sequence, self.run = sequence, run
        self.items = {}
        self.channels = dict(native='not_checked', engineer='not_checked', reference='not_checked')
        self.collecting = False
        self.history = None
        self.reference_rendered = False
        self.notes = set()
        self.reference_ids = set()
        self.tools = {}
        self.edits = {}
        self.consumed = False
        self.goal = None

    def add(self, kind, ident, action=None):
        # Count the same candidate once across repeated lookups and pre-edit rebinding.
        token = (kind, ident, action) if kind == 'engineer' else (kind, ident)
        item = self.items.setdefault(token, dict(kind=kind, id=ident, action=action,
                                                local_eligible=False, trial_candidate=False))
        if action:
            item['action'] = action
        return item

    def signature_support(self, inputs):
        """Descriptive coverage in this task's evidence view, never authority."""
        from t2_tehm_execution_policy import whole_task_config_witness
        state = (inputs['plan'].get('tehm_v2') or {}).get('state') or {}
        signature = state.get('signature')
        if not signature or not isinstance(inputs.get('units'), (list, tuple)):
            return
        units = {u['unit_id']: u for u in inputs['units'] if u.get('unit_id')
                 and u.get('source_eligible')
                 and (u.get('shared_label') or {}).get('signature') == signature}
        self.history = dict(signature=signature, matching_units=len(units),
            admitted=sum(u['shared_label'].get('admitted') is True for u in units.values()),
            whole_task_witnesses=sum(whole_task_config_witness(u) for u in units.values()))

    def native_plan(self, plan):
        if not plan:
            self.notes.add('no_native_plan')
            return
        self.channels['native'] = 'checked'
        for c in plan.get('strategies') or []:
            if str(c.get('source','')).startswith('tehm'):
                self.add('native', c['id'], move(c.get('rerun_from'), c.get('config_edits')))
        for d in (plan.get('tehm_v2') or {}).get('decisions', []):
            if d.get('memory') and d.get('id'):
                item = self.add('native', d['id'])
                if d.get('deferred'):
                    item['deferred']=True
                if d.get('decision')=='rejected':
                    item['filter'] = d.get('mechanism') or 'native_deferred'
                    item['detail'] = d.get('reason')

    def native_result(self, decision, enabled=True):
        self.notes.add(decision['reason'])
        self.channels['native']='checked'
        for d in decision.get('examined', []):
            if d.get('reason')=='replicated_verified_procedure_trial':
                if decision['reason']=='current_task_contract_rejects_local_action':
                    self.add('native',d['id'])['filter']=decision['reason']
            else:
                self.add('native',d['id']).setdefault('filter',d['reason'])
        for d in decision.get('dynamic_deferrals', []):
            self.add('native',d['id'])['filter'] = d['reason']
        if decision.get('deferred_candidate'):
            self.add('native',decision['deferred_candidate'])['filter'] = decision['reason']
        action=decision.get('candidate')
        if action:
            item=self.add('native',action['id'],move(action.get('rerun_from'),action.get('config_edits')))
            item.pop('filter',None)
            item['local_eligible']=True
            if not enabled:
                item['filter']='local_execution_disabled'

    def remaining_local(self, memory, inputs, remaining, top_id):
        """Shadow-check the tail after first-fit, never invoking the stateful selector."""
        from t2_tehm_flexible_policy import choose
        from t2a_envelope import check_config
        from repair_context import local_block
        base=memory.base
        winner_seen=False
        for candidate in remaining:
            if candidate['id']==top_id:
                winner_seen=True
                continue
            if not winner_seen or not str(candidate.get('source','')).startswith('tehm'):
                continue
            item=self.add('native',candidate['id'])
            if item.get('filter'):
                continue
            plan={**inputs['plan'],'strategies':[candidate]}
            try:
                d=choose(**{**inputs,'plan':plan},blocked=base.blocked_families)
                if not d.get('candidate'):
                    item['filter']=next((x['reason'] for x in d['examined']),d['reason'])
                    continue
                reason=memory.local_deferral(d,inputs,inspect_only=True)
                edits=candidate['config_edits']
                reason=reason or local_block(base.repair_context,edits)
                if not reason:
                    cfg={k:v for k,v in {**inputs['cfg'],**edits}.items() if v!='<unset>'}
                    if not check_config(memory.manifest,cfg,project=base.project,env=base.env)['ok']:
                        reason='current_task_contract_rejects_local_action'
                if reason:
                    item['filter']=reason
                else:
                    item.update(local_eligible=True,filter='lower_native_priority')
            except (KeyError,ValueError,OSError,TypeError,AttributeError) as exc:
                item['inspection_error']=type(exc).__name__

    def engineer(self, o):
        return self.add('engineer',o['id'],operation(o))

    def inventory(self, options, trials, tried, shown):
        self.channels['engineer']='checked'
        for o in [*options,*trials]:
            item=self.engineer(o)
            item['trial_candidate']=bool(item['action'] and o.get('authority')=='optional_reference')
            if item['action'] in tried or o.get('advisory_move') in tried:
                item['filter']='already_tried'
            elif not item['action']:
                item['filter']='already_shown' if o['id'] in shown else 'advice_only'

    def rank(self, pool, rows, menu, goal, allowed):
        self.goal=goal
        for o,_,_ in pool:
            if goal and not allowed(o):
                binding=o.get('_binding',{})
                review=binding.get('residual',{}).get('review_only')
                self.engineer(o)['filter']=('weak_area_response_needs_review'
                    if review and goal=='area_recovery' else 'outside_authorized_goal')
            else:
                self.engineer(o).setdefault('filter','duplicate_action')
        for o,score,_ in rows:
            item=self.engineer(o)
            item['score']=score
            item['filter']='nonpositive_score' if score<=0 else 'outside_shortlist'
        for o in menu:
            self.engineer(o).pop('filter',None)

    def offer(self, o, tool):
        item=self.engineer(o)
        item.pop('filter',None)
        item['tool_id']=tool
        self.tools[tool]=item
        self.edits[tool]=dict(o['proposed_operation']['arguments']['set'])

    def outcome(self, row=None, interruption=None):
        from adaptive_repair import executed_move
        row=row or {}
        x=row.get('execution') or {}
        args=(row.get('decision') or {}).get('arguments') or {}
        selected=None
        if self.consumed:
            for item in self.items.values():
                if item.get('advisory_only'):
                    item['shown']=True
        if row.get('native_memory'):
            self.notes.add('native_selected')
            action=row['native_memory']
            selected=self.add('native',action['id'],move(action.get('rerun_from'),action.get('config_edits')))
            selected.pop('filter',None)
            selected['local_eligible']=True
            selected['choice']='local'
        elif 'delegated_by' in row:
            selected=self.tools.get(args.get('tool_id'))
            if selected:
                selected['choice']='delegated'
        elif self.consumed:
            for tool,item in self.tools.items():
                item['shown']=True
                if interruption or row.get('status')=='REJECTED_DECISION':
                    item['choice']='unresolved'
                elif row.get('declined_tool_id')==tool:
                    item['choice']='declined'
                elif args.get('tool_id')==tool:
                    selected=item
                    item['choice']='adapted_tool' if args.get('overrides') else 'model_tool'
                elif self.edits[tool] and all(k in (args.get('set') or {}) and
                        str(args['set'][k])==str(v) for k,v in self.edits[tool].items()):
                    item['choice']='model_matching_edit'
                else:
                    item['choice']='not_selected'
        actual=executed_move(x)
        launched=x.get('flow_launched') is True
        if selected:
            selected.update(launched=launched,actual=actual,reason=x.get('reason'))
            if launched:
                selected['relation']=('UNKNOWN' if not actual or not selected['action'] else
                                      'exact' if actual==selected['action'] else 'adapted')
        items=list(self.items.values())
        for item in items:
            if item.get('local_eligible') and item is not selected:
                item.setdefault('filter','lower_native_priority')
            if item['kind']=='native' and not item['local_eligible'] and not item.get('filter'):
                item['unchecked']=True
            if actual and item['action']==actual and item is not selected:
                item['edit_overlap_only']=True
                if item.get('choice')=='not_selected' and selected is None:
                    item['choice']='model_matching_edit'
        executed=bool(selected and launched)
        v=x.get('verdict') or {}
        obs=x.get('attempt_observation') or {}
        measured=(executed and x.get('flow_rc')==0 and x.get('rolled_back') is False
                  and x.get('status')=='RETAINED' and not v.get('technical_signoff')
                  and obs.get('status')=='MEASURED_SIGNOFF' and obs.get('run')
                  and obs['run']==v.get('judged_run'))
        passed=bool(measured and v.get('accepted') is True and not obs.get('failed_checks')
                    and not obs.get('area_violations') and not obs.get('unknown_checks'))
        partial=x.get('partial_continuation') or {}
        effect=(x.get('step_assessment') or {}).get('effect')
        improved=bool(passed or (measured and partial.get('retained') is True
                      and partial.get('post_run')==obs.get('run') and self.run
                      and partial.get('pre_run')==self.run and not partial.get('deteriorated_metrics')
                      and (partial.get('drc_advanced') is True
                           or effect in ('setup_improved','checks_cleared') or
                           partial.get('setup_advanced') is True or partial.get('cleared_checks'))))
        filters=Counter(i['filter'] for i in items if i.get('filter'))
        counts=dict(retrieved=len(items),local_eligible=sum(i['local_eligible'] for i in items),
            reference_candidates=sum(i['trial_candidate'] for i in items),
            unchecked=sum(bool(i.get('unchecked')) for i in items),
            filtered=sum(filters.values()),shown=sum(bool(i.get('shown')) for i in items),
            reference_hits=len(self.reference_ids),
            reference_shown=int(self.consumed and self.reference_rendered),
            menu=sum(bool(i.get('tool_id')) for i in items),
            matching_edit_only=sum(i.get('choice')=='model_matching_edit' for i in items),
            selected=int(selected is not None),
            declined=sum(i.get('choice')=='declined' for i in items),
            not_selected=sum(i.get('choice')=='not_selected' for i in items),
            uncertain_execution=int(bool(interruption)),
            unverified=int(bool(executed and not measured and x.get('rolled_back') is not True)),
            executed=int(executed),improved=int(improved),step_accepted=int(passed),
            rolled_back=int(executed and x.get('rolled_back') is True))
        return dict(version=VERSION,sequence=self.sequence,run=self.run,goal=self.goal,
            channels=self.channels,history=self.history,notes=sorted(self.notes),reference_ids=sorted(self.reference_ids),
            candidates=items,counts=counts,filters=dict(filters),interrupted=interruption,
            status=row.get('status'),effect=effect,attempt_run=obs.get('run'),
            tool_id=args.get('tool_id'),origin=row.get('delegated_by'),accepted_run=obs.get('run') if passed else None,
            write_back=False,causal_use='UNKNOWN')


class Audit:
    def __init__(self, emit):
        self.emit=emit
        self.step=None

    def begin(self, sequence, verdict):
        self.step=Round(sequence,verdict.get('judged_run'))
        ACTIVE.set(self.step)

    def abort_scan(self):
        # Native lookup may run again after the last model turn. No new repair.
        self.step.notes.add('online_allowance_spent')
        self.emit('experience_scan_only',self.step.outcome())
        self.step=None
        ACTIVE.set(None)

    def end(self, row=None, interruption=None):
        if self.step is None:
            return
        step,self.step=self.step,None
        ACTIVE.set(None)
        self.emit('experience_omission',step.outcome(row,interruption))


@contextmanager
def watch(emit):
    audit=Audit(emit)
    reset=ACTIVE.set(None)
    try:
        yield audit
    except Exception as exc:
        audit.end(interruption=type(exc).__name__)
        raise
    finally:
        ACTIVE.reset(reset)


def summarize(events, receipt):
    """Credit only the actual repair run verified at the episode boundary."""
    turns=[e for e in events if e.get('type')=='experience_omission' and e.get('version')==VERSION]
    agent=receipt.get('agent_run') or {}
    if not turns:
        if agent.get('experience_audit')==VERSION and agent.get('decisions'):
            return dict(version=VERSION,complete=False,reason='missing_decision_events',
                        counts=None,rounds=[],filters={})
        return None
    observed=receipt.get('final_observation') or {}
    final=receipt.get('final') or {}
    status=receipt.get('status')
    decisions=agent.get('decisions',[])
    complete=(status in ('ACCEPTED','NOT_ACCEPTED') and observed.get('status')=='MEASURED_SIGNOFF'
              and observed.get('run') and observed['run']==final.get('judged_run')
              and final.get('accepted') is (status=='ACCEPTED')
              and not final.get('technical_signoff')
              and (status!='ACCEPTED' or not any(observed.get(k) for k in
                   ('failed_checks','unknown_checks','area_violations')))
              and not any(t['interrupted'] for t in turns)
              and [t['sequence'] for t in turns]==list(range(1,len(turns)+1))
              and [(t['sequence'], t.get('status')) for t in turns] ==
                  [(d.get('sequence'), d.get('status')) for d in decisions])
    totals=Counter()
    reasons=Counter()
    rows=[]
    for i,t in enumerate(turns):
        counts=dict(t['counts'])
        counts['final_accepted']=int(i==len(turns)-1 and status=='ACCEPTED' and
                t['accepted_run']==observed.get('run')) if complete else 'UNKNOWN'
        totals.update(t['counts'])
        reasons.update(t['filters'])
        rows.append(dict(sequence=t['sequence'],run=t.get('run'),counts=counts,filters=t['filters'],
                         channels=t['channels'],history=t.get('history'),notes=t['notes'],interrupted=t['interrupted']))
    totals['final_accepted']=rows[-1]['counts']['final_accepted']
    return dict(version=VERSION,complete=bool(complete),counts=dict(totals),filters=dict(reasons),
                rounds=rows,unit='candidate per decision',causal_use='UNKNOWN')
