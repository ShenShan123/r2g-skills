from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import asap7_slew_probe as probe


NET = dict(net='n', driver_pin='src/Y', worst_pin='u[2]/CI', worst_slew_ps=356.,
           sink_pins=['u[2]/CI'],reported_slew_ps={'u[2]/CI':356.},driver_slew_ps=None,
           worst_slack_ps=-36., driver_status='UNKNOWN')


def test_look_up_exact_pins_once():
    names, text = probe.queries([NET, NET])
    assert names == ['src/Y', 'u[2]/CI'] and 'sta::find_pin $name' in text
    assert 'get_full_name $pin' in text
    for name in ('u/*', 'u} {', 'out;exit', 'u\\\n'):
        with pytest.raises(ValueError):
            probe.queries([dict(NET, worst_pin=name)])


@pytest.mark.parametrize('driver,expected', [
    (337., 'inspect_driver_and_load'), (275., 'inspect_distributed_load_and_route'),
    (320.005, 'UNKNOWN')])
def test_same_edge_and_sink_limit_only(driver, expected):
    values = {'src/Y':dict(rise=399., fall=driver), 'u[2]/CI':dict(rise=292.,fall=356.000001)}
    row = probe.prioritize(NET, values, 320.)
    assert row['priority'] == expected
    assert not row['reported_driver_violation']
    if expected != 'UNKNOWN':
        assert row['edge'] == 'fall' and row['delta_ps'] == pytest.approx(356.000001-driver)
    values['u[2]/CI']['rise'] = 356.
    assert probe.prioritize(NET, values, 320.)['priority']=='UNKNOWN'
    with pytest.raises(ValueError):
        probe.prioritize(NET, values, 300.)
    with pytest.raises(ValueError):
        probe.prioritize(dict(NET, worst_slew_ps=354., worst_slack_ps=-34.), values, 320.)


def test_reference_and_both_pin_edges_must_reproduce(monkeypatch):
    monkeypatch.setattr(probe,'parse',lambda log, profile: {'matching':True})
    head = '\nmax slew\nsrc/Y 320 350 -30 (VIOLATED)\nSTA_AUDIT_DONE\n'
    end = 'PIN_PROBE_DONE\n'
    line = 'PIN_PS src/Y 350 319\n'
    def parse(body, matching=True):
        return probe.parse_pins(head+body+end, ['src/Y'], {'matching':matching},head)
    assert parse(line)['src/Y']==dict(rise=350.,fall=319.)
    with pytest.raises(ValueError):
        parse(line, False)
    with pytest.raises(ValueError, match='Individual violations'):
        probe.parse_pins(head+line+end,['src/Y'],{'matching':True},head.replace('src/Y','src/Q'))
    for invalid in ['', line*2, line.replace('src/Y','sink/A'),
                    *(line.replace('319',s) for s in ('Inf','nan','1e39','0','-1'))]:
        with pytest.raises(ValueError):
            parse(invalid)


def test_inconsistent_driver_and_same_net_unlisted_control():
    net = dict(NET,driver_status='VIOLATION',driver_slew_ps=322.,
               reported_slew_ps={'src/Y':322.,'u[2]/CI':356.},sink_pins=['u[2]/CI','u[3]/CI'])
    pins = {'src/Y':dict(rise=310.,fall=290.),'u[2]/CI':dict(rise=356.,fall=280.),
            'u[3]/CI':dict(rise=317.,fall=341.)}
    with pytest.raises(ValueError, match='contradicts'):
        probe.prioritize(net,pins,320.)
    pins['src/Y']['rise']=322.
    result=probe.prioritize(net,pins,320.)
    assert result['inspect_both']
    assert result['sink_comparison']['unlisted_below_reference']==1
    assert result['sink_comparison']['unlisted_range_ps']==[317.,317.]
