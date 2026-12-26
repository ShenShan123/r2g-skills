"""Run-bound signoff observations and optional, advisory engineering evidence."""
from pathlib import Path
import json
import math
import re

import t2a_envelope as envelope
import t2a_runtime as runtime
from t2_tehm_effective_state import current_execution, load_registry, resolve

TIMING_CHECKS = ('A6_setup', 'A7_hold', 'A8_drv_limits')
TIMING_FIELDS = ('setup_wns', 'setup_tns', 'hold_wns', 'hold_tns', 'setup_violation_count',
                 'hold_violation_count', 'max_slew_violations', 'max_cap_violations')


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def text(path):
    return path.read_text(errors='replace') if path.is_file() else ''


def measured(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e30


def current_run(project, verdict):
    project = Path(project)
    pointer = read(project/'backend/.r2g_signoff_run')
    tag = verdict.get('judged_run')
    if not tag or tag != pointer.get('run_tag') or Path(tag).name != tag:
        return None
    run = (project/'backend'/tag).resolve()
    if not run.is_relative_to((project/'backend').resolve()) or not run.is_dir():
        return None
    return run


def observation_for(project, verdict):
    """Keep current verifier decisions distinct from the configuration/area envelope."""
    run = current_run(project, verdict)
    result = {'status': 'UNKNOWN', 'accepted': None, 'failed_checks': [], 'unknown_checks': [],
              'timing_ns': {}, 'run_tag': None, 'post_cts': None}
    if run is None or verdict.get('technical_signoff'):
        return result
    a = verdict.get('acceptance') or {}
    if not isinstance(a.get('failed'), list) or not isinstance(a.get('unknown'), list):
        return result
    ppa = read(Path(project)/'reports/ppa.json')
    timing = (ppa.get('summary') or {}).get('timing') or {}
    timing = {k:v for k,v in timing.items() if k in TIMING_FIELDS and measured(v)} if ppa.get('run_tag')==run.name else {}
    stages = {item['stage']:item.get('status') for line in text(run/'stage_log.jsonl').splitlines()
              if line.strip() for item in [json.loads(line)]}
    clock = (a.get('checks') or {}).get('A9_task_clock')
    if isinstance(clock, dict):
        clock = clock.get('result')
    status = 'FAIL' if a['failed'] or (verdict.get('envelope') or {}).get('status')=='FAIL' else (
        'PASS' if verdict.get('accepted') is True and a.get('accepted') is True and not a['unknown'] else 'UNKNOWN')
    extra={}
    if 'A2_drc_full_deck' in a['failed']:
        from bound_signoff import read_transition
        obs,_=read_transition(project,verdict)
        if obs.get('drc_counts'):
            extra['drc_by_rule']=obs['drc_counts']
    return {**extra,'status':status,'accepted':{'PASS':True,'FAIL':False}.get(status),'failed_checks':a['failed'],
            'unknown_checks':a['unknown'],'run_tag':run.name,
            'timing_ns':{k:v for k,v in timing.items() if k.endswith(('_wns','_tns'))},
            'timing_counts':{k:v for k,v in timing.items() if not k.endswith(('_wns','_tns'))},
            'post_cts':stages.get('cts')==stages.get('finish')==0 and clock=='pass'}


def full_adders(report):
    path = next((part.split('data arrival time',1)[0] for part in report.split('Startpoint: ')[1:]
                 if 'Path Type: max' in part and 'VIOLATED' in part),'')
    return len(re.findall(r'/SUM \(sky130_fd_sc_hd__fa_\d+\)',path))


def select(project, manifest, signoff, verdict, *, allow_other_known_failures=False):
    if signoff['status']!='FAIL' or signoff['unknown_checks'] or not signoff['post_cts']:
        return None
    if (verdict.get('envelope') or {}).get('status')!='PASS':
        return None
    # ASAP7 uses the isolated public adapter and never the SKY donor registry.
    if manifest.get('platform') == 'asap7':
        return None
    fails=signoff['failed_checks']
    t=signoff['timing_ns']
    if 'A6_setup' in fails and measured(t.get('setup_wns')) and t['setup_wns']<0:
        # Match the action and its bound effective prestate, never infer a path
        # merely from the platform default or the presence of adder extraction.
        knob='ADDER_MAP_FILE'
        action={knob:''}
        project=Path(project)
        cfgfile=project/'constraints/config.mk'
        cfg=envelope.effective_config(text(cfgfile))
        run=current_run(project,verdict)
        registry=load_registry()
        active=resolve(cfg,action,registry,execution=current_execution(project,cfgfile))[knob]
        if (run is not None and (fails==['A6_setup'] or allow_other_known_failures)
                and active['status']=='KNOWN'
                and active['value']==registry['literal_file_knobs'][knob]['path']
                and 'Executing EXTRACT_FA pass' in text(run/'logs/1_2_yosys.log')
                and envelope.check_config(manifest,{**cfg,**action},project=project)['ok']):
            count=full_adders(text(run/'reports_orfs/6_finish.rpt'))
            if count>1:
                return {'id':'sky130hd_adder_mapping','observed_full_adder_sum_arcs':count,
                        'proposed_operation':{'operation':'repair','arguments':{'set':action,'unset':[],
                                                'rerun_from':'synth','rationale':'Compare technology mapping on the failing full-adder path.'}},
                        'source':'upstream ORFS sky130hd Ibex config and three audited independent DEV trials',
                        'measured_dev_outcomes':{'strict_pass':2,'area_rejection_rolled_back':1,
                                                'worst_observed_stdcell_growth_percent':59.86},
                        'verification':'Check WNS/TNS and full area, DRC, LVS and signoff before retaining.',
                        'authority':'optional_reference'}
        if 'A8_drv_limits' not in fails:
            return {'id':'cts_setup_resizer',
                    'source':'OpenROAD resizer documentation, repair_timing -setup with propagated clocks',
                    'verification':'Use an available contract-authorized ORFS action for the measured setup deficit. Confirm it changes the active pass, then recheck setup, hold, DRV and area.',
                    'authority':'optional_reference'}
    return None


def add_observation(H,project,env,manifest,last,observation,records):
    signoff=observation_for(project,last)
    observation['current_signoff']=signoff
    use_skill=env.get('R2G_ENGINEER_SKILL_REFERENCE')=='1'
    offered=select(project,manifest,signoff,last) if use_skill else None
    # A reference is optional and appears at most once for a task. Subsequent
    # requests get the checked outcome and current state from the normal runner.
    if offered and not records:
        observation['engineer_skill_reference']=offered
    runtime.event(H,project,'skill_observation',{'run_tag':signoff['run_tag'],'failed_checks':signoff['failed_checks'],
        'status':signoff['status'],'online_reference_enabled':use_skill,
        'skill_id':offered['id'] if offered and not records else None,
        'automatic_execution':False})
