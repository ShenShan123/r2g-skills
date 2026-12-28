"""Frozen paired SKY130HD DEV runner, no imports from previous experiment trees.

In a fresh tools/freeze_runtime.py export:
  python3.11 -B code/memory/scripts/engineer_portfolio_dev.py prepare PREVIOUS TOOLS [--evidence FILE] [--only-design ID]
  python3.11 -B code/memory/scripts/engineer_portfolio_dev.py run
Only run admits paid decisions. No retries, write-back or shared mutable memory.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.request

from engineer_component_dev import (CODE, ROOT, SKILL, create_cell, digest, executor,
                                    harness, ledger_cost, read, read_transition, require,
                                    resolve_area_reference, runtime, save, settings,
                                    validate_code, verdict)
from experiment_paths import relocated, relocated_pins
from dynamic_card import VERSION as DYNAMIC
from engineer_binding import bind_memory
from engineer_delegation import LIMIT, POLICY
import repair_residual
import shared_toolchain
from portfolio_card import VERSION as PORTFOLIO
from skill_observation import observation_for, select
from t2_agent_dispatch import episode_budget
from t2_agent_request_resume import install_online
from t2_agent_runtime import run as run_agent
from t2a_batch import mark_engineer_restore

HOST = 'api.deepseek.com'
INPUTS = ROOT/'inputs'
EVIDENCE = 'R2G_ENGINEER_COMPONENT_EVIDENCE'
PHASE_BUDGET = dict(caps={}, halt_on_unknown_usage=False, reserve={})


def gate_check(code):
    """A gate that would use an absent or standalone fallback is not a DEV gate."""
    flow = code/'r2g-skills/signoff-loop/scripts/flow'
    gate = code/'r2g-skills/def-graph/scripts/flow/signoff_gate.py'
    for path in (gate, flow/'run_strict_signoff.sh',flow/'stage_artifacts.py',flow/'effective_stages.py'):
        require(path.is_file(), 'Missing signoff dependency: '+str(path))
    subprocess.run(['python3','-B','-c',
                    "import runpy,sys; g=runpy.run_path(sys.argv[1]); "
                    "sys.exit(int(g['_EFFECTIVE_STAGES'] is None))",str(gate)],check=True,timeout=15)


def configure():
    # Preserve the original worker's endpoint-specific direct HTTPS route.
    values = [v for v in os.getenv('no_proxy',os.getenv('NO_PROXY','')).split(',') if v]
    os.environ['no_proxy'] = os.environ['NO_PROXY'] = ','.join(dict.fromkeys(values+[HOST]))
    require(urllib.request.proxy_bypass(HOST), 'Missing direct HTTPS binding')
    install_online()
    policy = runtime.configure_online(harness)
    require(harness.LLM_ENDPOINT=='https://'+HOST+'/chat/completions' and
            harness.LLM_API_MODEL=='deepseek-flash' and policy['total_online_requests']==3
            and policy['transport_retries']==0, 'Provider policy drift')
    return policy


def check_baseline(previous):
    reg = read(previous/'registration.json')
    require(digest(previous/'registration.json')==(previous/'freeze.sha256').read_text().strip(),
            'Previous registration hash mismatch')
    require(len(reg['jobs'])==2 and {j['id'] for j in reg['jobs']}=={'C00924','C00382'}
            and all(j['label']=='SHORT_CARD' for j in reg['jobs']), 'Wrong paired tasks')
    require(reg['platform']=='sky130hd' and reg['clock_ns']==5 and reg['model']=='deepseek-flash'
            and not reg['write_back'] and not reg['paper_data'] and reg['implicit_retries']==0
            and reg['max_requests_per_episode']==3 and reg['max_engineer_trials']==LIMIT==10,
            'Wrong prior evaluation contract')
    return reg


def choose_jobs(jobs, first_cpu, only_design):
    # Keep the original slot even when its peer is still running in an older package.
    selected=[]
    for i,job in enumerate(jobs):
        if only_design is None or job['id']==only_design:
            start=first_cpu+8*i
            selected.append((job,list(range(start,start+8))))
    require(bool(selected) and (only_design is None or len(selected)==1),
            'Expected exactly one registered match for --only-design')
    return selected


def prepare(previous, tools, evidence, first_cpu, only_design=None):
    require(CODE.name=='code' and (ROOT/'snapshot.json').is_file(),'Use a fresh Git export')
    require(not (ROOT/'registration.json').exists(), 'Already registered')
    revision = validate_code()
    gate_check(CODE)
    previous = relocated(previous)
    old = check_baseline(previous)
    selected = choose_jobs(old["jobs"],first_cpu,only_design)
    online = configure()
    for name in ('inputs','episodes','receipts','work','preflight','online-phase','logs','ledgers','controls'):
        (ROOT/name).mkdir()
    env_file = previous/'code/r2g-skills/signoff-loop/references/env.local.sh'
    checker = relocated(old['jobs'][0]['checker'])
    expected = relocated_pins({k:v for k,v in old['runtime_pins'].items() if
        Path(k).name in ('env.local.sh',checker.name) or Path(k).parent.name=='controls'})
    require(all(relocated(j['checker'])==checker for j in old['jobs']), 'Checker mismatch')
    for src, dest in [(env_file,INPUTS/'env.local.sh'),(checker,INPUTS/'checker.json')]+[
            (previous/'controls'/(j['id']+'.json'),ROOT/'controls'/(j['id']+'.json')) for j,_ in selected]:
        shutil.copyfile(src,dest)
        require(digest(dest)==expected[str(src)],'Changed prior data '+str(src))
    save(INPUTS/'budget.json',episode_budget())
    save(INPUTS/'online-budget.json',PHASE_BUDGET)
    if evidence:
        require(isinstance(read(evidence),dict),'Expected a JSON evidence object')
        shutil.copyfile(evidence, INPUTS/'component-evidence.json')
    history = relocated(old['history'])
    source_pins = relocated_pins({k:v for k,v in old['source_pins'].items()
        if Path(k).is_relative_to(old['history']) or Path(k).name=='manifest.json'})
    external = {str(previous/'registration.json'):digest(previous/'registration.json')}
    for path in history.rglob('*'):
        if path.is_file():
            external[str(path)] = source_pins[str(path)]
    for path, sha in old['source_pins'].items():
        if Path(path).is_relative_to(tools):
            external[path] = sha
    for path,sha in external.items():
        require(digest(Path(path))==sha,'Source drift: '+path)
    subprocess.run([sys.executable, '-B', CODE/'memory/scripts/engineer_orfs/prepare_overlay.py',
                    tools/'OpenROAD-flow-scripts-clean/flow', ROOT/'orfs',
                    tools/'tehm-toolchain/yosys/bin/yosys-abc'],check=True)
    slots = [cpus for _,cpus in selected]
    require(set(sum(slots,[]))<=os.sched_getaffinity(0),'CPU set unavailable')
    jobs=[]
    for job, cpus in selected:
        src = relocated(job['template'])
        require(digest(src/'manifest.json')==source_pins[str(src/'manifest.json')],'Task drift')
        manifest = read(src/'manifest.json')
        manifest['allowlist'].update(job['allowlist'])
        executor.configure(manifest)
        manifest['allowlist']['R2G_PIN_AVOID'] = dict(type='enum',values=['1'])
        name = job['id']+'--SHORT_CARD'
        cfg = create_cell(src,manifest,manifest['initial_config'],name,{},cpus,logical_source=job['template'])
        require(cfg['ABC_AREA']=='1' and cfg[executor.ABC]=='5000' and cfg['ADDER_MAP_FILE'],
                'Expected initial mapped SKY130HD state')
        project = ROOT/'episodes'/name
        paths = [project/'manifest.json',project/'constraints/config.mk',
                 *(project/r for r in manifest['immutable']['files'])]
        jobs.append(dict(id=job['id'],name=name,label=job['label'],cpus=cpus,
                         pins={str(p):digest(p) for p in paths}))
    files = [ROOT/'snapshot.json',ROOT/'orfs/flow/Makefile',*INPUTS.iterdir(),*(ROOT/'controls').iterdir()]
    files.extend(p for p in (ROOT/'orfs/flow/scripts').rglob('*') if p.is_file())
    reg = dict(revision=revision,jobs=jobs,history=str(history),history_isolation=old['history_isolation'],
               evidence=old['evidence'],component_evidence=digest(INPUTS/'component-evidence.json') if evidence else None,
               platform='sky130hd',clock_ns=5,paper_data=False,write_back=False,model=harness.LLM_API_MODEL,
               max_requests_per_episode=3,max_engineer_trials=LIMIT,delegation_policy=POLICY,
               dynamic_policy=DYNAMIC,portfolio_policy=PORTFOLIO,online=online,
               recovery_policy='bound-pending-restoration-v2',residual_metric=repair_residual.VERSION,
               pins={**external,**{str(p):digest(p) for p in files}})
    save(ROOT/'registration.json',reg)
    (ROOT/'registration.sha256').write_text(digest(ROOT/'registration.json')+'\n')
    print('FROZEN_READY',revision,PORTFOLIO,digest(ROOT/'registration.json'),flush=True)


def registration(index=None):
    path = ROOT/'registration.json'
    require(CODE.name=='code' and (ROOT/'snapshot.json').is_file(),'Run a Git export only')
    require(digest(path)==(ROOT/'registration.sha256').read_text().strip(),'Registration drift')
    reg = read(path)
    require(validate_code()==reg['revision'] and reg['portfolio_policy']==PORTFOLIO,'Runtime drift')
    require(reg['platform']=='sky130hd' and reg['clock_ns']==5 and reg['model']=='deepseek-flash'
            and reg['paper_data'] is False and reg['write_back'] is False
            and reg['max_requests_per_episode']==3 and reg['max_engineer_trials']==LIMIT
            and reg['delegation_policy']==POLICY and reg['dynamic_policy']==DYNAMIC
            and reg['residual_metric']==repair_residual.VERSION,'Experiment contract drift')
    if index is not None:
        require(type(index) is int and 0<=index<len(reg['jobs']),'Unregistered worker index')
    gate_check(CODE)
    require(configure()==reg['online'],'Online policy drift')
    for pins in [reg['pins']]+[j['pins'] for i,j in enumerate(reg['jobs']) if index is None or i==index]:
        for name, sha in pins.items():
            require(digest(Path(name))==sha,'Input drift: '+name)
    if 'shared_toolchain_sha256' in reg:
        require(shared_toolchain.identity(reg['pins'],ROOT,Path(reg['tools']),reg['platform'])
                ==reg['shared_toolchain_sha256'],'Shared toolchain mismatch')
    return reg


def dev_scope(reg):
    """The original pilot cannot dispatch the separate cohort runner's jobs."""
    jobs=reg.get('jobs',[])
    require('cohort' not in reg and 1<=len(jobs)<=2
            and len({j['id'] for j in jobs})==len(jobs)
            and all(j['id'] in ('C00382','C00924') and j['label']=='SHORT_CARD'
                    and j['name']==j['id']+'--SHORT_CARD' for j in jobs),
            'Wrong DEV registration scope')


