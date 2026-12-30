"""Architecture tests use deterministic, synthetic signed-branch projections."""
from copy import deepcopy
import json
from threading import Barrier, get_ident

import pytest

from r2g_agent import harness_architecture as ha, harness_evolution as he, rsi_evidence as ev
from test_harness_evolution import prefix, project


def history(*projects):
    obj = he.Evolution()
    for p in projects:
        obj.observe(he.episode(p))
    return obj


def change(p, setup, drc):
    arm = p["slots"][1]
    m = arm["metrics"]
    m.update(drc_violations=drc, drc_rules={"M5.S": drc} if drc else {},
             setup_tns=setup, setup_wns=setup/3)
    arm["score"] = ev.grade(p["baseline"]["metrics"], m)
    return p


def test_committee_disjoint_challenges_replay_and_parallel_read_only(monkeypatch):
    pool = [change(project(i), -70, 1) for i in range(6)]
    target = prefix(project(88))
    partial = ha.learn(history(*pool[:5]))
    assert ha.plan(partial, target)["specialists"] == ["setup"]
    policy = ha.learn(history(*pool))
    assert policy["events"][:len(partial["events"])] == partial["events"]
    state, = policy["routes"].values()
    assert state["active"]["donors"] == 3
    assert state["active"]["challenges"] == ["C00003", "C00004", "C00005"]
    plan = ha.plan(json.loads(json.dumps(policy)), target)
    assert plan["strategy"] == "committee"
    assert plan["specialists"] == ["drc", "setup"]
    before = deepcopy(plan)
    serial = ha.diagnose(ha.plan(policy, target, max_workers=1))
    barrier, threads, original = Barrier(2, timeout=3), set(), ha._expert
    def inspect(*args):
        threads.add(get_ident())
        barrier.wait()
        return original(*args)
    monkeypatch.setattr(ha, "_expert", inspect)
    out = ha.diagnose(plan)
    assert len(threads) == out["workers"] == out["calls"] == 2
    assert serial == dict(out, workers=1)
    assert plan == before
    assert out["findings"][0]["excerpt"]["rules"] == {"M5.S": [2, 0]}
    assert json.loads(out["context"])["totals"]["observations"] == 6
    assert policy == ha.learn(history(*pool))
    assert "committee" in ha.manual(policy)


def test_costly_missed_risk_rolls_back_and_vetoes_identical_route():
    projects = [project(i) for i in range(6)]
    target = prefix(project(10))
    initial = ha.learn(history(*projects))
    assert ha.plan(initial, target)["specialists"] == ["drc"]
    projects.append(change(project(6), -60, 0))
    rolled = ha.learn(history(*projects))
    assert rolled["events"][-1]["outcome"] == "rollback"
    assert rolled["events"][-1]["lost"] == ["setup"]
    assert ha.plan(rolled, target)["specialists"] == ["setup"]
    state, = rolled["routes"].values()
    assert ["focus", ["drc"]] in state["blocked"]
    assert all(t["strategy"] != "focus" for t in state["trials"])


def test_skip_optional_diagnostics_only_after_separate_challenges():
    projects = [change(project(i), -50, 0) for i in range(6)]
    policy = ha.learn(history(*projects))
    p = ha.plan(policy, prefix(project(8)))
    assert p["strategy"] == "quiet"
    report = ha.diagnose(p)
    assert report["workers"] == report["calls"] == 0
    projects.append(project(8, win=True))
    policy = ha.learn(history(*projects))
    assert policy["events"][-1]["outcome"] == "rollback"
    assert policy["events"][-1]["lost"] == ["benefit"]


def test_prefix_has_no_future_or_related_evidence():
    policy = ha.learn(history(*(project(i) for i in range(6))))
    p = prefix(project(12))
    plan = ha.plan(policy, p)
    assert plan["strategy"] == "focus"
    assert ha.plan(policy, dict(p, slots=object(), receipt=object())) == plan
    for update in (dict(case="C00000"), dict(origin=project(1)["origin"]),
                   dict(family_hash=project(2)["family_hash"]), dict(scope=ev.digest("other")),
                   dict(intent=None), dict(intent="child/" + p["first"]["recipes"][0])):
        out = ha.plan(policy, dict(p, **update))
        assert not out["memory"] and out["strategy"] == "residual"
    p["first"]["score"] = .99
    with pytest.raises(ValueError, match="score"):
        ha.plan(policy, p)


