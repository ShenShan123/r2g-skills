"""One ASAP7 initial flow per historical U80 input. No agents, repair, or promotion."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from engineer_component_dev import (CODE, ROOT, SKILL, capture, digest, harness, ledger_cost,
                                    read, require, resolve_area_reference, runtime, save, validate_code)
from asap7_smoke import FLOW, bind, hashes
from shared_toolchain import identity
import asap7_platform as ap
from t2_agent_verdict import native_failure
from t2_attempt_feedback import read_bound_failure
from engineer_options import asap7_offline_reference, physical_reference

# Source identities only. No historical candidate, layout or remedy enters a run.
SOURCES = {
    'C00231': ('sky130hd-u80-isolated-c00231-20261226-r6',
               'c893ce3c7f569a568571f5384b74e536421c0315287554452c538defb8ca1caa'),
    'C00838': ('sky130hd-u80-isolated-c00838-20261226-r6',
               'd970428d2effb991ce3b1bb919d256e693fde1908807f0847fe785984a6d22f9'),
    'C00924': ('sky130hd-u80-effective-20261226-r5',
               'de0fa78457db5905550eeee9f84b52f6fa450971bf3de17344c79548020772a0'),
}
SDC_SHA = 'f22abde9d5f231d4463b69d61436b4905f4d180096cf2e6c5417801f1f27f868'
BUDGET = dict(budget_id='asap7-u80-qualification',caps=dict(flows=1,llm_requests=0,repair_attempts=0), reserve={})


def source_inputs(runs, name):
    base, sha = SOURCES[name]
    root = runs/base
    regfile = root/'registration.json'
    require(digest(regfile)==sha, 'Source registration drift')
    jobs = read(regfile)['jobs']
    records = []
    files = [regfile]
    for method in ('NB','TEHM'):
        job, = [j for j in jobs if j['name']==name+'--'+method]
        p = root/'episodes'/job['name']
        pins = job['pins']
        def source(path):
            require(path.resolve()==path and pins[str(path)]==digest(path), 'Input drift: '+str(path))
            files.append(path)
            return path
        m = read(source(p/'manifest.json'))
        old = m['initial_config']
        require(m['expected_clock_period_ns']==5 and old['PLATFORM']=='sky130hd'
                and old['CORE_UTILIZATION']=='80' and old['ABC_AREA']=='1'
                and old['SYNTH_MEMORY_MAX_BITS']=='131072', 'Unexpected old task')
        # A completed arm's working config may already contain edits.
        require(pins[str(p/'constraints/config.mk')]==m['initial_config_sha256'],
                'Initial configuration identity mismatch')
        sdc = source(p/'constraints/constraint.sdc')
        require(digest(sdc)==SDC_SHA and m['immutable']['files']['constraints/constraint.sdc']=='sha256:'+SDC_SHA,
                'Unreviewed source constraint')
        rtl = [source(Path(path)) for path in old['VERILOG_FILES'].split()]
        require(len({f.name for f in rtl})==len(rtl)>0 and all(f.is_relative_to(p/'rtl')
                and f.suffix in ('.v','.sv') and not re.search(r'\x60include|\$readmem', f.read_text())
                for f in rtl), 'RTL requires non-flat inputs')
        require({str(f.relative_to(p)):'sha256:'+digest(f) for f in [sdc,*rtl]}==m['immutable']['files'],
                'Source RTL incomplete')
        log = p/'eval_arm.log'
        ports = set(re.findall(r'^R2G_CLOCK (.*)$', log.read_text(errors='replace'), re.M))
        require(len(ports)==1 and re.fullmatch(r'real [A-Za-z_][A-Za-z0-9_]*',next(iter(ports))),
                'Clock was not uniquely measured')
        files.append(log)
        identity = dict(top=old['DESIGN_NAME'],port=next(iter(ports)).split()[1],
                        rtl=[(f.name,digest(f)) for f in rtl])
        records.append((identity,rtl))
    require(records[0][0]==records[1][0], 'Historical arms differ on task inputs')
    return records[0][0],records[0][1],files


def stage(runs, project):
    identity, rtl, files = source_inputs(runs, project.name)
    project.mkdir()
    for sub in ('backend','reports','input','drc','lvs','rcx','lint','synth','sim','constraints','rtl','.orfs-work'):
        (project/sub).mkdir()
    for path in rtl:
        shutil.copyfile(path,project/'rtl'/path.name)
    top, port = identity['top'], identity['port']
    (project/'constraints/constraint.sdc').write_text(ap.one_clock(top,port,5,legacy_u80=True))
    m = ap.manifest(project,top,port,5,80,legacy_u80=True)
    require(m['initial_config']['VERILOG_FILES'].split()==[str(project/'rtl'/f.name) for f in rtl],
            'Changed RTL compilation order')
    (project/'constraints/config.mk').write_text(ap.config_text(m['initial_config']))
    save(project/'manifest.json',m)
    return identity,files


def prepare(tools):
    revision = validate_code()
    for directory in ('inputs','episodes','preflight','receipts','logs'):
        (ROOT/directory).mkdir()
    src = tools/'OpenROAD-flow-scripts-clean/flow'
    subprocess.run([sys.executable,'-B',CODE/'memory/scripts/engineer_orfs/prepare_overlay.py',
                    src,FLOW.parent,tools/'tehm-toolchain/yosys/bin/yosys-abc','--platform','asap7',
                    '--bind-routing-adjustment'],check=True)
    save(ROOT/'inputs/budget.json',BUDGET)
    cpus = sorted(os.sched_getaffinity(0))
    require(len(cpus)>=24,'At least 24 allowed CPUs needed')
    jobs = {}
    for i,name in enumerate(SOURCES):
        project = ROOT/'episodes'/name
        ident,source = stage(ROOT.parent,project)
        group = cpus[-24+8*i:][:8]
        bind(project,tools,group)
        folder = ROOT/'preflight'/name
        folder.mkdir()
        os.chdir(project/'.orfs-work')
        rc = capture(project,folder,FLOW,project/'constraints/config.mk',name)
        result = read(folder/'effective-config.json')
        require(rc==0, f"{name} effective config: {result['errors']}")
        libs = ap.verify_libraries(result['effective'])
        jobs[name] = dict(inputs=ident,cpus=group,libraries=libs,source_files=list(map(str,source)),
                          pins=hashes(tools,[project],source_files=source))
    common = {identity(job['pins'], ROOT, tools, 'asap7') for job in jobs.values()}
    require(len(common)==1, 'Toolchain differs between qualification tasks')
    reg = dict(revision=revision,scope='ASAP7_U80_QUALIFICATION_ONLY',paper_data=False,
               shared_toolchain_sha256=common.pop(),
               write_back=False,tools=str(tools),jobs=jobs,online_requests=0,
               formal_launch_allowed=False,capability=ap.capability(FLOW),budget=BUDGET)
    save(ROOT/'registration.json',reg)
    (ROOT/'registration.sha256').write_text(digest(ROOT/'registration.json')+'\n')
    print('Qualification locked', list(jobs),revision,flush=True)


def verify(name):
    require(digest(ROOT/'registration.json')==(ROOT/'registration.sha256').read_text().strip(),
            'Registration changed')
    reg = read(ROOT/'registration.json')
    require(validate_code()==reg['revision'] and reg['scope']=='ASAP7_U80_QUALIFICATION_ONLY'
            and reg['paper_data'] is False and reg['formal_launch_allowed'] is False
            and reg['write_back'] is False and reg['online_requests']==0
            and read(ROOT/'inputs/budget.json')==reg['budget']==BUDGET, 'Invalid qualification registration')
    tools = Path(reg['tools'])
    job = reg['jobs'][name]
    p = ROOT/'episodes'/name
    require(hashes(tools,[p],source_files=list(map(Path,job['source_files'])))==job['pins'],
            'Registration input drift')
    common = identity(job['pins'], ROOT, tools, 'asap7')
    require(common==reg['shared_toolchain_sha256'], 'Shared toolchain mismatch')
    return p,tools,job,common


def record_terminal(p,job,env,row):
    log = p/'eval_arm.log'
    rc = harness.run(['bash',harness.FLOW/'run_orfs.sh',p,'asap7'],env,log,28800)
    row['flow_rc']=rc
    run, = (p/'backend').glob('RUN_*')
    row['run']=run.name
    effective = read(run/'effective-config.json')
    pre = read(ROOT/'preflight'/p.name/'effective-config.json')
    m = read(p/'manifest.json')
    require(effective['status']=='PASS' and effective['effective']==pre['effective']
            and ap.verify_libraries(effective['effective'])==job['libraries'], 'Execution input mismatch')
    row['stages']=[json.loads(s) for s in (run/'stage_log.jsonl').read_text().splitlines()]
    row['execution']=[json.loads(s) for s in (run/'executor.jsonl').read_text().splitlines()]
    require(row['execution'][0]['ps']==5000 and row['execution'][0]['abc_script']=='abc_area.script',
            'ABC evidence missing')
    if rc:
        failure=native_failure(p,env)
        require(failure,'Unverified native failure, inspect flow.log')
        observation,evidence=read_bound_failure(p,failure['proof'])
        require(observation.get('status')=='MEASURED_NATIVE_FAILURE','Unbound failure')
        resolve_area_reference(m)
        row.update(failure=failure,observation=observation,reference=physical_reference(observation,m))
        return 'MEASURED_INITIAL_FAILURE'
    require([s['stage'] for s in row['execution']]==['synth','floorplan','place','cts','route','finish'],
            'Incomplete stage evidence')
    require(harness.run(['python3',SKILL/'scripts/extract/extract_ppa.py',p,p/'reports/ppa.json'],
                        env,log,600)==0,'PPA extraction failed')
    verdict = harness.final_verdict(p,env,log)
    row['terminal']=verdict
    require(verdict['accepted'] is False and verdict.get('technical_signoff')=='unqualified_asap7_signoff',
            'Expected unqualified strict signoff')
    timing=asap7_offline_reference(p,m,verdict)
    row['timing_probe']=timing
    states=verdict['acceptance']['checks']
    require(timing and verdict['final_clk_period']==5 and set(verdict['acceptance']['unknown'])==
            set(ap.capability(FLOW)['unverified_checks']) and
            all(states[k]=='pass' for k in ('A1_flow_complete','A9_task_clock','A10_rcx','A11_provenance'))
            and verdict['envelope']['status'] in ('PASS','FAIL'), 'Additional unverified checks')
    return 'STRICT_SIGNOFF_UNAVAILABLE'


def run(name):
    p,tools,job,common=verify(name)
    os.sched_setaffinity(0,job['cpus'])
    os.chdir(p/'.orfs-work')
    env=bind(p,tools,job['cpus'])
    ledger=p/'reports/resource_ledger.jsonl'
    require(not ledger.exists() and not any((p/'backend').iterdir()), 'Already started')
    path=ROOT/'receipts'/(name+'.json')
    (ROOT/'receipts'/(name+'.started')).touch(exist_ok=False)
    row=dict(name=name,paper_data=False,write_back=False,formal_launch_allowed=False,
             status='TECHNICAL_STOP',started=time.time(),toolchain_before=common)
    save(path,{**row,'status':'RUNNING'})
    try:
        runtime.event(harness,p,'attempt_start',dict(arm='QUALIFICATION',id=name,online_request_cap=0))
        status=record_terminal(p,job,env,row)
        _,_,_,row['toolchain_after']=verify(name)
        require(row['toolchain_after']==common,'Toolchain changed during qualification')
        events=[json.loads(s) for s in ledger.read_text().splitlines()]
        check=runtime.accounting_check(events,list((p/'backend').glob('RUN_*')))
        row['accounting']=check
        require(check['passed'] and check['flows']==1 and check['zero_online_requests']
                and check['repair_attempts']==0, 'Ledger mismatch')
        row['status']=status
    except Exception as exc:
        row['reason']=str(exc)
        raise
    finally:
        row['seconds']=time.time()-row['started']
        try:
            row['cost']=ledger_cost(ledger) if ledger.exists() else None
        finally:
            save(path,row)
            print(name,row['status'],row.get('reason',''),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(dest='command',required=True)
    actions.add_parser('prepare').add_argument('tools',type=Path)
    actions.add_parser('run').add_argument('name',choices=SOURCES)
    opts=parser.parse_args()
    if opts.command=='prepare':
        prepare(opts.tools.resolve(strict=True))
    else:
        run(opts.name)