def online_settings(project, job, reg):
    for key in list(os.environ):
        if key.startswith(('R2G_', 'TEHM_')) or key in ('FROM_STAGE','ORFS_STAGES','WORK_HOME'):
            del os.environ[key]
    os.environ.update(R2G_PHASE_LEDGER=str(ROOT/'online-phase/resource_ledger.jsonl'),
                      R2G_PHASE_BUDGET_FILE=str(INPUTS/'online-budget.json'),R2G_REQUIRE_LLM_BUDGET='1')
    if reg['component_evidence']:
        path = INPUTS/'component-evidence.json'
        require(digest(path)==reg['component_evidence'],'Evidence drift')
        os.environ[EVIDENCE]=str(path)
    if 'routing_policy' in reg:
        for key in ('FASTROUTE_TCL','ROUTING_LAYER_ADJUSTMENT'):
            os.environ.pop(key,None)
    env = settings(project,job['cpus'],'base')
    if 'paired_prompt' in reg:
        from compact_engineer_request import PAIRED_PROMPT
        require(reg['paired_prompt']==PAIRED_PROMPT and job['label'] in ('NB','TEHM'),
                'Unregistered paired prompt')
        env['R2G_PAIRED_PROMPT']=PAIRED_PROMPT
        if 'routing_policy' in reg:
            require(reg['routing_policy']=='explicit-hook-v1' and
                    str(ROOT/'orfs/flow/scripts/r2g_fastroute.tcl') in reg['pins'],
                    'Unregistered routing hook')
            os.environ['R2G_ROUTE_POLICY']=env['R2G_ROUTE_POLICY']=reg['routing_policy']
    env['R2G_VERIFY_RESTORED_LAYOUT']='1'
    os.environ['R2G_ACTION_ID']=env['R2G_ACTION_ID']=job['name']+':initial'
    return env


