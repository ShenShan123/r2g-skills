"""Opt-in three-way selector with candidate-independent advisory retrieval."""
import json
from pathlib import Path

import t2_agent_memories as M
from t2_partial_progress import retained as partial_retained
from t2_tehm_execution_policy import load_evidence
from t2_tehm_flexible_policy import VERSION, choose, references


class FlexibleMemory(M.Memory):
    def __init__(self, H, project, arm, root, env):
        super().__init__(H, project, arm, root, env)
        if self.execution_policy != VERSION:
            raise M.IntegrityStop('Flexible selector needs its own registration')
        self.blocked_families = set()
        self.active_references = []
        self.active_knowledge = []

    def evidence(self):
        try:
            return load_evidence(self.root, self.env)
        except (OSError, ValueError, KeyError) as exc:
            raise M.IntegrityStop('Flexible reference integrity failure: ' + str(exc)) from exc

    def native_action(self):
        if len(self.used) >= getattr(self,'local_trial_limit',3):
            M.T.event(self.H, self.project, 'memory_execution_choice', {
                'policy': self.execution_policy, 'choice': 'reference_check_required',
                'reason': 'local_trials_spent' if hasattr(self,'local_trial_limit') else 'three_local_trials_spent', 'extra_requests': 0})
            return None
        return super().native_action()

    def adaptive_context(self, query, sit):
        self.guidance_active = False
        self.active_references = []
        self.active_knowledge = []
        text, ids = self.route_knowledge(query, sit)
        if self.procedure_route_blocked():
            M.T.event(self.H, self.project, 'memory_execution_choice', {
                'policy': self.execution_policy, 'choice': 'no_experience_online',
                'reason': 'native_router_veto_or_abstention', 'extra_requests': 0})
            return '', []
        plan = self.diagnose() or {}
        units, index, excluded, refs = self.evidence()
        cfg = M.E.effective_config((self.project/'constraints/config.mk').read_text())
        manifest = json.loads(Path(self.env['R2G_TASK_MANIFEST']).read_text())
        cards = references(plan=plan, situation=sit, cfg=cfg, units=units, index=index,
            exclude_families=excluded, manifest=manifest, blocked=self.blocked_families)
        from experience_audit import current
        if current():
            current().channels['reference']='checked'
            current().reference_ids.update(c['family_id'] for c in cards)
            current().reference_ids.update(ids)
        blocks = list(cards)
        selected = [c['family_id'] for c in cards]
        signature = (plan.get('tehm_v2') or {}).get('state', {}).get('signature')
        knowledge_keys = ['knowledge:' + M.digest([signature, ident]) for ident in ids]
        if self.route_state.get('knowledge_route') in ('CONSIDER', 'APPLY') and ids and not (
                set(knowledge_keys) & self.blocked_families):
            block = {'kind': 'native_selected_knowledge', 'selected_ids': ids, 'content': text}
            if len(M.A.stable(blocks + [block]).encode()) <= 14000:
                blocks.append(block); selected.extend(ids)
                self.active_knowledge = knowledge_keys
        self.active_references = [c['family_id'] for c in cards]
        receipt = {'policy': self.execution_policy, 'selected_ids': selected,
            'choice': 'experience_assisted_online' if blocks else 'no_experience_online',
            'candidate_independent_retrieval': True, 'evidence_binding': refs,
            'withdrawn_families': sorted(self.blocked_families),
            'automatic_execution': False, 'causal_authority_granted': False,
            'agent_may_adapt_or_ignore': True, 'extra_requests': 0, 'write_back': False}
        M.T.event(self.H, self.project, 'memory_execution_choice', receipt)
        if not blocks:
            return '', []
        self.guidance_active = True
        self.fallback_reason = None
        return M.A.stable({'mode': 'experience_assisted', 'selected_evidence': blocks,
            'instruction': 'Adapt parameters to current evidence or ignore these observations. '
                'Historical values do not prescribe your repair. Use the same tools and verification '
                'as without memory. A new proposal is unverified until executed and checked.',
            'automatic_causal_promotion': False, 'write_back': False}), selected

    def withdraw(self, keys, reason, sequence=None):
        self.blocked_families.update(keys)
        self.guidance_active = False
        self.fallback_reason = reason
        M.T.event(self.H, self.project, 'memory_fallback', {
            'policy': self.execution_policy, 'reason': reason, 'sequence': sequence,
            'withdrawn_families': sorted(keys), 'mode': 'reselect_or_no_experience',
            'withdrawal_basis': 'Task feedback after exposure; not proof that memory caused failure',
            'global_memory_disabled': False, 'task_feedback_retained': True,
            'common_tools_and_knobs_unchanged': True, 'extra_requests': 0, 'write_back': False})

    def observe_decision(self, row):
        if not self.guidance_active:
            return
        execution = row.get('execution') or {}
        verdict = execution.get('verdict') or row.get('verdict') or {}
        if verdict.get('accepted'):
            return
        progress = execution.get('target_progress') or row.get('target_progress') or {}
        if (not execution.get('rolled_back') and progress.get('improved') is True
                and row.get('status') not in ('REJECTED_DECISION', 'UNVERIFIED')):
            return
        self.withdraw(self.active_references + self.active_knowledge,
            'reference_exposure_without_verified_progress', row.get('sequence'))

    def native_outcome(self, action, result):
        self.used.append(action['id'])
        selected = self.local_selection or {}
        M.T.event(self.H, self.project, 'memory_procedure_consumption', {
            'policy': self.execution_policy, 'candidate': action['id'], 'selection': selected,
            'flow_launched': result.get('flow_launched', False),
            'journal_ref': result.get('journal_ref'), 'status': result.get('status'),
            'rolled_back': result.get('rolled_back'), 'model_requests': 0,
            'causal_authority_granted': False, 'write_back': False})
        if result.get('rolled_back') or not ((result.get('verdict') or {}).get('accepted') or partial_retained(result)):
            self.native_failures += 1
            fid = selected.get('family_id')
            if fid:
                self.withdraw([fid], 'local_procedure_not_fully_accepted')
            else:
                raise M.IntegrityStop('Flexible local selection lacks its withdrawal identity')

    def gated_native_action(self):
        action = super().gated_native_action()
        if action is not None:
            # The chosen family is bound to the same typed state and config used
            # by choose_procedure; no fresh retrieval or extra model is needed.
            plan = self._last_local_choice
            self.local_selection['family_id'] = plan['family_id']
        return action

    def choose_procedure(self, **kwargs):
        self._last_local_choice = choose(**kwargs, blocked=self.blocked_families)
        return self._last_local_choice
