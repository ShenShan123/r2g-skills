"""Recognize only fully evidenced, terminal synthesis skips in the DEV runner."""
import json

from bound_signoff import read_transition
from continuity import digest
from synth_guard import receipt
from t2_agent_verdict import terminal_status


def restored_failure(project, agent):
    decisions = agent.get('decisions') or []
    x = (decisions[-1].get('execution') or {}) if decisions else {}
    if x.get('status') != 'SYNTH_EQUIVALENT':
        return None
    last = agent['last']
    prior = last.get('judged_run')
    if not prior or not last.get('final_layout') or last.get('continuation_only'):
        raise ValueError('No bound failed signoff for equivalent synthesis')
    backend = project / 'backend'
    pointer = json.loads((backend / '.r2g_signoff_run').read_bytes())
    if (last.get('accepted') is not False or terminal_status(last) != 'NOT_ACCEPTED'
            or not last.get('final_layout') or pointer['run_tag'] != prior
            or pointer['run_dir'] != str(backend / prior)
            or (project / 'reports/t2a-workspace-unsafe.json').exists()):
        raise ValueError('No bound failed signoff for equivalent synthesis')
    for kind in ('def', 'gds'):
        if digest(backend / prior / 'results' / ('6_final.' + kind)) != pointer[kind + '_sha256']:
            raise ValueError('Restored layout mismatch')
    runs = sorted(p.name for p in backend.glob('RUN_*') if p.is_dir())
    pending = runs[runs.index(prior)+1:]
    ledger = [json.loads(s) for s in (project/'reports/resource_ledger.jsonl').read_text().splitlines()]
    for tag in reversed(pending):
        d, = [r['execution'] for r in decisions if (r.get('execution') or {}).get('synthesis_run') == tag]
        owner = json.loads((backend / tag / 'r2g_action.json').read_bytes())
        if (d['status'] != 'SYNTH_EQUIVALENT' or d['rolled_back'] is not True
                or d['flow_rc'] != 77 or d['flow_launched'] is not True
                or owner['run_tag'] != tag or owner['action_id'] != d['journal_ref']['action_id']
                or receipt(project, owner['action_id'], prior) != tag
                or sum(e.get('type') == 'synthesis_equivalent' and e.get('run') == tag
                       and e.get('prior') == prior and e.get('sequence') == d['sequence']
                       for e in ledger) != 1):
            raise ValueError('Unbound synthesis skip')
        snap = project/'reports/t2a-rollback'/f"turn-{d['sequence']}"
        for name in ('config.mk', 'constraint.sdc'):
            if digest(snap/'constraints'/name) != digest(project/'constraints'/name):
                raise ValueError('Synthesis rollback mismatch')
    if (not pending or pending[-1] != x['synthesis_run']
            or read_transition(project,last,verify_drc=True)[0]['status'] != 'MEASURED_SIGNOFF'):
        raise ValueError('Missing restored measurement')
    return dict(last, restored_after_identical_synthesis=pending)