def signature(row):
    return dict(id=row['id'],area=row['fresh_area'],arcs=row['initial_sum_arcs'],
                executor=[[e['stage'],e.get('abc_script'),e.get('ps'),e.get('cts_input')]
                          for e in row['initial_executor']],
                signoff={k:v for k,v in row['qualification_observation'].items() if k!='run_tag'})


def qualify(project, first, manifest, row):
    obs,_ = read_transition(project,first,verify_drc=True)
    require(obs['status']=='MEASURED_SIGNOFF','Not a measured initial signoff: '+str(obs))
    if (set(obs['failed_checks'])-{'A6_setup','A2_drc_full_deck'} or 'A6_setup' not in obs['failed_checks']
            or obs['setup_wns']>=0 or obs['setup_tns']>=0 or obs['area_violations']
            or first['final_clk_period']!=5 or first['envelope']['status']!='PASS'):
        return False
    initial = observation_for(project,first)
    card = select(project,manifest,initial,first,allow_other_known_failures=True) or {}
    stages = project/'backend'/first['judged_run']/'executor.jsonl'
    row.update(qualification_observation=initial, eligible_reference=card.get('id'),
               initial_sum_arcs=card.get('observed_full_adder_sum_arcs'),
               initial_executor=list(map(json.loads,stages.read_text().splitlines())))
    control = ROOT/'controls'/(row['id']+'.json')
    row['control_input_sha256']=digest(control)
    return signature(row)==read(control)


