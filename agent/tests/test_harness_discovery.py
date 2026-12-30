"""Synthetic receipts for bounded, development-only recipe discovery."""
from copy import deepcopy
from dataclasses import replace

import pytest

from r2g_agent import harness_discovery as hd, rsi_evidence as ev
from test_rsi_develop import A, B, C, h, measured


def _controls(i, drc=A.split("+")[0], timing=C.split("+")[-1]):
    d = measured(i, False)
    d["intervention"] = h("build")
    d["ledger"]["RUN_003"]["metrics"].update(drc_violations=2, drc_rules={"M5.S.4": 2})
    d["ledger"]["RUN_004"]["metrics"].update(setup_tns=-20, setup_wns=-10)
    for j, ids in enumerate(([drc, B], [B], [B, timing])):
        branch = d["branches"][f"RUN_{j+2:03}"]
        for p in (d["offers"][j], branch):
            p.update(recipes=ids, key=h(ids))
        branch["config_hash"] = h(str(ids)+"config")
    return d


def _probe(original):
    d = deepcopy(original)
    case = d["case"]
    ids = d["offers"][0]["recipes"] + d["offers"][2]["recipes"][1:]
    plan = dict(d["offers"][0], recipes=ids, key=h(ids))
    branch = dict(plan, config_hash=h(str(ids)+"config"), flow_seconds=12, signoff_seconds=2)
    data = d["ledger"][ev.FIRST]
    data.update(report=h(case+"report"), gds=h(case+"gds"), sta=h(case+"sta"))
    data["metrics"].update(setup_tns=-5, setup_wns=-1)
    d.update(receipt=h(case+"probe"), ledger={ev.ROOT: d["ledger"][ev.ROOT], ev.FIRST: data},
             branches={ev.FIRST: branch}, offers=[plan], agent_eda_seconds=14,
             caps=dict(run_flow=1, run_signoff=1, wall_seconds=100), exploratory=True)
    d.pop("default_action")
    return d


def _rows():
    return [ev.parse(_controls(i)) for i in (1, 2)]


def test_missing_joint_is_inferred_and_never_authorized():
    rows = _rows()
    conflicting = _controls(3)
    conflicting["ledger"]["RUN_004"]["metrics"].update(setup_tns=-70, setup_wns=-35)
    rows.append(ev.parse(conflicting))
    result = hd.discover(rows)
    assert result == hd.discover(rows[::-1])
    p = result["proposal"]
    assert result["status"] == "missing_control" and p["support"] == ["D1", "D2"]
    assert p["base"] == B and p["drc_arm"] == A and p["timing_arm"] == C
    assert p["missing_action"] == A+"+"+C.split("+")[-1]
    assert p["evidence"][-1]["status"] == "timing_counterexample"
    assert p["evidence"][-1]["seconds"] == {A: 11, B: 11, C: 11}
    assert p["guide_question"] and p["fallback"] == "retain_signed_incumbent"
    assert not result["votes"] and not result["promotion_authorized"] and not result["execution_authorized"]


def test_other_compatible_edits_are_discoverable_without_changing_the_algorithm():
    samples = [ev.parse(_controls(i, "asap7_gate_pad1_um", "drop_adder_map")) for i in (1, 2)]
    assert hd.discover(samples)["proposal"]["missing_action"] == f"asap7_gate_pad1_um+{B}+drop_adder_map"


@pytest.mark.parametrize("problem", ["order", "unsafe_lef", "missing", "same_family", "scope", "already_offered",
                                     "existing_permutation", "setup_loss", "hold", "unnecessary"])
def test_abstain_instead_of_inventing_controls_or_relabeling_a_known_action(problem):
    first, second = _rows()
    if problem == "order":
        d = _controls(2)
        d["offers"][0]["recipes"] = d["branches"][ev.FIRST]["recipes"] = A.split("+")[::-1]
        second = ev.parse(d)
    if problem == "unsafe_lef":
        first, second = [ev.parse(_controls(i, drc="asap7_v1_obs_bloat")) for i in (1, 2)]
    if problem == "missing":
        second = replace(second, arms={k: v for k, v in second.arms.items() if k != B})
    if problem == "same_family":
        second = replace(second, prefix=replace(second.prefix, family=first.prefix.family))
    if problem == "scope":
        second = replace(second, prefix=replace(second.prefix, scope=h("other build")))
    if problem in ("already_offered", "existing_permutation"):
        ids = _probe(_controls(2))["offers"][0]["recipes"]
        if problem == "existing_permutation":
            ids.reverse()
        second = replace(second, prefix=replace(second.prefix, offers=(*second.prefix.offers, ev.action(ids))))
    if problem in ("setup_loss", "hold", "unnecessary"):
        d = _controls(2)
        timing = d["ledger"]["RUN_004"]["metrics"]
        if problem == "hold":
            timing.update(hold_wns=-1, hold_tns=-1, hold_violating_endpoints=1)
        elif problem == "setup_loss":
            timing.update(setup_tns=-80, setup_wns=-40)
        else:
            timing.update(drc_violations=0, drc_rules={})
            d["delivered_run"] = "RUN_004"
        second = ev.parse(d)
    assert hd.discover([first, second])["proposal"] is None


