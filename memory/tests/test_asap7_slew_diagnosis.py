import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_slew_diagnosis as diagnosis
from asap7_sta_audit import overlay, parse, sha, tcl


SPEF = r'''*DESIGN "core"
*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*NAME_MAP
*1 net
*2 src
*3 u\.ff\[1\]
*PORTS
*D_NET *1 0.01
*CONN
*I *2:Y O *D BUF
*I *3:A I *D FF
*CAP
1 *3:A 0.01
*END
'''
SDC = """current_design core
create_clock -name core_clk -period 5000.0000 [get_ports {clk}]
set_clock_uncertainty 0.0000 core_clk
set_propagated_clock [get_clocks {core_clk}]
"""
LOG = """ time 1ps
Found 0 unannotated drivers.
Found 0 partially unannotated drivers.
worst slack max 100
worst slack min 10
tns max 0
tns min 0
QA inputs 1
QA outputs 1
QA slew 1
QA cap 0
QA setup_count 0
QA hold_count 0
QA async_pins 0
BEGIN rr
a b 100.0
END rr
BEGIN ir
a b 100.0
END ir
BEGIN ro
a b 100.0
END ro
BEGIN io
a b 100.0
END io
max slew
u.ff[1]/A 320 345 -25 (VIOLATED)
STA_AUDIT_DONE
"""


def write(path, data):
    path.write_text(json.dumps(data))


@pytest.fixture
def sample(tmp_path):
    screen = tmp_path/'screen'
    folder = screen/'D'/'orfs20-SS'
    folder.mkdir(parents=True)
    audit = tmp_path/'audit'
    audit.mkdir()
    paths = dict(odb='final.odb', spef='final.spef', suppressions='supp.tcl', sdc='source.sdc')
    job = dict(top='core', port='clk', run_tag='RUN_X', **{k: str(tmp_path/v) for k,v in paths.items()})
    libraries = [str(tmp_path/f'{i}_RVT_SS_nldm_1.lib') for i in range(5)]
    for p in [*libraries, job['odb'], job['suppressions']]:
        Path(p).write_text(p)
    Path(job['sdc']).write_text(SDC)
    Path(job['spef']).write_text(SPEF)
    pins = {str(p): sha(p) for p in tmp_path.iterdir() if p.is_file()}
    flags = dict(formal_launch_allowed=False, paper_data=False)
    plan = dict(**flags, schema='asap7-postroute-screen-1', io_contract='BENCHMARK_ONLY',
                write_back=False, jobs={'D': job}, libraries={'SS': libraries}, pins=pins)
    write(screen/'plan.json', plan)
    (folder/'measure.tcl').write_text(tcl(job, libraries))
    (folder/'constraint.sdc').write_text(overlay(SDC, 'core', 'clk', 5000, 'orfs20'))
    (folder/'sta.log').write_text(LOG)
    receipt = dict(**flags, case='orfs20', corner='SS', profile='orfs20', design='D',
                   period_ps=5000, status='MEASURED', rc=0, model_requests=0, tokens=0,
                   orfs_flows=0, openroad_invocations=1, measurement=parse(LOG, 'orfs20'),
                   hashes={p.name: sha(p) for p in folder.iterdir()})
    write(folder/'receipt.json', receipt)
    write(screen/'result.json', dict(**flags, input_hashes_verified=True, rows=[receipt],
                                     screen={'D': {'complete': True}}))
    csv = audit/'slew_pins.csv'
    csv.write_text('design,net,pin,master,limit_ps,actual_ps,slack_ps\nD,net,u.ff[1]/A,FF,320,345,-25\n')
    summary = dict(pins=1, distinct_nets=1, affected_by_net={'net': 1})
    write(audit/'audit.json', dict(**flags, designs={'D': {'slow_slew': summary}},
                                   sha256={csv.name: sha(csv)}))
    return screen, audit