def settle(row, project):
    src=project/'reports/resource_ledger.jsonl'
    dst=ROOT/'ledgers'/(project.name+'.jsonl')
    shutil.copyfile(src,dst)
    row.update(ledger=str(dst),ledger_sha256=digest(dst))
    # A killed worker can leave a partial final write. Keep the raw copy
    # and its digest intact, and report only the verified prefix as a lower
    # bound. Never parse past a gap or impute an unobserved dispatch.
    events=[]
    bad_line=None
    with dst.open('rb') as ledger:
        for number,line in enumerate(ledger,1):
            try:
                event=json.loads(line)
                if not isinstance(event,dict):
                    raise ValueError('Invalid ledger event')
            except ValueError:
                bad_line=number
                break
            events.append(event)
    usage=runtime.request_token_totals(events)
    charges=sum(e.get('type')=='engineering_trial_charge' for e in events)
    costs=dict(requests=usage['llm_requests'],unknown_requests=usage['unknown_usage_requests'],
               pending_request_holds=usage['pending_request_holds'],
               known_tokens=usage['known_input_tokens']+usage['known_output_tokens'])
    if bad_line or usage['pending_request_holds']:
        costs.update(requests=None,unknown_requests=None,confirmed_requests=usage['llm_requests'])
    row.update(costs=costs,token_usage=usage,engineer_charges=charges)
    if bad_line:
        usage.update(measurement_complete=False,input_tokens='UNKNOWN',output_tokens='UNKNOWN',
                     total_tokens='UNKNOWN')
        costs.update(flows=None,tool_calls=None,
                     known_flows=sum(e.get('type')=='budget_charge' and e.get('resource')=='flows' for e in events),
                     known_tool_calls=sum(e.get('type') in ('tool_call','checker_run') for e in events))
        error=f'Invalid ledger event at line {bad_line}, prefix only'
        row.update(ledger_error_line=bad_line,accounting_error=error,
                   accounting=dict(passed=False,errors=[error]),underlying_status=row['status'],
                   status='ACCOUNTING_FAILURE')
        return
    # The historical helper includes checker calls from the project log.
    # Keep the strict request subtotals already attached even if it fails.
    row['costs']={**ledger_cost(src),**costs}
    require(digest(src)==row['ledger_sha256'],'Ledger changed during settlement')
    audit=runtime.accounting_check(events,list((project/'backend').glob('RUN_*')))
    row['accounting']=audit
    if not audit['passed'] or not usage['measurement_complete'] or usage['llm_requests']>3 or charges>LIMIT:
        row.update(underlying_status=row['status'],status='ACCOUNTING_FAILURE')
    from experience_audit import summarize
    summary=summarize(events,row)
    if summary is not None:
        row['experience_omission']=summary
        save(project/'reports/experience_omission.json',summary)


