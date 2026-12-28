"""Offline contracts. No installation of the frozen run tree or OpenROAD required."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_feedback_eda as eda
from engineer_executor import ASAP7_VERSION, ASAP7_PROFILE

MAN = dict(ASAP7_PROFILE, paper_data=False, write_back=False, engineer_executor=ASAP7_VERSION,
           expected_clock_period_ns=5, initial_config={}, immutable=dict(knobs=['CORNER']),
           area={'stdcell': {'soft_rel_increase': .55}},
           allowlist={k:dict(type='enum', values=v) for k,v in (
               ('R2G_ROUTE_CAP_MARGIN',['10','20','40']),
               ('R2G_ROUTE_SLEW_MARGIN',['10','20','40']),
               ('SETUP_SLACK_MARGIN',['0','200']))})
PLATFORM = dict(platform_config='export DONT_USE_CELLS = dummy*\nexport MIN_ROUTING_LAYER ?= M1\n'
                'export MIN_CLK_ROUTING_LAYER ?= M3\nexport MAX_ROUTING_LAYER ?= M6\n',
                fastroute='set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) 0.37')
SDC = """current_design top
create_clock -name core_clk -period 1859 [get_ports {clk}]
set_clock_uncertainty 0.0000 core_clk
set_input_delay 371.8 -clock core_clk [all_inputs -no_clocks]
set_output_delay 371.8 -clock core_clk [all_outputs]
set_propagated_clock [get_clocks {core_clk}]
"""
SETUP = dict(op='setup', margin=0)
SLEW = dict(op='slew', slew=10, cap=0)
LOG = """ time 1ps
TOP top
PLACEMENT_OK
tns max -11.2
tns min 0.0
PORTS 8 4 2
BEGIN rr
a b -7.00
END rr
BEGIN ir
a b 24.00
END ir
BEGIN ro
a b 40.00
END ro
BEGIN io
No paths found.
END io
FEEDBACK_DONE
"""


def counts(text, phase):
    assert phase == 'view'
    return dict(setup_ps=-7., hold_ps=1., slew=3, cap=0, setup=2, hold=0,
                instances=100, rounded_area_um2=10.)


def test_profile_and_closed_renderer():
    assert eda._scenario(SDC) == ('top',1859)
    for s in [SDC.replace('top','other'), SDC.replace('371.8','372.0'), SDC + 'exit\n']:
        with pytest.raises(ValueError):
            eda._scenario(s, 'top', 'clk')
    for margin in (0,200):
        body = eda._render(MAN,dict(SETUP,margin=margin),**PLATFORM)
        cmd = f'repair_timing -setup -setup_margin {margin} -repair_tns 100'
        assert body.index('global_route -start') < body.index(cmd) < body.index('detailed_placement')
        assert 'repair_design' not in body and body.index('check_placement') < body.index('write_db')
    assert '-slew_margin 10 -cap_margin 20' in eda._render(MAN,dict(SLEW,cap=20),**PLATFORM)


@pytest.mark.parametrize('action', [dict(SETUP,margin=False),dict(SETUP,margin=30),dict(SETUP,tcl='exit'),
                                    dict(SLEW,slew='10'),dict(SLEW,cap=1),{},None])
def test_no_unregistered_action(action):
    with pytest.raises(ValueError):
        eda._render(MAN,action,**PLATFORM)


@pytest.mark.parametrize('bad', ['1ps','PLACEMENT_OK','TOP top','FEEDBACK_DONE','-11.2','BEGIN ir'])
def test_invalid_measurement(bad):
    with pytest.raises(ValueError):
        eda._parse(LOG.replace(bad,'missing'), 'top', counts)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    files = dict(manifest=tmp_path/'manifest.json', platform=tmp_path/'config.mk', binary=tmp_path/'binary')
    eda.save(files['manifest'], MAN)
    files['platform'].write_text(PLATFORM['platform_config'])
    files['binary'].write_text('fixture')
    (tmp_path/'fastroute.tcl').write_text(PLATFORM['fastroute'])
    source = tmp_path/'5_1_grt.odb'
    source.write_bytes(b'baseline')
    sdc = tmp_path/'pressure.sdc'
    sdc.write_text(SDC)
    fake = SimpleNamespace(designs=['frozen'], inputs=lambda n:files, platform=tmp_path, metrics='',
                           identify=lambda n:{str(p):eda.sha(p) for p in files.values()},
                           init=lambda n,c,db:f'read_db {db}\n', counts=counts)
    monkeypatch.setitem(sys.modules, 'asap7_threeway_backend', fake)

    def run(cmd, *, cwd, stdout, **kwargs):
        if cmd[-1] == 'edit.tcl':
            (cwd/'trial.odb').write_bytes(b'candidate')
            stdout.write('TRIAL_DONE\n')
        else:
            assert (cwd/'trial.odb').is_file()
            stdout.write(LOG)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(eda.subprocess, 'run', run)
    return eda.prepare('new_rtl',sdc,source_odb=source)


def test_stagnation_and_branch_from_original(scene,tmp_path):
    start = eda.step(scene,tmp_path/'start')
    for label,action in [('a',SETUP),('b',SLEW)]:
        row = eda.step(scene,tmp_path/label,action,start)
        assert row == eda.read(tmp_path/label/'result.json')
        assert row['status'] == 'MEASURED' and row['strict'] == 'UNKNOWN'
        assert row['area_ok'] is None and row['placement_ok'] is True
        assert row['cost']['openroad_invocations'] == 3 and row['cost']['model_requests'] == 0
        assert row['parent_sha256'] == start['odb_sha256'] != row['odb_sha256']
        assert row['metrics'] == start['metrics']
        assert row['metrics']['SS']['setup_tns_ps'] == -11.2 and row['metrics']['FF']['io_ps'] is None
        assert not row['write_back'] and not row['automatic_execution']
    assert scene.source_odb.read_bytes() == Path(start['odb']).read_bytes() == b'baseline'
    with pytest.raises(FileExistsError):
        eda.step(scene,tmp_path/'start')


@pytest.mark.parametrize('file',['SS.log','trial.odb','constraint.sdc','result.json','../pressure.sdc'])
def test_tampering_blocks_continuation(scene,tmp_path,file):
    start = eda.step(scene,tmp_path/'start')
    (tmp_path/'start'/file).write_text('{}')
    row = eda.step(scene,tmp_path/'trial',SETUP,start)
    assert row['status'] == 'UNKNOWN' and row['cost']['openroad_invocations'] == 0
    assert row['odb'] is None and row['error']


def test_timeout_preserves_cost(scene,tmp_path,monkeypatch):
    def fail(cmd, **kwargs):
        raise eda.subprocess.TimeoutExpired(cmd,1)
    monkeypatch.setattr(eda.subprocess,'run',fail)
    row = eda.step(scene,tmp_path/'failed')
    assert row['cost']['openroad_invocations'] == 1 and not row['metrics']
    assert row['status'] == 'UNKNOWN' and 'TimeoutExpired' in row['error']
    assert eda.read(tmp_path/'failed/SS.receipt.json')['rc'] is None
