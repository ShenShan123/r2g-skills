"""Synthetic controller boundaries, independent of the model and physical runner."""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from r2g_agent import rsi_controller as ctrl, rsi_evidence as ev, rsi_policy as pol
from test_rsi_develop import B, C, donors, h, measured


def _nonimproving(i, *, wide=False):
    d = measured(i, False)
    if wide:
        d["offers"].append(dict(d["offers"][1], recipes=["drop_adder_map"], key=h("extra")))
    return ev.parse(d)


def test_stop_validation_cannot_borrow_folds_from_different_menu():
    p = _nonimproving(25).prefix
    # Six support cases suffice to propose stopping but not to reproduce
    # that decision with any one's family held out.
    donors = [_nonimproving(i) for i in range(6)]
    assert pol.decide(p, donors, price=.001)["guarded"] == B
    donors.extend(_nonimproving(i, wide=True) for i in range(6, 14))
    result = pol.decide(p, donors, price=.001)
    assert result["action"] == "" and result["guarded"] == B
    assert result["guard"]["wins"] == 0
    assert pol.decide(_nonimproving(26, wide=True).prefix, donors, price=.001)["guarded"] == ""


@pytest.mark.parametrize("extra", ["different_menu", "archive_without_menu", "same_menu"])
def test_known_improvement_vetoes_stop_even_if_the_menu_changes(extra):
    p = _nonimproving(25).prefix
    train = [_nonimproving(i) for i in range(7)]
    d = measured(60, False)
    d["ledger"]["RUN_003"]["metrics"].update(setup_tns=-20, setup_wns=-10)
    d["delivered_run"] = "RUN_003"
    if extra == "different_menu":
        d["offers"].append(dict(d["offers"][1], recipes=["drop_adder_map"], key=h("extra")))
    elif extra == "archive_without_menu":
        d.pop("offers")
        d.pop("default_action")
    win = ev.parse(d)
    assert pol.decide(p, train + [win], price=.001)["guarded"] == B
    result = pol.decide(p, train, price=.001, veto=[win])
    assert result["guarded"] == B
    assert result["guard"]["counterexamples"][0]["case"] == "D60"
    assert pol.decide(p, train, price=.001, veto=[_nonimproving(60, wide=True)])["guarded"] == ""


def test_no_credit_for_deadline_stop():
    train = [_nonimproving(i) for i in range(7)]
    expired = [replace(s, prefix=replace(s.prefix, remaining_s=0)) for s in train]
    result = pol.decide(_nonimproving(90).prefix, expired, price=.001)
    assert result["guarded"] == B
    assert result["guard"]["wins"] == 0


def _probe(monkeypatch):
    d = measured(40)
    d["branches"].pop("RUN_004")
    attempts = [dict(v, run=k) for k, v in d["branches"].items()]
    tools = SimpleNamespace(root=Path("backend/RUN_001"), branches=d["branches"],
                            eligible_run=lambda _: True, _signoff_json=lambda _: {},
                            branch_plans=lambda _: {"plans": d["offers"][2:]})
    monkeypatch.setitem(sys.modules, "evolution_cost", SimpleNamespace(complete=lambda _: True))
    return tools, attempts


def test_forbid_duplicate_control_before_another_flow(monkeypatch):
    tools, attempts = _probe(monkeypatch)
    tools.branch_plans(None)["plans"][0]["key"] = attempts[1]["key"]
    with pytest.raises(ValueError):
        ctrl.control_probe(tools, attempts, C, 100)


def test_probe_rechecks_time_after_validation(monkeypatch):
    tools, attempts = _probe(monkeypatch)
    t = [0]
    def plan(_):
        t[0] += 5
        return {"plans": measured(40)["offers"][2:]}
    tools.branch_plans = plan
    monkeypatch.setattr(ctrl, "monotonic", lambda: t[0], raising=False)
    # A nominal 20 s can afford a 1.5 * 11 s probe. Validation consumed
    # 5 s, so submitting the same job now would cross the reserve.
    with pytest.raises(ValueError, match="room"):
        ctrl.control_probe(tools, attempts, C, 20)
    assert ctrl.control_probe(tools, attempts, C, 22)["recipes"] == C.split("+")


def test_live_planning_cost_does_not_change_offline_counterfactual(monkeypatch):
    record = measured(70)
    prefix = replace(ev.parse(record).prefix, remaining_s=20)
    menu = record["offers"][1:]
    monkeypatch.setattr(ctrl, "monotonic", lambda: 5)
    def decide(deadline):
        return ctrl.second_slot(prefix, donors(), menu[0], menu, apply=True, deadline=deadline)
    assert decide(None)[0] == menu[1]
    assert decide(22)[0] == menu[1]
    selected, trace = decide(20)
    assert selected == menu[0]
    assert trace["dispatched"] == trace["guarded"] == B and trace["action"] == C
    assert not trace["guard"]["allow_development"]
    assert "insufficient_headroom_after_planning" in trace["guard"]["veto"]


@pytest.mark.parametrize("key", ["key", "recipes"])
def test_probe_needs_distinct_action_and_effective_configuration(key, monkeypatch):
    tools, attempts = _probe(monkeypatch)
    tools.branches["RUN_003"][key] = attempts[1][key] = attempts[0][key]
    with pytest.raises(ValueError, match="duplicate"):
        ctrl.control_probe(tools, attempts, C, 90)
