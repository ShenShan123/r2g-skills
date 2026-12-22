"""Continue completed, orphaned initial ORFS jobs without another initial flow."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import shutil
import hashlib

root = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0,str(root/'code/memory/scripts'))
from engineer_portfolio_cohort import qualify, report, MIN_FREE, VERSION
from engineer_portfolio_dev import (registration, read, save, require, digest, ROOT, SKILL,
    online_settings, runtime, harness, resolve_area_reference, verdict, bind_memory,
    PORTFOLIO, run_agent, mark_engineer_restore, read_transition, settle, repair_residual)

side = root/'continuation'
def absent(pid):
    try:os.kill(int(pid),0)
    except ProcessLookupError:return True
    return False


def check_pins():
    pins=read(side/'pins.json')
    require(digest(Path(__file__))==pins['continuation'] and
            digest(ROOT/'registration.json')==pins['registration'], 'Continuation drift')
    return pins


def take_over(index):
    pins=check_pins()
    reg=registration(index)
    job=reg['jobs'][index]
    project=ROOT/'episodes'/job['name']
    dest=ROOT/'receipts'/(project.name+'.json')
    require(digest(dest)==pins['orphaned'][dest.name],'Worker already resumed')
    row=read(dest)
    require(row['status']=='RUNNING' and absent(row['pid']) and row['project']==str(project)
            and all(row[k]==v for k,v in job.items()), 'Foreign worker')
    (side/(project.name+'.started')).touch(exist_ok=False)
    row.update(original_pid=row['pid'],pid=os.getpid(),rejoined=time.time())
    save(dest,row)
    qualifier=qualify
    try:
        os.sched_setaffinity(0,job['cpus'])
        env=online_settings(project,job,reg)
        ledger=project/'reports/resource_ledger.jsonl'
        log=project/'eval_arm.log'
        manifest=read(project/'manifest.json')
        while True:
            events=list(map(json.loads,ledger.read_text().splitlines()))
            if len(events)>2:break
            require(time.time()-row['started']<28860,'No initial flow outcome by deadline')
            time.sleep(5)
        require([e['type'] for e in events]==['attempt_start','budget_charge','flow_run'],
                'Unexpected prior work')
        start,charge,outcome=events
        run,=list((project/'backend').glob('RUN_*'))
        owner=read(run/'r2g_action.json')
        require(start['id']==job['id'] and start['arm']==job['label'] and charge['resource']=='flows'
                and charge['amount']==1 and charge['component']==outcome['component']=='initial'
                and outcome['run_dir']==str(run) and owner['run_tag']==outcome['run_tag']==run.name
                and owner['action_id']==job['name']+':initial','Unbound initial flow')
        row.update(initial_rc=outcome['rc'],initial_wrapper_cpu='UNKNOWN',
                   initial_wrapper_elapsed='UNKNOWN',initial_rejoined_at=time.time())
        runtime.event(harness,project,'tool_call',dict(tool='run_orfs.sh',parent='harness',
            source='reconstructed_from_unique_charged_flow',exit_status=outcome['rc'],run_tag=run.name,
            start=None,end=None,elapsed_s=None,cpu_s=None,timeout_s=28800,timed_out=outcome.get('timeout')))
        require(not outcome.get('timeout') and not outcome.get('budget_stop'),'Initial stop')
        require(row['initial_rc']==0,'Initial ORFS flow incomplete')
        row['fresh_area']={k:v['ref'] for k,v in resolve_area_reference(manifest)['area'].items()}
        harness.run(['python3',SKILL/'scripts/extract/extract_ppa.py',project,project/'reports/ppa.json'],env,log,600)
        first=verdict.terminal_verdict(harness,project,env)
        row['initial']=first
        row['pair_ready']=qualifier(project,first,manifest,row)
        if not row['pair_ready']:
            row.update(status='QUALIFICATION_BLOCKED',reason='Different starting state from paired control')
            return
        runtime.event(harness,project,'pilot_qualification',dict(case=job['id'],label=job['label'],
                      signoff=row['qualification_observation'],eligibility=row['eligible_reference']))
        save(dest,row)
        memory=bind_memory(harness,project,env,reg['history'],reg['evidence'],portfolio_policy=PORTFOLIO)
        key=harness.llm_key(Path.home()/'.llm_env')
        row['agent_run']=run_agent(harness,project,'TM0',env,key,first,mark_engineer_restore,memory)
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
        row['repair_residual']=repair_residual.measure(row,(row.get('final_observation') or {}).get('setup_wns'))
        row.update(ended=time.time(),wall_s=time.time()-row['started'])
        save(dest,row)



def resume():
    pins=check_pins()
    reg=registration()
    require(reg['cohort']==VERSION and len(reg['jobs'])==35 and absent(pins['dispatcher']),'Dispatcher active')
    require({p.name:digest(p) for p in (ROOT/'receipts').glob('*.json')}==pins['orphaned'],'Receipt drift')
    require(all(absent(read(ROOT/'receipts'/n)['pid']) for n in pins['orphaned']),'Worker active')
    require(len(pins['orphaned'])==reg['parallel']==6,'Unexpected orphan count')
    (side/'started').touch(exist_ok=False)
    (side/'pid').write_text(str(os.getpid())+'\n')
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
                           repair_residual=repair_residual.unknown('no_terminal_observation'))
                project=ROOT/'episodes'/name
                if (project/'reports/resource_ledger.jsonl').exists():
                    try:settle(row,project)
                    except Exception as exc:row.update(status='ACCOUNTING_FAILURE',accounting_error=str(exc))
                save(dst,row)
            print('ENDED',name,row['status'],row.get('reason',''),flush=True)
        phase='RUNNING' if pending or active else 'ENDED'
        if (ROOT/'pause.request').exists():phase='DRAINING' if active else 'PAUSED'
        elif shutil.disk_usage(ROOT).free<MIN_FREE and pending:phase='WAITING_DISK'
        if phase=='RUNNING':
            used={tuple(j['cpus']) for j in reg['jobs'] if j['name'] in active}
            for idx,job in pending.copy():
                slot=tuple(job['cpus'])
                if slot in used:continue
                name=job['name']
                if name+'.json' in pins['orphaned']:
                    cmd=[sys.executable,'-B',__file__,str(ROOT),'adopt',str(idx)]
                    logfile=side/(name+'.log')
                else:
                    cmd=[sys.executable,'-B',ROOT/'code/memory/scripts/engineer_portfolio_cohort.py','worker',str(idx)]
                    logfile=ROOT/'logs'/(name+'.log')
                with logfile.open('x') as log:
                    active[name]=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT)
                used.add(slot)
                pending.remove((idx,job))
                print('START',name,active[name].pid,flush=True)
        report(reg,active,pending,phase)
        if phase=='PAUSED':return
        if pending or active:time.sleep(15)

if __name__=='__main__':
    os.umask(0o077)
    require(ROOT==root,'Wrong package')
    if sys.argv[2]=='adopt':take_over(int(sys.argv[3]))
    elif sys.argv[2]=='resume':resume()
