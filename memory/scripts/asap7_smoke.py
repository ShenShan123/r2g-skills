"""Frozen, zero-model ASAP7 integration checks with ORFS's public gcd input.

Run 'prepare TOOLS' and 'run' in an export. 'readiness TOOLS' checks the
paper-study gate without generating any runs. No support override is exported
to a caller or a production worker.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from engineer_component_dev import (CODE, ROOT, SKILL, capture, digest, harness, ledger_cost,
                                    read, require, runtime, save, validate_code)
import asap7_platform as ap
from shared_toolchain import identity
from engineer_options import asap7_offline_reference, physical_reference
from t2_agent_verdict import native_failure
from t2_attempt_feedback import read_bound_failure
from engineer_binding import bind_public_engineer

FLOW = ROOT/'orfs/flow'
CASES = {
    'stock': (5, {}),
    'override': (5, {'ABC_CLOCK_PERIOD_IN_PS':'4500','ROUTING_LAYER_ADJUSTMENT':'0.18'}),
    'native-clock': (0.31, {}),
    'placement-stress': (5, {}),
}


def environment(project, tools, cpus):
    """Build a private environment from registered paths. Inherit no credentials."""
    tool = tools/'tehm-toolchain'
    return dict(HOME=str(Path.home()), PATH='/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8',
               PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(CODE/'memory')+':'+str(CODE/'memory/scripts'),
               ORFS_ROOT=str(FLOW.parent), FLOW_HOME=str(FLOW), PLATFORM_HOME=str(FLOW/'platforms'),
               R2G_TOOLCHAIN_ROOT=str(tool), R2G_PREFIX=str(tool), R2G_HERMETIC='1',
               R2G_IGNORE_ENV_LOCAL='1', R2G_ALLOW_UNSUPPORTED_PLATFORM='1',
               OPENROAD_EXE=str(tool/'openroad-matched/bin/openroad'),
               YOSYS_EXE=str(tool/'yosys/bin/yosys'), STA_EXE=str(tool/'sta/bin/sta'),
               KLAYOUT_CMD=str(tool/'klayout/bin/klayout.bin'), QT_QPA_PLATFORM='offscreen',
               ORFS_CPU_SET=','.join(map(str,cpus)), NUM_CORES=str(len(cpus)),
               ORFS_MAX_CPUS=str(len(cpus)), OMP_NUM_THREADS=str(len(cpus)),
               ORFS_TIMEOUT='5400', R2G_ORFS_WORK_HOME=str(project/'.orfs-work'),
               TMPDIR=str(project/'.orfs-work'), R2G_MEMORY_BACKEND='none', R2G_MEMORY_READ_ONLY_EVAL='1',
               R2G_RUN_BOUND_SIGNOFF='1', R2G_INCREMENTAL_SIGNOFF='1', R2G_METER_STRICT_CHECKERS='1',
               R2G_KNOWLEDGE_DB=str(SKILL/'knowledge/knowledge.sqlite'),
               R2G_JOURNAL_DB=str(project/'journal.sqlite'), R2G_TEHM_ROOT=str(CODE/'memory'),
               R2G_ENGINEER_EXECUTOR=ap.executor.ASAP7_VERSION, R2G_ROUTE_POLICY='explicit-hook-v1',
               R2G_REQUIRE_TASK_MANIFEST='1', R2G_TASK_MANIFEST=str(project/'manifest.json'),
               R2G_BUDGET_FILE=str(ROOT/'inputs/budget.json'), R2G_BUDGET_COMPONENT='initial',
               R2G_ACTION_ID=project.name, R2G_VERIFICATION_PURPOSE='final_acceptance',
               R2G_LEDGER_PATH=str(project/'reports/resource_ledger.jsonl'))


def hashes(tools, projects, *, source_files=None):
    files = [ROOT/'snapshot.json', ROOT/'inputs/budget.json', FLOW/'Makefile']
    files.extend(source_files if source_files is not None else
                 [tools/'OpenROAD-flow-scripts-clean/flow/designs/src/gcd/gcd.v'])
    for folder in [FLOW/'scripts', FLOW/'platforms']:
        files.extend(p for p in folder.rglob('*') if p.is_file())
    for p in projects:
        files.extend([p/'manifest.json', p/'constraints/config.mk', p/'constraints/constraint.sdc',
                      ROOT/'preflight'/p.name/'effective-config.json'])
        files.extend(sorted((p/'rtl').iterdir()))
    env = environment(projects[0], tools, [0])
    files.extend(Path(env[key]) for key in ('YOSYS_EXE','OPENROAD_EXE','STA_EXE','KLAYOUT_CMD'))
    files.append(tools/'tehm-toolchain/yosys/bin/yosys-abc')
    return {str(p):digest(p) for p in files}


def bind(p, tools, cpus):
    env = environment(p, tools, cpus)
    os.environ.clear()
    os.environ.update(env)
    harness.CFG = {'platform':'asap7'}
    harness.SKILL = SKILL
    harness.FLOW = SKILL/'scripts/flow'
    harness.EVAL = ROOT
    harness._EPISODE['ledger'] = p
    return env


def prepare(tools, names):
    revision = validate_code()
    for name in ('inputs','episodes','preflight','receipts'):
        (ROOT/name).mkdir()
    src = tools/'OpenROAD-flow-scripts-clean/flow'
    subprocess.run([sys.executable, '-B', CODE/'memory/scripts/engineer_orfs/prepare_overlay.py',
                    src, FLOW.parent, tools/'tehm-toolchain/yosys/bin/yosys-abc',
                    '--platform','asap7','--bind-routing-adjustment'],check=True)
    save(ROOT/'inputs/budget.json',dict(budget_id='asap7-offline',caps=dict(llm_requests=0),reserve={}))
    cpus = sorted(os.sched_getaffinity(0))[-4:]
    projects = []
    jobs = {}
    for name in names:
        ns, edit = CASES[name]
        project = ROOT/'episodes'/name
        projects.append(project)
        project.mkdir()
        for sub in ('backend','reports','input','drc','lvs','rcx','lint','synth','sim','constraints','rtl','.orfs-work'):
            (project/sub).mkdir()
        shutil.copyfile(src/'designs/src/gcd/gcd.v',project/'rtl/gcd.v')
        (project/'constraints/constraint.sdc').write_text(ap.one_clock('gcd','clk',ns))
        # Use the local ORFS reference geometry for interface coverage only.
        # The prior 80% stress test remains an independent placement failure.
        utilization = 80 if name == 'placement-stress' else 65
        m = ap.manifest(project,'gcd','clk',ns,utilization)
        config = project/'constraints/config.mk'
        # Each integration case is a fresh task. STA stays fixed when ABC changes.
        m['initial_config'].update(edit)
        config.write_text(ap.config_text(m['initial_config']))
        m['initial_config_sha256'] = digest(config)
        save(project/'manifest.json',m)
        bind(project, tools, cpus)
        folder = ROOT/'preflight'/name
        folder.mkdir()
        rc = capture(project,folder,FLOW,config,name)
        result = read(folder/'effective-config.json')
        require(rc==0, f'Invalid effective config: {result["errors"]}')
        jobs[name] = dict(clock_ns=ns,utilization=utilization,changes=edit,libraries=ap.verify_libraries(result['effective']))
    reg = dict(revision=revision,tools=str(tools),cpus=cpus,jobs=jobs,paper_data=False,
               online_requests=0,write_back=False,capability=ap.capability(FLOW),pins=hashes(tools,projects))
    reg['shared_toolchain_sha256'] = identity(reg['pins'], ROOT, tools, 'asap7')
    save(ROOT/'registration.json',reg)
    (ROOT/'registration.sha256').write_text(digest(ROOT/'registration.json')+'\n')
    print('Registered',', '.join(names),'for offline integration only')


def execute(project, tools, cpus, job, row):
    env = bind(project,tools,cpus)
    m = read(project/'manifest.json')
    bind_public_engineer(harness,project,env)
    runtime.event(harness,project,'attempt_start',dict(arm='ASAP7_SMOKE',id=project.name,online_request_cap=0))
    log = project/'eval_arm.log'
    rc = harness.run(['bash',harness.FLOW/'run_orfs.sh',project,'asap7'],env,log,28800)
    row['flow_rc'] = rc
    stress_stop = project.name == 'placement-stress' and rc == 2
    require(rc == 0 or stress_stop, f'ORFS exited {rc}, inspect {log}')
    run, = (project/'backend').glob('RUN_*')
    cfg = read(run/'effective-config.json')
    preflight = read(ROOT/'preflight'/project.name/'effective-config.json')
    require(cfg['status']=='PASS' and cfg['effective']==preflight['effective']
            and ap.verify_libraries(cfg['effective'])==job['libraries'], 'Preflight or library drift')
    steps = [json.loads(line) for line in (run/'executor.jsonl').read_text().splitlines()]
    expected = ['synth','floorplan'] if stress_stop else ['synth','floorplan','place','cts','route','finish']
    require([s['stage'] for s in steps]==expected, 'Incomplete stage receipts')
    want = m['initial_config']
    require(steps[0]['ps']==int(want[ap.executor.ABC])
            and steps[1]['routing_layer_adjustment_override']==want.get('ROUTING_LAYER_ADJUSTMENT'),
            'ABC or route binding mismatch')
    row.update(run=run.name,execution=steps)
    require(int(cfg['effective']['CORE_UTILIZATION']['value']) == job['utilization'], 'Utilization drift')
    if stress_stop:
        receipt = native_failure(project,env)
        require(receipt and receipt['proof']['error_code']=='GPL-0301', 'Unverified placement stop')
        observation, evidence = read_bound_failure(project,receipt['proof'])
        card = physical_reference(observation,m)
        row['placement_probe'] = dict(observation=observation, evidence=evidence, reference=card,
                                      automatic_execution=False, write_back=False)
        row['terminal'] = dict(accepted=False, native_failure_receipt=receipt)
        require(card and card['authority']=='optional_reference' and card['options'],
                'Missing optional engineering reference for placement failure')
        return
    ppa = project/'reports/ppa.json'
    require(harness.run(['python3',SKILL/'scripts/extract/extract_ppa.py',project,ppa],
                        env,log,600)==0,'PPA extraction failed')
    verdict = harness.final_verdict(project,env,log)
    row['terminal'] = verdict
    require(verdict['final_clk_period']==job['clock_ns'] and verdict['accepted'] is False
            and verdict.get('technical_signoff')=='unqualified_asap7_signoff'
            and set(ap.capability(FLOW)['unverified_checks'])<=set(verdict['acceptance']['unknown']),
            'Expected a measured clock but no strict pass')
    row['timing_probe'] = asap7_offline_reference(project,m,verdict)
    probe = row['timing_probe']
    require(probe and probe['automatic_execution'] is False and probe['write_back'] is False,
            'Expected a verifiable, read-only timing observation')
    timing = read(project/'reports/timing_check.json')
    require(timing.get('fixed_clock') is True and not timing['auto_fixable']
            and 'suggested_clock_period' not in timing, 'Unexpected SDC repair advice')
    if project.name=='native-clock':
        w = probe['timing_ns']
        require('A6_setup' in probe['failed_checks'] and w['setup_wns']<0 and w['setup_tns']<0
                and (probe['reference'] or {}).get('id')=='cts_setup_resizer'
                and probe['reference']['authority']=='optional_reference',
                'Negative control must exercise setup-failure advice')
    else:
        require(verdict['acceptance']['checks']['A6_setup']=='pass' and probe['reference'] is None,
                'Expected clean timing without engineering advice')


def run():
    require(validate_code() and digest(ROOT/'registration.json')==(ROOT/'registration.sha256').read_text().strip(),
            'Invalid registration')
    reg = read(ROOT/'registration.json')
    tools = Path(reg['tools'])
    projects = [ROOT/'episodes'/n for n in CASES if n in reg['jobs']]
    require(reg['revision']==validate_code() and not reg['paper_data'] and not reg['write_back']
            and reg['online_requests']==0 and len(projects)==len(reg['jobs'])>0,
            'Invalid smoke scope')
    common = identity(reg['pins'], ROOT, tools, 'asap7')
    require(common == reg['shared_toolchain_sha256'], 'Shared toolchain mismatch')
    os.sched_setaffinity(0, reg['cpus'])
    (ROOT/'started').touch(exist_ok=False)
    for project in projects:
        name = project.name
        ledger = project/'reports/resource_ledger.jsonl'
        require(not ledger.exists() and not any((project/'backend').iterdir()),'Never repeat a started project')
        require(hashes(tools,projects)==reg['pins'],'Input drift before '+name)
        row = dict(name=name,status='TECHNICAL_STOP',paper_data=False,started=time.time(),
                   toolchain_before=common)
        path = ROOT/'receipts'/(name+'.json')
        path.touch(exist_ok=False)
        try:
            execute(project,tools,reg['cpus'],reg['jobs'][name],row)
            require(hashes(tools,projects)==reg['pins'] and validate_code()==reg['revision'],'Input drift after '+name)
            row['toolchain_after'] = common
            events=[json.loads(x) for x in ledger.read_text().splitlines()]
            row['accounting']=runtime.accounting_check(events,list((project/'backend').glob('RUN_*')))
            require(row['accounting']['passed'] and row['accounting']['flows']==1
                    and row['accounting']['zero_online_requests'],'Accounting mismatch')
            row['status']='INTERFACE_VERIFIED'
        except Exception as error:
            row['reason']=str(error)
            raise
        finally:
            row['seconds']=time.time()-row['started']
            row['cost']=ledger_cost(ledger) if ledger.exists() else None
            save(path,row)
            print(name,row['status'],row['cost'],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_subparsers(dest='command',required=True)
    modes.add_parser('readiness').add_argument('tools',type=Path)
    build=modes.add_parser('prepare')
    build.add_argument('tools',type=Path)
    build.add_argument('--case',choices=CASES,action='append')
    modes.add_parser('run')
    args=parser.parse_args()
    if args.command=='readiness':
        result=ap.capability(args.tools.resolve()/'OpenROAD-flow-scripts-clean/flow')
        print(json.dumps(result,indent=2))
        try:
            ap.require_formal(result)
        except ValueError:
            sys.exit(65)
    elif args.command=='prepare':
        prepare(args.tools.resolve(strict=True),args.case or list(CASES))
    else:
        run()
