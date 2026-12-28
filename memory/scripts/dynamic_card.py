"""State-bound three-way TEHM adapter for the paired setup DEV harness."""
import json
import shutil
from pathlib import Path

from engineer_delegation import Delegation, LIMIT
from engineer_options import key
from repair_context import area_forecast, capture, local_block
from short_card import ShortCard
from t2_agent_dispatch import IntegrityStop
from t2_tehm_execution_policy import MIN_SOURCE_GROUPS, whole_task_config_witness, value
from t2_tehm_flexible_memory import FlexibleMemory
from t2_tehm_agent_memory import digest

VERSION = 'dynamic-verified-reference-independent-v3'


def exact_support(decision, units, index, excluded):
    """Supplement the native gate. Index and whole-action proof must agree."""
    ids = set(decision['witness_ids'])
    if len(ids) < MIN_SOURCE_GROUPS or len(ids) != len(decision['witness_ids']):
        return False
    matching = [u for u in units if u['unit_id'] in ids]
    if len(matching) != len(ids) or {u['unit_id'] for u in matching} != ids:
        return False
    groups, families = set(), set()
    for unit in matching:
        if not whole_task_config_witness(unit):
            return False
        label = unit['shared_label']
        rows = [r for r in index['entries'] if r['unit_id'] == unit['unit_id']]
        origins = {(r.get('source_group'),r.get('ip_family')) for r in rows}
        if len(origins) != 1 or {r.get('knob') for r in rows} != set(label['edits']):
            return False
        if len(rows) != len(label['edits']):
            return False
        before = unit['raw_row'].get('config_before') or {}
        for r in rows:
            k = r['knob']
            if 'after' not in r or value(r['after']) != value(label['edits'][k]):
                return False
            if k in before and ('before' not in r or value(r['before']) != value(before[k])):
                return False
        group, family = next(iter(origins))
        if not group or not family or family in excluded:
            return False
        if any(r.get('outcome') != 'admitted_positive' or r.get('signature') != label['signature'] for r in rows):
            return False
        groups.add(group)
        families.add(family)
    return (groups == set(decision['source_groups']) and
            min(len(groups),len(families)) >= MIN_SOURCE_GROUPS)


