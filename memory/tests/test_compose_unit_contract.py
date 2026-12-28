"""Proposals may narrow but never rewrite a clock or invent an enum."""
import pytest
from tehm.retrieval.compose import _translate, compositions


@pytest.mark.parametrize("knob",("SETUP_SLACK_MARGIN","HOLD_SLACK_MARGIN"))
def test_native_margins_are_not_silently_clipped(knob):
    edits={knob:dict(before="0",after="200")}
    assert _translate(edits,{knob:"0"},platform="asap7")=={knob:"200"}
    assert _translate(edits,{knob:"0"},platform="sky130hd") is None
    assert _translate(edits,{knob:"0"}) is None
    edits[knob]["after"]="0.2"
    assert _translate(edits,{knob:"0"},platform="sky130hd")=={knob:"0.2"}
    assert _translate(edits,{knob:"0"},platform="asap7") is None


def test_composition_propagates_situation_and_does_not_pool_distinct_targets():
    situation=dict(check='timing',platform='asap7')
    pool=[dict(transition_id=str(i),tier='component_trial',situation=situation,
               knob_edits={'SETUP_SLACK_MARGIN':dict(before='0',after='200'),
                           'R2G_ROUTE_SLEW_MARGIN':dict(before=str(i),after=str(i*2))},
               severity_before=3,severity_after=0) for i in (10,20)]
    rows=compositions(pool,situation,{'R2G_ROUTE_SLEW_MARGIN':'10'},2)
    assert {tuple(sorted(row['edits'].values())) for row in rows}=={('20','200'),('200','40')}
    assert all(row['support']==1 for row in rows)


def test_absolute_enums_no_clock_shift_and_no_clipping():
    abc="ABC_CLOCK_PERIOD_IN_PS"
    edits={abc:dict(before="5000",after="4500")}
    assert _translate(edits,{abc:"5000"})=={abc:"4500"}
    assert _translate(edits,{abc:"500"}) is None
    assert _translate(edits,{}) is None
    for k in ("R2G_ROUTE_SLEW_MARGIN","R2G_ROUTE_CAP_MARGIN"):
        assert _translate({k:dict(before="10",after="20")},{k:"40"})=={k:"20"}
        assert _translate({k:dict(before="10",after="30")},{k:"40"}) is None
    assert _translate({"CORE_UTILIZATION":dict(before="30",after="10")},{"CORE_UTILIZATION":"15"}) is None
    for bad in ("NaN", "inf", "bad", True):
        assert _translate({"CORE_UTILIZATION":bad},{}) is None
