"""Post-replay controls for model proposals. Synthetic traces exercise edge cases."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_evolution as he, harness_models as hm, harness_replay as hr
from r2g_agent import rsi_evidence as ev
from test_harness_evolution import project, split
from test_harness_models import RULE, Simulated, VERSION


@pytest.fixture
def ledger():
    obj = he.Evolution()
    for i in range(6):
        obj.observe(he.episode(project(i)))
    return obj


def proposal(ledger, model="candidate", scheduler="round_robin", rules=None):
    body = dict(scheduler=scheduler, rules=rules or [])
    if rules is None:
        body["first"] = dict(scope=0, weights=[1, 0, 0, 0])
    return hm.propose(ledger, VERSION, Simulated(body=json.dumps(body)), model)


def test_moving_unpaid_projects_is_not_replication(ledger, split):
    items = [project(i, seconds=20 if i<36 else 10) for i in range(31,37)]
    r = hm.race(ledger, VERSION, [proposal(ledger)], items, budget=10, split=split)
    row, = r["results"]
    assert len(row["arrival_changes"]) == 6
    assert row["executed_reordering"] == ["C00036"]
    assert row["summary"]["covered"] == 1 and all(c["gain"] > 0 for c in row["vs"].values())
    assert row["reasons"] == ["insufficient_executed_reordering"]
    assert not row["eligible_for_review"] and r["status"] == "retain"


def test_priority_tie_break_that_changes_nothing(ledger, split):
    items = [project(i) for i in range(31,37)]
    r = hm.race(ledger, VERSION, [proposal(ledger, scheduler="fixed")], items, budget=50, split=split)
    row, = r["results"]
    assert row["summary"]["covered"] == 5 and len(row["arrival_changes"]) == 6
    assert not row["executed_reordering"]
    assert "insufficient_executed_reordering" in row["reasons"]


def test_replicated_improvement_is_review_only(ledger, split):
    items = [project(i, seconds=40 if i<34 else 10) for i in range(31,37)]
    records = [proposal(ledger, "old", "fixed"), proposal(ledger)]
    r = hm.race(ledger, VERSION, records, items, budget=30, split=split, incumbent="old")
    old, row = r["results"]
    assert row["summary"]["covered"] == 3 and len(row["executed_reordering"]) == 3
    assert not old["eligible_for_review"] and row["eligible_for_review"] and not row["reasons"]
    assert r["opportunity"]["status"] == "possible"
    assert r["status"] == "review_only" and not r["promotion_authorized"]
    r = hm.race(ledger, VERSION, records, items, budget=30, split=split, incumbent="candidate")
    assert r["status"] == "retain"
    assert r["opportunity"]["status"] == "improvement_over_budget"


@pytest.mark.parametrize("change", ["recipe", "parent", "missing"])
def test_announce_one_action_measure_another(ledger, split, change):
    rec = proposal(ledger, scheduler="serial", rules=[RULE])
    items = [project(i) for i in range(31,37)]
    if change == "recipe":
        items[0]["slots"][1]["recipes"] = ["drop_adder_map"]
    elif change == "parent":
        items[0]["slots"][1]["parent"] = ev.FIRST
    else:
        items[0]["slots"].pop()
    result = hm.race(ledger, VERSION, [rec], items, budget=60, split=split)["results"][0]
    assert not result["eligible_for_review"]
    call = result["advice"][0]
    assert not call["matched"] and not call["effective"]
    assert call["gain_at_risk"] is None and call["focus_observed"] is None
    assert "unmatched_follow_up" in result["reasons"]


def test_advice_needs_real_dispatch_effect(ledger, split):
    batch = [project(i) for i in range(31,37)]
    serial = proposal(ledger, "a", "serial", [RULE])
    robin = proposal(ledger, "b", "round_robin", [RULE])
    a, b = hm.race(ledger, VERSION, [serial, robin], batch, budget=60, split=split)["results"]
    # Only three second slots would have been purchased before the cutoff.
    assert a["effective_deferrals"] == [3]
    assert b["effective_deferrals"] == [0]
    assert all(call["matched"] for call in a["advice"]+b["advice"])
    assert "insufficient_effective_deferrals" in b["reasons"]


def test_each_rule_needs_separate_evidence(split):
    obj = he.Evolution()
    for i in range(6):
        obj.observe(he.episode(project(i, endpoints=10+i)))
    rec = proposal(obj, "a", "serial", [
        dict(RULE, when=[["setup_endpoints","<=",12]]),
        dict(RULE, when=[]),
    ])
    batch = [project(i, endpoints=10 if i<33 else 14) for i in range(31,43)]
    r = hm.race(obj, VERSION, [rec], batch, budget=120, split=split)["results"][0]
    assert r["effective_deferrals"] == [2,4]
    assert "insufficient_effective_deferrals" in r["reasons"]


@pytest.mark.parametrize("which", ["receipt","identities","top","files","folder","alias","bad_alias",
                                   "missing_origin","missing_seal","mixed_scope","empty_abnormal","reuse"])
def test_challenge_membership_not_just_history_overlap(ledger, split, which):
    x, y = project(70), project(71)
    if which in ("receipt","identities"):
        y[which] = x[which]
    elif which in ("top","files"):
        y["origin"][which] = x["origin"][which]
    elif which == "folder":
        x["origin"]["folders"] = [y["family_hash"]]
    elif which == "alias":
        for p, name in [(x,"owner/IP"), (y,"fork/ip.git")]:
            p["family"], p["family_hash"] = name, sha256(name.encode()).hexdigest()
    elif which == "bad_alias":
        x["family"] = "changed"
    elif which == "missing_origin":
        del x["origin"]
    elif which == "missing_seal":
        x["identities"] = []
    elif which == "mixed_scope":
        x["scope"] = ev.digest("different build")
    elif which == "empty_abnormal":
        x["abnormal"] = None
    else:
        y["receipt"] = x["identities"][0]
    with pytest.raises(ValueError):
        hm.race(ledger, VERSION, [proposal(ledger)], [x,y], budget=50, split=split)


@pytest.mark.parametrize("key,value", [
    ("seconds",-1), ("seconds",True), ("seconds",None), ("model",""), ("model",None), ("calls",True),
    ("promotion_authorized",0), ("total_tokens",False), ("token_limit",float(hm.MAX_TOTAL)),
    ("failure","TimeoutError"), ("compiled","bool"),
])
def test_metadata_stays_valid_even_after_redigest(ledger, key, value):
    rec = deepcopy(proposal(ledger))
    if key == "compiled":
        rec["compiled"][0]["weights"][0] = True
    else:
        rec[key] = value
    rec["digest"] = ev.digest({k:v for k,v in rec.items() if k != "digest"})
    with pytest.raises(ValueError):
        hm.evaluator(ledger, VERSION, rec)


def test_bounds_require_paying_for_protected_prefixes():
    batch = [project(i, win=True) for i in range(20,23)]
    x = hr.replay(batch, "serial", 20)
    y = hr.replay(batch[::-1], "serial", 20)
    r = hm.opportunity(batch, {"fixed":x,"workspace":y},20)
    assert r["status"] == "protection_over_budget"
    assert r["minimum_improvement_seconds"] == r["minimum_protected_seconds"] == 40
    # A late improvement can never be purchased without paying its predecessor.
    r = hm.opportunity(batch, {"serial":x},25)
    assert r["minimum_protected_seconds"] == 20 and r["minimum_improvement_seconds"] == 30
    assert r["status"] == "improvement_over_budget"
    full = hr.replay(batch, "serial")
    r = hm.opportunity(batch, {"serial":full},60)
    assert r["status"] == "saturated" and r["minimum_improvement_seconds"] is None
    assert r["protected_ceiling"] == r["target_score"] == r["full_score"]


def test_bounds_block_tradeoff_hidden_by_total_score():
    p = project(10)
    second = p["slots"][1]
    m = second["metrics"]
    m.update(drc_violations=1, drc_rules={"M5.S":1}, setup_tns=-1, setup_wns=-1)
    second["score"] = ev.grade(p["baseline"]["metrics"], m)
    assert second["score"] > p["slots"][0]["score"]
    first = hr.replay([p], "serial", 10)
    full = hr.replay([p], "serial")
    r = hm.opportunity([p], {"workspace":first}, 20)
    assert r["status"] == "quality_conflict" and r["protected_ceiling"] == r["target_score"]
    r = hm.opportunity([p], {"workspace":first,"fixed":full}, 20)
    assert r["status"] == "quality_conflict" and r["minimum_protected_seconds"] is None


@pytest.mark.parametrize("field,value", [
    ("identity", ev.digest("unknown")), ("passed", None), ("control", True),
])
def test_ordinary_slots_must_be_verified(ledger, split, field, value):
    x = project(72)
    x["slots"][1]["report" if field == "identity" else field] = value
    with pytest.raises(ValueError, match="unverified challenge branch"):
        hm.race(ledger, VERSION, [proposal(ledger)], [x], budget=10, split=split)


@pytest.mark.parametrize("edit", [
    {"parent":"RUN_009"}, {"score":0.5}, {"valid":False}, {"effective_recipes":["drop_adder_map"]},
])
def test_bad_second_slot_in_direct_api_is_not_missing_evidence(ledger, split, edit):
    x = project(72)
    x["slots"][1].update(edit)
    with pytest.raises(ValueError):
        hm.race(ledger, VERSION, [proposal(ledger)], [x], budget=10, split=split)


def test_oracle_bound_matches_small_exhaustive_search():
    # Compare to all 3**4 independent prefix choices without assuming which
    # design to serve first, using full trajectory delivery as the value oracle.
    from itertools import product
    panel = [project(i, seconds=3+i, win=i%2==0) for i in range(4)]
    alternatives = []
    for lengths in product(range(3), repeat=len(panel)):
        rows = [dict(p, slots=p["slots"][:n]) for p,n in zip(panel,lengths)]
        alternatives.append(hr.replay(rows, "serial"))
    for budget in (1, 6, 9, 15, 19, 29, 33, 36):
        controls = {"fixed":hr.replay(panel, "fixed", budget),
                    "workspace":hr.replay(panel[::-1], "serial", budget)}
        target = max(c["summary"]["score"] for c in controls.values())
        optimum = hm.opportunity(panel, controls, budget)
        # Explicitly enumerate the same protected controls under a different
        # implementation, including all ties, with workspace always protected.
        guards = [c for k,c in controls.items() if k=="workspace" or c["summary"]["score"]==target]
        feasible = [a["summary"] for a in alternatives if all(
            v["score"] >= ref["results"][k]["score"] and not ev.regressions(ref["results"][k], v)
            for ref in guards for k,v in a["results"].items())]
        wins = [a["seconds"] for a in feasible if a["score"] > target]
        assert optimum["minimum_protected_seconds"] == min((a["seconds"] for a in feasible),default=None)
        assert optimum["minimum_improvement_seconds"] == min(wins,default=None)
        assert optimum["protected_ceiling"] == max((a["score"] for a in feasible),default=None)
        assert (optimum["status"] == "possible") == any(t <= budget for t in wins)
