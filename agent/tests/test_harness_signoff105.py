from copy import deepcopy
import pytest
from r2g_agent.harness_signoff105 import assess, digest, propose


def bill(prefix="learn", count=4):
    rows = []
    for i in range(count):
        tag = prefix+str(i)
        shared = dict(confirmed=True, retries=0, lower_bound=False, cpu=100.)
        rows.append(dict(tag=tag, terminal=digest(tag), shared=shared,
                         whole=dict(shared, retries=1, cpu=10.),
                         staged=dict(shared, cpu=8.), mismatch=False,
                         differences=[], first="staged" if i%2==0 else "whole"))
    return total(dict(registered=[r["tag"] for r in rows], rows=rows,
                     calibration_cpu_s=9., pending=[], settled=count, lower_bound=False))


def total(d):
    d["actual_cpu_s"] = d["calibration_cpu_s"] + sum(
        r[k]["cpu"] for r in d["rows"] for k in ("shared","whole","staged") if r[k])
    return d


def outcome(b):
    a = bill()
    return assess(propose(a), a, total(b))


def test_feedback_is_advice_only():
    a = bill(count=2)
    assert propose(a)["advice"]=="staged"
    assert propose(bill(count=1))["advice"]=="whole"
    x = outcome(bill("new"))
    assert x["state"]=="further_validation"
    assert x["production"] is False and x["newly_closed"]==0
    assert x["measurement"]["common"]==409


@pytest.mark.parametrize("change",["missing","conflict","regression","expensive","one_order"])
def test_no_approval_from_average(change):
    b = bill("new")
    first = b["rows"][0]
    if change == "regression":
        first["staged"]["confirmed"] = False
    if change == "conflict":
        first.update(mismatch=True, differences=["drc"])
    if change == "expensive":
        first["staged"]["cpu"] = 13.
    if change == "missing":
        first["whole"] = None
    if change == "one_order":
        for r in b["rows"]:
            r["first"] = "whole"
    x = outcome(b)
    expected = ("withdraw" if change in ("regression","conflict") else
                "keep_fixed" if change=="expensive" else "insufficient")
    assert x["state"]==expected
    assert x["production"] is False and x["newly_closed"]==0


def test_mixed_orders_cannot_hide_cost_increase():
    b = bill("new")
    for r in b["rows"]:
        r["staged"]["cpu"] = 1. if r["first"]=="whole" else 11.
    assert outcome(b)["state"]=="keep_fixed"


@pytest.mark.parametrize("fault",["dup","busy","cheap","missing","order","changed","overlap","aliased"])
def test_refuse_untrusted_evidence(fault):
    a = bill()
    b = bill("new")
    first = b["rows"][0]
    fixed = propose(a)
    if fault=="dup":b["rows"][1]["terminal"] = first["terminal"]
    if fault=="busy":b["pending"].append("q")
    if fault=="cheap":first["staged"]["cpu"] = 0.
    if fault=="missing":first["staged"]["lower_bound"] = True
    if fault=="order":b["rows"].reverse()
    if fault=="changed":fixed["training"]["n"] += 1
    if fault=="overlap":b = deepcopy(a)
    if fault=="aliased":first["terminal"] = a["rows"][0]["terminal"]
    with pytest.raises(ValueError):
        assess(fixed, a, b)
