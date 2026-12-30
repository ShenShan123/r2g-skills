"""Synthetic proof-shape tests. The four historical designs are checked by macro45.py."""
from copy import deepcopy
import pytest

from r2g_agent.harness_macro45 import capability, compare, route


def fixture():
    macro = dict(masters={"ram": 2}, macro_count=2, physical=["ram"])
    catalog = {"ram": dict(lef="ram.lef", lib="ram.lib", gds="ram.gds")}
    layout, sdc, corner = "a"*64, "b"*64, "c"*64
    proof = dict(layout=layout, finished=True, routed_drc=0, power_connected=True,
                 drc=dict(count=0, status="clean", full_deck=True, layout=layout, rules="d"*64),
                 lvs=dict(status="clean", layout=layout, mismatches=0, blackboxes=[], receipt="e"*64),
                 strict=True, strict_missing=[], requested_rules="d"*64, requested_sdc=sdc, applied_sdc=sdc, requested_corner=corner,
                 internal={"ram": dict(layout=layout, receipt="f"*64, verified=True)},
                 sta=dict(layout=layout, sdc=sdc, corner=corner, setup_tns=0, setup_wns=0,
                          hold_tns=0, hold_wns=1, constraints_bound=True,
                          setup_violating_endpoints=0, hold_violating_endpoints=0))
    return macro, catalog, proof


def test_empty_census_not_negated_requirement():
    a, c, p = fixture()
    for n in (None, "2", True, -1, 0, 1):
        assert route(dict(a, macro_count=n), c, p)["level"] == "unknown"
    assert not capability(a, {})["bound"]
    assert not capability(a, {"ram": dict(lef="present")})["bound"]
    assert not capability(dict(a, physical=[]), c)["bound"]
    assert not capability(dict(a, physical={}), c)["bound"]


def test_model_layout_coverage_does_not_substitute_for_signoff():
    a, c, p = fixture()
    pre = route(a, c)
    assert pre["level"] == "bound" and pre["next_step"] == "measure_implementation"
    a.update(physical=[])
    del c["ram"]["gds"]
    assert route(a, c, goal="bound")["achieved"]
    assert route(a, c, p, goal="boundary")["achieved"]
    assert route(a, c, p, goal="implementation")["achieved"]
    assert route(a, c)["next_step"] == "obtain_macro_layout"
    assert not route(a, c, p)["achieved"]


@pytest.mark.parametrize("field,value", [
    ("requested_rules", "9"*64), ("applied_sdc", "e"*64), ("sta.corner", None), ("sta.sdc", "a"*64), ("sta.hold_tns", -0.1), ("sta.setup_wns", -1),
    ("sta.hold_violating_endpoints", 1), ("sta.constraints_bound", False), ("drc.full_deck", False),
    ("lvs.blackboxes", ["ram"]), ("internal", {}), ("strict", False), ("strict_missing", ["GDS"])
])
def test_external_checks_preserved_but_full_signoff_denied(field, value):
    a, c, p = fixture()
    path = field.split(".")
    (p[path[0]] if len(path) == 2 else p)[path[-1]] = value
    v = route(a, c, p)
    assert v["level"] == "boundary" and not v["achieved"] and v["blockers"]


@pytest.mark.parametrize("field,value", [
    ("drc.status", "failed"), ("lvs.layout", "f"*64), ("drc.count", False),
    ("lvs.mismatches", 2), ("lvs.receipt", None), ("drc.rules", None)
])
def test_wrong_run_or_failed_checks_cannot_earn_a_boundary_pass(field, value):
    a, c, p = fixture()
    k, key = field.split(".")
    p[k][key] = value
    assert route(a, c, p)["level"] == "implementation"


def test_zero_route_count_cannot_certify_power_or_completed_run():
    a, c, p = fixture()
    assert route(a, c, dict(p, power_connected=False))["level"] == "bound"
    assert route(a, c, dict(p, finished=False))["level"] == "bound"
    assert route(a, c, dict(p, routed_drc=1))["level"] == "bound"
    assert route(a, c, p)["level"] == "full_signoff"
    assert not route(a, c, p)["production_authorized"]


def test_deck_or_clock_drift_disallows_a_repair_delta():
    a, c, p = fixture()
    first = dict(platform="test", top="dut", repo="mock", commit="source", rtl="c"*64, sdc="b"*64,
                 period_ns=9, geometry=[1, 2], masters=a["masters"], stage_cap=90, cores=2,
                 catalog=c, acquisition=a, proof=p, seconds=15, cpu=20)
    second = deepcopy(first)
    p["drc"].update(count=10, status="violations")
    pair = compare(first, second)
    assert pair["drc_change"] == -10 and pair["scope"] == "same_input_rebuild" and not pair["paired"]
    assert compare(first, dict(second, period_ns=10))["scope"] == "unmatched"
    second["proof"]["drc"]["rules"] = "0"*64
    assert compare(first, second)["drc_change"] is None
    second["proof"]["drc"]["rules"] = p["drc"]["rules"]
    second["proof"]["applied_sdc"] = "0"*64
    assert compare(first, second)["drc_change"] is None