def test_localization_keeps_unreported_driver_unknown(sample):
    before = {p: sha(p) for p in sample[0].parent.rglob('*') if p.is_file()}
    row, = diagnosis.diagnose(*sample)
    assert row['status'] == 'LOCALIZED' and row['sink_only_nets'] == 1
    assert not row['automatic_execution'] and not row['write_back'] and not row['formal_launch_allowed']
    net, = row['nets']
    assert net['driver_status'] == 'UNKNOWN' and net['driver_slew_ps'] is None
    assert net['driver_pin'] == 'src/Y' and net['violating_sinks'] == net['sink_count'] == 1
    assert net['worst_pin'] == 'u.ff[1]/A' and net['worst_slack_ps'] == -25
    assert before == {p: sha(p) for p in sample[0].parent.rglob('*') if p.is_file()}


def test_driver_and_sinks_are_distinct():
    pins = {'net': {'src/Y': ('BUF', 330, -10), 'u.ff[1]/A': ('FF', 345, -25)}}
    net, = diagnosis._spef(SPEF, 'core', pins)
    assert net['driver_status'] == 'VIOLATION' and net['driver_slew_ps'] == 330
    assert net['violating_pins'] == 2 and net['violating_sinks'] == 1


@pytest.mark.parametrize('old,new', [
    ('1 PF', '1 FF'), ('1 NS', '1 PS'), ('"core"', '"other"'), ('PIN_CAP NONE', 'PIN_CAP INCLUDED'),
    ('*1 net', '*1 renamed'), ('*1 net', '*1 net\n*1 net'), ('*D FF', '*D OTHER'),
    ('*3:A', '*3:B'), ('*2:Y O', '*2:Y I'), ('*3:A I', '*3:A O'),
    ('*D FF', '*D FF\n*I *3:A I *D FF'), ('*END', ''), ('0.01', 'nan')
])
def test_repinned_but_inconsistent_spef_is_unknown(sample, old, new):
    screen, audit = sample
    path = screen.parent/'final.spef'
    path.write_text(SPEF.replace(old, new))
    plan = json.loads((screen/'plan.json').read_text())
    plan['pins'][str(path)] = sha(path)
    write(screen/'plan.json', plan)
    row, = diagnosis.diagnose(screen, audit)
    assert row['status'] == 'UNKNOWN' and 'nets' not in row


@pytest.mark.parametrize('relative', ['final.spef', 'final.odb', 'audit/slew_pins.csv',
                                      'screen/D/orfs20-SS/sta.log', 'screen/D/orfs20-SS/measure.tcl'])
def test_digest_drift_blocks_diagnosis(sample, relative):
    path = sample[0].parent/relative
    path.write_bytes(path.read_bytes()+b'\n')
    row, = diagnosis.diagnose(*sample)
    assert row['status'] == 'UNKNOWN' and not row['automatic_execution']


@pytest.mark.parametrize('field,value', [('corner','FF'), ('status','UNKNOWN'), ('rc',124),
                                         ('period_ps',1000), ('formal_launch_allowed',True)])
def test_bad_ss_receipt(sample, field, value):
    path = sample[0]/'D/orfs20-SS/receipt.json'
    write(path, {**json.loads(path.read_text()), field: value})
    row, = diagnosis.diagnose(*sample)
    assert row['status'] == 'UNKNOWN'


def test_missing_files(tmp_path):
    row, = diagnosis.diagnose(tmp_path, tmp_path)
    assert row['design'] is None and row['status'] == 'UNKNOWN'


def test_ambiguous_owner_on_unreported_net():
    text = SPEF.replace('*1 net', '*1 net\n*4 other') + '*D_NET *4 0.1\n*CONN\n*I *3:A I *D FF\n*END\n'
    with pytest.raises(ValueError, match='ownership'):
        diagnosis._spef(text, 'core', {'net': {'u.ff[1]/A': ('FF', 345, -25)}})


def test_rehashed_csv_cannot_disagree_with_log(sample):
    screen, audit = sample
    csv = audit/'slew_pins.csv'
    csv.write_text(csv.read_text().replace('345,-25', '340,-20'))
    report = json.loads((audit/'audit.json').read_text())
    report['sha256'][csv.name] = sha(csv)
    write(audit/'audit.json', report)
    row, = diagnosis.diagnose(screen, audit)
    assert row['status'] == 'UNKNOWN' and 'nets' not in row
