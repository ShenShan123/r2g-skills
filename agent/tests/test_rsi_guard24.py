"""Decision and evidence boundaries. All measurements in this file are synthetic."""
from copy import deepcopy
from types import SimpleNamespace
import sys
from pathlib import Path

import pytest

from r2g_agent import rsi_controller as ctrl, rsi_evidence as ev, rsi_policy as pol
from test_rsi_develop import B, C, h, measured, save

MAP = "backend_aware_synth_retune"


def test_supplementary_signoff_kept_separate_from_controller_time(tmp_path):
    d = measured(12)
    new = d["ledger"]["RUN_004"]["report"]
    d["rechecks"] = {"RUN_004":dict(original=h("partial"), new=new, seconds=12.5)}
    rows, ledger = ev.load_archives([save(tmp_path/"ok", [d])])
    assert h("partial") in rows[0].identities
    assert ledger["supplemental_signoff_seconds"] == 12.5
    assert ledger["measured_branch_seconds"] == 33 and ledger["beyond_second_seconds"] == 11
    d["rechecks"]["RUN_004"]["new"] = h("another")
    rows, ledger = ev.load_archives([save(tmp_path/"other", [d])])
    assert not rows and ledger["supplemental_signoff_seconds"] == 12.5


def _multi(i):
    # Two families benefit from C. MAP, a different action, helps slightly
    # everywhere. On precisely the two C wins the refit can only choose MAP.
    d = measured(i)
    r = "RUN_005"
    if i >= 2:
        d["ledger"]["RUN_004"]["metrics"] = deepcopy(d["ledger"]["RUN_003"]["metrics"])
        d["delivered_run"] = r
    d["offers"].append(dict(d["offers"][1], recipes=[MAP], key=h(MAP)))
    d["branches"][r] = dict(d["branches"]["RUN_003"], **d["offers"][-1], config_hash=h("map"))
    m = dict(d["ledger"]["RUN_003"]["metrics"], setup_tns=-49)
    d["ledger"][r] = dict(d["ledger"]["RUN_003"], metrics=m, gds=h(f"{i}g"),
                          report=h(f"{i}r"), sta=h(f"{i}s"))
    d["caps"].update(run_flow=4, run_signoff=4)
    d["agent_eda_seconds"] += 11
    return ev.parse(d)


def test_a_different_action_cannot_finance_the_last_rules_validation():
    history = [_multi(i) for i in range(6)]
    result = pol.decide(_multi(11).prefix, history, price=.001, rounds=0)
    assert result["action"] == C
    assert result["guarded"] == B
    assert result["guard"]["wins"] == 0
    assert result["guard"]["target_action"] == C
    assert result["guard"]["matched_changes"] == 4
    assert "too_few_families" in result["guard"]["veto"]


def test_worse_negative_slack_cannot_hide_behind_higher_average_score():
    data = [measured(i) for i in range(4)]
    for d in data:
        for run in ("RUN_002", "RUN_003"):
            d["ledger"][run]["metrics"].update(setup_wns=-10)
        d["ledger"]["RUN_004"]["metrics"].update(setup_wns=-14)
    samples = [ev.parse(d) for d in data]
    for s in samples:
        assert s.best(C).score > s.best(B).score
        assert pol.lesson(s, C)["outcome"] == "negative"
        assert pol.outcome(s, C)["raw_harm"] == ["setup_wns"]
    assert not pol.fit(samples).action


def test_new_hold_violation_not_hidden_by_an_existing_drc_risk():
    history = [ev.parse(measured(i)) for i in range(4)]
    d = measured(70)
    d["ledger"]["RUN_003"]["metrics"].update(drc_violations=1, drc_rules={"M5.S.4": 1})
    d["ledger"]["RUN_004"]["metrics"].update(hold_tns=-1, hold_wns=-1, hold_violating_endpoints=1)
    d["delivered_run"] = "RUN_002"
    history.append(ev.parse(d))
    guard = pol.guard(history, "", .001)
    assert not guard["allow_development"]
    assert "added_risk" in guard["veto"]


