"""Optional paired experiment references. No change to native execution authority."""
import json
from hashlib import sha256
from engineering_pack import args,area_view,bound_trials,forecast,family,number
from engineer_options import key,priority,reference_stage
from dynamic_card import DynamicCard
from engineer_delegation import Delegation
from engineer_memory import EngineerMemory
from t2_agent_dispatch import IntegrityStop
from trial_selection import describe

import portfolio_evidence as evidence
import native_regression
import abc_repeat_review

VERSION = 'portfolio-v14'
CROSS_GOAL='setup_then_area'
ADAPTIVE='setup_then_compensate'
HELP=(' Choose a live ID, adapt or solve independently. used_growth_pct is already consumed. '
      'left_um2 is the remaining allowance. Donor growth uses initial floorplan, not current area. '
      'With local_trials>0 optionally set local_goal to area_recovery or setup_progress. '
      'Optional local_goal="setup_then_area", local_trials=2 permits one setup trial after retained '
      'progress, then one area compensation only if timing improves but cell area fails. '
      'Both spend that same grant. A direct area rejection permits just the compensation. '
      'Optional local_goal="setup_then_compensate" with local_trials=N permits setup after retained progress, '
      'or retry a measured setup gain rolled back for cell area or final DRV with targeted compensation. '
      'drv_recovery permits only DRV compensation. Same shared cap. '
      'No grant by default. Avoid mixing unrelated edits.')

def parse_goal(content):
    from t2_agent_runtime import read_decision_json
    try:d=read_decision_json(content)
    except (ValueError,TypeError):return content,None
    a=d.get('arguments') if isinstance(d,dict) else None
    if not isinstance(a,dict) or 'local_goal' not in a:return content,None
    if (a['local_goal'] not in ('area_recovery','setup_progress',CROSS_GOAL,ADAPTIVE,'drv_recovery') or
            (a['local_goal']==CROSS_GOAL and a.get('local_trials')!=2) or
            type(a.get('local_trials'))!=int or not 1<=a['local_trials']<=10):
        return content,None  # strict decoder rejects unconsumed fields
    goal=a.pop('local_goal')
    return json.dumps(d),goal

def identity(o):
    a=args(o)
    return key(a['rerun_from'],a['set'])

def eligible_for_goal(option,goal,parent):
    b=option.get('_binding',{})
    residual=b.get('residual')
    if residual:
        # A weak same-input response warrants a fresh agent decision.
        # Keep the option available outside delegated execution.
        return bool(not residual.get('review_only') and goal in ('area_recovery','drv_recovery') and goal==residual.get('goal')
                    and parent and parent==b.get('trial_run') and b.get('proof') and b.get('current')
                    and b.get('restoration') and number(residual.get('gain_ns')) and residual['gain_ns']>0)
    if goal=='area_recovery':
        t=b.get('tradeoff') or {}
        return bool(parent and b.get('trial_run')==parent and b.get('proof') and b.get('current')
            and number(t.get('wns_gain')) and t['wns_gain']>0 and number(t.get('stdcell_excess'))
            and t['stdcell_excess']>0 and family(args(option)['set']) in
                ('placement_resize','extract','arithmetic_swap','abc','multiplier'))
    if goal=='setup_progress':
        return bool(parent and option.get('run_tag')==parent and not b.get('tradeoff')
                    and option.get('id')!='pin_spacing')
    return False

