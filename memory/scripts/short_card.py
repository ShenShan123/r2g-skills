"""Run the gated native selector and present at most one additional engineering option."""
from hashlib import sha256
import json
from pathlib import Path

from engineer_memory import EngineerMemory, apply_bound_edit
from engineer_options import candidates, key, reference_option, reference_stage, select_next
from t2_agent_dispatch import IntegrityStop
from t2_agent_tools import valid_overrides
from t2_tehm_agent_memory import digest
import short_card_progress
import t2a_envelope as envelope


class ShortCard(EngineerMemory):
    parameterized_reference = True
    reference_progress_policy = short_card_progress

    def __init__(self, base, adder_evidence):
        super().__init__(base)
        self.adder_evidence = adder_evidence
        self.reference_friction = {}
        self.declined = set()
        self.area_trials = []
        self.retained_runs = set()
        self.kept_steps = {}
        self.advice_shown = set()
        self.advisory = None
        self.bypasses = {}
        self.native_reference = False

        self.path_family = None
        self.path_trials = {}
        self.abstain = False

    def bind_repair_context(self,context,verdict):
        self.base.bind_repair_context(context,verdict)
        self.offer = self.advisory = self.request_receipt = None
        self.cached = self.selection = self.forced = None
        self.native_reference = self.abstain = False
        family=((context or {}).get('path') or {}).get('family')
        if not family or family==self.path_family or not self.signoff_tag():
            return
        if self.path_family:
            self.event('engineering_path_reassessed',{'from':self.path_family,
                       'to':family,'run':self.signoff_tag()})
            self.path_trials[self.path_family]=(self.reference_attempted,self.advice_shown,self.area_trials)
            self.reference_attempted,self.advice_shown,self.area_trials=self.path_trials.get(family,(set(),set(),[]))
        self.path_family=family

    def diagnose(self, apply=None):
        plan = super().diagnose(apply)
        if not plan or apply is not None:
            return plan
        from experience_audit import current
        audit=current() if not getattr(self,'bound_selection',None) else None
        if audit:audit.native_plan(plan)
        remaining = []
        for candidate in plan.get('strategies') or []:
            move = key(candidate.get('rerun_from'),candidate.get('config_edits') or {}, manifest=self.manifest)
            if move in self.reference_attempted:
                if audit and str(candidate.get('source','')).startswith('tehm'):
                    audit.add('native',candidate['id'])['filter']='already_tried'
                self.event('engineering_repeat_withdrawn', {'id':candidate['id']})
                continue
            remaining.append(candidate)
        return {**plan,'strategies':remaining}

    def presentation_key(self, move):
        # Local to this episode and measured state, independent of design names.
        proof=(getattr(self.base,'repair_context',None) or {}).get('proof')
        cfg=(self.base.project/'constraints/config.mk').read_text()
        return digest([self.require_signoff_tag(),proof,cfg,move])

    def presentations(self, options):
        """Only control what is suggested. Never change native authority."""
        declined=getattr(self,'declined',set())
        friction=getattr(self,'reference_friction',{})
        for option in options:
            args=option.get('proposed_operation',{}).get('arguments')
            if args and (declined or friction):
                identity=self.presentation_key(key(args['rerun_from'],args['set']))
                if identity in declined:
                    from experience_audit import current
                    if current() and current().collecting:current().engineer(option)['filter']='previously_declined'
                    continue
                count=friction.get(identity,0)
                if count:
                    option={**option,'_preflight_count':count}
            yield option

    def decline_reference(self, tool_id, sequence):
        if not self.has_reference_tool(tool_id):
            raise IntegrityStop('No live reference to decline')
        self.declined.add(self.offer['state_key'])
        self.event('engineering_reference_declined',{'tool_id':tool_id,'sequence':sequence,
            'skill':self.offer['card']['id'],'effect':'UNKNOWN','write_back':False})
        self.offer=None

    def next_option(self, *, record=False):
        from experience_audit import current
        audit=current() if record else None
        if current():current().collecting=record
        run = self.signoff_tag()
        if not run:
            if audit:
                audit.channels['engineer']='no_bound_signoff'
            return None
        if self.no_memory() or self.base.procedure_route_blocked():
            if audit:
                audit.channels['engineer']='disabled_or_unbound' if self.no_memory() else 'router_veto_or_abstention'
            return None
        options = list(candidates(self.base.project, self.manifest, self.last, history=self.adder_evidence))
        from trial_phases import compensation,structure_seed
        alternatives = [compensation(self.base.project,self.manifest,self.last,options,x)
                        for x in self.area_trials]
        from engineer_trials import trials
        combos=[(a,x['trial_phases']) for a,x in zip(alternatives,self.area_trials) if a]
        # Keep the compensation pool separate: the top raw GPL score must
        # not crowd out an unrelated, evidence-backed fallback.
        placement_options=[a for a,_ in combos]
        # Geometry failures may require new synthesis even when no GPL
        # compensation is valid. Do not grant placement actions from a seed.
        for a,x in zip(alternatives,self.area_trials):
            if a is None:
                parents=options
                if hasattr(self,'composite_parent'):
                    parent=self.composite_parent(options,x)
                    if parent:
                        parents=[*options,parent]
                seed=structure_seed(self.base.project,self.manifest,self.last,parents,x)
                if seed:
                    combos.append((seed,x['trial_phases']))
        # Recheck both the new run and prior ownership on each lookup, including
        # the lookup immediately before an offered action would be executed.
        from continuity import rebound
        link=rebound(self.base.project,self.last,self.kept_steps)
        retained=self.retained_runs.copy()
        if link:
            retained.add(link['run'])
            if record:
                self.event('engineering_progress_revalidated',link)
        trial_options=list(trials(self.base.project,self.manifest,getattr(self.base,'repair_context',None),
                                  combos,retained,**({'adaptive':True} if getattr(type(self),'dynamic_policy',None) else {})))
        trial_options.extend(placement_options)
        if hasattr(self,'add_trials'):
            trial_options.extend(self.add_trials(combos))
        if link:
            for opt in trial_options:
                opt['_binding']={**opt['_binding'],'recovery':link}
        options = [reference_option(o, self.manifest) for o in options]
        offered=list(self.presentations(options))
        if hasattr(self,'coupled_trial') and not combos:
            eligible=[o for o in offered if o['id']=='sky130hd_adder_mapping' and
                      o.get('proposed_operation') and not self.unavailable_reference(
                          key(o['proposed_operation']['arguments']['rerun_from'],
                              o['proposed_operation']['arguments']['set']))]
            extra=self.coupled_trial(eligible)
            if extra:
                trial_options.append(extra)
        trial_options = [reference_option(o, self.manifest) for o in trial_options]
        if audit:audit.inventory(options,trial_options,self.reference_attempted,self.advice_shown)
        untried=[o for o in trial_options if key(o['proposed_operation']['arguments']['rerun_from'],
              o['proposed_operation']['arguments']['set']) not in self.reference_attempted]
        # Form related options before filtering. A declined parent must
        # not suppress different compensations or public repair operations.
        untried=list(self.presentations(untried))
        def log(rows):
            setup=(getattr(self.base,'repair_context',None) or {}).get('setup')
            self.abstain=bool(options or setup) and not any(r['evidence_backed'] for r in rows)
            if self.abstain and not untried:
                self.event('engineering_skill_abstained',{'run':run,
                    'reason':'no_supported_gain' if rows else ('already_attempted_or_shown' if options else 'no_applicable_reference')})
            self.event('engineering_skill_ranking', {'run':run, 'candidates':rows})
        selected=select_next(offered,self.reference_attempted,self.advice_shown,log=log if record else None)
        from trial_selection import choose, describe, rank
        context = getattr(self.base, 'repair_context', None)
        if hasattr(self, 'compare'):
            ranked = rank(untried, context)
            ranking = [dict(id=option['id'], **score) for option, score in ranked]
            choice = self.compare(offered, ranked, record)
        else:
            choice, ranking = choose(untried, selected, context)
        if record and ranking:
            self.event('engineering_trial_ranking',{'run':run,
                'candidates':ranking,'selected':choice['id'] if choice else None,
                'gain':'UNKNOWN','automatic_execution':False})
        if choice is None:
            if getattr(self,'dynamic_policy',None) and not self.engineering_delegation.pending:
                from adaptive_repair import explore
                advice=explore(untried,self.base.repair_context,self.advice_shown)
                if advice:
                    move=advice.pop('exposure_key')
                    if audit:
                        for item in audit.items.values():
                            if item['kind']=='engineer' and item['action']==move:
                                item.pop('filter',None)
                                item['advisory_only']=True
                    if record:
                        self.event('engineering_uncertain_advice',dict(skill=advice['id'],
                            move=move,automatic_execution=False,delegable=False,write_back=False))
                    return advice
            if ranking:
                self.abstain=True
                if record:
                    resize=[r for r in ranking if r['target']=='resize']
                    reason=('no_bound_goal_candidate' if getattr(getattr(self,'engineering_delegation',None),'goal',None)
                            else 'insufficient_area_compensation' if any(r.get('area') for r in resize)
                            else 'unknown_area_support' if resize else 'no_supported_gain')
                    self.event('engineering_skill_abstained',{'run':run,
                               'reason':reason,'route':'no_experience_online'})
            return None
        self.abstain=False
        if record and choice.get('test_only'):
            self.event('engineering_trial_reference',{'run':run,
                'eligible':[o['id'] for o in untried],'selected':choice['id'],
                'gain':'UNKNOWN','automatic_execution':False})
        return choice if hasattr(self,'compare') else describe(choice)

    def no_memory(self):
        ctx = getattr(self.base, 'repair_context', None)
        return (self.base.experience_disabled or (self.selection and self.selection.mode=='NO_MEMORY')
                or (ctx is not None and not ctx['proof'].get('run')))

    def record_bypass(self, row, result):
        """Record what the agent passed over, without grading an untested action."""
        skill = self.offer['card']['id']
        self.bypasses[skill] = self.bypasses.get(skill,0)+1
        self.event('engineering_skill_bypass',{'sequence':row.get('sequence'),
            'skill':skill,'count':self.bypasses[skill],'other_action':result.get('status')})

    def native_action(self):
        self.base.route_state = None
        self.base.local_selection = None
        if self.no_memory():
            return None
        return super().native_action()

    def native_outcome(self, action, result):
        self.base.native_outcome(action, result)
        from adaptive_repair import executed_move
        actual=executed_move(result)
        if actual:self.reference_attempted.add(actual)

    def option_bindings(self, options):
        """One fresh proof per menu operation. Never cache across a model or tool call."""
        if not options:
            return []
        run = self.require_signoff_tag()
        from repair_context import capture
        project = self.base.project
        config = (project/'constraints/config.mk').read_text()
        proof = capture(project, self.last)['proof']
        if proof.get('run') != run or any(o.get('run_tag') != run for o in options):
            raise IntegrityStop('Reference and live signoff run do not agree')
        return [(o, digest([run, config, self.manifest, o, proof]))
                for o in options]

    def binding(self, option):
        return self.option_bindings([option])[0][1]

    def physical_advice(self, observation):
        """One reference for the measured failure. It never creates a tool or delegation."""
        from engineer_options import physical_reference
        from experience_audit import current
        failure = observation.get('current_physical_failure')
        if not failure or self.signoff_tag() or not getattr(self,'portfolio_policy',None):
            return None
        proof = self.last.get('partial_execution') or (self.last.get('native_failure_receipt') or {}).get('proof')
        if (not proof or not failure.get('run') or Path(proof['run_dir']).name != failure['run']
                or self.no_memory() or self.base.procedure_route_blocked()):
            return None
        note = physical_reference(failure, self.manifest, observation.get('last_execution_transition'))
        if not note:
            return None
        if vars(self).get('_route_trials'):
            from routing_feedback import update_reference
            note = update_reference(note, self._route_trials, observation, self.manifest, proof, self.event)
        observation['engineering_physical_reference'] = {k:v for k,v in note.items() if k!='source_ids'}
        audit = current()
        if audit:
            audit.channels['engineer']='physical_advice_only'
            audit.channels['reference']='checked'
            audit.reference_ids.add(note['id'])
            audit.reference_rendered=True
            audit.engineer(note)['advisory_only']=True
        self.event('engineering_physical_prepared',dict(skill=note['id'],run=failure['run'],
                   source_ids=note['source_ids'],automatic_execution=False,write_back=False))
        return note

    def agent_context(self, observation, gateway):
        self.offer = None
        self.advisory = None
        self.advice_identity = None
        self.native_reference = False
        observation.pop('engineering_physical_reference',None)
        delegation = getattr(self,'engineering_delegation',None)
        if self.base.route_state is None and not self.no_memory() and (not delegation or delegation.left):
            self.base.route_knowledge(json.dumps(observation,sort_keys=True),self.base.current_situation())
        self.abstain=False
        option = self.next_option(record=True) if not delegation or delegation.left else None
        physical = self.physical_advice(observation) if not option and (not delegation or delegation.left) else None
        if delegation and not delegation.left:self.abstain=True
        context = ''
        rendered = b''
        if physical:
            rendered=json.dumps(observation['engineering_physical_reference'],sort_keys=True,separators=(',',':')).encode()
            self.advisory = physical['id']
        elif option:
            args = option.get('proposed_operation', {}).get('arguments')
            card = {k: v for k, v in option.items() if k not in ('proposed_operation', 'run_tag','advisory_move','_rank','_binding','_preflight_count','_effective_rank','_residual_headroom')}
            if args and hasattr(self,'present_menu'):
                rendered=self.present_menu(observation)
            elif args:
                token = self.binding(option)
                ident = 'engineer-reference@' + token[:16]
                move=key(args['rerun_from'],args['set'])
                self.offer = {'tool_id': ident, 'token': token, 'card': option,
                              'identity': move, 'state_key': self.presentation_key(move)}
                card.update(tool_id=ident, source='engineer_experience', **{
                    k: args[k] for k in ('set', 'unset', 'rerun_from')})
                if option['id'] == 'sky130hd_adder_mapping':
                    card['historical_outcomes'] = self.adder_evidence
                observation['available_repair_actions'].append(card)
                rendered = json.dumps(card,sort_keys=True,separators=(',',':')).encode()
            else:
                context = json.dumps(card,sort_keys=True,separators=(',',':'))
                rendered = context.encode()
                self.advice_shown.add(option['id'])
                self.advisory = option['id']
                from experience_audit import current
                if current():
                    for item in current().items.values():
                        if item['kind']=='engineer' and item['id']==self.advisory and not item['action']:
                            item.pop('filter',None)
                            item['advisory_only']=True
                if option.get('authority')=='advice_only':
                    self.advice_identity=key(option['restart'],option['proposed_knobs'])
        elif self.abstain and (not getattr(self,"independent_history",False) or not delegation.left):
            self.base.guidance_active=False
        elif not self.no_memory() and not self.base.procedure_route_blocked():
            # A single native reference may fill an empty engineering slot.
            # Never echo an unsuccessful engineering edit through this fallback.
            context = self.base.agent_context(observation,gateway)
            if context:
                doc = json.loads(context)
                blocks = doc.get('selected_evidence') or []
                unavailable = getattr(self, 'unavailable_reference', self.reference_attempted.__contains__)
                repeats = any(unavailable(key(example['rerun_from'],example['after'],manifest=self.manifest))
                              for b in blocks for example in b.get('examples',[]))
                if (len(blocks)==1 and not repeats and len(context.encode())<=1600 and
                        (blocks[0].get('examples') or not self.reference_attempted)):
                    self.native_reference = True
                    from experience_audit import current
                    if current():current().reference_rendered=True
                    return context
                self.base.guidance_active=False
                context = ''
                from experience_audit import current
                if current():current().notes.add('reference_repeat' if repeats else 'single_card_budget')
                self.event('native_reference_not_rendered',{'reason':'already_tried_or_declined' if repeats else 'single_card_budget'})
        self.request_receipt = {
            'selected_skill': (option or physical or {}).get('id'),
            'offered_identity': self.offer['identity'] if self.offer else None,
            'tool_id': self.offer['tool_id'] if self.offer else None,
            'route': 'experience_assisted_online' if option or physical else 'no_experience_online',
            'judged_run': self.signoff_tag(),
            'context_sha256': sha256(rendered).hexdigest(), 'context_bytes': len(rendered),
            'automatic_execution': False, 'write_back': False}
        if physical:
            self.request_receipt.update(physical_run=observation['current_physical_failure']['run'],
                                        advisory_only=True, causal_use='UNKNOWN')
        if getattr(self,'offers',None):
            self.request_receipt['offered_skills']={k:v['card']['id'] for k,v in self.offers.items()}
            self.request_receipt['selected_skill']=None
            self.request_receipt['primary_skill']=option['id']
            self.request_receipt['menu_only']=True
        self.event('engineering_skill_route', self.request_receipt)
        return context

    def consume(self, messages, prefix):
        if self.native_reference:
            return self.base.consume(messages, prefix)
        observation, _, advice = messages[-1]['content'].partition('\nSelected historical memory:\n')
        data = json.loads(observation.removeprefix('Current evidence:\n'))
        offered = [c for c in data['available_repair_actions'] if c.get('source') == 'engineer_experience']
        physical=data.get('engineering_physical_reference')
        if (len(offered) > 1 or sum(map(bool,(offered,advice,physical)))>1
                or bool(physical)!=bool(self.request_receipt.get('physical_run'))
                or (physical and self.request_receipt['physical_run']!=data['current_physical_failure']['run'])):
            raise IntegrityStop('More than one engineering option in a request')
        card = offered[0] if offered else physical
        rendered = json.dumps(card, sort_keys=True, separators=(',',':')) if card else advice
        if sha256(rendered.encode()).hexdigest() != self.request_receipt['context_sha256']:
            raise IntegrityStop('Engineering option changed during rendering')
        super().consume(messages, prefix)

    def matches_offer(self, decision):
        if not self.offer or decision['operation'] != 'repair':
            return False
        args = decision['arguments']
        return (not args.get('unset') and
                key(args.get('rerun_from'), args.get('set', {}),
                    manifest=vars(self).get('manifest')) == self.offer['identity'])

    def uses_offer(self, decision):
        if not self.offer or decision.get('operation')!='repair':
            return False
        args=decision['arguments']
        expected=self.offer['card']['proposed_operation']['arguments']
        stage = reference_stage(args.get('rerun_from'), args.get('set'), vars(self).get('manifest'))
        return (stage==expected['rerun_from'] and all(
            k in args.get('set',{}) and str(args['set'][k])==str(v)
            for k,v in expected['set'].items()))

    def apply_reference_tool(self, tool_id, overrides=None, turn=None):
        if not self.has_reference_tool(tool_id):
            raise IntegrityStop('Reference tool was not offered')
        if json.loads(Path(self.base.env['R2G_TASK_MANIFEST']).read_bytes())!=self.manifest:
            raise IntegrityStop('Task contract changed before execution')
        current = self.rebound_option() if hasattr(self,'rebound_option') else self.next_option()
        if not current or self.binding(current) != self.offer['token']:
            raise IntegrityStop('Reference evidence changed before execution')
        if overrides is None:
            return apply_bound_edit(self.base.H,self.base.project,self.base.env,self.manifest,current)
        # Only an explicitly referenced current offer inherits parameters.
        # Apply the merged variant as a fresh agent proposal, never as a
        # verified local action. The host owns turn accounting and restart.
        if not turn:
            return None,'not_a_repair_turn'
        if not valid_overrides(overrides):
            return None,'invalid_reference_overrides'
        template=current['proposed_operation']['arguments']
        project=self.base.project
        path=project/'constraints/config.mk'
        before=envelope.effective_config(path.read_text())
        edit={**template['set'],**{k:str(v) for k,v in overrides.items()}}
        if template.get('unset') or not set(edit)<=set(self.base.H.executable_knobs(self.manifest)):
            return None,'unauthorized_reference_edit'
        if not any(before.get(k)!=edit[k] for k in template['set']):
            return None,'reference_cancelled_use_independent_repair'
        expected={**before,**edit}
        check=envelope.check_config(self.manifest,expected,project=project,env=self.base.env)
        if not check['ok']:
            return None,{'reason':'reference_contract','violations':check['violations']}
        payload=json.dumps({**template,'set':edit,'rationale':'agent-adapted reference '+tool_id})
        stage,applied=self.base.H.apply_llm(project,payload,turn=turn,manifest=self.manifest)
        if stage is not None and envelope.effective_config(path.read_text())!=expected:
            raise IntegrityStop('Adapted action produced unexpected config')
        return stage,applied

    def note_preflight(self,row,result):
        """A rejected proposal provides no evidence of efficacy or harm."""
        if not self.offer or result.get('status') not in ('REJECTED_PROPOSAL','CONSTRAINT_REJECTION'):
            return
        decision=row.get('decision') or {}
        args=decision.get('arguments') or {}
        required=self.offer['card']['proposed_operation']['arguments']
        missing=[]
        if decision.get('operation')=='repair':
            # Associate incomplete manual edits only if the overlapping
            # parameters agree and adding the missing ones resolves the
            # constraint in a dry check. Never modify the actual proposal.
            edits=args.get('set') or {}
            shared=set(edits)&set(required['set'])
            missing=sorted(set(required['set'])-shared)
            if (not shared or not missing or args.get('unset') or
                    args.get('rerun_from')!=required['rerun_from'] or
                    any(str(edits[k])!=required['set'][k] for k in shared)):
                return
            project=self.base.project
            cfg=envelope.effective_config((project/'constraints/config.mk').read_text())
            proposed={**cfg,**{k:str(v) for k,v in edits.items()}}
            def valid(config):
                return envelope.check_config(self.manifest,config,project=project,env=self.base.env)['ok']
            if valid(proposed) or not valid({**proposed,**required['set']}):
                return
        elif not (decision.get('operation')=='tool' and self.has_reference_tool(args.get('tool_id'))):
            return
        ident=self.offer['state_key']
        self.reference_friction[ident]=self.reference_friction.get(ident,0)+1
        self.event('engineering_reference_preflight',{'sequence':row.get('sequence'),
            'skill':self.offer['card']['id'],'effect':'UNKNOWN','missing':missing,
            'flow_launched':False,'count':self.reference_friction[ident],'write_back':False})

    def observe_decision(self, row):
        if self.native_reference:
            self.base.observe_decision(row)
        result = row.get('execution') or {}
        if not result.get('flow_launched'):
            self.note_preflight(row,result)
            return
        obs=result.get('attempt_observation') or {}
        if (not result.get('rolled_back') and (result.get('partial_continuation') or {}).get('retained')
                and obs.get('status')=='MEASURED_SIGNOFF' and obs.get('run')
                and obs['run']==(result.get('verdict') or {}).get('judged_run')):
            if (result['partial_continuation'].get('setup_advanced',True)
                    and 'A6_setup' in obs.get('failed_checks',[])):
                self.retained_runs.add(obs['run'])
                self.kept_steps[obs['run']]=result
        if result.get('rolled_back') and result.get('trial_phases'):
            self.area_trials.append(result)
        applied = result.get('applied') or {}
        decision = row.get('decision') or {}
        args = decision.get('arguments') or {}
        associated={'cts_setup_resizer':{'SETUP_SLACK_MARGIN','TNS_END_PERCENT'},
                    'abc_speed_mapping':{'ABC_AREA'}}
        if self.advisory in associated:
            changed = applied.get('set') or applied.get('config_edits') or {}
            overlap = sorted(set(changed) & associated[self.advisory])
            if overlap:
                self.event('advisory_action_overlap', {'sequence':row.get('sequence'),
                    'skill':self.advisory,'knobs':overlap,'causal_use':'UNKNOWN',
                    'rolled_back':result.get('rolled_back')})
        from adaptive_repair import executed_move
        actual = executed_move(result)
        if actual:
            self.reference_attempted.add(actual)
        if self.offer:
            selected = decision.get('operation')=='tool' and self.has_reference_tool(args.get('tool_id'))
            exact = decision.get('operation')=='repair' and self.matches_offer(decision)
            template=self.offer['identity']
            exact_execution=actual==template
            adapted=not exact_execution and (selected or self.uses_offer(decision))
            from engineer_delegation import composite_overlap
            composite = not adapted and composite_overlap(self.offer, decision, result)
            self.event('engineering_action_identity',{
                'sequence':row.get('sequence'),'reference':template,'executed':actual,
                'relation':'unknown' if not actual else 'exact' if exact_execution else
                           'variant' if adapted else 'composite' if composite else 'other',
                'causal_use': 'UNKNOWN',
                'requested_stage':result.get('requested_stage') or args.get('rerun_from'),
                'executed_stage':result.get('rerun_from'),
                'effective_delta':result.get('effective_delta'),'write_back':False})
            if selected or exact or adapted:
                self.event('engineering_skill_execution',{
                    'tool_id':self.offer['tool_id'],'skill':self.offer['card']['id'],
                    'agent_selected':selected and 'delegated_by' not in row,'agent_proposed':not selected,'adapted':adapted,
                    'delegated_by':row.get('delegated_by'),
                    'flow_launched':True,'action':applied,'rolled_back':result['rolled_back'],
                    'strict_accepted':bool((result.get('verdict') or {}).get('accepted')),
                    'partial_retained':bool((result.get('partial_continuation') or {}).get('retained')),
                    'status':result['status'],'extra_online_requests':0,'write_back':False})
            elif not composite:
                self.record_bypass(row, result)
