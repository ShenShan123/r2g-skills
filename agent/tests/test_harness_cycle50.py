"""Offline lifecycle, admission and tamper tests for the ordinary Pipeline's RSI."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import threading

import pytest

from r2g_agent import harness_cycle50 as cycle, harness_release50 as release
from r2g_agent.rsi_evidence import digest


def metrics(idx):
    n = 8 if idx % 2 else 128
    return dict(gds=digest(["layout", idx]), report=digest(["signoff", idx]), area=20.0,
                power=0.001, leakage=1e-8, time_unit="ps", drc_violations=0,
                drc_rules={}, lvs="clean", hold_wns=4., hold_tns=0, hold_violating_endpoints=0,
                setup_wns=-20., setup_tns=-10 * n, setup_violating_endpoints=n)


def open_cycle(tmp_path, budget=2000., scope="A"):
    return cycle.Cycle(tmp_path, scope=digest(scope), budget_s=budget)


def start(c, idx, **edits):
    args = dict(family=f"family-{idx}", hashes=[digest(["source",idx])], metrics=metrics(idx),
                parent=digest(["initial",idx]), job=[f"job-{idx}", f"module{idx}"], remaining_s=1000.)
    return c.begin(**dict(args, **edits))


def outcome(ticket, idx, **edits):
    role = ticket["role"]
    trial = role in ("trial", "active")
    item = dict(delivered=True, accepted=trial, verified=True, kept=role=="active",
                gain=.005 if trial else 0., charge_s=50. if trial else 0., initial_s=75.,
                metrics=metrics(idx), receipt=digest(["execution", idx]), reason="")
    return dict(item, **edits)


def task(c, idx, **edits):
    ticket, _ = start(c, idx)
    return c.end(ticket, outcome(ticket, idx, **edits))


def learn(c):
    assert task(c, 1)["result"] == "recorded"
    receipt = task(c, 2)
    assert receipt["result"] == "proposed"
    return receipt["trial"]


def promote(c):
    v = learn(c)
    assert task(c, 3)["result"] == "validated"
    assert task(c, 4)["result"] == "promoted"
    assert c.snapshot()["active"] == v
    return v


def journal(c):
    with closing(c.connect()) as db:
        rows = db.execute("SELECT seq,body,digest FROM journal ORDER BY seq").fetchall()
    previous = None
    result = []
    for seq, body, key in rows:
        event = json.loads(body)
        assert seq == event["seq"] == len(result)+1
        assert event["previous"] == previous
        assert event["scope"] == c.scope
        assert digest(event) == key
        result.append(event)
        previous = key
    assert result[-1]["state"] == digest(c.snapshot())
    return result


def test_end_to_end_activation_challenge_rollback_and_new_proposal(tmp_path):
    c = open_cycle(tmp_path)
    candidate = learn(c)
    assert set(p.name for p in (c.root/candidate).iterdir()) == set(release.FILES)
    with closing(c.connect()) as db:
        bundle = c.load(db, candidate)
    assert bundle["iteration"] == 0
    assert len(bundle["evidence"]) == 2
    for idx in [3, 4]:
        c = open_cycle(tmp_path)
        t, action = start(c, idx)
        assert t["role"] == "trial" and t["version"] == candidate
        assert action == release.resolve(bundle, metrics(idx), remaining_s=1000.)
        assert action["hook"] == ("candidate.tcl" if idx == 3 else "critical.tcl")
        r = c.end(t, outcome(t, idx))
        assert r["active"] == (candidate if idx == 4 else None)
    c = open_cycle(tmp_path)
    t, a = start(c, 5)
    assert t["role"] == "active" and a["version"] == candidate
    assert c.end(t, outcome(t, 5))["result"] == "retained"
    assert task(c, 6, accepted=False, kept=False, gain=0., reason="setup_wns")["result"] == "rollback"
    rollback = c.snapshot()
    assert not rollback["active"] and not rollback["trial"]
    assert rollback["blocked"][-1]["version"] == candidate
    assert rollback["blocked"][-1]["reason"] == "setup_wns"
    assert rollback["spent"] == 200
    second = task(c, 7)
    assert second["trial"] and second["trial"] != candidate
    with closing(c.connect()) as db:
        revised = c.load(db, second["trial"])
        assert c.load(db, candidate) == bundle
    assert revised["iteration"] == 1
    assert revised["files"] != bundle["files"]
    assert any(ev.get("result") == "promoted" for ev in journal(c))


def test_stale_late_success_after_failed_challenge_is_billed_once(tmp_path):
    c = open_cycle(tmp_path)
    v = learn(c)
    first, _ = start(c, 3)
    late, _ = start(c, 4)
    failure = c.end(first, outcome(first, 3, accepted=False, gain=0., reason="new_DRC"))
    assert failure["result"] == "rejected"
    stale = c.end(late, outcome(late, 4))
    assert stale["result"] == "stale" and stale["spent"] == 100
    assert not stale["active"] and not stale["trial"]
    assert c.snapshot()["blocked"][-1]["version"] == v
    assert not c.snapshot()["wins"]
    with pytest.raises(ValueError):
        c.end(late, outcome(late, 4))
    assert c.snapshot()["spent"] == 100


def test_active_failure_invalidates_concurrent_tickets(tmp_path):
    c = open_cycle(tmp_path)
    promote(c)
    t, _ = start(c, 5)
    assert task(c, 6, accepted=False, gain=0., kept=False)["result"] == "rollback"
    assert c.end(t, outcome(t, 5))["result"] == "stale"
    assert not c.snapshot()["active"] and c.snapshot()["spent"] == 200


@pytest.mark.parametrize("changes", [
    {"delivered": False}, {"accepted": False, "gain": 0.0}, {"verified": False},
    {"gain": 0.0}, {"kept": True}, {"charge_s": 0.0}, {"charge_s": 241.0},
])
def test_no_promotion_after_incomplete_or_wrongly_kept_trial(tmp_path, changes):
    c = open_cycle(tmp_path)
    learn(c)
    assert task(c, 3)["result"] == "validated"
    try:
        item = task(c, 4, **changes)
    except ValueError:
        # A malformed field may invalidate the entire completion receipt.
        assert not c.snapshot()["active"] and c.snapshot()["spent"] == 50
    else:
        assert item["result"] == "rejected"
        assert not c.snapshot()["wins"] and not item["active"]
        assert item["spent"] == 50 + changes.get("charge_s", 50)


def test_failed_initial_observation_never_counts_as_support(tmp_path):
    c = open_cycle(tmp_path)
    task(c, 1, delivered=False)
    task(c, 2)
    task(c, 3, verified=False)
    assert not c.snapshot()["trial"] and len(c.snapshot()["observations"]) == 1
    assert task(c, 4)["result"] == "proposed"


def test_same_family_or_file_cannot_participate_twice(tmp_path):
    c = open_cycle(tmp_path)
    task(c, 1)
    assert start(c, 2, family=" FAMILY_1 ") is None
    assert start(c, 3, hashes=[digest(["source",1]), digest("independent")]) is None
    assert task(c, 4)["result"] == "proposed"
    assert start(c, 5, hashes=[digest(["source",4])]) is None
    assert start(c, 6, family="family_4") is None
    assert len(c.snapshot()["observations"]) == 2
    assert len([e for e in journal(c) if e.get("result") == "not_independent"]) == 4


def test_catalog_uses_content_and_top_not_labels():
    row = dict(family=" CAN-Bus ", hashes=[digest("a"), digest("b")], top="Top")
    expected = {digest(["Top", sorted(row["hashes"])]): "canbus"}
    assert cycle.enrolled({"label": row}) == cycle.enrolled({"another": dict(row, hashes=row["hashes"][::-1])}) == expected
    for other in [dict(row, family="other"), dict(row, family="CAN_bus", hashes=[digest("new")]),
                  dict(row, family="other", top="Renamed"), dict(row, hashes=["fake"]), dict(row, top="")]:
        with pytest.raises(ValueError):
            cycle.enrolled({"a": row, "b": other})


def test_different_scopes_independent(tmp_path):
    a, b = open_cycle(tmp_path), open_cycle(tmp_path, scope="B")
    active = promote(a)
    assert b.snapshot() == cycle.empty_state()
    assert start(b, 3)[0]["role"] == "learn"
    assert a.snapshot()["active"] == active


@pytest.mark.parametrize("budget", [-1, 0, True, None, float("nan"), float("inf")])
def test_invalid_budget(tmp_path, budget):
    with pytest.raises(ValueError):
        open_cycle(tmp_path, budget)


def test_requires_independent_validation_budget(tmp_path):
    c = open_cycle(tmp_path, budget=479)
    task(c, 1)
    assert task(c, 2)["result"] == "deferred"
    assert not c.snapshot()["trial"] and not c.snapshot()["issued"]


def test_no_dispatch_if_local_or_global_allocation_exhausted(tmp_path):
    c = open_cycle(tmp_path, budget=480)
    learn(c)
    assert start(c, 3, remaining_s=239) is None
    first, a = start(c, 3, remaining_s=240)
    last, b = start(c, 4)
    assert a["limit_s"] == b["limit_s"] == 240
    assert start(c, 5) is None
    c.end(first, outcome(first, 3, charge_s=240))
    c.end(last, outcome(last, 4, charge_s=240))
    assert c.snapshot()["spent"] == 480 and start(c, 5) is None


def test_concurrent_duplicate_begin_and_finish(tmp_path):
    c = open_cycle(tmp_path)
    learn(c)
    workers = [open_cycle(tmp_path) for _ in range(6)]
    barrier = threading.Barrier(len(workers), timeout=10)

    def issue(w):
        barrier.wait()
        return start(w, 3)

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        scheduled = list(pool.map(issue, workers))
        (ticket, _), = [i for i in scheduled if i is not None]

        def finish(w):
            barrier.wait()
            try:
                return w.end(ticket, outcome(ticket, 3))["result"]
            except ValueError:
                return "replay"

        results = list(pool.map(finish, workers))
    assert results.count("validated") == 1 and results.count("replay") == 5
    assert c.snapshot()["spent"] == 50 and not c.snapshot()["pending"]
    journal(c)


def test_concurrent_budget_is_reserved_before_execution(tmp_path):
    c = open_cycle(tmp_path, budget=480)
    learn(c)
    workers = [open_cycle(tmp_path, budget=480) for _ in range(8)]
    barrier = threading.Barrier(len(workers), timeout=10)

    def schedule(i):
        barrier.wait()
        return start(workers[i], i+3)

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        results = list(pool.map(schedule, range(len(workers))))
    pending = list(c.snapshot()["pending"].values())
    assert len(pending) == len([r for r in results if r is not None]) == 2
    assert sum(t["limit_s"] for t in pending) == 480
    journal(c)


@pytest.mark.parametrize("field", ["id", "role", "limit_s", "family", "job", "generation", "parent", "hook", "version"])
def test_modified_ticket_rejected_transactionally(tmp_path, field):
    c = open_cycle(tmp_path)
    learn(c)
    ticket, _ = start(c, 3)
    before = c.snapshot()
    with pytest.raises(ValueError):
        c.end(dict(ticket, **{field: "bogus"}), outcome(ticket, 3))
    assert c.snapshot() == before
    assert c.end(ticket, outcome(ticket, 3))["result"] == "validated"


@pytest.mark.parametrize("damage", [*release.FILES, "link", "extra", "missing", "release_row", "release_data"])
def test_corrupted_artifact_withdraws_release_before_use(tmp_path, damage):
    c = open_cycle(tmp_path)
    v = promote(c)
    folder = c.root/v
    target = folder/"critical.tcl"
    if damage in release.FILES:
        (folder/damage).write_bytes(b"changed")
    elif damage == "link":
        target.unlink()
        target.symlink_to(folder/"candidate.tcl")
    elif damage == "missing":
        target.unlink()
    elif damage == "extra":
        (folder/"extra").write_bytes(b"")
    else:
        with closing(c.connect()) as db:
            if damage == "release_row":
                db.execute("DELETE FROM releases WHERE version=?", (v,))
            else:
                db.execute("UPDATE releases SET bundle='{}' WHERE version=?", (v,))
    assert start(c, 5) is None
    state = c.snapshot()
    assert state["active"] is None and state["blocked"][-1]["reason"] == "damaged_release"
    assert journal(c)[-1]["result"] == "quarantined"


@pytest.mark.parametrize("sql", [
    "UPDATE state SET data='{}'", "UPDATE state SET digest='x'",
    "UPDATE journal SET body='{}' WHERE seq=(SELECT MAX(seq) FROM journal)",
    "DELETE FROM journal WHERE seq=(SELECT MAX(seq) FROM journal)",
    "DELETE FROM journal",
])
def test_corrupt_pointer_refuses_read_and_allocation(tmp_path, sql):
    c = open_cycle(tmp_path)
    promote(c)
    with closing(c.connect()) as db:
        db.execute(sql)
    # Both errors are fail-closed data faults in the host's recoverable set.
    with pytest.raises((ValueError, KeyError)):
        c.snapshot()
    with pytest.raises((ValueError, KeyError)):
        start(c, 5)


def test_scope_copy_does_not_grant_activation(tmp_path):
    c = open_cycle(tmp_path)
    promote(c)
    c.root.rename(tmp_path/digest("B"))
    with pytest.raises(ValueError):
        open_cycle(tmp_path, scope="B").snapshot()


@pytest.mark.parametrize("change", [
    {"verified": "false"}, {"accepted": "false"}, {"kept": 0}, {"gain": True},
    {"metrics": None}, {"metrics": metrics(1)}, {"receipt": digest(["execution", 3])},
])
def test_invalid_proof_cannot_give_second_win(tmp_path, change):
    c = open_cycle(tmp_path)
    learn(c)
    assert task(c, 3)["result"] == "validated"
    try:
        task(c, 4, **change)
    except ValueError:
        pass
    assert c.snapshot()["active"] is None
    assert len(c.snapshot()["wins"]) <= 1


@pytest.mark.parametrize("idx", [3, 4])
def test_two_families_using_the_same_script_cannot_approve_both_scripts(tmp_path, idx):
    c = open_cycle(tmp_path)
    learn(c)
    assert task(c, idx)["result"] == "validated"
    attempt = start(c, idx+2)
    if attempt:
        t, _ = attempt
        c.end(t, outcome(t, idx+2))
    assert c.snapshot()["active"] is None
    other = 4 if idx == 3 else 3
    assert task(c, other)["result"] == "promoted"


def test_release_proposal_exhaustion_never_reissues_a_bad_version(tmp_path):
    c = open_cycle(tmp_path, budget=10000)
    learn(c)
    for i in range(release.ITERATIONS):
        before = c.snapshot()
        assert before["trial"]
        assert task(c, 3+2*i, accepted=False, gain=0., reason="unsafe")["result"] == "rejected"
        task(c, 4+2*i)
    state = c.snapshot()
    assert len(state["blocked"]) == len(set(state["issued"])) == release.ITERATIONS
    assert not state["trial"] and not state["active"]


def test_late_initial_observations_cannot_rewrite_frozen_proposal(tmp_path):
    c = open_cycle(tmp_path)
    t, _ = start(c, 8)
    version = learn(c)
    with closing(c.connect()) as db:
        candidate = c.load(db, version)
    c.end(t, outcome(t, 8))
    with closing(c.connect()) as db:
        assert candidate == c.load(db, version)
    assert len(candidate["evidence"]) == 2
    assert c.snapshot()["trial"] == version
    assert len(c.snapshot()["issued"]) == 1


@pytest.mark.parametrize("edits", [
    {"delivered": "yes"}, {"charge_s": -1}, {"charge_s": float("nan")},
    {"initial_s": float("inf")}, {"initial_s": True}, {"receipt": "wrong"},
])
def test_invalid_charge_or_delivery_is_transactionally_inert(tmp_path, edits):
    c = open_cycle(tmp_path)
    learn(c)
    t, _ = start(c, 3)
    before = c.snapshot()
    with pytest.raises(ValueError):
        c.end(t, outcome(t, 3, **edits))
    assert c.snapshot() == before


def test_no_new_active_pointer_while_admitted_trials_are_outstanding(tmp_path):
    c = open_cycle(tmp_path)
    version = learn(c)
    first, _ = start(c, 3)
    second, _ = start(c, 4)
    assert c.end(second, outcome(second, 4))["result"] == "validated"
    assert not c.snapshot()["active"]
    assert c.end(first, outcome(first, 3))["active"] == version
    assert not c.snapshot()["pending"]
    journal(c)


@pytest.mark.parametrize("identifier", ["gds", "report"])
def test_sha_bound_parent_cannot_be_relabelled_as_a_new_design(tmp_path, identifier):
    c = open_cycle(tmp_path)
    learn(c)
    original = metrics(1)[identifier]
    changed = dict(metrics(3), **{identifier: original})
    assert start(c, 3, metrics=changed) is None
    t, _ = start(c, 3)
    assert t["role"] == "trial"
    assert start(c, 4, metrics=dict(metrics(4), **{identifier: metrics(3)[identifier]})) is None
    assert set(c.snapshot()["pending"]) == {t["id"]}


def test_blob_relabelled_with_different_version_cannot_be_loaded(tmp_path):
    c = open_cycle(tmp_path)
    v = learn(c)
    with closing(c.connect()) as db:
        card = c.load(db, v)
        unrelated = release.propose(card["evidence"], iteration=1)
        db.execute("UPDATE releases SET bundle=? WHERE version=?", (json.dumps(unrelated),v))
    for name, text in unrelated["files"].items():
        (c.root/v/name).write_text(text)
    assert start(c, 3) is None
    assert c.snapshot()["blocked"][-1]["reason"] == "damaged_release"
    assert not c.snapshot()["trial"]


def test_rejected_completion_rolls_back_database_and_journal(tmp_path, monkeypatch):
    c = open_cycle(tmp_path)
    task(c, 1)
    t, _ = start(c, 2)
    before = c.snapshot()
    save = c._save

    def fail_after_write(db, card):
        save(db, card)
        raise OSError("simulated crash")

    monkeypatch.setattr(c, "_save", fail_after_write)
    with pytest.raises(OSError, match="simulated crash"):
        c.end(t, outcome(t, 2))
    assert c.snapshot() == before
    with closing(c.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 0
    journal(c)
    restarted = open_cycle(tmp_path)
    assert restarted.end(t, outcome(t, 2))["result"] == "proposed"
    assert len(restarted.snapshot()["issued"]) == 1
    journal(restarted)


def test_distinct_concurrent_winners_activate_only_after_final_bill(tmp_path):
    c = open_cycle(tmp_path)
    v = learn(c)
    callers = [open_cycle(tmp_path), open_cycle(tmp_path)]
    pairs = [start(c, i+3) for i in range(2)]
    barrier = threading.Barrier(2, timeout=10)

    def finish(i):
        t, _ = pairs[i]
        barrier.wait()
        return callers[i].end(t, outcome(t, i+3))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(finish, [0, 1]))
    assert sorted(r["result"] for r in results) == ["promoted", "validated"]
    assert c.snapshot()["active"] == v
    assert sorted(r["spent"] for r in results) == [50, 100]
    assert len(c.snapshot()["wins"]) == 2
    journal(c)