def worker_exit(row,exit_code):
    """Preserve the failed worker and costs without stopping its peers."""
    ended=time.time()
    row.update(status='TECHNICAL_WORKER_EXIT',ended=ended,exit_code=exit_code,
               repair_residual=repair_residual.unknown('no_terminal_observation'))
    if type(row.get('started')) in (int,float):
        row['wall_s']=ended-row['started']
    project=ROOT/'episodes'/row['name']
    if (project/'reports/resource_ledger.jsonl').exists():
        try:
            settle(row,project)
        except Exception as exc:
            row.update(underlying_status='TECHNICAL_WORKER_EXIT',status='ACCOUNTING_FAILURE',
                       accounting_error=str(exc))
    return row


def worker(index, *, qualifier=qualify, scope=dev_scope):
    require((ROOT/'dispatch.started').is_file(),'Dispatcher must start first')
    require(not (ROOT/'pause.request').exists(),'Dispatcher paused')
    reg=registration(index)
    scope(reg)
    job=reg['jobs'][index]
    project=ROOT/'episodes'/job['name']
    dest=ROOT/'receipts'/(project.name+'.json')
    dest.touch(exist_ok=False)
    row=dict(job,status='RUNNING',project=str(project),started=time.time(),pid=os.getpid())
    if 'shared_toolchain_sha256' in reg:
        row['toolchain_before']=reg['shared_toolchain_sha256']
    save(dest,row)
    try:
        os.sched_setaffinity(0,job['cpus'])
        env=online_settings(project,job,reg)
        runtime.event(harness,project,'attempt_start',dict(id=job['id'],arm=job['label'],online_request_cap=3))
        log=project/'eval_arm.log'
        manifest=read(project/'manifest.json')
        row['initial_rc']=harness.run(['bash',harness.FLOW/'run_orfs.sh',project,'sky130hd'],env,log,28800)
        pilot=manifest.get('initial_utilization_pilot')
        require(row['initial_rc']==0 or pilot and row['initial_rc']==2,'Initial ORFS flow incomplete')
        row['fresh_area']={k:v['ref'] for k,v in resolve_area_reference(manifest)['area'].items()}
        harness.run(['python3',SKILL/'scripts/extract/extract_ppa.py',project,project/'reports/ppa.json'],env,log,600)
        first=verdict.terminal_verdict(harness,project,env)
        row['initial']=first
        require(row['initial_rc']==0 or first.get('native_failure_receipt'),
                'Initial physical failure lacks a bound native verdict')
        row['pair_ready']=qualifier(project,first,manifest,row)
        if not row['pair_ready']:
            row.update(status='QUALIFICATION_BLOCKED',reason='Different starting state from paired control')
            return
        runtime.event(harness,project,'pilot_qualification',dict(case=job['id'],label=job['label'],
                      signoff=row.get('qualification_observation'),native_failure=row.get('initial_native_failure'),
                      eligibility=row['eligible_reference']))
        save(dest,row)
        arm='NB' if job['label']=='NB' else 'TM0'
        memory=None if arm=='NB' else bind_memory(harness,project,env,reg['history'],reg['evidence'],portfolio_policy=PORTFOLIO)
        key=harness.llm_key(Path.home()/'.llm_env')
        row['agent_run']=run_agent(harness,project,arm,env,key,first,mark_engineer_restore,memory)
        from restored_signoff import restored_failure
        final=restored_failure(project,row['agent_run'])
        if final:
            runtime.event(harness,project,'restored_signoff_reuse',dict(
                run=final['judged_run'],skipped=final['restored_after_identical_synthesis']))
        else:
            final=verdict.terminal_verdict(harness,project,env)
        row.update(status=verdict.terminal_status(final),final=final)
        if row['status'] in ('ACCEPTED','NOT_ACCEPTED') and final.get('final_layout'):
            obs,proof=read_transition(project,final,verify_drc=True)
            row.update(final_observation=obs,final_proof=proof)
            require(obs['status']=='MEASURED_SIGNOFF','Final run lacks bound signoff')
    except Exception as exc:
        row.update(status='TECHNICAL_STOP',reason=f'{type(exc).__name__}: {exc}')
    finally:
        try:
            settle(row,project)
        except Exception as exc:
            row.update(underlying_status=row['status'],status='ACCOUNTING_FAILURE',accounting_error=str(exc))
        if 'shared_toolchain_sha256' in reg:
            try:
                row['toolchain_after']=shared_toolchain.identity(
                    reg['pins'],ROOT,Path(reg['tools']),reg['platform'],recheck=True)
            except (OSError,ValueError) as exc:
                row.update(toolchain_error=str(exc),pair_ready=False)
                if row['status'] in ('ACCEPTED','NOT_ACCEPTED'):
                    row.update(underlying_status=row['status'],status='TECHNICAL_TOOLCHAIN_DRIFT')
        row['repair_residual']=repair_residual.measure(row,(row.get('final_observation') or {}).get('setup_wns'))
        row.update(ended=time.time(),wall_s=time.time()-row['started'])
        save(dest,row)


