"""Offline paired component experiments. Operate on a git export only, never train."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback

CODE = Path(__file__).resolve().parents[2]
ROOT = CODE.parent
SKILL = CODE / 'r2g-skills/signoff-loop'


def _runtime_files(folder):
    """Walk only actual directories and fail on unreadable paths or links."""
    with os.scandir(folder) as entries:
        for entry in entries:
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                yield from _runtime_files(path)
            elif entry.is_file(follow_symlinks=False) and entry.stat().st_nlink == 1:
                yield path
            else:
                raise ValueError(f'Runtime link or special file: {path}')


def validate_code():
    """Verify the exact exported tree, including files Python could import."""
    receipt = ROOT/'snapshot.json'
    if (CODE != ROOT/'code' or CODE.resolve() != CODE or not CODE.is_dir()
            or receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_nlink != 1):
        raise ValueError('Runtime export or snapshot missing or linked')
    info = json.loads(receipt.read_bytes())
    if (not isinstance(info, dict) or info.get('destination') != str(ROOT)
            or info.get('branch') != 'maint/tehm-runtime'
            or not isinstance(info.get('revision'), str)
            or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', info['revision'])
            or not isinstance(info.get('files'), dict) or not info['files']):
        raise ValueError('Runtime snapshot has missing or invalid metadata')
    expected = info['files']
    remaining = set(expected)
    for path in _runtime_files(CODE):
        name = str(path.relative_to(CODE))
        if name not in remaining:
            raise ValueError('Runtime unregistered file: '+name)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected[name]:
            raise ValueError('Runtime changed: '+name)
        remaining.remove(name)
    if remaining:
        raise ValueError('Runtime missing file: '+min(remaining))
    return info['revision']


# Reject a shadow module before importing the experiment dependencies. Prepare
# and each registered worker also validate the snapshot at their own boundary.
if Path(__file__).absolute().parents[2].name == 'code':
    if Path(__file__).absolute() != Path(__file__).resolve():
        raise ValueError('Runtime entry point or parent directory is linked')
    validate_code()

sys.path[:0] = [str(CODE/'memory/scripts'), str(CODE/'memory'), str(SKILL/'scripts/flow')]
import engineer_executor as executor
import t2a_envelope as envelope
import t2a_runtime as runtime
import t2_agent_verdict as verdict
import r2g_memory_eval as harness
from bound_signoff import read_transition
from t2_nb_firstlook import resolve_area_reference
from t2_nb_followup import ledger_cost
from t2a_effective_config import capture

# Experiment registration only. No design-specific rules in the repair policy.
STATES = [('C00924', 3, 'map_speed'), ('C00382', 1, 'early')]
ABC = executor.ABC
MAP = 'ADDER_MAP_FILE'


def read(path):
    return json.loads(path.read_bytes())


def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False)+'\n')
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def cells(manifest, current, extra):
    allowed = manifest['allowlist'][ABC]['values']
    lower = str(max(int(x) for x in allowed if int(x) < int(current)))
    mapping = {MAP: ''}
    target = {ABC: lower}
    speed = {'ABC_AREA': '0'}
    secondary = {'map_speed': {**mapping, **speed},
                 'early': {'ENABLE_PLACE_REPAIR_TIMING': '1', 'TNS_END_PERCENT': '5'}}
    return {'base': {}, 'map': mapping, 'target': target, 'map_target': {**mapping, **target},
            'speed': speed, extra: secondary[extra]}


def settings(project, cpus, label):
    work = (project/'.orfs-work').resolve(strict=True)
    overlay = ROOT/'orfs'
    harness.CFG = {'platform': 'sky130hd'}
    harness.SKILL = SKILL
    harness.FLOW = SKILL/'scripts/flow'
    harness.LOOP = SKILL/'scripts/loop/engineer_loop.py'
    harness.EVAL = ROOT
    harness.CASES = ROOT/'episodes'
    harness._EPISODE['ledger'] = project
    env = harness.base_env('none')
    env.update(R2G_BUDGET_FILE=str(ROOT/'inputs/budget.json'),
               R2G_LEDGER_PATH=str(project/'reports/resource_ledger.jsonl'),
               R2G_REQUIRE_TASK_MANIFEST='1', R2G_ENGINEER_EXECUTOR=executor.VERSION,
               ORFS_ROOT=str(overlay), FLOW_HOME=str(overlay/'flow'),
               PLATFORM_HOME=str((overlay/'flow/platforms').resolve()),
               NUM_CORES=str(len(cpus)), ORFS_MAX_CPUS=str(len(cpus)), OMP_NUM_THREADS=str(len(cpus)),
               ORFS_CPU_SET=','.join(map(str, cpus)), CUDA_VISIBLE_DEVICES='',
               R2G_ENV_FILE=str(ROOT/'inputs/env.local.sh'),
               PYTHONPATH=str(CODE/'memory')+':'+str(CODE/'memory/scripts'), PYTHONDONTWRITEBYTECODE='1',
               R2G_TEHM_ROOT=str(CODE/'memory'), R2G_TASK_MANIFEST=str(project/'manifest.json'),
               R2G_JOURNAL_DB=str(project/'journal.sqlite'), R2G_ORFS_WORK_HOME=str(project/'.orfs-work'),
               TMPDIR=str(work), R2G_BUDGET_COMPONENT='initial' if label=='base' else 'memory',
               R2G_VERIFICATION_PURPOSE='repair', R2G_METER_STRICT_CHECKERS='1', LVS_CRASH_RETRIES='1',
               DRC_BEOL_ONLY='0', DRC_BEOL_STRICT='0', R2G_DRC_CHECKER_PIN_FILE=str(ROOT/'inputs/checker.json'),
               R2G_ACTION_ID=project.name, R2G_RUN_BOUND_SIGNOFF='1', R2G_INCREMENTAL_SIGNOFF='1')
    os.environ.update(env)
    return env


def cfg_text(values):
    return ''.join(f'export {k} = {v}\n' for k, v in sorted(values.items()))


def rebase_config(values, source, project, logical_source=None):
    """Relocate only a proven template and its exact logical path in the old contract."""
    from experiment_paths import relocated
    original = Path(logical_source or source)
    require(relocated(original) == source and source.is_absolute(), 'Unrelated template source')
    result = {}
    for key, value in values.items():
        for prefix in {str(original)+'/', str(source)+'/'}:
            value = value.replace(prefix, str(project)+'/')
        result[key] = value
    return result


def create_cell(source, manifest, start, name, edit, cpus, *, logical_source=None):
    project = ROOT/'episodes'/name
    work = ROOT/'work'/name
    work.mkdir()
    project.mkdir()
    (project/'.orfs-work').symlink_to(work, target_is_directory=True)
    for sub in ('backend','reports','input','drc','lvs','rcx','lint','synth','sim'):
        (project/sub).mkdir()
    for rel, expected in manifest['immutable']['files'].items():
        dst = project/rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/rel, dst)
        require('sha256:'+digest(dst)==expected, 'Source drift '+rel)

    def rebase(values):
        return rebase_config(values, source, project, logical_source)

    initial = rebase(manifest['initial_config'])
    man = dict(manifest, source_project=str(project), initial_config=initial,
               initial_config_sha256=hashlib.sha256(cfg_text(initial).encode()).hexdigest())
    save(project/'manifest.json', man)
    cfg = rebase(start)
    config = project/'constraints/config.mk'
    config.write_text(cfg_text({**cfg, **edit}))
    env = settings(project, cpus, name.split('--')[1])
    os.environ['WORK_HOME'] = str(work)
    check = envelope.check_config(man, envelope.effective_config(config.read_text()), env=env, project=project)
    require(check['ok'], str(check))
    dest = ROOT/'preflight'/name
    dest.mkdir()
    rc = capture(project, dest, ROOT/'orfs/flow', config, 'preflight')
    receipt = read(dest/'effective-config.json')
    require(rc==0, f"{name} resolution failed {receipt['errors']}")
    return {k:v['value'] for k,v in receipt['effective'].items()}


def prepare(previous, toolroot, env_file, first_cpu, *, mapping=False):
    rev = validate_code()
    inputs = ROOT/'inputs'
    for folder in ('inputs','work','episodes','receipts','preflight'):
        (ROOT/folder).mkdir()
    shutil.copyfile(env_file, inputs/'env.local.sh')
    save(inputs/'budget.json', {'budget_id':'component-dev-offline','caps':{'llm_requests':0,
         'repair_attempts':0}, 'reserve':{}})
    subprocess.run([sys.executable, '-B', CODE/'memory/scripts/engineer_orfs/prepare_overlay.py',
                    toolroot/'OpenROAD-flow-scripts-clean/flow', ROOT/'orfs',
                    toolroot/'tehm-toolchain/yosys/bin/yosys-abc'], check=True)
    slots = [list(range(i,i+8)) for i in range(first_cpu,first_cpu+32,8)]
    require(set(sum(slots,[])) <= os.sched_getaffinity(0), 'CPU unavailable')
    jobs = []
    prior_jobs = read(previous/'registration.json')['jobs']
    states=STATES
    if mapping:
        from mapping_screen import variants, booth_variants, booth_validation
        states=[('C00924',3,None)]
    for design, turn, extra in states:
        prior, = [j for j in prior_jobs if j['id']==design and j['label']=='SHORT_CARD']
        from experiment_paths import relocated
        pin = relocated(prior['checker']) if 'checker' in prior else previous/'inputs/checker.json'
        if not (inputs/'checker.json').exists():
            shutil.copyfile(pin,inputs/'checker.json')
        require(digest(pin)==digest(inputs/'checker.json'), 'Checker mismatch')
        src = previous/'episodes'/(design+'--SHORT_CARD')
        snap = src/f'reports/t2a-rollback/turn-{turn}'
        obs, proof = read_transition(src, None, snapshot=snap, verify_drc=True)
        require(obs['status']=='MEASURED_SIGNOFF', str(obs))
        m = resolve_area_reference(read(src/'manifest.json'))
        m.pop('area_reference_policy',None)
        cfg = envelope.effective_config((snap/'constraints/config.mk').read_text())
        effective = src/'backend'/proof['run']/'effective-config.json'
        require(digest(effective)==proof['hashes'][effective.name], 'Unbound input')
        old = {k:v['value'] for k,v in read(effective)['effective'].items()}
        require(old[MAP] and old['ABC_AREA']=='1' and old[ABC]==cfg.get(ABC,executor.period(m)), 'Wrong state')
        save(inputs/(design+'.json'), dict(source=str(snap), observation=obs, proof=proof, area=m['area']))
        if mapping:
            require(old[ABC]=='4500' and old['ENABLE_PLACE_REPAIR_TIMING']=='1'
                    and old['TNS_END_PERCENT']=='5','Wrong retained state')
            cases={'validate':booth_validation,'booth':booth_variants,'general':variants}[mapping]()
        else:
            cases=cells(m,old[ABC],extra)
        for label, edit in cases.items():
            name = design+'--'+label
            actual = create_cell(src,m,cfg,name,edit,slots[0],logical_source=m.get('source_project'))
            expected = {k:edit.get(k, old.get(k)) for k in set(m['allowlist']) | {MAP,ABC,'ABC_AREA'}}
            require(all(actual.get(k)==v for k,v in expected.items()),
                    str({k:(v,actual.get(k)) for k,v in expected.items() if actual.get(k)!=v}))
            require(all(old.get(k)!=v for k,v in edit.items()), 'No-op component')
            jobs.append(dict(name=name, design=design, label=label, edit=edit, expected=expected))
    files = [ROOT/'snapshot.json', ROOT/'orfs/flow/Makefile', *inputs.iterdir()]
    files += [p for p in (ROOT/'orfs/flow/scripts').rglob('*') if p.is_file()]
    for job in jobs:
        p = ROOT/'episodes'/job['name']
        files += [p/'manifest.json',p/'constraints/config.mk',*(p/r for r in read(p/'manifest.json')['immutable']['files'])]
    reg = dict(revision=rev, jobs=jobs, slots=slots, screening_only=mapping in ('booth','general'), screen_group=mapping, learning=False, paper_data=False,
               pins={str(p.relative_to(ROOT)):digest(p) for p in files})
    save(ROOT/'registration.json', reg)
    (ROOT/'registration.sha256').write_text(digest(ROOT/'registration.json')+'\n')
    print('FROZEN_READY',rev,len(jobs),flush=True)


def registration():
    path = ROOT/'registration.json'
    require(digest(path)==(ROOT/'registration.sha256').read_text().strip(), 'Registration changed')
    reg = read(path)
    require(validate_code()==reg['revision'], 'Code revision changed')
    for rel, sha in reg['pins'].items():
        require(digest(ROOT/rel)==sha, 'Changed input '+rel)
    return reg


def audit_run(project, job):
    run, = (project/'backend').glob('RUN_*')
    cfg = read(run/'effective-config.json')
    expected = job['expected']
    require(cfg['status']=='PASS' and all(cfg['effective'][k]['value']==v for k,v in expected.items()),
            'Effective settings differ from preflight')
    synth, = [e for e in map(json.loads,(run/'executor.jsonl').read_text().splitlines()) if e['stage']=='synth']
    require(synth['ps']==int(expected[ABC]), 'Unbound ABC target')
    script = 'abc_area.script' if expected['ABC_AREA']=='1' else 'abc_speed.script'
    if expected.get('SWAP_ARITH_OPERATORS')=='1':
        script='abc_speed_gia_only.script'
    require(synth['abc_script']==script, 'Wrong ABC script')
    yosys = (run/'logs/1_2_yosys.log').read_text(errors='replace')
    booth = expected.get('R2G_USE_BOOTH')=='1'
    require(('Executing BOOTH pass' in yosys)==booth and bool(synth.get('booth_pass'))==booth,
            'Booth execution mismatch')
    mapped = bool(expected[MAP])
    require(('Executing EXTRACT_FA pass' in yosys)==mapped and
            ('cells_adders_hd.v' in yosys)==mapped, 'Adder execution mismatch')
    return dict(synthesis=synth, mapped=mapped, log_sha256=digest(run/'logs/1_2_yosys.log'))


def worker(index, lane):
    reg = registration()
    job, cpus = reg['jobs'][index], reg['slots'][lane]
    project = ROOT/'episodes'/job['name']
    receipt = ROOT/'receipts'/(project.name+'.json')
    receipt.touch(exist_ok=False)
    start = time.time()
    row = dict(job, started=start, cpu=cpus, status='RUNNING', pid=os.getpid())
    save(receipt,row)
    ledger = project/'reports/resource_ledger.jsonl'
    try:
        os.sched_setaffinity(0,cpus)
        env = settings(project,cpus,job['label'])
        runtime.event(harness,project,'attempt_start',dict(arm=job['label'],id=project.name,online_request_cap=0))
        log = project/'eval_arm.log'
        if reg.get('screening_only'):
            env['ORFS_STAGES']='synth floorplan'
        row['flow_rc'] = harness.run(['bash',harness.FLOW/'run_orfs.sh',project,'sky130hd'],env,log,28800)
        if not reg.get('screening_only'):
            require(row['flow_rc']==0,'Flow incomplete, inspect native logs')
        row['execution'] = audit_run(project,job)
        if reg.get('screening_only'):
            from mapping_screen import measure, check_stages
            run,=(project/'backend').glob('RUN_*')
            check_stages(run,job['name'],row['flow_rc'])
            row.update(status='SCREENED',screen=measure(run))
            return
        row['ppa_rc'] = harness.run(['python3',SKILL/'scripts/extract/extract_ppa.py',
                                     project,project/'reports/ppa.json'],env,log,600)
        terminal = verdict.terminal_verdict(harness,project,env)
        row['terminal'] = terminal
        obs, proof = read_transition(project,terminal,action_id=project.name,verify_drc=True)
        row.update(observation=obs,proof=proof)
        require(obs['status']=='MEASURED_SIGNOFF',str(obs))
        row.update(area=terminal['envelope']['area']['metrics'], status=verdict.terminal_status(terminal))
    except Exception:
        row.update(status='UNVERIFIED',error=traceback.format_exc())
    finally:
        try:
            events = list(map(json.loads,ledger.read_text().splitlines()))
            audit = runtime.accounting_check(events,list((project/'backend').glob('RUN_*')))
            row.update(accounting=audit, costs=ledger_cost(ledger),ledger_sha256=digest(ledger))
            if not (audit['passed'] and audit['flows']==1 and audit['zero_online_requests']):
                row.update(status='ACCOUNTING_FAILURE')
        except Exception:
            row.update(status='ACCOUNTING_FAILURE',accounting_error=traceback.format_exc())
        row.update(ended=time.time(),wall_s=time.time()-start)
        save(receipt,row)


def measured(row):
    return (row.get('status') in ('ACCEPTED','NOT_ACCEPTED') and
            row.get('observation',{}).get('status')=='MEASURED_SIGNOFF')


def report(reg, active):
    lines = ['# SKY130HD component DEV', '',
             'Independent synthesis through signoff at 5 ns. Deltas use the fresh same-design base. '
             'Positive WNS deltas indicate improvement. Missing or unverified measurements are excluded from deltas.',
             '', '|Case|Status|WNS ns|Δ WNS ns|TNS ns|DRC|Cell µm²|Δ cell µm²|Cell cap µm²|Flows|Tools|Tokens|Minutes|',
             '|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    rows = {}
    for job in reg['jobs']:
        name = job['name']
        path = ROOT/'receipts'/(name+'.json')
        row = read(path) if path.exists() and path.stat().st_size else dict(job,status='QUEUED')
        rows[name] = row
        base = rows[job['design']+'--base']
        costs = row.get('costs',{})
        values = ['—']*7
        if measured(row):
            obs = row['observation']
            area = row['area']['stdcell']
            values = [obs['setup_wns'],'—',obs['setup_tns'],sum(obs.get('drc_counts',{}).values()),
                      area['final'],'—',round(area['ref']*(1+area['cap']),2)]
            if measured(base):
                values[1] = round(values[0]-base['observation']['setup_wns'],6)
                values[5] = round(area['final']-base['area']['stdcell']['final'],2)
        lines.append('|'+ '|'.join(map(str,[name,row['status'],*values,costs.get('flows','—'),
                    costs.get('tool_calls','—'),costs.get('known_tokens','—'),
                    round(row['wall_s']/60,2) if 'wall_s' in row else '—']))+'|')
    finished = [r for r in rows.values() if 'ended' in r]
    valid=measured
    if reg.get('screening_only'):
        from mapping_screen import render
        lines=render(rows.values())
        valid=lambda row:row.get('status')=='SCREENED'
    phase = 'RUNNING'
    if not active and len(finished)==len(rows):
        phase = 'COMPLETE' if all(map(valid,finished)) else 'COMPLETE_WITH_GAPS'
    save(ROOT/'state.json',dict(phase=phase,pid=os.getpid(),registered=len(rows),active=active,
         finished=len(finished),measured=sum(map(valid,finished)),updated=time.time()))
    (ROOT/'results.tmp').write_text('\n'.join(lines)+'\n')
    (ROOT/'results.tmp').replace(ROOT/'results.md')


def dispatch():
    reg = registration()
    (ROOT/'dispatch.started').touch(exist_ok=False)
    active = {}
    todo = list(enumerate(reg['jobs']))
    while todo or active:
        for lane, (proc, name) in list(active.items()):
            if proc.poll() is None:
                continue
            del active[lane]
            path = ROOT/'receipts'/(name+'.json')
            if proc.returncode or not path.is_file() or not path.stat().st_size or 'ended' not in read(path):
                raise RuntimeError(f'Worker interrupted {name}, inspect {path}')
        for lane in range(len(reg['slots'])):
            if lane in active or not todo:
                continue
            index, job = todo.pop(0)
            name = job['name']
            with (ROOT/'receipts'/(name+'.log')).open('x') as log:
                proc = subprocess.Popen([sys.executable,'-B',__file__,'worker',str(index),str(lane)],
                                        stdout=log,stderr=subprocess.STDOUT)
            active[lane] = (proc,name)
        report(reg,{name:p.pid for p,name in active.values()})
        if active:
            time.sleep(10)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode',required=True)
    prep = commands.add_parser('prepare')
    for arg in ('previous','toolroot','env_file'):
        prep.add_argument(arg,type=Path)
    modes=prep.add_mutually_exclusive_group()
    modes.add_argument('--validate-booth',dest='mapping_screen',action='store_const',const='validate')
    modes.add_argument('--mapping-screen',nargs='?',const='general',choices=('general','booth'))
    prep.add_argument('--first-cpu',type=int,default=80)
    commands.add_parser('run')
    child = commands.add_parser('worker')
    child.add_argument('index',type=int)
    child.add_argument('lane',type=int)
    args = parser.parse_args()
    if args.mode=='prepare':
        prepare(args.previous.resolve(),args.toolroot.resolve(),args.env_file.resolve(),args.first_cpu,mapping=args.mapping_screen)
    elif args.mode=='run':
        dispatch()
    else:
        worker(args.index,args.lane)