@pytest.mark.parametrize("damage", ["missing_signoff", "invalid_total", "partial_totals"])
def test_missing_cost_cannot_erase_other_measured_work(tmp_path, damage):
    d = measured(12)
    del d["branches"]["RUN_004"]["signoff_seconds"]
    d.pop("agent_eda_seconds")
    d.pop("verification_eda_seconds")
    if damage == "invalid_total":
        d["agent_eda_seconds"] = -1
    if damage == "partial_totals":
        d.update(agent_eda_seconds=55, verification_eda_seconds=-1)
    d["baseline_signoff_s"] = 6.3
    records, ledger = ev.load_archives([save(tmp_path, [d])])
    assert not records
    assert ledger["measured_branch_seconds"] == (55 if damage == "partial_totals" else 32)
    assert ledger["baseline_signoff_seconds"] == 6.3
    assert ledger["unknown_cost_runs"] == 1


def test_replay_cannot_train_a_slot_the_live_controller_never_reaches():
    d = measured(12)
    d["ledger"]["RUN_002"]["metrics"] = deepcopy(d["ledger"]["RUN_001"]["metrics"])
    s = ev.parse(d)
    assert s.best().run == ev.ROOT
    assert not s.prefix.default and not s.prefix.offers
    assert len(s.arms) == 4
    assert pol.evaluate([s], price=.001, rounds=4)["unavailable"] == 1


@pytest.mark.parametrize("swap", [(0, 1), (1, 2)])
def test_reordered_menu_cannot_relabel_the_original_plan(swap):
    d = measured(12)
    a, b = swap
    d["offers"][a], d["offers"][b] = d["offers"][b], d["offers"][a]
    with pytest.raises(ValueError):
        ev.parse(d)


def test_probe_must_prove_two_distinct_attempts_and_complete_costs(monkeypatch):
    d = measured(15)
    d["branches"].pop("RUN_004")
    attempts = [dict(item, run=rid) for rid, item in d["branches"].items()]
    root = Path("backend/RUN_001")
    tools = SimpleNamespace(branches=d["branches"], root=root, eligible_run=lambda p: True,
                            branch_plans=lambda parent: {"plans": d["offers"][2:]},
                            _signoff_json=lambda p: {})
    costs = SimpleNamespace(complete=lambda _: True)
    monkeypatch.setitem(sys.modules, "evolution_cost", costs)
    assert ctrl.control_probe(tools, attempts, C, 90) == d["offers"][2]
    with pytest.raises(ValueError):
        ctrl.control_probe(tools, [attempts[0]] * 2, C, 90)
    d["branches"]["RUN_003"]["flow_seconds"] = -1
    with pytest.raises(ValueError):
        ctrl.control_probe(tools, attempts, C, 90)


def test_weighted_win_returning_drc_cannot_teach_a_positive_rule():
    # Both second choices beat the original score, but reintroduce a DRC
    # that the first signed branch had already eliminated.
    history = []
    for i in range(4):
        d = measured(i)
        d["ledger"]["RUN_001"]["metrics"].update(drc_violations=10, drc_rules={"M5.S.4": 10})
        for rid in ("RUN_003", "RUN_004"):
            d["ledger"][rid]["metrics"].update(drc_violations=1, drc_rules={"M5.S.4": 1})
        d["ledger"]["RUN_003"]["metrics"]["setup_tns"] = -40
        s = ev.parse(d)
        assert s.best(C).score > s.best(B).score > s.best().score
        assert pol.lesson(s, C)["outcome"] == "negative"
        history.append(s)
    assert not pol.fit(history).action
    assert not pol.guard(history, "", .001)["allow_development"]


def test_closed_first_with_full_menu_is_factual_without_buying_second():
    d = measured(1)
    d["ledger"]["RUN_002"]["metrics"].update(setup_tns=0, setup_wns=0, setup_violating_endpoints=0)
    for run in ("RUN_003", "RUN_004"):
        d["branches"].pop(run)
        d["ledger"].pop(run)
    d["agent_eda_seconds"] = 11
    d["delivered_run"] = "RUN_002"
    sample = ev.parse(d)
    assert ev.closed(sample.prefix.m) and len(sample.arms) == 2
    assert not sample.prefix.default and not sample.prefix.offers
    assert pol.evaluate([sample], price=.001, rounds=4)["unavailable"] == 1
