"""Pure, pre-action measurement tests. No tools or model required."""
from pathlib import Path
import json
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import asap7_risk_physical as physical
from asap7_sta_audit import read, sha


def _row(directory, driven=True):
    violation = 'U/Y 4 5 -1 (VIOLATED)\n' if driven else ''
    n = 2 if driven else 1
    log = f""" time 1ps
 capacitance 1fF
worst slack max -5
worst slack min 10
DRV view {n} 1 1 0 8
tns max -5
tns min 0
PORTS 1 1 3
max slew
Pin Limit Slew Slack
{violation}B/D 4 8 -4 (VIOLATED)
max capacitance
Pin Limit Cap Slack
C/D 1 3 -2 (VIOLATED)
FEEDBACK_DONE
"""
    data = {'checks': [dict(type='check', path_type='max', path_group='core_clk',
                             startpoint='U/Y', endpoint='B/D', slack=-5e-12,
                             source_path=[dict(instance='U', pin='U/Y', net='n'),
                                          dict(instance='B', pin='B/D', net='n')])]}
    files = {
        'trial.odb': 'layout',
        'SS.tcl': physical.coupling.inline(),
        'SS.log': log,
        'inputs.json': json.dumps({'binding': 'pre'}),
        'joint-paths.json': json.dumps(data),
        'joint-bindings.tsv': ('U/Y\tn\tU\nB/D\tn\tU\nC/D\tn\tU\n'
                               'W/Y\tn2\tW\nio\tn2\tW\n'
                               'U/VSS\tVSS\t?\nB/VSS\tVSS\t?\nC/VSS\tVSS\t?\nW/VSS\tVSS\t?\nEND\n'),
    }
    for key, value in files.items():
        (directory/key).write_text(value)
    receipt = dict(command=['openroad', 'SS.tcl'], rc=0, inputs_verified=True,
                   log_sha256=sha(directory/'SS.log'), script_sha256=sha(directory/'SS.tcl'))
    (directory/'SS.receipt.json').write_text(json.dumps(receipt))
    metrics = dict(slew=n, cap=1, instances=8, setup_count=1, hold_count=0,
                   setup_ps=-5., setup_tns_ps=-5., hold_ps=10., hold_tns_ps=0.,
                   inputs=1, outputs=1, registers=3)
    row = dict(status='MEASURED', placement_ok=True, binding='pre', out=str(directory),
               odb=str(directory/'trial.odb'), odb_sha256=sha(directory/'trial.odb'),
               metrics={'SS': metrics}, artifacts={p.name:sha(p) for p in directory.iterdir()})
    (directory/'result.json').write_text(json.dumps(row))
    return row


def test_current_state_only_and_ss_units(tmp_path):
    row = _row(tmp_path)
    v = physical.extract(row)
    assert v['driver_slew_excess_ratio'] == .25
    assert v['peak_slew_excess_ratio'] == 1.
    assert v['slew_violations_per_mapped_net'] == 2/3
    assert v['slew_violating_net_fraction'] == 1/3
    assert v['slew_concentration'] == 1.
    assert v['max_fanout'] == v['violating_max_fanout'] == v['critical_max_fanout'] == 2
    assert v['endpoint_boundary_fraction'] == 0.
    assert v['setup_pin_proxy_fraction'] == .25
    assert v['violating_endpoint_fraction'] is None
    assert v['slew_violations_per_total_net'] is None
    assert row == read(tmp_path/'result.json')
    (tmp_path/'sibling').mkdir()
    (tmp_path/'sibling/result.json').write_text('a later unverified attempt')
    assert v == physical.extract(row)


def test_no_inference_from_sinks(tmp_path):
    v = physical.extract(_row(tmp_path, driven=False))
    assert v['peak_slew_excess_ratio'] == 1.
    assert v['driver_slew_excess_ratio'] is None
    assert v['violating_max_fanout'] == 2


@pytest.mark.parametrize('filename', ['trial.odb', 'SS.log', 'inputs.json', 'joint-paths.json', 'joint-bindings.tsv'])
def test_stale_data_returns_unknown(tmp_path, filename):
    row = _row(tmp_path)
    with (tmp_path/filename).open('a') as f:
        f.write(' ')
    assert set(physical.extract(row).values()) == {None}


def test_missing_driver_is_not_zero(tmp_path):
    row = _row(tmp_path)
    path = tmp_path/'joint-bindings.tsv'
    path.write_text(path.read_text().replace('\tn\tU\n', '\tn\t?\n'))
    row['artifacts'][path.name] = sha(path)
    (tmp_path/'result.json').write_text(json.dumps(row))
    v = physical.extract(row)
    assert v['driver_slew_excess_ratio'] is v['violating_max_fanout'] is None
    assert v['peak_slew_excess_ratio'] == 1.


def test_no_violations_preserve_only_measured_zeros(tmp_path):
    row = _row(tmp_path)
    log = (tmp_path/'SS.log').read_text().replace('DRV view 2', 'DRV view 0')
    log = log[:log.index('max slew')] + log[log.index('max capacitance'):]
    v = physical._values(dict(row['metrics']['SS'],slew=0), log,
                         read(tmp_path/'joint-paths.json')['checks'],
                         physical.coupling._bindings(tmp_path/'joint-bindings.tsv'))
    assert v['slew_violations_per_mapped_net'] == v['slew_violating_net_fraction'] == 0.
    assert all(v[k] is None for k in ('peak_slew_excess_ratio', 'driver_slew_excess_ratio',
                                      'slew_concentration', 'violating_max_fanout'))
    assert v['critical_max_fanout'] == 2


def test_ambiguous_output_and_inconsistent_sources_are_not_drivers():
    pins = {'unit/in':dict(net='n',driver='unit'), 'unit/out':dict(net='n',driver='unit')}
    assert physical._internal_nets(pins)==(1,{}, {})
    pins['unit/in']['driver']='other'
    with pytest.raises(ValueError,match='conflicting'):
        physical._internal_nets(pins)


def test_unbound_row_or_claimed_endpoints_returns_unknown(tmp_path):
    row = _row(tmp_path)
    row['metrics']['SS']['registers'] += 1
    assert set(physical.extract(row).values()) == {None}
    (tmp_path/'result.json').write_text(json.dumps(row))
    assert physical.extract(row)['setup_pin_proxy_fraction'] is None
    assert set(physical.extract({}).values()) == {None}
