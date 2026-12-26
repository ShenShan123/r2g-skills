"""Execution-bound ORFS effective config receipt. No EDA is launched by the query."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[4]/'memory/scripts'))
import t2a_envelope as E


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stock_mapping(manifest, config):
    # Reproduce the unedited Table 2 synthesis even on a full rollback.
    # Any explicit mapping change enters the engineering delay-binding contract.
    if (manifest.get('platform', 'sky130hd') != 'sky130hd'
            or manifest.get('initial_mapping') != 'table2-stock-area-v1'):
        return False
    keys = ('ABC_AREA', 'ABC_CLOCK_PERIOD_IN_PS', 'ADDER_MAP_FILE', 'R2G_FA_MODE',
            'R2G_USE_BOOTH', 'SWAP_ARITH_OPERATORS', 'OPENROAD_HIERARCHICAL', 'SYNTH_HIERARCHICAL')
    return (config.get('ABC_AREA') == '1' and
            all(config.get(k) == manifest['initial_config'].get(k) for k in keys))


def make_arguments(manifest, project, environment):
    """Bind explicitly selected, permitted knobs above platform Make defaults.

    Both the execution and its resolver use this exact argument list. Never
    override an immutable/non-allowlisted key or accept environment injection.
    """
    config=E.effective_config((project/'constraints/config.mk').read_text())
    guard=E.check_config(manifest,config,env=environment,project=project)
    if not guard['ok']:raise ValueError('Invalid task config: '+json.dumps(guard['violations']))
    immutable=set(manifest.get('immutable',{}).get('knobs',[]))
    keys=sorted(set(config)&set(manifest.get('allowlist',{}))-immutable)
    if manifest.get('engineer_executor'):
        from engineer_executor import ABC,period
        default=period(manifest)
        if ABC in immutable or default not in manifest['allowlist'][ABC]['values']:
            raise ValueError('ABC target outside contract')
        if ABC not in keys and not stock_mapping(manifest,config):
            keys.append(ABC)
            config[ABC]=default
    return [k+'='+config[k] for k in keys]


def verify(manifest, project, executed, values, environment):
    config=E.effective_config((project/'constraints/config.mk').read_text())
    errors=[]
    if manifest.get('engineer_executor'):
        from engineer_executor import ABC,period
        row=values.get(ABC,{})
        if stock_mapping(manifest, config):
            if row.get('origin')!='file' or row.get('value')!='5' or period(manifest)!='5000':
                errors.append({'kind':'stock_mapping_drift'})
        elif row.get('origin')!='command line' or row.get('value')!=config.get(ABC,period(manifest)):
            errors.append({'kind':'unbound_abc_delay'})

    # run_orfs adds these as later command-line overrides, outside Make's query.
    # Formal tasks have no fast mode; reject it rather than certify a different command.
    for key in ('PLACE_FAST','ROUTE_FAST','ROUTE_FAST_SKIP_DRT','ROUTE_FAST_DRT_ITERS'):
        if environment.get(key) not in (None,'','0') or config.get(key) not in (None,'','0'):
            errors.append({'kind':'unbound_fast_override','knob':key})
    for key,want in config.items():
        got=values.get(key)
        if not got or got['value'].strip()!=str(want).strip():
            errors.append({'kind':'execution_config_mismatch','knob':key,'configured':want,'effective':got})
    for key,row in values.items():
        if row['origin'].startswith('environment') and (key in manifest.get('allowlist',{}) or
                                                       key in manifest.get('immutable',{}).get('knobs',[])):
            errors.append({'kind':'execution_environment_override','knob':key,'effective':row})
    guard=E.check_config(manifest,config,env=environment,project=project)
    errors+=guard['violations']
    if digest(executed)!=digest(project/'constraints/config.mk'):
        errors.append({'kind':'executed_config_copy_changed'})
    return errors


def check_overlay(manifest, project, flow, values, env):
    """Verify Make selected the reviewed hook. The stage log proves Tcl consumed it."""
    from engineer_orfs.prepare_overlay import parameterized_route
    platform = manifest.get('platform')
    config = E.effective_config((project/'constraints/config.mk').read_text())
    if (platform not in ('sky130hd', 'asap7') or
            env.get('R2G_ROUTE_POLICY') != 'explicit-hook-v1' or
            manifest.get('routing_policy') != 'explicit-hook-v1' or
            values.get('PLATFORM', {}).get('value') != platform):
        return [{'kind': 'routing_policy_mismatch'}]
    errors = []
    directory = flow/'platforms'/platform
    stock = directory/'fastroute.tcl'
    hook = flow/'scripts/r2g_fastroute.tcl'
    try:
        if hook.is_symlink() or hook.read_text() != parameterized_route(stock.read_text(), platform):
            raise ValueError('Wrong generated routing hook')
    except (ValueError, OSError):
        errors.append({'kind': 'routing_script_mismatch'})
    explicit = 'ROUTING_LAYER_ADJUSTMENT' in config
    expected = hook if explicit else stock
    if (values.get('FASTROUTE_TCL') != {'origin': 'override' if explicit else 'file', 'value': str(expected)}
            or values.get('ROUTING_LAYER_ADJUSTMENT', {}).get('origin') != ('command line' if explicit else 'file')):
        errors.append({'kind': 'unbound_routing_adjustment'})
    if explicit:
        try:
            if not 0 <= float(config['ROUTING_LAYER_ADJUSTMENT']) < 1:
                raise ValueError
        except ValueError:
            errors.append({'kind': 'invalid_routing_adjustment'})
    if platform == 'asap7':
        from engineer_executor import ASAP7_VERSION
        if (manifest.get('engineer_executor') != ASAP7_VERSION or env.get('R2G_ENGINEER_EXECUTOR') != ASAP7_VERSION):
            errors.append({'kind': 'unbound_asap7_executor'})
        profile = {'ASAP7_USE_VT': 'RVT', 'VT_LIST': 'RVT', 'LIB_MODEL': 'NLDM', 'CORNER': 'BC',
                   'PLATFORM_DIR': str(directory), 'LIB_DIR': str(directory/'lib/NLDM'),
                   'ADDER_MAP_FILE': str(directory/'yoSys/cells_adders_R.v')}
        for key, required in profile.items():
            row = values.get(key, {})
            if row.get('origin') != 'file' or row.get('value', '').strip() != required:
                errors.append({'kind': 'asap7_profile_mismatch', 'knob': key})
        libs = values.get('LIB_FILES', {}).get('value', '').split()
        groups = {'AO','INVBUF','OA','SIMPLE','SEQ'}
        found = set()
        for path in map(Path, libs):
            match = re.fullmatch(r'asap7sc7p5t_([A-Z]+)_RVT_FF_nldm_[0-9]+[.]lib(?:[.]gz)?', path.name)
            if match and path.parent == directory/'lib/NLDM' and path.is_file():
                found.add(match[1])
        if len(libs) != len(groups) or found != groups or values['LIB_FILES']['origin'] != 'file':
            errors.append({'kind': 'asap7_library_mismatch'})
        if values.get('ABC_AREA', {}).get('value') not in ('0', '1'):
            errors.append({'kind': 'invalid_asap7_mapping'})
        if values.get('R2G_PIN_AVOID', {}).get('value') or values.get('CORNERS', {}).get('value'):
            errors.append({'kind': 'asap7_unsupported_override'})
    return errors


def capture(project, backend, flow, design_config, variant):
    manifest=json.loads(Path(os.environ['R2G_TASK_MANIFEST']).read_text())
    keys=set(E.effective_config((project/'constraints/config.mk').read_text()))
    keys.update(manifest.get('allowlist',{}));keys.update(manifest.get('immutable',{}).get('knobs',[]))
    keys.update(('CORE_UTILIZATION','PLACE_DENSITY','PLACE_DENSITY_LB_ADDON','DIE_AREA','CORE_AREA'))
    bound_route = (manifest.get('routing_policy') == 'explicit-hook-v1' or
                   os.getenv('R2G_ROUTE_POLICY') == 'explicit-hook-v1' or
                   (manifest.get('platform') == 'asap7' and manifest.get('engineer_executor')))
    if bound_route:
        keys.update(('FASTROUTE_TCL','ROUTING_LAYER_ADJUSTMENT','PLATFORM'))
    if bound_route and manifest.get('platform') == 'asap7':
        keys.update(('ASAP7_USE_VT','VT_LIST','LIB_MODEL','CORNER','CORNERS','PLATFORM_DIR',
                     'LIB_DIR','LIB_FILES','ADDER_MAP_FILE','R2G_PIN_AVOID','ABC_AREA'))
    if any(not re.fullmatch('[A-Z_][A-Z_0-9]*',k) for k in keys):raise ValueError('Invalid config key')
    start,cpu=time.time(),resource.getrusage(resource.RUSAGE_CHILDREN)
    cmd=['make','--no-print-directory','-f',str(flow/'Makefile'),'-f',str(Path(__file__).with_suffix('.mk')),
         'DESIGN_CONFIG='+str(design_config),'FLOW_VARIANT='+variant,'R2G_SNAPSHOT_KEYS='+' '.join(sorted(keys)),
         *make_arguments(manifest,project,os.environ),'r2g-effective-config']
    result=subprocess.run(cmd,capture_output=True,text=True,timeout=60)
    values={}
    for line in result.stdout.splitlines():
        if line.startswith('__R2G_CONFIG__'):
            key,origin,value=line[len('__R2G_CONFIG__'):].split('|',2)
            values[key]={'origin':origin,'value':value}
    errors=verify(manifest,project,design_config,values,os.environ) if result.returncode==0 else [
          {'kind':'make_resolution_failed','rc':result.returncode}]
    if os.getenv('R2G_ENGINEER_EXECUTOR') and os.getenv('R2G_ENGINEER_EXECUTOR') != manifest.get('engineer_executor'):
        errors.append({'kind': 'executor_manifest_mismatch'})
    if bound_route and result.returncode == 0:
        errors += check_overlay(manifest, project, flow, values, os.environ)
    after=resource.getrusage(resource.RUSAGE_CHILDREN)
    receipt={'status':'FAIL' if errors else 'PASS','run_dir':str(backend),'errors':errors,'effective':values,
         'project_config_sha256':digest(project/'constraints/config.mk'),'executed_config_sha256':digest(design_config),
         'manifest_sha256':digest(os.environ['R2G_TASK_MANIFEST']),'makefile_sha256':digest(flow/'Makefile'),
         'resolver_sha256':digest(__file__),'fragment_sha256':digest(Path(__file__).with_suffix('.mk')),
         'command':cmd,'wall_s':time.time()-start,'cpu_s':after.ru_utime-cpu.ru_utime+after.ru_stime-cpu.ru_stime}
    (backend/'effective-config.json').write_text(json.dumps(receipt,indent=2,sort_keys=True)+'\n')
    (backend/'effective-config.log').write_text(result.stdout+result.stderr)
    return 76 if errors else 0


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--make-args',action='store_true',help='NUL-separated validated Make arguments')
    ap.add_argument('--project',type=Path,required=True)
    for key in ('backend','flow','design-config'):ap.add_argument('--'+key,type=Path)
    ap.add_argument('--variant')
    a=ap.parse_args()
    if a.make_args:
        manifest=json.loads(Path(os.environ['R2G_TASK_MANIFEST']).read_text())
        for arg in make_arguments(manifest,a.project,os.environ):
            sys.stdout.buffer.write(arg.encode()+b'\0')
        sys.exit(0)
    if not all((a.backend,a.flow,a.design_config,a.variant)):ap.error('capture requires backend, flow, design-config and variant')
    sys.exit(capture(a.project,a.backend,a.flow,a.design_config,a.variant))