def test_budget_empty_zero_and_invalid():
    policy = ha.learn(he.Evolution())
    p = prefix(project(0))
    for k in ("max_workers", "max_calls"):
        assert ha.diagnose(ha.plan(policy, p, **{k: 0}))["calls"] == 0
    assert not ha.diagnose(ha.plan(policy, p, max_chars=10))["context"]
    for k in ("max_calls", "max_workers", "max_chars"):
        with pytest.raises(ValueError, match="budget"):
            ha.plan(policy, p, **{k: -1})
    with pytest.raises(ValueError, match="budget"):
        ha.learn(he.Evolution(), seconds=float("nan"))


def test_scheduler_requires_independent_safe_improvements_and_reverts_on_one_loss():
    batches = [[project(i, win=i == 6) for i in range(n, n+3)] for n in (0, 3, 6)]
    obj = history(*(p for batch in batches for p in batch))
    first = ha.learn(obj, batches[:1], seconds=30)
    assert first["scheduler"] == "serial"
    assert first["replay"][0]["nominated"] == "round_robin"
    accepted = ha.learn(obj, batches[:2], seconds=30)
    assert accepted["scheduler"] == "round_robin"
    last = ha.learn(obj, batches, seconds=30)
    assert last["scheduler"] == "serial"
    assert last["replay"][:-1] == accepted["replay"]
    event = last["replay"][-1]
    assert event["rollback"]
    diff = event["comparisons"]["round_robin"]
    assert diff["gain"] > 0 and diff["behind"] == ["C00006"]


def test_reordered_first_slots_never_read_outcomes_or_cost():
    pool = [[project(i, seconds=100 if i % 3 == 2 else 10)
             for i in (n+2, n+1, n)] for n in (0, 3)]
    obj = history(*(p for batch in pool for p in batch))
    policy = ha.learn(obj, pool, seconds=20)
    assert policy["scheduler"] == "small_first"
    incoming = [dict(project(i), slots=object(), receipt=object()) for i in (10, 9, 8)]
    assert ha.order(policy, incoming) == ["C00008", "C00009", "C00010"]


def test_archive_provenance_exclusions_duplicates_and_time_order():
    batch = [project(i) for i in range(4)]
    obj = history(*batch[:3])
    policy = ha.learn(obj, [batch])
    assert policy["replay"][0]["cases"] == [p["case"] for p in batch[:3]]
    for bad in ([batch, batch], [batch[::-1]]):
        with pytest.raises(ValueError, match="order"):
            ha.learn(obj, bad)
    for k in ("receipt", "scope", "family_hash"):
        with pytest.raises(ValueError, match="archive"):
            ha.learn(obj, [[dict(batch[0], **{k: ev.digest("altered")})]])
    for k in ("abnormal", "aliases"):
        assert not ha.learn(obj, [[dict(p, **{k:["x"]}) for p in batch]])["replay"]


def test_only_announced_actions_count_and_cannot_vote_on_their_own_predictions():
    pool = [project(i) for i in range(9)]
    pool[7]["intent"] = None
    pool[8]["intent"] = "child/" + pool[8]["intent"].split("/")[1]
    policy = ha.learn(history(*pool), [pool])
    d = policy["diagnostics"]
    assert d["announced"] == d["targets"] == 7
    assert d["baseline"] == dict(calls=7, hits=0, first_hits=0)
    assert d["learned"] == dict(calls=7, hits=1, first_hits=1)


def test_example_excerpts_and_one_call_budget():
    pool = [change(project(i), -70, 1) for i in range(6)]
    pool.append(project(6, win=True))
    policy = ha.learn(history(*pool))
    target = prefix(project(12))
    p = ha.plan(policy, target)
    brief = json.loads(ha.diagnose(p)["context"])
    assert brief["counterexample"]["outcomes"] == ["benefit"]
    assert "C00006" not in str(brief)
    assert ha.plan(policy, target, max_calls=1)["specialists"] == ["setup"]
    tiny = ha.diagnose(ha.plan(policy, target, max_chars=175))
    assert len(tiny["context"]) <= 175
    assert set(json.loads(tiny["context"])) == {"drc", "setup"}
    assert ha.diagnose(ha.plan(policy, target, max_chars=55))["context"] == ""


def test_unregistered_program_uses_current_signoff_and_revision_drift_fails():
    policy = ha.learn(history(*(project(i) for i in range(6))))
    p = prefix(project(80))
    for intent in ("root/new-local-program", "custom"):
        fallback = ha.plan(policy, dict(p, intent=intent))
        assert fallback["strategy"] == "residual" and not fallback["memory"]
    p["first"]["recipes"] = ["new-local-program"]
    assert ha.plan(policy, p)["strategy"] == "residual"
    policy["scheduler"] = "adaptive"
    with pytest.raises(ValueError, match="revision"):
        ha.order(policy, [project(90)])
    with pytest.raises(ValueError, match="revision"):
        ha.plan(policy, p)
