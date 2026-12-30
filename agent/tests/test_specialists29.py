"""No EDA, model, archived projects or external services are required."""
from copy import deepcopy
import re

import pytest

from r2g_agent import harness_forge as forge, rsi_evidence as ev
from r2g_agent.harness_specialists29 import specialists


def control():
    return dict(time_unit="ps", lvs="clean", drc_violations=0, drc_rules={},
                setup_tns=-150, setup_wns=-30, setup_violating_endpoints=10,
                hold_tns=0, hold_wns=2, hold_violating_endpoints=0,
                area=1, power=1, leakage=1)


def attempt(**changes):
    return dict(program=forge.synthesize(control()), metrics=dict(control(), **changes))


def test_no_state_leak_and_all_actions_compile():
    trial = attempt(setup_tns=-145, setup_wns=-31)
    inputs = (control(), [trial])
    original = deepcopy(inputs)
    result = specialists(*inputs)
    assert inputs == original
    assert [d["role"] for d in result] == ["timing", "physical", "ppa"]
    for d in result:
        assert d.keys() == {"role", "reason", "program"}
        assert re.fullmatch("[a-z_]+", d["reason"])
        program = d["program"]
        assert program != trial["program"]
        script = forge.tcl(program)
        count = len(program["steps"]) // 3
        assert script.count("check_placement -verbose") == count
        assert script.count("estimate_parasitics -placement") == count + 1
    trial["future"] = dict(score=1, winner="ppa")
    trial["metrics"].update(source="top.v", extra="exit", proposed="exec")
    assert specialists(*inputs) == result
    result[0]["program"]["steps"].clear()
    assert specialists(*inputs)[0]["program"]["steps"]


def test_timing_distinguishes_endpoint_count_wns_and_aggregate():
    latest = [attempt(setup_tns=-130, setup_violating_endpoints=11),
              attempt(setup_tns=-128, setup_wns=-35),
              attempt(setup_tns=-170, setup_wns=-29)]
    plans = [specialists(control(), latest[:n]) for n in (1, 2, 3)]
    assert [p[0]["reason"] for p in plans] == ["new_endpoints", "worst_path", "total_slack"]
    (ep, wns, tns) = [p[0]["program"]["steps"][0] for p in plans]
    assert ep[1] < tns[1] < wns[1]
    assert ep[2] == tns[2] == 100
    assert wns[2] < 50
    assert plans[0][1:] == plans[1][1:] == plans[2][1:]


def test_prior_slew_attempt_and_physical_risk():
    base = attempt()
    original = specialists(control(), [base])
    assert original[1]["program"]["steps"][0][0] == "buffer"
    base["program"] = forge.build([["buffer", 10]])
    modified = specialists(control(), [base])
    assert modified[1]["reason"] == "post_setup_slew"
    assert modified[1]["program"]["steps"][3][0] == "buffer"
    drc = specialists(control(), [attempt(drc_rules={"M5": 1}, drc_violations=1)])
    assert drc[1]["reason"] == "limit_edits"
    assert drc[1]["program"]["steps"][3] == ["buffer", 1]
    hold = specialists(control(), [attempt(hold_wns=-1, hold_tns=-2, hold_violating_endpoints=2)])
    assert hold[0]["reason"] == "hold_risk"
    assert hold[1] == drc[1]


@pytest.mark.parametrize("metric", ["area", "power", "leakage"])
def test_ppa_responds_to_cost_without_affecting_timing_or_physical(metric):
    def get(n):
        return specialists(control(), [attempt(**{metric: n})])
    previous, increase, severe = get(1.05), get(1.1), get(4)
    assert increase[:2] == previous[:2] == severe[:2]
    assert previous[2]["reason"] == "recover_slack"
    assert increase[2]["reason"] == metric + "_risk"
    assert increase[2]["program"]["steps"][3] == ["power", 10]
    assert severe[2]["program"]["steps"][3] == ["power", 20]


def test_terminal_unique_search_even_with_failed_branches():
    prefix = [attempt(setup_wns=-32)]
    seen = {ev.digest(prefix[0]["program"])}
    longest = 0
    for _ in range(5):
        batch = specialists(control(), prefix)
        if not batch:
            break
        for row in batch:
            p = row["program"]
            assert ev.digest(p) not in seen
            seen.add(ev.digest(p))
            longest = max(longest, len(p["steps"]))
            prefix.append(dict(program=p, metrics=None))
    assert not batch and longest == 9


@pytest.mark.parametrize("update", [
    dict(drc_rules={"M7": 1}, drc_violations=1),
    dict(setup_tns=0, setup_wns=2, setup_violating_endpoints=0),
    dict(hold_tns=-1, hold_wns=-1, hold_violating_endpoints=1),
])
def test_no_proposals_outside_setup_only_scope(update):
    assert specialists(dict(control(), **update), []) == []


@pytest.mark.parametrize("change", [
    dict(area=True), dict(leakage=float("inf")), dict(power=0),
    dict(lvs="unknown"), dict(time_unit="ns"), dict(setup_tns=float("nan")),
    dict(setup_violating_endpoints=2**64),
])
def test_reject_unusable_signed_metrics(change):
    with pytest.raises(ValueError):
        specialists(dict(control(), **change), [])
    with pytest.raises(ValueError):
        specialists(control(), [attempt(**change)])


def test_unknown_or_injected_attempts_do_not_reach_proposals():
    trial = attempt()
    trial["program"]["steps"][0] = ["exec", 1]
    for wrong in ([trial], [dict(program=forge.build([["power", 1]]))], [None], {}):
        with pytest.raises(ValueError):
            specialists(control(), wrong)
