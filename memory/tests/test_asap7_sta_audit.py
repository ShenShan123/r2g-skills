import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_sta_audit as audit


def test_pressure_never_uses_status_or_method():
    assert audit.pressure(5000, 3000)==(1900,2100)
    assert audit.pressure(5000, -1)==(4750,5252)
    for x in (None,float('nan'),float('inf'),-1e30,5000,6000):
        with pytest.raises(ValueError):
            audit.pressure(5000,x)


SOURCE = """current_design some_core
create_clock -name core_clk -period 5000.0000 [get_ports {clk}]
set_clock_uncertainty 0.0000 core_clk
set_propagated_clock [get_clocks {core_clk}]
"""


def test_canonical_source_sdc_only():
    assert audit.overlay(SOURCE,'some_core','clk',5000,'legacy')==SOURCE
    for changed in [SOURCE.replace('5000','5'), SOURCE.replace('{clk}','{other}'),
                    SOURCE+'set_false_path -from [all_inputs]\n',SOURCE+SOURCE]:
        with pytest.raises(ValueError):
            audit.overlay(changed,'some_core','clk',5000,'orfs20')
    with pytest.raises(ValueError):
        audit.overlay(SOURCE,'some_core','clk',5000,'invented')


def test_io_profile_and_control():
    s=audit.overlay(SOURCE,'some_core','clk',1281,'orfs20')
    assert 'period 1281 ' in s and '256.2' in s and 'all_inputs -no_clocks' in s
    assert 'all_outputs' in s and 'false_path' not in s and '-min 0' not in s
    v=audit.overlay(SOURCE,'some_core','clk',1281,'early0')
    assert v.count('-min 0')==2 and v.count('-max 256.2')==2


def test_missing_slew_data_and_infinite_slack_invalid():
    for bad in ['','MEAS 1 2 3','worst slack max 1e+39\nDONE','[ERROR STA-0001] unknown\nDONE']:
        with pytest.raises(ValueError):
            audit.parse(bad,'legacy')


def test_an_unchecked_hold_does_not_screen_as_a_target():
    x=dict(setup_ps=5,hold_ps=3,setup_count=0,hold_count=0,slew=0,cap=0)
    y=dict(x,setup_ps=-5,setup_count=1)
    assert audit.isolated(x,x,y,x)
    for bad in [dict(x,hold_ps=-1),dict(x,slew=1),dict(x,cap=1),dict(x,hold_count=1)]:
        assert not audit.isolated(bad,x,y,x)
        assert not audit.isolated(x,x,y,bad)
    assert not audit.isolated(x,x,dict(y,setup_count=0),x)
    assert not audit.isolated(x,x,dict(y,slew=1),x)
    assert not audit.isolated(x,x,x,x)


def example():
    text = """ time 1ps
Found 3 unannotated drivers.
Found 0 partially unannotated drivers.
worst slack max -19.2
worst slack min 1.1
tns max -22.1
tns min 0
QA inputs 3
QA outputs 4
QA slew 2
QA cap 0
QA setup_count 2
QA hold_count 0
QA async_pins 1
BEGIN rr
a b  200.2
END rr
BEGIN ir
reset r1  300.2
input d  -19.2
END ir
BEGIN ro
a y  200.2
END ro
BEGIN io
Startpoint Endpoint Slack
No paths found.
END io
STA_AUDIT_DONE"""
    return text


def test_separate_async_group_and_absent_path_class():
    r=audit.parse(example(),'orfs20')
    assert r['ir_ps']==-19.2 and r['io_ps'] is None and r['setup_count']==2
    assert r['unannotated']==3 and r['slew']==2


@pytest.mark.parametrize('old,new',[('1ps','1ns'),('min 1.1','min 1e+39'),
                                  ('0 partially','4 partially'),('QA slew 2',''),
                                  ('a b  200.2','No paths found.'),
                                  (' time 1ps','Warning: There are 2 unconstrained endpoints.\n time 1ps')])
def test_unmeasured_never_clean(old,new):
    with pytest.raises(ValueError):
        audit.parse(example().replace(old,new),'orfs20')