class GoalDelegation(Delegation):
    goal=None
    parent=None
    cross=False
    adaptive=False

    def narrow(self,x):
        obs=x.get('attempt_observation') or {}
        rejected=x.get('rolled_back') is True
        retained=(x.get('partial_continuation') or {}).get('retained') is True
        if (type(x.get('rolled_back')) is not bool or
                x.get('flow_launched') is not True or x.get('flow_rc')!=0
                or obs.get('status')!='MEASURED_SIGNOFF' or not obs.get('run')
                or obs['run']!=(x.get('verdict') or {}).get('judged_run')
                or (x.get('verdict') or {}).get('accepted') is not False):
            return None
        if rejected and x.get('trial_phases') and any(a.get('metric')=='stdcell' for a in obs.get('area_violations',[])):
            return 'area_recovery'
        if not rejected and retained and 'A6_setup' in obs.get('failed_checks',[]) and not obs.get('area_violations'):
            return 'setup_progress'

    def observe_online(self,row,n,reference):
        self.goal=self.parent=None
        requested=row.get('local_goal')
        self.cross=requested==CROSS_GOAL and type(n) is int and n==2
        x=row.get('execution') or {}
        self.adaptive=requested==ADAPTIVE and type(n) is int and 1<=n<=10
        allowed=self.narrow(x) if n else None
        if self.adaptive or requested=='drv_recovery':
            allowed=self.next_goal(x,allowed)
        if self.cross:
            if allowed=='area_recovery' and self.improved_over_area(x):
                n=1
            elif allowed!='setup_progress' or not self.kept_setup(x):
                allowed=None
        if n and (not allowed or (requested and requested!=allowed and not self.cross and not self.adaptive)):
            self.log('engineering_goal_not_bound',sequence=row['sequence'],requested_goal=requested,
                     requested_trials=n,authorized=0,observed=allowed)
            n=0
        if n:
            self.goal=allowed
            self.parent=x['attempt_observation']['run']
        super().observe_online(row,n,reference)
        if self.pending:
            self.log('engineering_goal_bound',goal=self.goal,parent=self.parent,requested_goal=requested)
        else:self.goal=self.parent=None

    @staticmethod
    def kept_setup(x):
        part=x.get('partial_continuation') or {}
        return (part.get('setup_advanced') is True and
                part.get('post_run')==(x.get('attempt_observation') or {}).get('run'))

    @staticmethod
    def improved_over_area(x):
        # Preliminary permission only. The candidate builder must independently
        # re-open the measured rejection, its parent, and the restored state.
        step=x.get('step_assessment') or {}
        diff=step.get('delta') or {}
        obs=x.get('attempt_observation') or {}
        return (step.get('effect')=='area_rejected'
                and all(number(diff.get(k)) and diff[k]>0 for k in ('setup_wns','setup_tns'))
                and number(diff.get('setup_violations')) and diff['setup_violations']<=0
                and obs.get('hold_check')=='pass'
                and not set(obs.get('failed_checks') or [])-{'A6_setup','A2_drc_full_deck'}
                and (x.get('journal_ref') or {}).get('action_id') and
                (x.get('attempt_evidence') or {}).get('run')==obs.get('run'))

    def next_goal(self,x,observed):
        from residual_trials import goal_for
        if observed=='setup_progress' and self.kept_setup(x):
            return observed
        return goal_for(x)

    def advance(self,row):
        x=row['execution']
        row['local_goal']=self.goal
        if not self.pending:
            return
        observed=self.narrow(x)
        if self.adaptive:
            next_goal=self.next_goal(x,observed)
            if not next_goal:
                self.cancel('no_verified_progress_or_compensation')
                return
            prior=self.parent
            previous=self.goal
            self.goal=next_goal
            self.parent=x['attempt_observation']['run']
            self.log('engineering_goal_transition',prior=prior,parent=self.parent,
                     from_goal=previous,goal=self.goal,consent=ADAPTIVE,sequence=row['sequence'])
        elif self.cross:
            if (self.goal=='setup_progress' and observed=='area_recovery'
                    and self.improved_over_area(x)):
                prior=self.parent
                self.goal='area_recovery'
                self.parent=x['attempt_observation']['run']
                self.pending=min(self.pending,1,self.left)
                self.log('engineering_goal_transition',prior=prior,parent=self.parent,
                         goal=self.goal,consent=CROSS_GOAL,sequence=row['sequence'])
            else:
                self.cancel('no_authorized_area_transition')
        elif self.goal=='setup_progress' and observed=='setup_progress':
            self.parent=x['attempt_observation']['run']
        elif x.get('rolled_back') is not True:
            self.cancel('goal_met_or_live_state_changed')

    def trial(self,*a,**kw):
        row=super().trial(*a,**kw)
        if row:
            self.advance(row)
        return row


