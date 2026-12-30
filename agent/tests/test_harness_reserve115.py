"""Budget hints must not turn timeouts into durations or disable a route."""
import pytest

from r2g_agent.harness_reserve115 import estimate


def row(i,**patch):
    source = dict(ordinal=i,family=f"f{i}",rtl=[str(i)],status="paired",end=i*10.,
                  parent_rules=333,candidate_rules=334,parent_drc=1,candidate_drc=0,
                  parent_s=10.,candidate_s=10.+i,area_um2=10.)
    return dict(source,**patch)


def predict(history,**patch):
    args = dict(at=100.,available_s=16.,a_s=10.,other_s=1.,area_um2=20.)
    return estimate(history,row(10),**dict(args,**patch))


def test_prefix_excludes_future_aliases_and_censored_duration():
    cohort = [row(i) for i in range(1,5)]
    more = [row(5,end=101.),row(6,status="timeout",candidate_s=5000.),
            row(7,family="f10"),row(8,rtl=["10"]),row(9,family="f1"),row(11,end=1.)]
    p = predict(more+cohort[::-1])
    assert p==predict(cohort)
    assert p["scenario_s"]==dict(low=13.,median=16.,high=19.)
    assert p["balance_s"]==dict(low=3.,median=0.,high=-3.)
    assert p["outside_area_support"] and p["warning"]=="high_over"
    assert p["advisory_only"] and not p["block"] and p["saved_cpu_s"]==0.


def test_warning_never_becomes_a_gate():
    cohort = [row(i) for i in range(1,5)]
    for budget,condition in [(12.,"all_scenarios_over"),(14.,"median_over"),(19.,"fits_scenarios")]:
        p = predict(cohort,available_s=budget)
        assert p["warning"]==condition and not p["block"]
    assert predict(cohort[:3])["scenario_s"] is None
    assert predict(cohort[:3]+[row(4,candidate_s=1.)])["warning"]=="unstable_scaling"


def test_no_duplicate_support_or_invalid_costs():
    for patch in (dict(ordinal=1),dict(parent_rules=334),dict(candidate_rules=333),
                  dict(candidate_drc=1),dict(area_um2=0),dict(parent_s=float("nan"))):
        with pytest.raises(ValueError):
            predict([row(1),row(2,**patch)])
    for patch in (dict(at=90.),dict(a_s=0.),dict(available_s=True),dict(area_um2=float("inf"))):
        with pytest.raises(ValueError):
            predict([],**patch)
