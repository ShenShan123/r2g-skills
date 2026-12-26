"""Contract and tool receipts for isolated SKY130HD and ASAP7 DEV executors."""
import hashlib
import os
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

VERSION = 'sky130hd-abc-cts-v1'
ASAP7_VERSION = 'asap7-rvt-nldm-v1'
ASAP7_PROFILE = dict(platform='asap7', sta_time_unit='1ps', primary_vt='RVT', lib_model='NLDM', corner='BC')
ABC = 'ABC_CLOCK_PERIOD_IN_PS'
RULES = ('Ordinary ABC only: ABC_AREA=1 uses abc_area.script, 0 uses abc_speed.script. '
         'ABC target is in ps for mapping only, default 5000. STA stays fixed. '
         'SWAP_ARITH_OPERATORS=1 requires OPENROAD_HIERARCHICAL=1 and empty ADDER_MAP_FILE together, '
         'uses GIA instead of ABC_AREA. Never combine SWAP_ARITH_OPERATORS with R2G_USE_BOOTH. '
         'R2G_FA_MODE requires the platform map. Never combine it with an empty ADDER_MAP_FILE. '
         'GPL_KEEP_OVERFLOW requires timing-driven GPL. ENABLE_PLACE_REPAIR_TIMING runs before CTS.')


def period(manifest):
    try:
        n = Decimal(str(manifest['expected_clock_period_ns'])) * 1000
    except (InvalidOperation, KeyError) as exc:
        raise ValueError('Invalid task clock') from exc
    if manifest.get('platform') == 'asap7':
        if (not asap7_contract(manifest) or not n.is_finite() or not 0 < n <= 2147483647 or n != n.to_integral_value()
                or manifest.get('initial_mapping') == 'table2-stock-area-v1'):
            raise ValueError('Unregistered ASAP7 ABC/STA contract')
    elif (manifest.get('platform', 'sky130hd') != 'sky130hd'
          or manifest.get('engineer_executor') != VERSION or not n.is_finite() or n != 5000):
        raise ValueError('Unregistered ABC/STA contract')
    return str(int(n))


def asap7_contract(manifest):
    return (manifest.get('engineer_executor') == ASAP7_VERSION
            and all(manifest.get(k) == v for k, v in ASAP7_PROFILE.items()))


def tool_rules(manifest):
    if manifest.get('platform') != 'asap7':
        return RULES
    return (f"ASAP7 RVT NLDM BC. ABC target defaults to {period(manifest)} ps. "
            "ABC_AREA=1 selects area, 0 speed. Mapping does not change the STA clock. "
            "SETUP_SLACK_MARGIN is in ps. Reported timing_ns is in ns. "
            "GPL_KEEP_OVERFLOW requires timing-driven GPL. ENABLE_PLACE_REPAIR_TIMING runs before CTS.")