class PortfolioCard(DynamicCard):
    portfolio_policy=VERSION
    route_history_enabled=True
    def __init__(self,base,evidence):
        super().__init__(base,evidence)
        self.engineering_delegation=GoalDelegation(self)
        self.menu=[]
        self.offers={}
        self.failed_mappings={}
        self.rejections=[]
        self.state_warnings=[]
        self.recent_trials=[]
        self.route_review=None

    def coupled_trial(self, parents):
        return evidence.coupled_trial(self, parents)

    def composite_parent(self, options, trial):
        # Rebuild the exact combined offer against the verified restoration.
        # Never attribute a combined result to the standalone adder edit.
        applied = trial.get('applied') or {}
        changes = applied.get('set') or applied.get('config_edits') or {}
        if changes.get('ADDER_MAP_FILE') == '' and changes.get('GPL_KEEP_OVERFLOW')=='0.0':
            parent = evidence.coupled_trial(self, options, rebind_only=True)
            if parent and args(parent)['set'] == changes:
                return parent

    def bind_repair_context(self,context,verdict):
        super().bind_repair_context(context,verdict)
        # Reuse only the latest complete stage-time sample in this episode.
        # It confers no evidence about the new layout or its repairability.
        costs=(context or {}).get('stage_seconds',{})
        if all(k in costs for k in ('synth','floorplan','place','cts','route','finish')):
            self.cost_sample=(context['proof']['run'],dict(costs))
        self.state_warnings=[]
        if not self.failed_mappings or not (context or {}).get('setup'):
            return
        try:
            p=self.base.project
            state=evidence.active(p,p,context['proof'])
            self.state_warnings=self.failed_mappings.get(state,[])
        except evidence.INVALID:
            pass

    def observe_decision(self,row):
        super().observe_decision(row)
        import residual_trials as rt
        x=row.get('execution') or {}
        if x.get('flow_launched') is True:
            self.recent_trials=[*vars(self).get('recent_trials',[])[-1:],x]
        if rt.goal_for(x):
            try:
                record=rt.diagnose(self.base.project,x,self.manifest)
            except rt.INVALID:
                record=None
            if record:
                self.rejections.append((x,record))
            self.event('engineering_residual_review',dict(sequence=row['sequence'],
                       goal=rt.goal_for(x),bound=bool(record),evidence=record,write_back=False))
        item=evidence.failed_mapping(self.base.project,row.get('execution'))
        if item:
            bucket=self.failed_mappings.setdefault(item['state'],[])
            bucket.append(item)
            self.event('engineering_failed_mapping',dict(**item,advisory_only=True,
                       summary=evidence.warning(bucket),write_back=False))

    def next_option(self,*,record=False):
        self.menu=[]
        self.route_review=None
        return super().next_option(record=record)

    def record_route(self,route,**details):
        details['pack_version']=VERSION
        if route=='reference' and self.offers:
            details['offered_skills']=[o['card']['id'] for o in self.offers.values()]
        super().record_route(route,**details)

    def add_trials(self, combos):
        from residual_trials import options
        yield from bound_trials(self, combos)
        yield from options(self)

    def compare(self, offered, ranked_trials, record):
        b = self.engineering_delegation
        pool=[]
        for o in offered:
            if args(o) and identity(o) not in self.reference_attempted:
                pool.append((o, priority(o), 'history'))
        for o, s in ranked_trials:
            pool.append((o, s['score'], 'trial'))
        initial_pool=pool
        # Recheck on both menu construction and pre-edit binding. A rollback
        # narrows only the delegated setup trial, never the agent's own menu.
        recent=vars(self).get('recent_trials',[])
        review=native_regression.review(self.base.project,recent) if len(recent)==2 else None
        self.route_review=review
        repeat = None
        if self.portfolio_policy == VERSION and b.goal == 'setup_progress' and len(recent) == 2:
            context = getattr(self.base, 'repair_context', None) or {}
            proof = context.get('proof') or {}
            if b.parent and proof.get('run') == b.parent:
                repeat = abc_repeat_review.review(self.base.project, recent, proof)
        def needs_review(o):
            return b.goal=='setup_progress' and (native_regression.matches(o,review)
                                                or native_regression.matches(o,repeat))
        def allowed(o):
            return eligible_for_goal(o,b.goal,b.parent) and not needs_review(o)
        if b.goal:
            pool = [row for row in pool if allowed(row[0])]
            if record:
                if any(native_regression.matches(o,repeat) for o,_,_ in initial_pool):
                    self.event('engineering_abc_repeat_review',dict(**repeat,
                               goal=b.goal,automatic_execution=False,write_back=False))
                if b.goal=='setup_progress' and any(native_regression.matches(o,review) for o,_,_ in initial_pool):
                    self.event('engineering_native_regression_review',dict(**review,
                               goal=b.goal,automatic_execution=False,write_back=False))
                self.event('engineering_scope_check',dict(goal=b.goal,parent=b.parent,
                    available=len(initial_pool),in_scope=len(pool),
                    needs_agent_review=[o['id'] for o,_,_ in initial_pool
                        if needs_review(o) or o.get('_binding',{}).get('residual',{}).get('review_only')],
                    outside_scope=[o['id'] for o,_,_ in initial_pool if not allowed(o)]))
        # A retained step can expose the same edit through both catalogues.
        # Preserve the more specific, already bound offer and count the edit once.
        unique = {}
        for row in pool:
            move = identity(row[0])
            # Scores are comparable only within a lane. Preserve a positive
            # history offer over a trial and keep the strongest duplicate.
            if (move not in unique or (unique[move][1] <= 0 < row[1]) or
                    (unique[move][2] == row[2] and row[1] > unique[move][1])):
                unique[move] = row
        failures = getattr(self,'state_warnings',[])
        from stage_priority import discount
        rows=[]
        import repair_planning as planning
        stages={}
        adjustments={}
        costs={}
        context=getattr(self.base,'repair_context',None) or {}
        cost_context=context
        sample=getattr(self,'cost_sample',None)
        if sample:
            cost_context=dict(context,stage_seconds=sample[1])
        for o,s,source in unique.values():
            value,detail=discount(o,context,evidence.discount(o,s,failures))
            if detail:
                stages[identity(o)]=detail
            value,reason=planning.weigh(o,value,context)
            if reason:
                adjustments[identity(o)]=reason
            value,cost=planning.continuation_cost(o,cost_context,value)
            if cost:
                costs[identity(o)]=dict(cost,sample_run=sample[0] if sample else context.get('proof',{}).get('run'))
            rows.append((o,value,source))
        selected = planning.order(context, evidence.suggestions(rows), rows, b.goal)
        if b.goal:
            # Never compare scores across lanes or leave the delegated scope.
            selected = selected[:1]
        self.menu = [o if o.get('pack') else describe(o) for o in selected]
        if record:
            from experience_audit import current
            if current():
                current().rank(initial_pool,rows,self.menu,b.goal,allowed)
                for o,_,_ in initial_pool:
                    if needs_review(o):
                        current().engineer(o)['filter']=('abc_repeat_needs_review'
                            if native_regression.matches(o,repeat) else 'native_regression_needs_review')
            self.event('engineering_menu',dict(
                candidates=[dict(skill=o['id'], score=s, score_source=source,
                                 coverage=planning.coverage(o,context,getattr(self,'adder_evidence',{})),
                                 continuation_cost=costs.get(identity(o)),
                                 plan_adjustment=adjustments.get(identity(o)),
                                 stage_adjustment=stages.get(identity(o)),
                                 mechanism=family(args(o)['set'])) for o,s,source in rows],
                offered=[o['id'] for o in self.menu],goal=b.goal,
                evidence_level='trial_only',automatic_execution=False))
        return self.menu[0] if self.menu else None

    def bind_offer(self,o):
        return self._offer(o,self.binding(o))

    def _offer(self,o,token):
        move=identity(o)
        return dict(tool_id='engineer-reference@'+token[:16],token=token,card=o,
                    identity=move,state_key=self.presentation_key(move))

    def rebound_option(self):
        self.next_option()
        hits=[o for o,token in self.option_bindings(self.menu) if token==self.offer['token']]
        return hits[0] if len(hits)==1 else None

    def present_menu(self,observation):
        cards=[]
        self.offers={}
        from experience_audit import current
        for o,token in self.option_bindings(self.menu):
            offer=self._offer(o,token)
            a=args(o)
            card=dict(id=o['id'],tool_id=offer['tool_id'],source='engineer_experience',
                       authority='optional_reference',set=a['set'],unset=[],rerun_from=a['rerun_from'],
                       why=o.get('difference',o['current_match']),risk=o['risk'],
                       area=forecast(o, self.adder_evidence,
                                     (getattr(self.base, 'repair_context', None) or {}).get('deficit_ns')))
            if offer['tool_id'] in self.offers:raise IntegrityStop('Duplicate menu binding')
            if cards and len(json.dumps(cards+[card],sort_keys=True,separators=(',',':')).encode())>1600:
                if current():current().engineer(o)['filter']='card_bytes'
                self.event('engineering_secondary_omitted',dict(reason='card_bytes',skill=o['id']))
                break
            if current():current().offer(o,offer['tool_id'])
            self.offers[offer['tool_id']]=offer
            cards.append(card)
        self.offer=next(iter(self.offers.values()))
        observation['available_repair_actions'].extend(cards)
        return json.dumps(cards,sort_keys=True,separators=(',',':')).encode()

    def agent_context(self,observation,gateway,*,records=()):
        self._route_trials=records
        self.offers={}
        self.engineering_delegation.goal=self.engineering_delegation.parent=None
        self.engineering_delegation.cross=False
        self.engineering_delegation.adaptive=False
        ctx=self.base.repair_context or {}
        if ctx.get('setup') and self.last.get('envelope',{}).get('status')=='PASS':
            observation['area_budget']=area_view(self.last['envelope']['area']['metrics'])
        text=super().agent_context(observation,gateway)
        from repair_planning import plan
        cards=[item['card'] for item in self.offers.values()]
        review=vars(self).get('route_review')
        if any(native_regression.matches(o,review) for o in cards):
            observation['local_routing_feedback']=dict(step=review['sequence'],edit=review['edit'],
                other_effective_changes=review.get('other_effective_changes',{}),
                failure=review['signal'],advice='The whole trial lost routing before the retained timing change. '
                'The restored synthesis is still active. Consider another mechanism or explicitly retry.')
            cards=[o for o in cards if not native_regression.matches(o,review)]
        route = plan(ctx,cards,self.engineering_delegation.left,adaptive=True)
        if route:
            observation['repair_plan']=route
            self.event('engineering_repair_plan',dict(run=ctx.get('proof',{}).get('run'),
                       plan=route,offered=[c['card']['id'] for c in self.offers.values()]))
        note=evidence.warning(getattr(self,'state_warnings',[]))
        if note:
            observation['local_mapping_feedback']=note
        return text

    def consume(self,messages,prefix):
        if not self.offers:return super().consume(messages,prefix)
        observation,sep,_=messages[-1]['content'].partition('\nSelected historical memory:\n')
        data=json.loads(observation.removeprefix('Current evidence:\n'))
        cards=[x for x in data['available_repair_actions'] if x.get('source')=='engineer_experience']
        rendered=json.dumps(cards,sort_keys=True,separators=(',',':')).encode()
        if (sep or data.get('engineering_physical_reference') or len(cards)>2
                or list(self.offers)!=[x.get('tool_id') for x in cards]
                or sha256(rendered).hexdigest()!=self.request_receipt['context_sha256']):
            raise IntegrityStop('Changed engineering menu')
        return EngineerMemory.consume(self,messages,prefix)

    def log_choices(self,row,error):
        # The focused card may be the second one. Count each displayed slot once.
        a=(row.get('decision') or {}).get('arguments') or {}
        for slot,(tool,offer) in enumerate(self.offers.items(),1):
            edits=args(offer['card'])['set']
            if error:
                choice='unresolved'
            elif row.get('declined_tool_id')==tool:
                choice='declined'
            elif a.get('tool_id')==tool:
                choice='adapted_tool' if a.get('overrides') else 'tool'
            elif all(k in (a.get('set') or {}) and str(a['set'][k])==str(v) for k,v in edits.items()):
                choice='matching_edit'
            else:
                choice='not_selected'
            self.event('engineering_card_choice',dict(sequence=row['sequence'],slot=slot,
                skill=offer['card']['id'],binding=offer['token'],choice=choice,
                causal_use='UNKNOWN',write_back=False))

    def focus(self,decision):
        # One canonical offer for verification, override handling, billing and attribution.
        a=decision['arguments']
        tool=a.get('tool_id')
        if isinstance(tool,str) and tool in self.offers:
            self.offer=self.offers[tool]
        elif decision['operation']=='repair':
            edit=a.get('set') or {}
            matches = [v for v in self.offers.values() if all(
                k in edit and str(edit[k]) == str(value)
                for k, value in args(v['card'])['set'].items())]
            stage = reference_stage(a.get('rerun_from'), edit, vars(self).get('manifest'))
            same_stage = [v for v in matches if args(v['card'])['rerun_from'] == stage]
            hits = same_stage or matches
            # Focus only identifies the reference. The verifier checks the actual edit.
            if len(hits) == 1:
                self.offer = hits[0]
        return self.offer
