"""Explicit opt-in adapter; selectors never change native eligibility or actions."""
from dataclasses import asdict
import json

import t2_agent_memories as M
import t2a_envelope as E
from tehm_v2.policy import moves
from t2_tehm_geometry_screen import load_geometry,screen
from conditional_selector import ConditionalSelector,ReferenceAssessment,Selection
from tehm.retrieval.adaptive_route import VERSION,Metric,Profile,State,route


def recent_measured_failures(project):
    path=project/'reports/resource_ledger.jsonl'
    if not path.exists():return 0
    owners=set()
    for line in path.read_text().splitlines():
        event=json.loads(line)
        if event.get('type') not in ('memory_candidate','agent_decision'):continue
        row=event.get('execution') or {}
        if (row.get('status') not in ('FAILED_NATIVE','FAILED','REGRESSION')
                or row.get('flow_launched') is not True or row.get('rolled_back') is not True):continue
        verdict=row.get('verdict') or {};receipt=verdict.get('native_failure_receipt') or {}
        native=(receipt.get('schema')=='agent-native-infeasibility-v1'
            and receipt.get('proof',{}).get('status')=='KNOWN_INCOMPLETE'
            and receipt.get('accounting',{}).get('passed') is True
            and receipt.get('flow_outcome',{}).get('rc')==2
            and not receipt.get('flow_outcome',{}).get('timeout')
            and not receipt.get('flow_outcome',{}).get('budget_stop'))
        acceptance=verdict.get('acceptance') or {};checks=acceptance.get('checks') or {}
        known=(bool(checks) and all(x in ('pass','fail') for x in checks.values())
            and not acceptance.get('unknown') and verdict.get('envelope',{}).get('status') in ('PASS','FAIL'))
        owner=(row.get('journal_ref') or {}).get('action_id')
        if owner and (native or known):owners.add(owner)
    return len(owners)


class BenefitAwareMemory:
    # Three TOTAL calls: if one is used for selection, the gateway leaves two.
    # None removes the old two-generation isolation cap. The unchanged metered
    # gateway enforces THREE all-online calls for helpers and repair together.
    repair_request_limit=None

    def __init__(self,native,profile_provider=None):
        self.native=native;self.base=native.base;self.profile_provider=profile_provider
        reg=json.loads((self.base.root/'registration.json').read_text())
        if reg.get('adaptive_route_policy')!=VERSION:
            raise M.IntegrityStop('Benefit-aware routing requires explicit new registration')
        self.decision_model_enabled = reg.get('adaptive_route_decision_model', False)
        if type(self.decision_model_enabled) is not bool:
            raise M.IntegrityStop('Decision model setting must be a boolean')
        self.selector=ConditionalSelector(self.event);self.plan_state=None

    def __getattr__(self,name):return getattr(self.native,name)

    def event(self,kind,data):self.native.event(kind,{'adaptive_route_policy':VERSION,**data})

    def prepare_choice(self,gateway):
        self.native.selection=None;self.native.forced=None
        self.plan_state=self.native.state_key();actions=self.native.eligible_menu()
        cfg=E.effective_config((self.base.project/'constraints/config.mk').read_text())
        typed=getattr(self.native,'last_plan',{}).get('tehm_v2',{}).get('state',{})
        geometry=load_geometry(self.base.project,self.base.env)
        state=State(tuple(typed.get('failures') or ()),recent_measured_failures(self.base.project),
                    bool(typed.get('interacting_constraints',False)))
        profiles=[];evidence=[]
        for a in actions:
            mv=moves(a.get('config_edits') or {},cfg)
            family=json.dumps([typed.get('signature'),a.get('rerun_from'),a.get('recheck'),
                               sorted((k,v[2]) for k,v in mv.items())],sort_keys=True)
            estimate=screen(geometry,a)
            cheap=(estimate['predicted_width_um']-estimate['minimum_strap_width_um']
                   if estimate.get('allow_local') is True else None)
            # No provider installed means UNKNOWN gain/cost, not a zero estimate.
            metrics=self.profile_provider(a,self.plan_state) if self.profile_provider else {}
            gain=metrics.get('gain');costs=metrics.get('costs',{})
            if gain is not None and not isinstance(gain,Metric):
                raise M.IntegrityStop('Expected evidence-backed whole-task metric')
            if not isinstance(costs,dict) or any(not isinstance(m,Metric) for m in costs.values()):
                raise M.IntegrityStop('Invalid full-trajectory cost metrics')
            profiles.append(Profile(a['id'],True,gain,costs,family,cheap))
            proof=(getattr(self.native,'cached',None) or {}).get('proofs',{}).get(a['id'],{})
            def view(m):
                if m is None or not m.known():return 'UNKNOWN'
                return {'low':m.low,'high':m.high,'unit':m.unit,'scope':m.comparison_scope,
                        'evidence_refs':list(m.evidence_refs)[:2]}
            evidence.append({'id':a['id'],'gain':view(gain),
                'whole_trajectory_cost':{k:view(v) for k,v in costs.items()},
                'independent_sources':len(proof.get('source_groups',[])),
                'geometry_estimate':{k:estimate.get(k) for k in
                    ['status','predicted_width_um','minimum_strap_width_um']}})
        plan=route(profiles,state,online_remaining=gateway.remaining(),selector_spent=self.selector.attempted)
        if self.native.state_key()!=self.plan_state:raise M.IntegrityStop('Task changed while ranking')
        self.event('benefit_protected_route',{'plan':asdict(plan),'state':asdict(state),
            'profiles':evidence,'qualified_candidates_retained':len(actions),
            'decision_model_enabled':self.decision_model_enabled,
            'source_counts_are_not_gain_estimates':True})
        by_id={a['id']:a for a in actions}
        if plan.mode=='LOCAL':
            self.native.selection=Selection('LOCAL',plan.reason,action=by_id[plan.selected_id])
        elif plan.mode=='DECISION':
            if not self.decision_model_enabled:
                self.native.selection=Selection('REFERENCE','decision_model_disabled')
                self.event('conditional_decision_skip',{'reason':'decision_model_disabled',
                    'eligible_distinct_actions':len(actions)})
                return
            observation={'current_failure':self.base.current_situation(),'routing_reason':plan.reason,
                'whole_task_profiles':evidence,'frontier_ids':list(plan.frontier_ids),
                'protected_ids':list(plan.protected_ids),'unknown_gain_ids':list(plan.unknown_gain_ids),
                'instruction':'Unknown gain is not zero. Consider high-gain alternatives and full future trial/recovery cost. Geometry is only an estimate.'}
            facts=(getattr(self.base,'repair_context',None) or {}).get('facts')
            if facts:observation['worst_setup_path']=facts
            # Every qualified option remains in this compact menu; no cheapest-K truncation.
            self.native.selection=self.selector.select(actions,None,validate_local=self.native.validate,
                assess_reference=lambda *args:ReferenceAssessment(),state_key=self.native.state_key,
                gateway=gateway,prefix=self.base.project/'memory-decision-1',
                observation=observation,decision_required=True)

    def native_action(self):
        if self.plan_state is not None and self.native.state_key()!=self.plan_state:
            raise M.IntegrityStop('Replan after task/evidence change before execution')
        return self.native.native_action()  # original fresh gates and original apply/rollback