def dispatch():
    require(not (ROOT/'pause.request').exists(),'Dispatcher paused')
    reg=registration()
    dev_scope(reg)
    require(not (ROOT/'dispatch.started').exists() and not list((ROOT/'receipts').glob('*.json')),
            'Already started')
    with socket.create_connection((HOST,443),timeout=12) as raw:
        with ssl.create_default_context().wrap_socket(raw,server_hostname=HOST) as tls:
            print('Verified TLS',tls.version(),flush=True)
    (ROOT/'dispatch.started').touch(exist_ok=False)
    workers={}
    for i,job in enumerate(reg['jobs']):
        with (ROOT/'logs'/(job['name']+'.log')).open('x') as log:
            workers[job['name']]=subprocess.Popen([sys.executable,'-B',__file__,'worker',str(i)],
                                                  stdout=log,stderr=subprocess.STDOUT)
    rows=[]
    while workers:
        for name,p in list(workers.items()):
            if p.poll() is None:
                continue
            del workers[name]
            path=ROOT/'receipts'/(name+'.json')
            row=read(path) if path.exists() and path.stat().st_size else {'name':name}
            if 'ended' not in row:
                worker_exit(row,p.returncode)
                save(path,row)
            rows.append({k:row.get(k) for k in ('name','status','reason','initial','costs','token_usage',
                                                'engineer_charges','final_observation','repair_residual','wall_s')})
        save(ROOT/'comparison.json',dict(paper_data=False,portfolio_policy=PORTFOLIO,rows=rows))
        save(ROOT/'state.json',dict(phase='RUNNING' if workers else 'ENDED',pid=os.getpid(),
             active={name:p.pid for name,p in workers.items()},registered=len(reg['jobs']),finished=len(rows)))
        if workers:
            time.sleep(20)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='mode',required=True)
    prep=sub.add_parser('prepare')
    prep.add_argument('previous',type=Path)
    prep.add_argument('tools',type=Path)
    prep.add_argument('--evidence',type=Path)
    prep.add_argument('--only-design',help='Register only this exact baseline design ID')
    prep.add_argument('--first-cpu',type=int,default=64)
    sub.add_parser('run')
    child=sub.add_parser('worker')
    child.add_argument('index',type=int,choices=(0,1))
    cli=parser.parse_args()
    os.umask(0o027)
    if cli.mode=='prepare':
        prepare(cli.previous.resolve(),cli.tools.resolve(),cli.evidence,cli.first_cpu,cli.only_design)
    elif cli.mode=='run':
        dispatch()
    else:
        worker(cli.index)
