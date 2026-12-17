"""Registered low-overhead consumer, using the unchanged original history."""
import json
from pathlib import Path

import t2_agent_memories as M
from t2_tehm_targeted_memory import TargetedMemory
from t2_tehm_local_capacity import VERSION, MIN_SOURCE_GROUPS, capacity_groups


class LogicMemory(TargetedMemory):
    logic_only_policy = VERSION

    def __init__(self, H, project, arm, root, env):
        registration = json.loads((Path(root) / 'registration.json').read_text())
        if registration.get('tehm_logic_policy') != VERSION:
            raise M.IntegrityStop('Low-overhead memory requires its own registration')
        flag = registration.get('tehm_logic_negative_reference', False)
        if type(flag) is not bool:
            raise M.IntegrityStop('Negative-reference switch must be an explicit boolean')
        super().__init__(H, project, arm, root, env)
        self.negative_reference_enabled = flag
        self.negative_signatures_shown = set()

    def native_action(self):
        # These old terminal paths need no evidence scan. Preserve their events.
        if self.experience_disabled or len(self.used) >= 3:
            return super().native_action()
        situation = self.current_situation()
        units, index, excluded, refs = self.evidence()
        groups = capacity_groups(units, index, excluded, situation)
        if groups is not None and len(groups) < MIN_SOURCE_GROUPS:
            M.T.event(self.H, self.project, 'memory_local_capacity', {
                'version': VERSION, 'eligible': False,
                'reason': 'insufficient_positive_source_capacity',
                'source_groups': groups, 'minimum_source_groups': MIN_SOURCE_GROUPS,
                'evidence_binding': refs, 'skipped_native_diagnose': True,
                'reference_lookup_unchanged': True, 'action_executed': False})
            return None
        # Unknown context and possibly sufficient pools always use the old gate.
        return super().native_action()

    def render_context(self, cards, situation, signature, native):
        result = super().render_context(cards, situation, signature, native)
        text, ids, receipt = result
        if (text or not self.negative_reference_enabled
                or signature in self.negative_signatures_shown):
            return result
        # No dependency on the optional renderer on the default path.
        from t2_tehm_negative_reference import render_negative
        units, index, excluded, refs = self.evidence()
        cfg = M.E.effective_config((self.project / 'constraints/config.mk').read_text())
        manifest = json.loads((self.project / 'manifest.json').read_text())
        text, ids, negative = render_negative(
            signature=signature, situation=situation, cfg=cfg, units=units,
            index=index, excluded=excluded, manifest=manifest,
            blocked=self.blocked_families, tokenizer=self.tokenizer)
        if not text:
            return result
        self.negative_signatures_shown.add(signature)
        return text, ids, {**negative, 'evidence_binding': refs,
                           'omitted': receipt.get('omitted', [])}
