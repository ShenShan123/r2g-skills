"""Run a single TEHM release on the registered SKY130HD residual intersection.

Prepare only in a fresh maintenance export. No writes to the archived runs.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import time

import engineer_portfolio_dev as dev
from engineer_component_dev import CODE, ROOT, cfg_text, digest, read, require, save
from t2a_envelope import effective_config
from t2_tehm_execution_policy import load_evidence

VERSION = 'sky130hd-three-common35-v1'
AREA_PAIR = 'sky130hd-soft-stdcell-area-paired-v1'
AREA_PAIR_IDS = ('C00231', 'C00838', 'C00924')
BASE = ('NB', 'RECIPE', 'TM0')
MIN_FREE = 90 * (1 << 30)


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def roster(audit):
    row, = [x for x in rows(audit/'summary.csv') if x['group']=='SKY100_three' and x['method']=='TEHM']
    ids = row['ids'].split('|')
    cells = [x for x in rows(audit/'cells.csv') if x['batch']=='SKY100' and x['common_three']=='1']
    require(len(ids)==len(set(ids))==int(row['n'])==35 and len(cells)==105, 'Unexpected cohort')
    result = {}
    for i in ids:
        group = [x for x in cells if x['design']==i]
        require({x['arm'] for x in group}==set(BASE) and
                len({x['state_hash'] for x in group})==1 and all(
                x['state_hash'] and x['category']=='measured' and x['initial_failed'] for x in group),
                'Unpaired audit row: '+i)
        result[i] = {x['arm']:x for x in group}
    return result


def check_isolation(i, repo, files, origins):
    rtl = {v for k,v in files.items() if k.startswith('rtl/')}
    require(rtl and repo, 'Source identity unavailable: '+i)
    for other, src in origins.items():
        require(i!=other and src['repository'].lower().rstrip('/')!=repo.lower().rstrip('/')
                and not rtl.intersection(src['hashes']), 'Shared donor lineage: '+i)


def observed(first, timing):
    a = first['acceptance']
    env = first['envelope']
    require(first['final_layout'] and first['judged_run'] and not a['unknown'] and
            len(a['checks'])==11 and set(a['checks'].values()) <= {'pass','fail'} and
            sorted(k for k,v in a['checks'].items() if v=='fail')==sorted(a['failed']) and
            not env['area']['unverified'] and env['status'] in ('PASS','FAIL') and
            all(dev.repair_residual.valid_ns(timing.get(k)) for k in ('setup_wns','hold_wns','setup_tns')),
            'Unmeasured or incomplete starting state')
    return dict(clock=first['final_clk_period'], checks=a['checks'], area=env['area']['metrics'],
                envelope=env['status'], drc=first['drc'], lvs=first['lvs'],
                timing={k:timing[k] for k in ('setup_wns','hold_wns','setup_tns')})


def qualify(project, first, manifest, row):
    control = ROOT/'controls'/(row['id']+'.json')
    if manifest.get('initial_utilization_pilot'):
        return qualify_utilization(project, first, manifest, row, control)
    expected = read(control)['observation']
    obs,proof = dev.read_transition(project, first, verify_drc=True)
    initial = dev.observation_for(project,first)
    actual = observed(first,initial['timing_ns'])
    delta = [k for k in expected if expected[k]!=actual[k]]
    if initial['status']!='FAIL' or not initial['post_cts'] or initial['unknown_checks'] or not initial['failed_checks']:
        delta.append('initial_status')
    if obs['status']!='MEASURED_SIGNOFF' or proof['config_sha256']!=manifest['initial_config_sha256']:
        delta.append('unbound_configuration')
    row.update(qualification_observation=initial, initial_proof=proof, starting_differences=delta,
               control_input_sha256=digest(control), eligible_reference=None)
    return not delta


def qualify_utilization(project, first, manifest, row, control):
    """Bind the new starting state to its own execution, not the 20% measurements."""
    settings = dict(control_input_sha256=digest(control), eligible_reference=None)
    native = (first.get('native_failure_receipt') or {}).get('proof')
    if native:
        from t2_attempt_feedback import read_bound_failure
        observation, proof = read_bound_failure(project,native)
        if (observation['status']!='MEASURED_NATIVE_FAILURE'
                or native['config_sha256']!=manifest['initial_config_sha256']):
            return False
        row.update(**settings,initial_native_failure=observation,initial_proof=proof,
                   starting_signature={k:v for k,v in observation.items() if k!='run'},
                   starting_differences=[])
        return True
    obs,proof=dev.read_transition(project,first,verify_drc=True)
    if obs['status']!='MEASURED_SIGNOFF' or proof['config_sha256']!=manifest['initial_config_sha256']:
        return False
    initial=dev.observation_for(project,first)
    if initial['status'] not in ('PASS','FAIL') or not initial['post_cts'] or initial['unknown_checks']:
        return False
    row.update(**settings,qualification_observation=initial,initial_proof=proof,
               starting_signature=observed(first,initial['timing_ns']),starting_differences=[])
    return True


def prepare(previous, audit, sky, tools, width, *, area_pair=False, first_cpu=64, initial_utilization=None):
    require(CODE.name=='code' and (ROOT/'snapshot.json').exists() and not (ROOT/'registration.json').exists(),
            'Use a fresh maintenance export')
    require(1<=width<=8 and set(range(first_cpu,first_cpu+8*width))<=os.sched_getaffinity(0),'CPU slots unavailable')
    require(initial_utilization is None or area_pair and 5<=initial_utilization<=90,
            'Initial utilization override requires the paired pilot and a valid percentage')
    rev = dev.validate_code()
    dev.gate_check(CODE)
    online = dev.configure()
    require(digest(previous/'registration.json')==(previous/'registration.sha256').read_text().strip(),
            'Previous registration changed')
    ref = read(previous/'registration.json')
    require(ref['portfolio_policy']==dev.PORTFOLIO and ref['max_requests_per_episode']==3 and
            ref['max_engineer_trials']==dev.LIMIT==10 and ref['model']=='deepseek-flash'
            and not ref['write_back'] and ref['platform']=='sky130hd' and ref['clock_ns']==5
            and ref['online']==online and ref['component_evidence'] is None, 'DEV policy drift')
    require(digest(audit/'repair_residual.py')==digest(Path(dev.repair_residual.__file__)), 'Metric drift')
    cohort = roster(audit)
    if area_pair:
        cohort = {i:cohort[i] for i in AREA_PAIR_IDS}
    tasks = {t['id']:t for t in read(sky/'registration.json')['tasks']}
    history = Path(ref['history'])
    pins = {k:h for k,h in ref['pins'].items() if Path(k).is_relative_to(tools) or Path(k).is_relative_to(history)}
    for k,h in pins.items():
        require(digest(Path(k))==h,'Changed frozen input: '+k)
    for name in ('inputs','episodes','receipts','work','preflight','online-phase','logs','ledgers','controls'):
        (ROOT/name).mkdir()
    for src in (previous/'inputs').iterdir():
        require(digest(src)==ref['pins'][str(src)],'Changed worker inputs')
        shutil.copyfile(src,dev.INPUTS/src.name)
    require(read(dev.INPUTS/'budget.json')==dev.episode_budget() and
            read(dev.INPUTS/'online-budget.json')==dev.PHASE_BUDGET, 'Budget drift')
    units,_,_,refs=load_evidence(history,{'R2G_TEHM_V2_POLICY':str(history/'tehm-v2-policy.json')})
    exclusion = read(history/'exclusions.json')
    origins = {k:exclusion['lineages'][k] for k in exclusion['kept_origins']}
    require(set(origins)==set(ref['history_isolation']['donors'])=={u['source_handoff_id'] for u in units},
            'History origin mismatch')
    subprocess.run([sys.executable,'-B',CODE/'memory/scripts/engineer_orfs/prepare_overlay.py',
                    tools/'OpenROAD-flow-scripts-clean/flow',ROOT/'orfs',
                    tools/'tehm-toolchain/yosys/bin/yosys-abc'],check=True)
    jobs=[]
    for n,(i,base) in enumerate(cohort.items()):
        t=tasks[i]
        src=Path(t['template'])
        require(src==sky/'tasks'/i and digest(src/'manifest.json')==t['pins'][str(src/'manifest.json')],
                'Template identity changed: '+i)
        manifest=read(src/'manifest.json')
        require(manifest['source_handoff_id']==i and manifest['expected_clock_period_ns']==5
                and all(not Path(k).is_absolute() and '..' not in Path(k).parts
                        for k in manifest['immutable']['files']), 'Wrong source')
        check_isolation(i,t['source_repository'],manifest['immutable']['files'],origins)
        b=base['NB']
        path=audit.parent/b['receipt']
        require(path.is_relative_to(sky) and digest(path)==b['sha256'], 'Bad control receipt: '+i)
        raw=read(path)
        first=raw['initial']
        require(first['judged_run']==b['initial_tag'] and sorted(first['final_config'].replace(raw['project']+'/',str(src)+'/').splitlines())
                ==sorted((src/'constraints/config.mk').read_text().splitlines()), 'Starting configuration differs: '+i)
        expected=observed(first,{x:float(b['initial_'+x+'_ns']) for x in ('setup_wns','hold_wns','setup_tns')})
        if area_pair:
            require(expected['envelope']=='PASS' and expected['area']['stdcell']['cap']==.55
                    and all(expected['area'][k]['cap']==1. for k in ('core','die')),
                    'Expected original measured area contract: '+i)
            expected['area']['stdcell'].update(cap=None,soft_rel_increase=.55)
            manifest['area']['stdcell'].update(max_rel_increase=None,soft_rel_increase=.55)
        control=ROOT/'controls'/(i+'.json')
        save(control,dict(observation=expected,controls=base,repository=t['source_repository']))
        manifest['allowlist']['ADDER_MAP_FILE']=dict(type='enum',values=[''])
        dev.executor.configure(manifest)
        manifest['initial_mapping']='table2-stock-area-v1'
        manifest['allowlist']['R2G_PIN_AVOID']=dict(type='enum',values=['1'])
        if initial_utilization is not None:
            start=manifest['initial_config']
            require(start.get('CORE_UTILIZATION')=='20' and not any(start.get(k)
                    for k in ('DIE_AREA','CORE_AREA','FLOORPLAN_DEF','FOOTPRINT')),
                    'Expected utilization-based 20% reference: '+i)
            manifest['initial_utilization_pilot']=initial_utilization
            start['CORE_UTILIZATION']=str(initial_utilization)
        for label in (('NB','TEHM') if area_pair else ('TEHM',)):
            name=i+'--'+label
            slot=first_cpu+8*(len(jobs)%width)
            cpus=list(range(slot,slot+8))
            cfg=dev.create_cell(src,manifest,manifest['initial_config'],name,{},cpus)
            project=ROOT/'episodes'/name
            expected_cfg=first['final_config'].replace(raw['project']+'/',str(project)+'/')
            if initial_utilization is not None:
                expected_cfg=cfg_text({**effective_config(expected_cfg),'CORE_UTILIZATION':str(initial_utilization)})
            require(cfg.get('ABC_AREA')=='1' and cfg.get(dev.executor.ABC)=='5' and cfg.get('ADDER_MAP_FILE')
                    and (initial_utilization is None or cfg.get('CORE_UTILIZATION')==str(initial_utilization))
                    and (project/'constraints/config.mk').read_text()==expected_cfg,
                    'Preflight configuration mismatch: '+name)
            paths=[control,project/'manifest.json',project/'constraints/config.mk',
                   *(project/k for k in manifest['immutable']['files'])]
            jobs.append(dict(id=i,name=name,label=label,cpus=cpus,pins={str(p):digest(p) for p in paths}))
        print('PREFLIGHT',i,n+1,flush=True)
    files=[ROOT/'snapshot.json',previous/'registration.json',sky/'registration.json',audit/'cells.csv',
           audit/'summary.csv',ROOT/'orfs/flow/Makefile',*dev.INPUTS.iterdir()]
    files.extend(p for p in (ROOT/'orfs/flow/scripts').rglob('*') if p.is_file())
    reg=dict(revision=rev,cohort=AREA_PAIR if area_pair else VERSION,jobs=jobs,parallel=width,history=str(history),evidence=ref['evidence'],
             history_isolation=dict(origins=origins,refs=refs),component_evidence=None,platform='sky130hd',
             clock_ns=5,paper_data=False,write_back=False,model=dev.harness.LLM_API_MODEL,
             max_requests_per_episode=3,max_engineer_trials=dev.LIMIT,delegation_policy=dev.POLICY,
             dynamic_policy=dev.DYNAMIC,portfolio_policy=dev.PORTFOLIO,online=online,
             recovery_policy='bound-pending-restoration-v2',residual_metric=dev.repair_residual.VERSION,
             pins={**pins,**{str(p):digest(p) for p in files}})
    if area_pair:
        from compact_engineer_request import PAIRED_PROMPT
        reg['paired_prompt'] = PAIRED_PROMPT
        reg['area_protocol']={'stdcell_max_rel_increase':None,'stdcell_soft_rel_increase':.55,
                             'core_max_rel_increase':1.,'die_max_rel_increase':1.,
                             'reference':'initial_2_1_floorplan','write_back':False}
    if initial_utilization is not None:
        reg['initial_core_utilization_pct']=initial_utilization
    save(ROOT/'registration.json',reg)
    (ROOT/'registration.sha256').write_text(digest(ROOT/'registration.json')+'\n')
    print('FROZEN_READY',rev,reg['cohort'],digest(ROOT/'registration.json'),flush=True)


def _arm_totals(rows, registered):
    fields=('requests','flows','tool_calls','known_tokens','unknown_requests')
    def valid(value):
        return type(value) is int and value>=0
    def total(key):
        values=[x[key] for x in rows]
        return sum(values) if values and all(map(valid,values)) else None
    return dict(registered=registered, ended=len(rows),
        accepted=sum(x['status']=='ACCEPTED' for x in rows),
        measured=sum(x['pair_ready'] is True and x['status'] in ('ACCEPTED','NOT_ACCEPTED') for x in rows),
        residual_measured=sum(x['residual'] is not None for x in rows),
        qualification_blocked=sum(x['status']=='QUALIFICATION_BLOCKED' for x in rows),
        technical_stops=sum(x['status'] not in ('ACCEPTED','NOT_ACCEPTED','QUALIFICATION_BLOCKED') for x in rows),
        missing_cost_rows=sum(any(not valid(x[k]) for k in fields) for x in rows),
        known_tokens=sum(x['known_tokens'] for x in rows if valid(x['known_tokens'])),
        unknown_requests=total('unknown_requests'), requests=total('requests'),
        flows=total('flows'), tool_calls=total('tool_calls'))


def report(reg, active, pending, phase):
    output=[]
    area_pair=reg['cohort']==AREA_PAIR
    for job in reg['jobs']:
        name=job['name']
        receipt=ROOT/'receipts'/(name+'.json')
        if not receipt.exists() or not receipt.stat().st_size:
            continue
        r=read(receipt)
        if not r.get('ended'):
            continue
        m=r.get('repair_residual') or {}
        c=r.get('costs') or {}
        refs=read(ROOT/'controls'/(job['id']+'.json'))['controls']
        final=r.get('final') or {}
        metrics=(final.get('envelope') or {}).get('area',{}).get('metrics',{})
        ppa_file=ROOT/'episodes'/name/'reports/ppa.json'
        try:
            ppa=read(ppa_file) if ppa_file.is_file() else {}
        except (OSError, ValueError):
            ppa={}
        if not final.get('final_layout') or not final.get('judged_run') or ppa.get('run_tag')!=final.get('judged_run'):
            ppa={}
        output.append(dict(id=job['id'],arm=job['label'],status=r['status'],reason=r.get('reason'),pair_ready=r.get('pair_ready'),
            initial_rc=r.get('initial_rc'),initial_native_failure=r.get('initial_native_failure'),
            starting_signature=r.get('starting_signature'),initial_accepted=(r.get('initial') or {}).get('accepted'),
            remaining=m.get('remaining'),new=m.get('new'),residual=m.get('fraction'),setup_residual=m.get('setup_deficit_fraction'),
            initial_wns=m.get('initial_wns_ns'),final_wns=m.get('final_wns_ns'),
            residual_reason=m.get('reason'),
            R2G_residual=None if area_pair else refs['NB']['residual'],
            old_TEHM_residual=None if area_pair else refs['TM0']['residual'],
            requests=c.get('requests'),known_tokens=c.get('known_tokens'),unknown_requests=c.get('unknown_requests'),
            flows=c.get('flows'),tool_calls=c.get('tool_calls'),engineer_trials=r.get('engineer_charges'),wall_s=r.get('wall_s'),
            final_area=metrics,power=ppa.get('summary',{}).get('power'),utilization=ppa.get('geometry',{}).get('utilization')))
    paired=[x for x in output if x['residual'] is not None]
    comparison=dict(rows=output,accepted=sum(x['status']=='ACCEPTED' for x in output),
         measured=len(paired),mean_residual=sum(x['residual'] for x in paired)/len(paired) if paired else None,
         paired_R2G_residual=sum(float(x['R2G_residual']) for x in paired)/len(paired) if paired and not area_pair else None)
    if area_pair:
        # A native failure is a measured outcome without a signoff residual.
        # The old 20% hard-area control is never a paired result for this pilot.
        pairs=[]
        eligible=[x for x in output if x['pair_ready'] is True and x['status'] in ('ACCEPTED','NOT_ACCEPTED')]
        for i in AREA_PAIR_IDS:
            group=[x for x in eligible if x['id']==i]
            arms={x['arm']:x for x in group}
            if len(group)!=2 or set(arms)!={'NB','TEHM'}:
                continue
            if reg.get('initial_core_utilization_pct') is not None:
                sig=arms['NB']['starting_signature']
                if not sig or sig!=arms['TEHM']['starting_signature']:
                    continue
            pairs.append({'id':i,**arms})
        comparison['matched_pairs']=pairs
        comparison.update(measured=len(eligible),residual_measured=len(paired),
            paired_gains=sum(p['TEHM']['status']=='ACCEPTED' and p['NB']['status']=='NOT_ACCEPTED' for p in pairs),
            paired_regressions=sum(p['NB']['status']=='ACCEPTED' and p['TEHM']['status']=='NOT_ACCEPTED' for p in pairs))
        residual_pairs=[p for p in pairs if all(p[a]['residual'] is not None for a in ('NB','TEHM'))]
        comparison['residual_pairs']=len(residual_pairs)
        for arm,label in [('NB','R2G'),('TEHM','TEHM')]:
            comparison['paired_'+label+'_residual']=(sum(p[arm]['residual'] for p in residual_pairs)
                /len(residual_pairs) if residual_pairs else None)
        comparison['arm_totals']={arm:_arm_totals([x for x in output if x['arm']==arm],
            sum(j['label']==arm for j in reg['jobs'])) for arm in ('NB','TEHM')}
    save(ROOT/'comparison.json',comparison)
    save(ROOT/'state.json',dict(phase=phase,pid=os.getpid(),updated=time.time(),registered=len(reg['jobs']),
         active={name:p.pid for name,p in active.items()},queued=len(pending),finished=len(output)))


def run():
    reg=dev.registration()
    scope_ok=(reg['cohort']==VERSION and len(reg['jobs'])==35 or
              reg['cohort']==AREA_PAIR and len(reg['jobs'])==6 and
              {(j['id'],j['label']) for j in reg['jobs']}==
              {(i,arm) for i in AREA_PAIR_IDS for arm in ('NB','TEHM')})
    require(scope_ok and not list((ROOT/'receipts').glob('*.json')),
            'Wrong batch or prior receipts')
    require(bool(dev.harness.llm_key(Path.home()/'.llm_env')), 'Missing model credential')
    with socket.create_connection((dev.HOST,443),timeout=12) as raw:
        with ssl.create_default_context().wrap_socket(raw,server_hostname=dev.HOST) as tls:
            print('Verified TLS',tls.version(),flush=True)
    (ROOT/'dispatch.started').touch(exist_ok=False)
    active={}
    pending=list(enumerate(reg['jobs']))
    while pending or active:
        for name,p in list(active.items()):
            if p.poll() is None:continue
            del active[name]
            dst=ROOT/'receipts'/(name+'.json')
            row=read(dst) if dst.is_file() and dst.stat().st_size else {'name':name}
            if not row.get('ended'):
                row.update(status='TECHNICAL_WORKER_EXIT',ended=time.time(),exit_code=p.returncode,
                           repair_residual=dev.repair_residual.unknown('no_terminal_observation'))
                project=ROOT/'episodes'/name
                if (project/'reports/resource_ledger.jsonl').exists():
                    try:dev.settle(row,project)
                    except Exception as exc:row.update(status='ACCOUNTING_FAILURE',accounting_error=str(exc))
                save(dst,row)
            print('ENDED',name,row['status'],row.get('reason',''),flush=True)
        free=shutil.disk_usage(ROOT).free
        phase='RUNNING' if pending or active else 'ENDED'
        if (ROOT/'pause.request').exists():phase='DRAINING' if active else 'PAUSED'
        elif free<MIN_FREE and pending:phase='WAITING_DISK'
        if phase=='RUNNING':
            used={tuple(j['cpus']) for j in reg['jobs'] if j['name'] in active}
            for idx,job in pending.copy():
                slot=tuple(job['cpus'])
                if slot in used:continue
                name=job['name']
                with (ROOT/'logs'/(name+'.log')).open('x') as log:
                    active[name]=subprocess.Popen([sys.executable,'-B',__file__,'worker',str(idx)],
                                               stdout=log,stderr=subprocess.STDOUT)
                used.add(slot)
                pending.remove((idx,job))
                print('START',name,active[name].pid,flush=True)
        report(reg,active,pending,phase)
        if phase=='PAUSED':return
        if pending or active:time.sleep(20)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    modes=parser.add_subparsers(dest='mode',required=True)
    prep=modes.add_parser('prepare')
    for key in ('previous','audit','sky','tools'):prep.add_argument(key,type=Path)
    prep.add_argument('--width',type=int,default=6)
    prep.add_argument('--first-cpu',type=int,default=64)
    prep.add_argument('--area-pair',action='store_true')
    prep.add_argument('--initial-utilization',type=int)
    modes.add_parser('run')
    modes.add_parser('worker').add_argument('index',type=int,choices=range(35))
    cli=parser.parse_args()
    if cli.mode=='prepare':prepare(cli.previous.resolve(),cli.audit.resolve(),cli.sky.resolve(),cli.tools.resolve(),cli.width,
                                   area_pair=cli.area_pair,first_cpu=cli.first_cpu,
                                   initial_utilization=cli.initial_utilization)
    elif cli.mode=='run':run()
    else:dev.worker(cli.index,qualifier=qualify)
