"""Opt-in engineering adapter for the existing agent-selected run loop.

Use a separate project and environment per episode. The caller supplies a
registered history bundle and the evidence summary from its DEV registration.
The bound store and the three-request ledger stay under the existing harness.
"""
import json
from pathlib import Path

from t2_agent_dispatch import IntegrityStop
from experiment_paths import relocated


def bind_memory(H, project, env, history, evidence, *, portfolio_policy=None):
    """Bind a frozen history. Pass portfolio_policy="portfolio-v14" for goal-scoped trials.

    With no policy argument, retain the original single-reference adapter.
    """
    import t2a_runtime as runtime
    import t2_tehm_effective_state as effective
    from engineer_executor import VERSION, period
    from t2_agent_memories import make_memory, TM0_FLEXIBLE_POLICY
    from tehm.snapshot import bind_snapshot
    from short_card import ShortCard

    adapter = ShortCard
    if portfolio_policy is not None:
        from portfolio_card import PortfolioCard, VERSION as portfolio_version
        if portfolio_policy != portfolio_version:
            raise IntegrityStop('Unsupported engineering portfolio policy')
        adapter = PortfolioCard

    history = relocated(history).resolve()
    project = Path(project)
    registration = json.loads((history/'registration.json').read_text())
    if registration.get('tehm_consumer_policy') != TM0_FLEXIBLE_POLICY:
        raise IntegrityStop('A registered flexible memory policy is required')
    if (env.get('R2G_RUN_BOUND_SIGNOFF') != '1' or env.get('R2G_INCREMENTAL_SIGNOFF') != '1'
            or env.get('R2G_ENGINEER_EXECUTOR') != VERSION):
        raise IntegrityStop('Engineering execution requires bound incremental signoff')
    manifest = json.loads(Path(env['R2G_TASK_MANIFEST']).read_text())
    if manifest.get('platform') != 'sky130hd':
        raise IntegrityStop('Unsupported engineering executor platform')
    period(manifest)
    snapshot = bind_snapshot(history/'agent-store', project/'.tehm-store')
    runtime.event(H, project, 'memory_snapshot', snapshot)
    env.update(TEHM_DB=str(project/'.tehm-store/tehm.sqlite'),
               TEHM_ARTIFACTS_ROOT=str(project/'.tehm-store/artifacts'),
               TEHM_EVIDENCE_CALIBER='main', TEHM_D1_REQUIRE_VERIFIED_POSITIVE='1',
               TEHM_WITNESS_BINDING_POLICY='observed-joint-v1', R2G_MEMORY_BACKEND='tehm',
               R2G_TEHM_V2_POLICY=str(history/'tehm-v2-policy.json'))
    effective.REGISTRY = history/'effective-defaults.json'
    return adapter(make_memory(H, project, 'TM0', history, env), evidence)


class PublicEngineer:
    """One current-layout advisory. No store, donor, native action or delegation."""
    from t2_tehm_local_capacity import VERSION as logic_only_policy
    route_history_enabled = True

    def __init__(self, H, project, env):
        from engineer_executor import ASAP7_VERSION, asap7_contract, period
        self.host = H
        self.project = Path(project)
        self.path = self.project/'manifest.json'
        self.manifest = json.loads(self.path.read_bytes())
        if (not asap7_contract(self.manifest) or Path(env['R2G_TASK_MANIFEST']) != self.path
                or env.get('R2G_ENGINEER_EXECUTOR') != ASAP7_VERSION
                or env.get('R2G_RUN_BOUND_SIGNOFF') != '1' or env.get('R2G_INCREMENTAL_SIGNOFF') != '1'
                or env.get('R2G_ENGINEER_SKILL_REFERENCE') == '1'
                or env.get('R2G_MEMORY_BACKEND','none') != 'none'
                or any(env.get(k) for k in ('TEHM_DB','TEHM_ARTIFACTS_ROOT','R2G_TEHM_V2_POLICY',
                                            'R2G_TEHM_PRIORITY_FILE','R2G_RECIPE_FILE'))):
            raise IntegrityStop('Unbound public engineering adapter or foreign memory')
        period(self.manifest)
        self.flow = Path(env['ORFS_ROOT'])/'flow'

    def bind_repair_context(self, context, verdict):
        self.context, self.verdict = context, verdict

    def agent_context(self, observation, gateway, *, records=()):
        from engineer_options import physical_reference, asap7_timing_reference
        from t2_attempt_feedback import read_bound_failure
        from t2a_runtime import event
        if self.manifest != json.loads(self.path.read_bytes()):
            raise IntegrityStop('Engineering task changed')
        observation.pop('public_engineering_reference', None)
        self.note = None
        v = self.verdict
        proof = v.get('partial_execution') or (v.get('native_failure_receipt') or {}).get('proof')
        if proof and not v.get('final_layout') and not v.get('technical_signoff'):
            state, _ = read_bound_failure(self.project, proof)
            if state == observation.get('current_physical_failure'):
                self.note = physical_reference(state,self.manifest,observation.get('last_execution_transition'))
                from routing_feedback import update_reference
                self.note = update_reference(self.note, records, observation, self.manifest, proof,
                    lambda kind,data: event(self.host,self.project,kind,data))
        elif v.get('final_layout') and not v.get('technical_signoff'):
            self.note = asap7_timing_reference(self.project,self.manifest,v,self.context,self.flow)
        if self.note:
            observation['public_engineering_reference'] = {k:v for k,v in self.note.items() if k!='source_ids'}
        event(self.host,self.project,'public_engineering_reference',dict(
            selected=(self.note or {}).get('id'),source_ids=(self.note or {}).get('source_ids',[]),
            automatic_execution=False,write_back=False))
        return ''

    def consume(self, messages, prefix):
        from t2_tehm_agent_memory import digest, verify_request
        from t2a_runtime import event
        data = json.loads(messages[-1]['content'].removeprefix('Current evidence:\n'))
        shown = data.get('public_engineering_reference')
        if shown != ({k:v for k,v in self.note.items() if k!='source_ids'} if self.note else None):
            raise IntegrityStop('Public engineering reference changed during rendering')
        receipt = verify_request(self.project,dict(request_prefix=Path(prefix).name,
            messages_sha256=digest(messages), selected_skill=(self.note or {}).get('id'),
            automatic_execution=False,write_back=False))
        if not receipt['serialized_request_present']:
            raise IntegrityStop('Missing public engineering request')
        event(self.host,self.project,'public_engineering_consumption',receipt)


def bind_public_engineer(H, project, env):
    return PublicEngineer(H, project, env)