class DynamicCard(ShortCard):
    """Revisit the native menu every turn. Engineering cards never grant authority."""
    dynamic_policy = VERSION
    independent_history = True

    def __init__(self, base, evidence):
        if type(base) is not FlexibleMemory:
            raise IntegrityStop('Dynamic selector requires the registered flexible adapter')
        super().__init__(base, evidence)
        from effective_actions import ExecutionBook
        self.execution_book=ExecutionBook(base.project,base.env)
        self.engineering_delegation = Delegation(self)
        self.base.local_trial_limit = LIMIT
        # MenuMemory calls original_choose during selection AND pre-edit rebinding.
        self.attempts_by_state = {}
        self.native_choose = self.original_choose
        self.original_choose = self.guarded_choice
        self.bound_selection = None

    def bind_repair_context(self, context, verdict):
        super().bind_repair_context(context, verdict)
        self.execution_book.bind(context)
        from effective_actions import retained_context
        self.residual=retained_context(self)
        self.bound_selection = None
        proof=(context or {}).get('proof') or {}
        scope=(proof.get('config_sha256'),((context or {}).get('path') or {}).get('family'))
        if scope[0]:
            self.reference_attempted=self.attempts_by_state.setdefault(scope,set())
        self.base.last_native_decision = None
        self.base.guidance_active = False

    def local_deferral(self, decision, inputs, *, inspect_only=False):
        m = self.base
        ctx = m.repair_context or {}
        risk = (m.route_state or {}).get('risk') or {}
        if (risk.get('unresolved_state') is not False or
                type(risk.get('risk_penalty')) not in (int,float) or risk['risk_penalty'] != 0
                or m.procedure_route_blocked()):
            return 'unresolved_or_nonzero_risk'
        if not exact_support(decision,inputs['units'],inputs['index'],inputs['exclude_families']):
            return 'unverified_index_or_independence'
        action = decision['candidate']
        edits = action['config_edits']
        move = key(action['rerun_from'],edits,manifest=vars(self).get('manifest'))
        budget = self.engineering_delegation
        if budget.scope(move) in budget.excluded or budget.scope(move) in budget.tried:
            return 'already_tried_or_declined'
        if not ctx.get('proof',{}).get('run') or ctx['proof']['run'] != self.last.get('judged_run'):
            return 'unbound_active_run'
        if not ctx.get('setup') or self.last.get('envelope',{}).get('status') != 'PASS':
            return 'outside_measured_setup_scope'
        acceptance = self.last.get('acceptance') or {}
        if (acceptance.get('failed') != ['A6_setup'] or acceptance.get('unknown') != []
                or inputs['plan']['tehm_v2']['state'].get('signature') != 'setup'):
            return 'multiple_or_unknown_failures'
        if (self.execution_book.match(action['rerun_from'],edits) if inspect_only else
                self.execution_book.omit({'rerun_from':action['rerun_from'],'set':edits})):
            return 'equivalent_measured_failure'
        reason = local_block(ctx,edits)
        if reason:
            return reason
        if set(edits) == {'CORE_UTILIZATION'}:
            estimate = area_forecast(ctx,self.last,edits)
            if not estimate or estimate['over_cap']:
                return 'unproven_area_fit'
        return None

    def guarded_choice(self, **inputs):
        # Look past a deferred candidate, never a veto or failed proof for that action.
        plan = inputs['plan']
        remaining = list(plan.get('strategies') or [])
        skipped = []
        while True:
            decision = self.native_choose(**{**inputs,'plan':{**plan,'strategies':remaining}})
            action = decision.get('candidate')
            if not action:
                break
            why = self.local_deferral(decision, inputs)
            if not why:
                break
            skipped.append({'id':action['id'],'reason':why})
            others = [c for c in remaining if c['id'] != action['id']]
            if len(others) >= len(remaining):
                raise IntegrityStop('Unbound local candidate')
            remaining = others
        from experience_audit import current
        audit=current()
        if audit and not self.bound_selection:
            audit.native_plan(plan)
            audit.signature_support(inputs)
            if action:
                audit.remaining_local(self,inputs,remaining,action['id'])
        decision['dynamic_deferrals'] = skipped
        return decision

    def native_action(self):
        # The local gate below requires a measured setup failure. Incomplete
        # runs can still use bound physical advice in agent_context.
        if not self.signoff_tag():
            from experience_audit import current
            if current():
                current().channels['native']='no_bound_signoff'
            return None
        if not self.engineering_delegation.left:
            from experience_audit import current
            if current():current().notes.add('local_trials_spent')
            return None
        action = super().native_action()
        from experience_audit import current
        audit=current()
        if audit:
            decision=self.base.last_native_decision
            if decision:
                audit.native_result(decision,getattr(self.base,'local_execution_enabled',True))
            else:
                audit.notes.add('native_router_veto_or_abstention' if self.base.procedure_route_blocked()
                                else 'native_not_evaluated')
            audit.reference_ids.update((self.base.route_state or {}).get('selected_rule_ids') or [])
        if action:
            self.bound_selection = self.proof(action)
        return action

    def proof(self, action):
        m = self.base
        current = capture(m.project,self.last)
        if (current != m.repair_context or not current['proof'].get('run')
                or json.loads(Path(m.env['R2G_TASK_MANIFEST']).read_bytes()) != self.manifest):
            raise IntegrityStop('Changed active state before local execution')
        d = m.last_native_decision
        if d.get('candidate') != action or d.get('choice') != 'local_experience':
            raise IntegrityStop('Missing verified trial decision')
        return digest([current,self.manifest,action,d['source_groups'],d['witness_ids'],
                       d['evidence_binding'],d['config_sha256']])

    def reserve_native(self, sequence, action):
        if self.proof(action) != self.bound_selection:
            raise IntegrityStop('Changed local selection')
        if shutil.disk_usage(self.base.project).free < 12*(1<<30):
            raise IntegrityStop('Insufficient space for local trial and recovery')
        budget = self.engineering_delegation
        budget.origin = None
        budget.charge(sequence,'verified_local')
        self.record_route('verified_local',candidate=action['id'],binding=self.bound_selection,
                          source_groups=self.base.last_native_decision['source_groups'])

    def apply_native(self, action):
        if self.proof(action) != self.bound_selection:
            raise IntegrityStop('Stale selected action')
        # apply_native re-runs the native policy, contract and evidence checks, then
        # calls our diagnose(apply=...) immediately before the config write.
        return self.base.apply_native(action)

    def diagnose(self, apply=None):
        if apply is not None:
            choice = self.base.local_selection
            if (not choice or choice['action']['id'] != apply or
                    self.proof(choice['action']) != self.bound_selection):
                raise IntegrityStop('Native proof changed before edit')
        return super().diagnose(apply)

    def native_outcome(self, action, result):
        super().native_outcome(action,result)
        # Native and model edits must feed the same verified continuation state.
        self.observe_decision({'sequence':result.get('sequence'),'execution':result,
                               'status':result['status'],'native_memory':action})
        self.bound_selection = None

    def observe_decision(self,row):
        super().observe_decision(row)
        book=vars(self).get('execution_book')
        if book and book.remember(row.get('execution')):
            self.event('engineering_equivalence_bound',dict(sequence=row['sequence'],
                       inactive='ABC_AREA',scope='episode_state',write_back=False))

    def unavailable_reference(self, move):
        budget = self.engineering_delegation
        scope = budget.scope(move)
        return move in self.reference_attempted or scope in budget.excluded or scope in budget.tried

    def presentations(self, options):
        budget = self.engineering_delegation
        for o in super().presentations(options):
            args = (o.get('proposed_operation') or {}).get('arguments')
            if args:
                scope = budget.scope(key(args['rerun_from'],args['set']))
                from experience_audit import current
                if scope in budget.excluded or scope in budget.tried:
                    if current() and current().collecting:
                        current().engineer(o)['filter']='previously_declined' if scope in budget.excluded else 'already_tried'
                    continue
                book=vars(self).get('execution_book')
                if book and book.omit(args):
                    if current() and current().collecting:current().engineer(o)['filter']='equivalent_measured_failure'
                    continue
                if book and o.get('_binding'):
                    o={**o,'_effective_rank':True}
                    if vars(self).get('residual') and 'stdcell_headroom_um2' in self.residual:
                        std=self.last['envelope']['area']['metrics']['stdcell']
                        o['_residual_headroom']=self.residual['stdcell_headroom_um2']/std['final']
                if 'CORE_UTILIZATION' in args['set'] and len(args['set'])>1 and not args.get('unset'):
                    from adaptive_repair import mixed_risk
                    risk=mixed_risk(self.base.repair_context or {},self.last,args['set'],self.area_trials)
                    o={**o,'mixed_area_risk':risk}
            yield o

    def record_route(self, route, **details):
        d = self.base.last_native_decision or {}
        self.event('dynamic_route',dict(policy=VERSION,route=route,run=self.signoff_tag(),
            local_reason=d.get('reason'),deferred=d.get('dynamic_deferrals',[]),
            remaining=self.engineering_delegation.left,write_back=False,**details))

    def agent_context(self, observation, gateway):
        from adaptive_repair import area_hint
        hint=area_hint(self.base.repair_context or {},self.last,self.area_trials)
        if hint:
            observation['previous_mapping_risk']=hint
            observation.pop('utilization_area_preview',None)
        if vars(self).get('residual'):
            observation['retained_progress']=self.residual
            self.event('residual_reassessed',self.residual)
        book=vars(self).get('execution_book')
        if book:
            public=observation.get('available_repair_actions',[])
            observation['available_repair_actions']=[a for a in public if not book.omit(a)]
        text = super().agent_context(observation,gateway)
        if book and book.skipped:
            affected=sorted({v['prior_sequence'] for v in book.skipped.values()})
            observation['equivalent_attempts']={'prior_steps':affected,
              'reason':'Same input and GIA mapping. ABC_AREA alone has no effect. Choose a distinct effective change.'}
            self.event('engineering_equivalent_filtered',dict(run=self.require_signoff_tag(),
                       evidence=list(book.skipped.values()),automatic_execution=False))
        if self.offer:
            from effective_actions import decision_note
            note=decision_note(self.offer['card'],observation.get('online_requests_remaining'),
                               book.scripts if book else None)
            if note:
                observation['decision_support']=note
                self.event('engineering_decision_support',dict(skill=self.offer['card']['id'],
                           support=note,write_back=False))
        physical_run=(self.request_receipt or {}).get('physical_run')
        self.record_route('reference' if text or self.offer or physical_run else 'independent',
                          physical_run=physical_run,
                          skill=(self.request_receipt or {}).get('selected_skill'),
                          allow_delegation=bool(self.offer))
        return text
