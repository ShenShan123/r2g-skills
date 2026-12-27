"""Episode-local review of a repeated ABC target after a utilization change.

The prior trial's recorded synthesis digest is a ranking signal only. It
cannot establish equivalent execution, reuse a verdict or authorize a trial.
"""
import json
from pathlib import Path

from continuity import digest, load
from engineer_executor import ABC, VERSION, audit
from effective_actions import INVALID
from native_regression import _journal


def review(project, recent, proof):
    try:
        old, kept = recent
        edit = old['effective_delta']
        step = kept['effective_delta']
        if (set(edit) != {ABC} or set(step) != {'CORE_UTILIZATION'}
                or old['rerun_from'] != 'synth' or kept['rerun_from'] != 'floorplan'
                or old['rolled_back'] is not True or old['status'] != 'FAILED'
                or kept['rolled_back'] is not False or kept['status'] != 'RETAINED'
                or kept['partial_continuation']['setup_advanced'] is not True
                or kept['partial_continuation']['retained'] is not True
                or kept['attempt_observation']['run'] != proof['run']):
            return
        project = Path(project).resolve()
        prior, current = [_journal(project, x) for x in recent]
        inherited = proof['inherited_synth']
        if (current['parent_action'] != prior['action_id']
                or current['pre_run_tag'] != inherited['run']
                or prior['config_before'] != current['config_before']
                or prior['step_feedback']['step_assessment']['effect'] != 'setup_unchanged'
                or proof['config_sha256'] != kept['attempt_evidence']['config_sha256']
                or any(not value or proof['hashes'].get(k) != value
                       for k,value in kept['attempt_evidence']['hashes'].items()
                       if k != 'r2g_action.json')):  # Owner checked separately against the journal.
            return
        task = load(project/'manifest.json')
        if task.get('engineer_executor') != VERSION or task.get('platform') != 'sky130hd':
            return
        manifest = digest(project/'manifest.json')
        configs = []
        for x, row in zip(recent, (prior, current)):
            obs, evidence = x['attempt_observation'], x['attempt_evidence']
            applied = x['applied']
            if (applied.get('unset') or (applied.get('set') or applied.get('config_edits')) != x['effective_delta']
                    or row['step_feedback']['status'] != x['status'] or row['step_feedback']['unset']
                    or row['step_feedback']['edit'] != x['effective_delta']):
                return
            v = x['verdict']
            run = project/'backend'/obs['run']
            if (not obs['run'].startswith('RUN_') or run.resolve() != run or run.parent != project/'backend'
                    or obs['run'] != evidence['run'] or obs['run'] != v['judged_run']
                    or x['flow_rc'] != 0 or x['flow_launched'] is not True
                    or v['accepted'] is not False or v['acceptance']['unknown'] != []
                    or v['acceptance']['failed'] != ['A6_setup'] or v['envelope']['status'] != 'PASS'
                    or obs['status'] != 'MEASURED_SIGNOFF' or obs['hold_check'] != 'pass'
                    or evidence['hashes']['manifest.json'] != manifest
                    or digest(run/'effective-config.json') != evidence['hashes']['effective-config.json']
                    or digest(run/'r2g_action.json') != evidence['hashes']['r2g_action.json']):
                return
            cfg = load(run/'effective-config.json')
            owner = load(run/'r2g_action.json')
            if (cfg['status'] != 'PASS' or cfg['errors'] or cfg['manifest_sha256'] != manifest
                    or owner['run_tag'] != run.name or owner['action_id'] != x['journal_ref']['action_id']
                    or cfg['project_config_sha256'] != evidence['config_sha256']):
                return
            configs.append(cfg['effective'])
        a, b = configs
        if ({k for k in a.keys() | b.keys() if a.get(k) != b.get(k)} != edit.keys() | step.keys()
                or a[ABC]['value'] != edit[ABC] or b['CORE_UTILIZATION']['value'] != step['CORE_UTILIZATION']
                or int(b[ABC]['value']) != inherited['receipt']['ps']):
            return
        # The live context already validates the inherited synthesis. Recheck
        # the link and executor receipts when consuming a recorded prefix too.
        current_run = project/'backend'/proof['run']
        parent = project/'backend'/inherited['run']
        if (parent.parent != project/'backend' or parent.resolve() != parent
                or digest(current_run/'resume_meta.json') != inherited['resume_sha256']
                or digest(parent/'executor.jsonl') != inherited['parent_receipt_sha256']):
            return
        link = load(current_run/'resume_meta.json')['parent_lineage']['synth']
        if (link['verified'] is not True or link['parent_run'] != parent.name
                or link['sha256'] != inherited['artifact_sha256'] or link['parent_sha256'] != link['sha256']):
            return
        trial = project/'backend'/old['attempt_observation']['run']
        stage, = [r for r in map(json.loads, (trial/'stage_artifact_manifest.jsonl').read_text().splitlines())
                  if r['stage'] == 'synth']
        if (stage['run_tag'] != trial.name or stage['status'] != 0 or stage['artifact'] != '1_synth.odb'
                or not stage['sha256'] or stage['sha256'] != inherited['artifact_sha256']):
            return
        # Archived prefixes can retain stage receipts after ODB cleanup.
        # Any available artifact must agree with its recorded digest.
        odb = trial/'results/1_synth.odb'
        if odb.resolve() != odb or (odb.exists() and digest(odb) != stage['sha256']):
            return
        executed = audit('synth', {k:v['value'] for k,v in a.items()}, trial/'logs', trial/'objects')
        recorded, = [r for r in map(json.loads, (trial/'executor.jsonl').read_text().splitlines())
                     if r['stage'] == 'synth']
        if (executed != recorded or executed['abc_script'] != inherited['receipt']['abc_script']
                or executed['ps'] != int(edit[ABC])):
            return
        return dict(sequence=old['sequence'], trial=trial.name, current=proof['run'], edit=edit,
                    recorded_synth_sha256=stage['sha256'], journal_sha256=old['journal_ref']['row_sha256'])
    except INVALID:
        return