def test_repeated_evidence_is_not_another_family():
    a, b = _rows()
    with pytest.raises(ValueError, match="aliased"):
        hd.discover([a, replace(b, receipt=a.receipt)])
    with pytest.raises(ValueError, match="aliased"):
        hd.discover([a, replace(b, identities=a.identities)])


def test_selected_probe_does_not_retrain_or_supply_a_vote():
    original = _controls(1)
    probe = _probe(original)
    prior = hd.discover(_rows())
    report = hd.review(_rows(), [(original, probe)])
    assert report["proposal_id"] == prior["proposal_id"] and report["proposal"] == prior["proposal"]
    assert report["extra_seconds"] == 14 and report["status"] == "review_only"
    assert report["diagnostics"][0]["tradeoffs"] == ["unverified_ppa"]
    assert not report["diagnostics"][0]["full_closure"]
    assert not report["votes"] and not report["promotion_authorized"] and not report["execution_authorized"]
    assert "untested_support" in report["refusal"]


def test_ppa_and_endpoint_tradeoffs_survive_score_gain():
    original = _controls(1)
    probe = _probe(original)
    for d in (original, probe):
        d["physical"] = {k: dict(die=10, core=8, area=6, power=1, leakage=.1,
                                 abc="speed" if "backend_aware_synth_retune" in
                                 d["branches"].get(k, {}).get("recipes", []) else "area") for k in d["ledger"]}
    probe["physical"][ev.FIRST].update(power=1.1, leakage=.15)
    probe["ledger"][ev.FIRST]["metrics"]["setup_violating_endpoints"] += 1
    report = hd.review([ev.parse(original), _rows()[1]], [(original, probe)])
    entry = report["diagnostics"][0]
    assert entry["score_change"] > 0 and "unresolved_tradeoffs" in report["refusal"]
    assert entry["ppa_change_pct"] == {"power": 10., "leakage": 50., "area": 0.}
    assert entry["tradeoffs"] == ["power", "leakage", "setup_violating_endpoints"]


@pytest.mark.parametrize("problem", ["change_sdc", "missing_b", "foreign_root", "same_config",
                                     "inconsistent_sta", "duplicate", "budget"])
def test_unmatched_diagnostic_is_rejected(problem):
    original = _controls(1)
    probe = _probe(original)
    if problem == "change_sdc":
        probe["ledger"][ev.FIRST]["sdc"] = h("changed")
    elif problem == "missing_b":
        probe["ledger"][ev.FIRST]["b_complete"] = False
    elif problem == "foreign_root":
        probe["ledger"][ev.ROOT]["gds"] = h("changed")
    elif problem == "same_config":
        probe["branches"][ev.FIRST]["config_hash"] = original["branches"][ev.FIRST]["config_hash"]
    elif problem == "inconsistent_sta":
        probe["ledger"][ev.FIRST]["sta"] = original["ledger"]["RUN_004"]["sta"]
    elif problem == "budget":
        probe["caps"]["run_flow"] = 2
    with pytest.raises(ValueError):
        hd.review(_rows(), [(original, probe)] * (2 if problem == "duplicate" else 1))


def test_no_clipping_of_a_diagnostic_loss():
    original = _controls(1)
    probe = _probe(original)
    probe["ledger"][ev.FIRST]["metrics"].update(drc_violations=1, drc_rules={"M5.S.4": 1})
    result = hd.review(_rows(), [(original, probe)])
    assert result["status"] == "reject" and "measured_counterexample" in result["refusal"]
    assert result["diagnostics"][0]["score_change"] < 0
    assert "drc_violations" in result["diagnostics"][0]["risks"]


def test_rolling_rkb_quarantines_general_recommendation():
    samples = _rows()
    question = hd.discover(samples)
    assert hd.summarize([hd.sketch(s) for s in samples]) == question
    plan = question["proposal"]
    evidence = {k:plan[k] for k in ("scope","drc_arm","base","missing_action")}
    bad = dict(case="C00098", context=plan["context"],
               probe=dict(evidence, report=h("bad"), paid=16., raw_delta=-.02, regressions=["setup_tns"]))
    good = dict(case="C00099", context=plan["context"],
                probe=dict(evidence, report=h("good"), paid=14., raw_delta=.10, regressions=[]))
    report = hd.reconcile(question,[good,bad])
    assert report["status"]=="reject_general_use" and report["improved"]==["C00099"]
    assert report["paid"]==30 and report["counterexamples"]==["C00098"]
    assert report["votes"]==0 and not report["execution_authorized"]
    with pytest.raises(ValueError):
        hd.reconcile(question,[good,good])
    assert hd.reconcile(question,[dict(good,context="other")])==question
