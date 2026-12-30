"""Upper-metal residual experiment. No physical tool is invoked."""
import pytest

from r2g_agent import harness_residual110 as rule


def metrics(**changes):
    row = dict(time_unit="ps",lvs="clean",setup_wns=-.64973,setup_tns=-.64973,
               setup_violating_endpoints=1,hold_wns=16.1609,hold_tns=0,
               hold_violating_endpoints=0,drc_violations=33,
               drc_rules={"M5.S.4":2,"M5.S.5":16,"M6.S.4":6,"M6.S.5":4,"M7.S.5":5})
    return dict(row,**changes)


@pytest.mark.parametrize("wns,reserve",[(-.0001,3),(-.64973,3),(-1.,3),(-1.01,4),(-6.,8)])
def test_only_setup_margin_differs(wns,reserve):
    arms = rule.alternatives(metrics(setup_wns=wns,setup_tns=wns))
    assert tuple(arms)==rule.ARMS==("route_only","setup_reserve")
    plain,reserved = arms.values()
    assert plain==dict(version="residual-110",setup_margin_ps=0,hold_margin_ps=0,
                       route=dict(edits=dict(TECH_LEF=rule.port.UM),uncovered=[],from_stage="synth"),
                       keep_mapper=True,apply=False)
    assert reserved==dict(plain,setup_margin_ps=reserve)


def test_small_setup_miss_requires_hold_reserve():
    assert rule.alternatives(metrics(hold_wns=8.,setup_violating_endpoints=5))
    for changes in (dict(hold_wns=7.999),dict(setup_violating_endpoints=6),
                    dict(setup_wns=-6.1,setup_tns=-6.1),
                    dict(setup_wns=0.,setup_tns=0.,setup_violating_endpoints=0),
                    dict(hold_wns=-.1,hold_tns=-.1,hold_violating_endpoints=1)):
        assert rule.alternatives(metrics(**changes))=={}


def test_only_nonzero_upper_metal_spacing_counts_may_trigger():
    for name in ("M5.S.4","M6.S.5","M7.S.5"):
        assert rule.alternatives(metrics(drc_rules={name:33,"V1.S.1":0}))
    for name in ("M1.S.2","M4.S.5","M8.S.4","GATE.S.3","M5.A.4","M5.S.4.F","V1.S.1"):
        assert not rule.alternatives(metrics(drc_rules={name:1,"M5.S.4":32}))
    assert not rule.alternatives(metrics(drc_rules={},drc_violations=0))


@pytest.mark.parametrize("patch",[dict(time_unit="ns"),dict(lvs="fail"),dict(drc_violations=34),
                                   dict(setup_wns=float("nan")),dict(setup_violating_endpoints=True),
                                   dict(hold_tns=-1),dict(hold_wns=False)])
def test_invalid_parent_cannot_enter(patch):
    with pytest.raises(ValueError):
        rule.alternatives(metrics(**patch))
