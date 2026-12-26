"""ASAP7 / SKY130HD hook isolation using GNU Make and Tcl only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

FLOW = Path(__file__).resolve().parents[1] / 'scripts/flow'
sys.path.insert(0, str(FLOW))
import t2a_effective_config as binding
from engineer_orfs import prepare_overlay as overlay
from engineer_executor import ASAP7_PROFILE, ASAP7_VERSION, configure, route_receipt

STOCK = '''set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.25
set_routing_layers -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
'''


@pytest.mark.parametrize('platform,value', [('sky130hd','0.25'), ('asap7','0.2'), ('other','0.25')])
def test_only_reviewed_platform_reduction(platform, value):
    with pytest.raises(ValueError):
        overlay.parameterized_route(STOCK.replace('0.25', value), platform)


@pytest.mark.parametrize('override', [None, '0.10'])
def test_capacity_binding_and_drift(tmp_path, override):
    if not shutil.which('tclsh'):
        pytest.skip('Tcl unavailable')
    flow = tmp_path/'flow'
    platform = flow/'platforms/asap7'
    libs = platform/'lib/NLDM'
    libs.mkdir(parents=True)
    files = [libs/f'asap7sc7p5t_{group}_RVT_FF_nldm_211120.lib.gz'
             for group in ['AO','INVBUF','OA','SIMPLE','SEQ']]
    for file in files:
        file.touch()
    stock = platform/'fastroute.tcl'
    stock.write_text(STOCK)
    hook = flow/'scripts/r2g_fastroute.tcl'
    hook.parent.mkdir()
    hook.write_text(overlay.parameterized_route(STOCK, 'asap7'))
    config = tmp_path/'constraints/config.mk'
    config.parent.mkdir()
    base = {'PLATFORM':'asap7','ASAP7_USE_VT':'RVT','CORNER':'BC','LIB_MODEL':'NLDM'}
    manifest = configure(dict(ASAP7_PROFILE, initial_config=base, routing_policy='explicit-hook-v1',
                              expected_clock_period_ns=5, allowlist={'ROUTING_LAYER_ADJUSTMENT':
                                                                   {'type':'number','min':0,'max':0.7}}))
    entries = dict(base)
    if override:
        entries['ROUTING_LAYER_ADJUSTMENT'] = override
    config.write_text(''.join(f'export {k} = {v}\n' for k,v in entries.items()))
    (flow/'Makefile').write_text(f'''include $(DESIGN_CONFIG)
VT_LIST = $(if $(strip $(ASAP7_USE_VT)), $(ASAP7_USE_VT), RVT)
PLATFORM_DIR = {platform}
LIB_DIR = {libs}
LIB_FILES = {' '.join(map(str, files))}
ADDER_MAP_FILE = $(PLATFORM_DIR)/yoSys/cells_adders_R.v
SCRIPTS_DIR = {flow}/scripts
ABC_AREA ?= 0
ROUTING_LAYER_ADJUSTMENT ?= 0.5
FASTROUTE_TCL ?= $(PLATFORM_DIR)/fastroute.tcl
{overlay.ROUTING_RULE}
''')
    manifest_path = tmp_path/'manifest.json'
    manifest_path.write_text(json.dumps(manifest))
    env = dict(PATH=os.environ['PATH'], R2G_ENGINEER_EXECUTOR=ASAP7_VERSION,
               R2G_ROUTE_POLICY='explicit-hook-v1', R2G_TASK_MANIFEST=str(manifest_path))
    cmd = [sys.executable,'-B',str(FLOW/'t2a_effective_config.py'),'--flow',str(flow),'--project',
           str(tmp_path),'--backend',str(tmp_path),'--variant','case','--design-config',str(config)]
    subprocess.run(cmd, check=True, cwd=tmp_path, env=env)
    receipt = json.loads((tmp_path/'effective-config.json').read_text())
    effective = receipt['effective']
    assert effective['ABC_CLOCK_PERIOD_IN_PS'] == {'origin':'command line', 'value':'5000'}
    active = effective['FASTROUTE_TCL']['value']
    assert active == str(hook if override else stock)
    tcl = tmp_path/'check.tcl'
    tcl.write_text('''proc set_global_routing_layer_adjustment {layers value} {puts "$layers $value"}
proc set_routing_layers {kind layers} {puts "$kind $layers"}
set ::env(MIN_ROUTING_LAYER) M2
set ::env(MIN_CLK_ROUTING_LAYER) M4
set ::env(MAX_ROUTING_LAYER) M7
puts "source $::env(HOOK)"
source $::env(HOOK)
''')
    log = subprocess.check_output(['tclsh',str(tcl)], text=True,
        env=dict(env, HOOK=active, ROUTING_LAYER_ADJUSTMENT=effective['ROUTING_LAYER_ADJUSTMENT']['value']))
    assert log.splitlines()[1:4] == [f"M2-M7 {override or '0.25'}", '-clock M4-M7', '-signal M2-M7']
    assert route_receipt(log,effective['ROUTING_LAYER_ADJUSTMENT'],platform='asap7',flow_home=flow) == override
    for key, value in [('LIB_MODEL','CCS'),('CORNER','TC'),('FASTROUTE_TCL','/other/fastroute.tcl')]:
        wrong = {**effective, key:{'origin':'file','value':value}}
        assert binding.check_overlay(manifest,tmp_path,flow,wrong,env)
    for key, val in [('R2G_ROUTE_POLICY',''),('R2G_ENGINEER_EXECUTOR','sky130hd-abc-cts-v1')]:
        assert binding.check_overlay(manifest,tmp_path,flow,effective,{**env,key:val})
    assert binding.check_overlay(manifest,tmp_path,flow,{**effective,'LIB_FILES':{'value':''}},env)
    stock.write_text(STOCK.replace('0.25','0.2'))
    assert subprocess.run(cmd, cwd=tmp_path, env=env).returncode == 76


@pytest.mark.parametrize('platform,period,stock', [('asap7','5',False), ('asap7','5000',False),
                                                    ('sky130hd','5',True)])
def test_internal_abc_target_is_platform_specific(tmp_path, platform, period, stock):
    if not shutil.which('tclsh'):
        pytest.skip('Tcl unavailable')
    objects = tmp_path/'objects'
    objects.mkdir()
    abc = tmp_path/'abc_area.script'
    abc.write_text('map -B 0.9\nupsize -c\ndnsize -c\n')
    tcl = tmp_path/'test.tcl'
    tcl.write_text('source $::env(BIND)\ntarget_script $::env(ABC) $::env(PERIOD)\n')
    env = dict(os.environ, PLATFORM=platform, PERIOD=period, ABC=str(abc), OBJECTS_DIR=str(objects),
               BIND=str(Path(overlay.__file__).with_name('bind_abc.tcl')))
    log = subprocess.check_output(['tclsh',str(tcl)],env=env,text=True)
    output = (objects/abc.name).read_text()
    if stock:
        assert output == abc.read_text() and 'R2G_STOCK_AREA' in log
    else:
        assert f'R2G_ABC_TARGET abc_area.script {period} 3 ' in log
        assert all(cmd.endswith(' -D '+period) for cmd in output.strip().splitlines())


def test_platform_snapshot_has_local_scripts_and_pinnable_large_files(tmp_path):
    source, target = tmp_path/'src', tmp_path/'frozen'
    (source/'lib/NLDM').mkdir(parents=True)
    (source/'lib/CCS').mkdir()
    lib = source/'lib/NLDM/test.lib'
    lib.write_text('library')
    (source/'config.mk').write_text('config')
    overlay.copy_asap7(source,target)
    assert not (target/'config.mk').samefile(source/'config.mk')
    assert not (target/'lib/CCS').exists()
    files = [item for item in target.rglob('*') if item.is_file()]
    assert any(item.is_symlink() and item.samefile(lib) for item in files)


def test_shared_synthesis_map_is_required_and_private(tmp_path):
    source=tmp_path/'src'
    (source/'asap7').mkdir(parents=True)
    target=tmp_path/'out'
    with pytest.raises(ValueError, match='synthesis map'):
        overlay.copy_platform_inputs(source,target)
    common=source/'common/lcu_kogge_stone.v'
    common.parent.mkdir()
    common.write_text('shared map')
    overlay.copy_platform_inputs(source,target)
    common.write_text('changed')
    assert (target/'common'/common.name).read_text()=='shared map'
    assert not (target/'sky130hd').exists()
