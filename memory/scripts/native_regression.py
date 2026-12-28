"""Episode-only review of a synthesis trial that lost a routed layout.

The observation belongs to the whole edit and restart, not a causal claim
about any one knob. It may narrow setup delegation, never authorize an edit.
"""
from hashlib import sha256
import json
from pathlib import Path

from bound_signoff import read_transition
from continuity import INVALID, digest, inherited_synth, load, restoration_identity
from effective_actions import active
from engineer_executor import ABC, audit, restart
from t2_attempt_feedback import _native_attempt_summary, read_bound_failure
from t2a_envelope import effective_config


# Compare across one retained timing step only. A change to any other input,
# including placement density, utilization or routing capacity, ends the review.
TIMING = {'ENABLE_PLACE_REPAIR_TIMING', 'TNS_END_PERCENT', 'SETUP_SLACK_MARGIN'}


def _journal(project, x):
    ref = x['journal_ref']
    action = ref['action_id']
    if (ref['file'] != 'reports/fix_log.jsonl' or type(x['sequence']) is not int
            or action != f"agent:{project.name}#{x['sequence']}"):
        raise ValueError('wrong journal')
    line, = [line for line in (project/ref['file']).read_bytes().splitlines()
             if json.loads(line).get('action_id') == action]
    row = json.loads(line)
    if (sha256(line).hexdigest() != ref['row_sha256'] or row['iter'] != x['sequence']
            or row['from_stage'] != x['rerun_from'] or row['config_delta'] != x['effective_delta']
            or row['rolled_back'] is not x['rolled_back'] or row['flow_rc'] != x['flow_rc']
            or row['post_run_candidates'] != [x['attempt_observation']['run']]
            or row['acceptance_result'] != x['verdict'] or row['attempt_evidence'] != x['attempt_evidence']
            or row['attempt_observation'] != x['attempt_observation']):
        raise ValueError('unbound trial')
    return row


def _synth(run):
    """Check the actual synthesized database, including incremental lineage."""
    rows = [r for r in map(json.loads, (run/'stage_artifact_manifest.jsonl').read_text().splitlines())
            if r['stage'] == 'synth']
    if not rows:
        return inherited_synth(run)['artifact_sha256']
    row, = rows
    odb = run/'results/1_synth.odb'
    if (row['status'] != 0 or row['run_tag'] != run.name or row['artifact'] != odb.name
            or odb.resolve() != odb or not odb.stat().st_size or digest(odb) != row['sha256']):
        raise ValueError('unbound synthesis')
    return row['sha256']


def _config(root):
    return effective_config((root/'constraints/config.mk').read_text())


def _changed(a, b):
    return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}


def _same_observation(recorded, reopened, *, archived):
    """Require the original trial's artifacts even when the WNS still matches."""
    if recorded['run']!=reopened['run'] or recorded['config_sha256']!=reopened['config_sha256']:
        return False
    original = dict(recorded['hashes'])
    current = reopened['hashes']
    # The rollback snapshot omits the live strict checker report. The additional
    # DRC checks at review time must never replace any originally recorded field.
    if archived and 'strict_signoff.json' not in current:
        original.pop('strict_signoff.json')
    return (current.keys()-original.keys() <= {'drc.json','drc_deck'}
            and all(digest and current.get(k)==digest for k,digest in original.items()))