def targets(ps):
    # Retain the 80/90/100 percent mapping choices only where exactly representable.
    n = int(ps)
    return [str(n*i//10) for i in (8, 9, 10) if n*i % 10 == 0]


def configure(manifest):
    platform = manifest['platform']
    if platform not in ('sky130hd', 'asap7'):
        raise ValueError('Unsupported platform')
    version = ASAP7_VERSION if platform == 'asap7' else VERSION
    target = period(dict(manifest, engineer_executor=version))
    manifest['engineer_executor'] = version
    enums = {ABC:targets(target)}
    if platform == 'sky130hd':
        enums.update(R2G_FA_MODE=['half','full'], R2G_USE_BOOTH=['1'],
                     OPENROAD_HIERARCHICAL=['1'], SWAP_ARITH_OPERATORS=['1'])
    else:
        for knob in ('R2G_PIN_AVOID', 'R2G_FA_MODE', 'R2G_USE_BOOTH', 'OPENROAD_HIERARCHICAL',
                     'SWAP_ARITH_OPERATORS', 'ADDER_MAP_FILE'):
            manifest['allowlist'].pop(knob, None)
        margin = manifest['allowlist'].get('SETUP_SLACK_MARGIN')
        if margin:
            if (margin.get('type')!='enum' or not margin.get('values')
                    or set(margin['values'])-{'0','0.2','200'}):
                raise ValueError('Unknown ASAP7 setup margin contract')
            enums['SETUP_SLACK_MARGIN'] = ['200' if v=='0.2' else v for v in margin['values']]
    manifest['allowlist'].update({k:{'type':'enum','values':v} for k,v in enums.items()})
    manifest['allowlist']['GPL_KEEP_OVERFLOW'] = {'type':'number','min':0,'max':1}
    return manifest


def violations(cfg):
    swap = cfg.get('SWAP_ARITH_OPERATORS') == '1'
    if swap != (cfg.get('OPENROAD_HIERARCHICAL') == '1') or (swap and cfg.get('ADDER_MAP_FILE') != ''):
        yield {'kind':'swap_requires_hierarchical_and_disabled_adder_map'}
    if swap and 'R2G_USE_BOOTH' in cfg:
        yield {'kind':'conflicting_multiplier_transforms'}
    if 'R2G_FA_MODE' in cfg and cfg.get('ADDER_MAP_FILE') == '':
        yield {'kind':'no_adder_map_for_extraction'}
    if 'GPL_KEEP_OVERFLOW' in cfg and (cfg.get('GPL_TIMING_DRIVEN','1') != '1' or
            not re.fullmatch(r'(?:0(?:\.\d+)?|1(?:\.0+)?)',str(cfg['GPL_KEEP_OVERFLOW']))):
        yield {'kind':'invalid_timing_driven_overflow'}


def restart(stage, applied, config=None):
    edits = set(applied.get('set') or applied.get('config_edits') or {}) | set(applied.get('unset') or [])
    if edits & {ABC,'ABC_AREA','ADDER_MAP_FILE','SWAP_ARITH_OPERATORS','OPENROAD_HIERARCHICAL',
                'R2G_FA_MODE','R2G_USE_BOOTH','SYNTH_HIERARCHICAL'}:
        return 'synth'
    if edits & {'CORE_UTILIZATION','DIE_AREA','CORE_AREA','CORE_ASPECT_RATIO','CORE_MARGIN',
                'MIN_ROUTING_LAYER','MAX_ROUTING_LAYER','ROUTING_LAYER_ADJUSTMENT'} and stage!='synth':
        return 'floorplan'
    # floorplan.tcl calls repair_timing_helper before placement in this flow.
    if stage!='synth' and edits & {'SETUP_SLACK_MARGIN','TNS_END_PERCENT'}:
        return 'floorplan'
    if stage in ('cts','route','finish') and edits & {'R2G_PIN_AVOID','GPL_KEEP_OVERFLOW','ENABLE_PLACE_REPAIR_TIMING',
            'GPL_ROUTABILITY_DRIVEN','GPL_TIMING_DRIVEN','PLACE_DENSITY','PLACE_DENSITY_LB_ADDON',
            'CELL_PAD_IN_SITES_GLOBAL_PLACEMENT','CELL_PAD_IN_SITES_DETAIL_PLACEMENT'}:
        return 'place'
    if stage=='finish' and edits & {'R2G_ROUTE_SLEW_MARGIN','R2G_ROUTE_CAP_MARGIN',
            'MAX_REPAIR_ANTENNAS_ITER_GRT','MAX_REPAIR_ANTENNAS_ITER_DRT','SKIP_ANTENNA_REPAIR'}:
        return 'route'
    return stage


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def _stock_command_path(cfg, logs, path):
    """Archive verification reads frozen bytes but compares the original command path."""
    run = logs.parent
    if run.parent.name != 'backend' or not run.name.startswith('RUN_'):
        return path  # live stage audit, before archiving
    project = run.parent.parent
    require(logs == run/'logs' and path == run/'objects/abc_area.script'
            and path.resolve() == path and run.resolve() == run, 'Invalid ABC archive path')
    rows = [json.loads(line) for line in (run/'stage_artifact_manifest.jsonl').read_text().splitlines()]
    stage, = [row for row in rows if row['stage'] == 'synth']
    parts = (cfg['PLATFORM'], cfg['DESIGN_NAME'], project.name)
    require(all(x not in ('', '.', '..') and Path(x).name == x for x in parts)
            and (stage['platform'], stage['design'], stage['flow_variant']) == parts
            and stage['run_tag'] == run.name and stage['status'] == 0
            and stage['artifact'] == '1_synth.odb', 'Mismatched ABC stage')
    work = project/'.orfs-work'
    odb = run/'results/1_synth.odb'
    require(stage['artifact_path'] == str(work.resolve().joinpath('results', *parts, odb.name))
            and odb.resolve() == odb, 'Mismatched ABC artifact path')
    with odb.open('rb') as f:
        digest = hashlib.sha256()
        for block in iter(lambda:f.read(1<<20), b''):
            digest.update(block)
    require(digest.hexdigest() == stage['sha256'], 'Unverified ABC output')
    return work.joinpath('objects', *parts, path.name)


def route_receipt(text, effective, *, flow_home=None, platform='sky130hd'):
    """A make value alone does not show the FastRoute hook consumed the edit."""
    hooks = re.findall(r'^source (\S*fastroute\S*\.tcl)\s*$',text,re.M)
    require(platform in ('sky130hd', 'asap7') and len(hooks)==1, 'Missing or ambiguous routing hook')
    if platform == 'asap7' and effective['origin'] != 'command line':
        require(Path(hooks[0]).parts[-3:] == ('platforms', 'asap7', 'fastroute.tcl'),
                'Unexpected ASAP7 stock routing hook')
    if flow_home is not None:
        rel = ('scripts/r2g_fastroute.tcl' if effective['origin']=='command line'
               else f'platforms/{platform}/fastroute.tcl')
        require(Path(hooks[0]).resolve(strict=True)==(flow_home/rel).resolve(strict=True),
                'Routing hook does not belong to the frozen flow')
    marker = 'R2G_ROUTE_ADJUSTMENT '
    if effective['origin']!='command line':
        require(Path(hooks[0]).name=='fastroute.tcl' and marker not in text,
                'Unexpected override of platform routing default')
        return None
    value=effective['value']
    require(Path(hooks[0]).name=='r2g_fastroute.tcl' and text.count(marker)==1
            and marker+value in text.splitlines()
            and text.index(hooks[0]) < text.index(marker), 'Routing adjustment was not applied')
    return value


def audit(stage, cfg, logs, objects):
    def log(name):
        return (logs/name).read_text(errors='replace')
    out = {'stage':stage}
    if stage == 'synth':
        text = log('1_2_yosys.log')
        swap = cfg.get('SWAP_ARITH_OPERATORS') == '1'
        script = 'abc_speed_gia_only.script' if swap else (
                'abc_area.script' if cfg['ABC_AREA']=='1' else 'abc_speed.script')
        ps = cfg[ABC]
        if cfg.get('PLATFORM')!='asap7' and ps=='5' and script=='abc_area.script':
            # The original SDC-derived driver argument is not a 5 ps internal target.
            path = objects / script
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            require(sha=='58859a054b67f8334f9d20340657ef950f5acb865719c1ac303fd31f0cac03bf'
                    and text.splitlines().count('R2G_STOCK_AREA '+sha)==1,
                    'Unverified Table 2 stock script')
            call, = re.findall(r'^abc(?:_new)? -script .*$',text,re.M)
            invoked = _stock_command_path(cfg, logs, path)
            require(call.startswith('abc -script '+str(invoked)+' ') and ' -D 5 ' in call+' ',
                    'Wrong Table 2 ABC invocation')
            return dict(stage='synth',abc_script=script,ps=None,sha256=sha,stock_driver_arg=5)
        if cfg.get('PLATFORM') == 'asap7':
            require(re.fullmatch('[1-9][0-9]*', ps), 'Invalid ASAP7 mapping target')
        else:
            require(ps in ('4000','4500','5000'), 'Unregistered delay target')
        raw = (objects/script).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        commands = re.findall(r'^(?:map|&nf|upsize|dnsize)\b.*$',raw.decode(),re.M)
        require(commands and all(x.endswith(' -D '+ps) for x in commands), 'ABC target missing')
        marker = f'R2G_ABC_TARGET {script} {ps} {len(commands)} {digest}'
        require(text.splitlines().count(marker)==1, 'Unbound ABC script')
        call, = re.findall(r'^abc(?:_new)? -script .*$',text,re.M)
        require(call.startswith(('abc_new' if swap else 'abc')+' -script ') and
                '/'+script+' ' in call and ' -D '+ps+' ' in call+' ', 'ABC invocation mismatch')
        out.update(abc_script=script,ps=int(ps),commands=len(commands),sha256=digest)
        if cfg.get('R2G_FA_MODE'):
            flag = {'half':'-ha','full':'-fa'}[cfg['R2G_FA_MODE']]
            require('R2G_ADDER_EXTRACTION '+flag in text and 'Executing EXTRACT_FA pass' in text,
                    'Adder selection not applied')
            out['adder_extraction']=flag
        if cfg.get('R2G_USE_BOOTH')=='1':
            require('R2G_BOOTH_REQUESTED' in text and 'Executing BOOTH pass' in text,'Booth pass absent')
            out['booth_pass']=True
    elif stage == 'floorplan' and cfg.get('SWAP_ARITH_OPERATORS')=='1':
        require('ODB-0454' not in log('2_1_floorplan.log'),'Operator swap rejected by OpenDB')
        n = re.findall(r'\[INFO RSZ-0160\]\s+(\d+)',log('2_1_floorplan.log'))
        out['arithmetic_swaps']=int(n[0]) if len(n)==1 else 'UNKNOWN'
    elif stage == 'place' and (cfg.get('GPL_KEEP_OVERFLOW') or cfg.get('GPL_TIMING_DRIVEN')=='0'):
        cmd, = re.findall(r'^global_placement(?: .*?)?$',log('3_3_place_gp.log'),re.M)
        timing='-timing_driven' in cmd.split()
        require(timing==(cfg.get('GPL_TIMING_DRIVEN','1')=='1'),'GPL driver mismatch')
        out['timing_driven']=timing
        if cfg.get('GPL_KEEP_OVERFLOW'):
            v, = re.findall(r'-keep_resize_below_overflow\s+(\S+)',cmd)
            require(timing and Decimal(v)==Decimal(cfg['GPL_KEEP_OVERFLOW']),'GPL threshold mismatch')
            out['keep_overflow']=v
    elif stage == 'cts':
        early = cfg.get('ENABLE_PLACE_REPAIR_TIMING')=='1'
        prior = '3_6_place_repair_timing' if early else '3_5_place_dp'
        digest, = re.findall(r'^R2G_CTS_INPUT '+prior+r' ([0-9a-f]{64})$', log('4_1_cts.log'),re.M)
        if early:
            text=log(prior+'.log')
            require('R2G_POSTPLACE_OUTPUT '+digest in text and re.search('^repair_timing(?: |$)',text,re.M),
                    'Missing or unconsumed early repair')
        out.update(cts_input=prior,sha256=digest)
    if stage == 'place' and cfg.get('R2G_PIN_AVOID') == '1':
        iop = log('3_2_place_iop.log')
        count, = re.findall(r'^R2G_PIN_EXCLUSIONS (\d+)$', iop, re.M)
        command, = re.findall(r'^place_pins -hor_layers met3 -ver_layers met2(.*)$',iop,re.M)
        require(command.split().count('-exclude') == int(count), 'Unverified pin exclusions')
        out['pin_exclusions'] = int(count)
    if stage in ('place', 'cts') and cfg.get('ENABLE_PLACE_REPAIR_TIMING')=='1':
        text = log('3_6_place_repair_timing.log')
        evidence = re.findall(r'^R2G_CELL_POLICY (\w+) (\d+) (\d+) (\d+) (\d+)$',text,re.M)
        require(len(evidence)==1 and text.count('R2G_CELL_POLICY ')==1,
                'Missing or ambiguous early repair cell policy')
        sha,count,before,after,added = evidence[0]
        require(re.fullmatch('[a-f0-9]{64}',sha) and int(count)>0 and int(added)==0
                and int(after)<=int(before) and 0 <= text.find('\nrepair_timing ')
                < text.index('R2G_CELL_POLICY ') < text.find('R2G_POSTPLACE_OUTPUT '),
                'Invalid early repair cell policy')
        out['cell_policy'] = dict(sha256=sha,patterns=int(count),before=int(before),
                                  after=int(after),introduced=int(added))
    if stage=='route':
        for name in ('SLEW','CAP'):
            key='R2G_ROUTE_'+name+'_MARGIN'
            if not cfg.get(key):
                continue
            lines=re.findall(r'^repair_design .+$',log('5_1_grt.log'),re.M)
            require(len(lines)==1,'Expected one route repair_design')
            values=re.findall(r' -'+name.lower()+r'_margin +(\S+)',lines[0])
            require(len(values)==1 and Decimal(values[0])==Decimal(cfg[key]),'Route argument mismatch '+key)
            out[key]=cfg[key]
    if stage=='floorplan' and cfg.get('REMOVE_ABC_BUFFERS')!='1':
        text=log('2_1_floorplan.log')
        for key,flag in [('TNS_END_PERCENT','-repair_tns'),('SETUP_SLACK_MARGIN','-setup_margin')]:
            if cfg.get(key) in (None,''):
                continue
            commands=re.findall(r'^repair_timing .+$',text,re.M)
            require(len(commands)==1,'Missing or ambiguous floorplan repair_timing')
            values=re.findall(r' '+flag+r' +(\S+)',commands[0])
            require(len(values)==1 and Decimal(values[0])==Decimal(cfg[key]),'Floorplan argument mismatch '+key)
            out[key]=cfg[key]
    if stage=='cts' or (stage=='place' and cfg.get('ENABLE_PLACE_REPAIR_TIMING')=='1'):
        text=log('4_1_cts.log' if stage=='cts' else '3_6_place_repair_timing.log')
        for key,flag in [('TNS_END_PERCENT','-repair_tns'),('SETUP_SLACK_MARGIN','-setup_margin')]:
            if key not in cfg or (stage=='place' and key=='SETUP_SLACK_MARGIN'):continue
            setup_target = '200' if cfg.get('PLATFORM')=='asap7' else '0.2'
            if not cfg[key] or (key=='SETUP_SLACK_MARGIN' and cfg[key]!=setup_target):continue
            if key=='TNS_END_PERCENT' and cfg[key]=='100':continue
            commands=re.findall(r'^repair_timing .+$',text,re.M)
            require(bool(commands),'Missing repair_timing')
            for line in commands:
                values=re.findall(r'(?:^| )'+flag+r' +([^ ]+)',line)
                require(len(values)==1 and Decimal(values[0])==Decimal(cfg[key]),'Repair argument mismatch '+key)
            out[key]=cfg[key]
    return out


if __name__=='__main__':
    import sys
    run, stage, logs, objects = sys.argv[1:]
    rec = json.loads((Path(run)/'effective-config.json').read_text())
    require(rec['status']=='PASS','Unverified config')
    cfg = {k:v['value'] for k,v in rec['effective'].items()}
    if cfg.get('PLATFORM') == 'asap7' or os.getenv('R2G_ENGINEER_EXECUTOR') == ASAP7_VERSION:
        manifest = json.loads(Path(os.environ['R2G_TASK_MANIFEST']).read_bytes())
        require(asap7_contract(manifest) and cfg.get('PLATFORM') == 'asap7'
                and os.getenv('R2G_ENGINEER_EXECUTOR') == ASAP7_VERSION
                and cfg[ABC] in targets(period(manifest)) and cfg[ABC] in manifest['allowlist'][ABC]['values'],
                'Unbound ASAP7 execution')
    with (Path(run)/'executor.jsonl').open('a') as file:
        result=audit(stage,cfg,Path(logs),Path(objects))
        if stage=='floorplan' and os.getenv('R2G_ROUTE_POLICY')=='explicit-hook-v1':
            result['routing_layer_adjustment_override']=route_receipt(
                (Path(logs)/'2_1_floorplan.log').read_text(errors='replace'),
                rec['effective']['ROUTING_LAYER_ADJUSTMENT'],platform=cfg['PLATFORM'],flow_home=Path(os.environ['ORFS_ROOT'])/'flow')
        print(json.dumps(result,sort_keys=True),file=file)
