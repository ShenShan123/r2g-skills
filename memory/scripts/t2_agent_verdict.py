"""Agent-study terminal handling for proven native physical infeasibility.

The older experiment's terminal rules remain intact. A necessary flow-complete
condition can be false while later signoff checks were never measured. This
module records that distinction without manufacturing pass/fail signoff data.
"""
from __future__ import annotations
import json
import math
from pathlib import Path
import t2a_runtime as T

SCHEMA='agent-native-infeasibility-v1'


def task_failure(host, project):
    """Resolve a fresh setup-only residual which the legacy host labels physical."""
    original = host._task_failure(project)
    project = Path(project)
    pointer = project/'backend/.r2g_signoff_run'
    if original[0] != 'physical':
        return original
    if (project/'reports/t2a-workspace-unsafe.json').exists():
        return original
    try:
        if pointer.is_file():
            ref=json.loads(pointer.read_bytes())
            latest=ref['run_tag']
            active=project.resolve()/'backend'/latest
            if (not latest.startswith('RUN_') or Path(latest).name!=latest or not active.is_dir()
                    or active.resolve()!=active or ref.get('run_dir')!=str(active)):
                return original
        else:
            latest = max(p.name for p in (project/'backend').glob('RUN_*') if p.is_dir())
        reports = project/'reports'
        signoff = json.loads((reports/'strict_signoff.json').read_text())
        acceptance = json.loads((reports/'acceptance.json').read_text())
        ppa = json.loads((reports/'ppa.json').read_text())
        checks = acceptance['checks']
        failed = {key for key,value in checks.items() if value.get('result') == 'fail'}
        timing = ppa['summary']['timing']
        wns, tns = timing['setup_wns'], timing['setup_tns']
        detail = checks['A6_setup'].get('detail') or {}
        if (ppa['run_tag'] == signoff['run_tag'] == latest and not acceptance['unknown']
                and (reports/'acceptance.json').stat().st_mtime_ns >=
                    (reports/'strict_signoff.json').stat().st_mtime_ns
                and detail.get('setup_wns') == wns and detail.get('setup_tns') == tns
                and set(checks) == set(T.ACCEPTANCE_CHECKS) and failed == {'A6_setup'}
                and all(c.get('result') in ('pass', 'fail') for c in checks.values())
                and all(type(value) in (int, float) and math.isfinite(value) and -1e30 < value < 0
                        for value in (wns, tns))):
            # The matching route tools retain their own WNS and applicability checks.
            return 'timing', 'setup', 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return original


def native_failure(project,env):
    project=Path(project)
    if (project/'reports/t2a-workspace-unsafe.json').exists():return None
    proof=T.partial_execution_proof(project,env=env)
    if not proof:return None
    try:
        events=[json.loads(l) for l in (project/'reports/resource_ledger.jsonl').read_text().splitlines() if l.strip()]
        report=T.accounting_check(events,list((project/'backend').glob('RUN_*')))
        outcomes=[e for e in events if e.get('type')=='flow_run' and e.get('run_dir')==proof['run_dir']]
        if (not report['passed'] or len(outcomes)!=1 or outcomes[0].get('rc')!=2
                or outcomes[0].get('timeout') or outcomes[0].get('budget_stop')):return None
        return {'schema':SCHEMA,'proof':proof,'flow_outcome':outcomes[0],
                'accounting':report,'success_condition_failed':'A1_flow_complete',
                'unmeasured_checks':[k for k in T.ACCEPTANCE_CHECKS if k!='A1_flow_complete']}
    except (OSError,ValueError,TypeError,KeyError):return None


def attach_failure(project,env,verdict):
    if verdict.get('accepted') or verdict.get('final_layout'):return verdict
    if verdict.get('verification_stop') or verdict.get('execution_recovery') not in (None,'VERIFIED','PARTIAL_VERIFIED'):
        return verdict
    receipt=native_failure(project,env)
    return {**verdict,'accepted':False,'native_failure_receipt':receipt} if receipt else verdict


def terminal_verdict(H,project,env):
    return attach_failure(project,env,T.terminal_verdict(H,project,env))


def terminal_status(verdict):
    if verdict.get('technical_signoff'):
        return 'UNVERIFIED_OR_SAFETY_STOP'
    r=verdict.get('native_failure_receipt') or {}
    if (r.get('schema')==SCHEMA and (r.get('accounting') or {}).get('passed')
            and (r.get('proof') or {}).get('status')=='KNOWN_INCOMPLETE'
            and (r.get('flow_outcome') or {}).get('rc')==2 and verdict.get('accepted') is False
            and not verdict.get('final_layout') and not verdict.get('verification_stop')
            and verdict.get('execution_recovery') in (None,'VERIFIED','PARTIAL_VERIFIED')):
        return 'NOT_ACCEPTED'
    return T.terminal_status(verdict)


def terminal_reason(verdict,requests=0):
    if verdict.get('native_failure_receipt') and terminal_status(verdict)=='NOT_ACCEPTED':
        return 'measured_native_infeasibility'
    return T.terminal_reason(verdict,requests)