def review(project, executions, *, snapshot=None):
    """Reopen both trials at selection and rebind. Missing facts cannot veto.

    snapshot is the current pre-edit snapshot for an offline prefix replay.
    """
    try:
        x, kept = executions
        edit = x['effective_delta']
        step = kept['effective_delta']
        part = kept['partial_continuation']
        if (not edit or x['rerun_from'] != 'synth' or x['applied'].get('unset')
                or restart('finish', {'set': edit}) != 'synth'
                or (x['applied'].get('set') or x['applied'].get('config_edits')) != edit
                or x['verdict']['accepted'] is not False or x['verdict'].get('final_layout')
                or kept['flow_launched'] is not True or kept['flow_rc'] != 0 or kept['status'] != 'RETAINED'
                or kept['rolled_back'] is not False or not step or not step.keys() <= TIMING
                or kept['applied'].get('unset') or part['retained'] is not True
                or part['setup_advanced'] is not True or kept['verdict']['envelope']['status'] != 'PASS'):
            return
        signal = _native_attempt_summary(x)
        if not signal or signal.get('stage') != 'route' or not signal.get('total_overflow'):
            return
        project = Path(project).resolve()
        old, new = _journal(project, x), _journal(project, kept)
        if new['parent_action'] != old['action_id'] or new['pre_run_tag'] != part['pre_run']:
            return
        snap = project/'reports/t2a-rollback'/f"turn-{x['sequence']}"
        rejected = snap/'rejected'
        root = snapshot or project
        restored = snap.parent/f"turn-{kept['sequence']}"
        link = restoration_identity(project, snap.name, None, snapshot=restored)
        if (link['status'] != 'MATCH' or link['before'] != old['pre_run_tag']
                or link['after'] != new['pre_run_tag']):
            return
        before, prior = read_transition(project, None, snapshot=snap)
        now, proof = read_transition(project, kept['verdict'], snapshot=snapshot,
                                     action_id=new['action_id'], verify_drc=True)
        if (before['run'] != old['pre_run_tag'] or now != kept['attempt_observation']
                or now['run'] != part['post_run'] or now['run'] == before['run']
                or any(s['status'] != 'MEASURED_SIGNOFF' or s['failed_checks'] != ['A6_setup']
                       or s['area_violations'] for s in (before, now))
                or not active(project, root, proof)
                or not prior['config_sha256'] == x['pre_config_sha256'] == kept['pre_config_sha256']
                or not _same_observation(kept['attempt_evidence'],proof,archived=snapshot is not None)):
            return
        evidence = x['attempt_evidence']
        failed = evidence['proof']
        trial = Path(failed['run_dir'])
        obs, binding = read_bound_failure(project, failed)
        owner = trial/'r2g_action.json'
        owners = [p for p in (project/'backend').glob('RUN_*/r2g_action.json')
                  if load(p)['action_id'] == old['action_id']]
        if (obs != x['attempt_observation'] or binding['effective_config_sha256'] != evidence['effective_config_sha256']
                or owners != [owner] or load(owner)['run_tag'] != trial.name
                or digest(owner) != evidence['action_owner_sha256']
                or digest(rejected/'constraints/config.mk') != failed['config_sha256']
                or any(digest(d/'constraints/constraint.sdc') != failed['sdc_sha256']
                       for d in (snap, rejected, root))):
            return
        original = _config(snap)
        if (original != old['config_before'] or original != new['config_before']
                or not {**original, **edit} == _config(rejected) == old['cumulative_config']
                or not {**original, **step} == _config(root) == new['cumulative_config']
                or _changed(original, old['cumulative_config']) != edit.keys()):
            return
        parent, current = [project/'backend'/o['run'] for o in (before, now)]
        a, b, bad = [load(r/'effective-config.json')['effective'] for r in (parent, current, trial)]
        # A fresh synthesis can replace a stock ABC driver setting. Record
        # that difference and never credit the result to the isolated knob.
        extra = _changed(a, bad) - edit.keys()
        if (extra - {ABC} or not _changed(a, b) <= TIMING or any(b[k]['value'] != v for k,v in step.items())
                or any(bad[k]['value'] != v or a[k]['value'] == v for k,v in edit.items())):
            return
        receipt, = [r for r in map(json.loads, (trial/'executor.jsonl').read_text().splitlines())
                    if r['stage'] == 'synth']
        values = {k:v['value'] for k,v in bad.items()}
        if receipt != audit('synth', values, trial/'logs', trial/'objects'):
            return
        baseline = link['artifacts']['1_synth.odb'][0]
        rejected_synth = _synth(trial)
        if _synth(current) != baseline or rejected_synth == baseline:
            return
        return dict(sequence=x['sequence'], prior=before['run'], trial=trial.name, current=now['run'],
                    edit=edit, signal=signal, retained=step, synth_sha256=baseline,
                    trial_synth_sha256=rejected_synth, recovery=link['after'],
                    other_effective_changes={k:[a[k]['value'],bad[k]['value']] for k in extra},
                    action_id=old['action_id'], journal_sha256=x['journal_ref']['row_sha256'])
    except INVALID:
        return


def matches(option, record):
    action = option.get('proposed_operation', {}).get('arguments', {})
    return bool(record and option.get('run_tag') == record['current'] and not action.get('unset')
                and action.get('rerun_from') == 'synth' and action.get('set') == record['edit'])
