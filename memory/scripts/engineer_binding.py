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
    """Bind a frozen history. Pass portfolio_policy="portfolio-v12" for goal-scoped trials.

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
