"""Same-episode, byte-identical ABC target trials. Never reuse a signoff verdict."""
import hashlib
import json
import os
from pathlib import Path
import sys

ABC = 'ABC_CLOCK_PERIOD_IN_PS'
FILES = ('1_2_yosys.v', '1_2_yosys.sdc', '1_synth.sdc', '1_synth.odb')
DIRS = ('results', 'logs', 'reports', 'objects')
STAGES = ('synth', 'floorplan', 'place', 'cts', 'route', 'finish')
INVALID = (ValueError, TypeError, KeyError, OSError, IndexError, AttributeError)


def require(ok):
    if not ok:
        raise ValueError('unbound synthesis inputs')


def sha(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    require(p.stat().st_size > 0)
    return h.hexdigest()


def load(p):
    return json.loads(p.read_bytes())


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def artifacts(results):
    return {name: sha(results/name) for name in FILES}


def identity(run, results):
    """Bind actual outputs and executor observations, not just requested edits."""
    info = load(run/'effective-config.json')
    owner = load(run/'r2g_action.json')
    require(owner['run_tag'] == run.name and owner['action_id'] and info['status'] == 'PASS')
    require(info['run_dir']==str(run) and not info['errors'])
    settings = info['effective'].copy()
    target = int(settings.pop(ABC)['value'])
    require(target > 0 and settings['PLATFORM']['value'] == 'sky130hd')
    require(all(k in settings for k in ('CORE_UTILIZATION','PLACE_DENSITY','SDC_FILE','VERILOG_FILES')))
    def synth(name):
        row, = [x for x in map(json.loads,(run/name).read_text().splitlines()) if x['stage']=='synth']
        return row
    execution = synth('executor.jsonl')
    manifest = synth('stage_artifact_manifest.jsonl')
    hashes = artifacts(results)
    require(execution['ps']==target and execution['commands']>0 and execution['abc_script']
            and manifest['run_tag']==run.name and manifest['status']==0
            and manifest['artifact']=='1_synth.odb' and manifest['sha256']==hashes['1_synth.odb'])
    return dict(artifacts=hashes, target=target, owner=owner['action_id'], run=run.name,
                config=info['project_config_sha256'], script=execution['abc_script'],
                effective=digest(settings), toolchain=manifest['toolchain'],
                manifest=info['manifest_sha256'], makefile=info['makefile_sha256'])


def scope(run, flow, openroad, yosys):
    project = run.parent.parent
    cfg = load(run/'effective-config.json')
    require(sha(project/'manifest.json') == cfg['manifest_sha256']
            and sha(project/'constraints/config.mk') == cfg['project_config_sha256'])
    settings = cfg['effective']
    rtl = (project/'rtl').resolve()
    require(Path(settings['SDC_FILE']['value']).resolve() == (project/'constraints/constraint.sdc').resolve())
    for key in ('VERILOG_FILES','VERILOG_INCLUDE_DIRS'):
        for path in settings[key]['value'].split():
            require(Path(path).resolve(strict=True).is_relative_to(rtl))
    roots = [rtl, flow/'scripts', flow/'platforms/sky130hd']
    files = [Path(openroad), Path(yosys), flow/'Makefile', project/'constraints/constraint.sdc']
    for root in roots:
        require(root.is_dir())
        files.extend(p for p in root.rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.stat().st_size)
    # Include hook text, seeds, worker count and otherwise unlisted make overrides.
    # Persist only a digest, never environment values.
    volatile = {'_', 'SHLVL', 'PYTEST_CURRENT_TEST', 'R2G_ACTION_ID','R2G_BUDGET_COMPONENT','R2G_RERUN_REASON',
                'R2G_SYNTH_PARENT','FROM_STAGE','R2G_VERIFICATION_PURPOSE','R2G_BUDGET_PURPOSE'}
    env = {k:v for k,v in os.environ.items() if k not in volatile}
    raw = (project/'constraints/config.mk').read_text().splitlines()
    config = [x for x in raw if not x.startswith('export '+ABC+' = ')]
    # Custom Tcl hooks or an external floorplan are not covered by this contract.
    require(all(x.startswith('export ') and x.split()[1] in settings and '$' not in x for x in config))
    require(not any(k in settings for k in ('FLOORPLAN_DEF','FOOTPRINT','BLOCKS')))
    return digest([env,config,{str(p):sha(p) for p in files}])


def qualifies(parent, new):
    return (parent['target'] != new['target'] and parent['owner'] != new['owner']
            and parent['run'] != new['run'] and parent['config'] != new['config']
            and all(parent[k] == new[k] for k in
                    ('artifacts','script','effective','toolchain','manifest','makefile','scope')))


def park(run, paths, tag, token):
    """While holding the ORFS work lock, keep the prior workspace for exact restoration."""
    parent = run.parent/tag
    require(tag.startswith('RUN_') and parent.name == tag and parent.resolve().parent == run.parent
            and not parent.is_symlink() and parent != run)
    pointer = load(run.parent/'.r2g_signoff_run')
    require(pointer['run_tag']==tag and Path(pointer['run_dir'])==parent)
    old = load(parent/'synth-inputs.json')
    require(old['scope']==token and old==dict(identity(parent,parent/'results'), scope=token))
    stages = list(map(json.loads,(parent/'stage_log.jsonl').read_text().splitlines()))
    require(tuple(x['stage'] for x in stages)==STAGES and all(x['status']==0 for x in stages))
    require(artifacts(paths['results'])==old['artifacts'])
    for kind in ('def','gds'):
        name = '6_final.'+kind
        require(sha(paths['results']/name)==pointer[kind+'_sha256']==sha(parent/'results'/name))
    require(all(p.is_dir() and p.resolve()==p and p.stat().st_dev==run.stat().st_dev
                for p in paths.values()))
    # Keep retired variant trees out of the searchable run directory on a miss.
    archive = paths['results'].parents[3]/('.tehm-prior-'+run.name)
    archive.mkdir()
    try:
        for key,p in paths.items():
            p.rename(archive/key)
    except OSError:
        for key,p in paths.items():
            if (archive/key).exists():
                (archive/key).rename(p)
        raise
    return old


def guard(phase,run,suffix,flow,openroad,yosys):
    root = Path(os.environ['WORK_HOME']).resolve()
    require(len(Path(suffix).parts)==3 and '..' not in Path(suffix).parts and not Path(suffix).is_absolute())
    paths = {name:root/name/suffix for name in DIRS}
    archive = root/('.tehm-prior-'+run.name)
    tag = os.getenv('R2G_SYNTH_PARENT')
    if phase=='prepare':
        try:
            old = park(run,paths,tag,scope(run, flow, openroad, yosys))
        except INVALID:
            if archive.exists():
                raise
            return
        (run/'synth-parent.json').write_text(json.dumps(old))
        return
    try:
        new = identity(run,paths['results'])
        new['scope'] = scope(run,flow,openroad,yosys)
        (run/'synth-inputs.json').write_text(json.dumps(new,sort_keys=True))
        if not tag or not (run/'synth-parent.json').exists():
            return
        old = load(run/'synth-parent.json')
        if not qualifies(old,new):
            return
    except INVALID as exc:
        print('Synthesis equivalence unavailable, continuing full flow:',exc)
        return
    for key,p in paths.items():
        if p.exists():
            p.rename(run/('reports_orfs' if key=='reports' else key))
        (archive/key).rename(p)
    archive.rmdir()
    require(artifacts(paths['results'])==old['artifacts'])
    (run/'synth-match.json').write_text(json.dumps(dict(prior=old,attempt=new,skipped=STAGES[1:])))


def receipt(project,action,prior):
    hits=[]
    for p in (project/'backend').glob('RUN_*/synth-match.json'):
        item=load(p)
        if item['attempt']['owner']==action:
            require(item['prior']['run']==prior and item['attempt']['run']==p.parent.name
                    and qualifies(item['prior'],item['attempt'])
                    and item['attempt']['artifacts']==artifacts(p.parent/'results'))
            hits.append(p.parent.name)
    run,=hits
    return run


if __name__=='__main__':
    phase,run,suffix,flow,openroad,yosys=sys.argv[1:]
    guard(phase,Path(run),suffix,Path(flow),openroad,yosys)
