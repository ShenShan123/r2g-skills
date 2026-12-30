"""R50B cross-task pricing, renewal and lease tests using isolated local journals."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import threading
from types import SimpleNamespace

import pytest

from r2g_agent import (harness_admin50 as admin, harness_cycle50 as cycle,
                       harness_release50 as release, harness_strategy49 as pricing)
from r2g_agent.rsi_evidence import digest


def _open(root, name="A"):
    return cycle.Cycle(root, scope=digest(name), budget_s=4000)


def _args(i, *, run=0, cost=80., family=None, files=None, remaining=500.):
    count = 6 if i % 2 else 80
    metrics = dict(gds=digest(["gds", i]), report=digest(["reports", i]), area=420.,
                   power=.03, leakage=.00001, time_unit="ps", drc_violations=0,
                   drc_rules={}, lvs="clean", hold_tns=0., hold_wns=3.,
                   hold_violating_endpoints=0, setup_tns=-10.*count, setup_wns=-20.,
                   setup_violating_endpoints=count)
    family = family or f"Core-{i}"
    files = files or [digest(["top", i]), digest(["submodule", i])]
    job = [f"job-{i}-{run}", f"top{i}"]
    parent = dict(metrics=metrics, diagnosis=dict(mechanism="logic_depth"),
                  rtl={f"{k}.v": v for k, v in enumerate(files)})
    x = pricing.ticket(job[0], dict(family=cycle.family_key(family)), parent,
                       [dict(stage="flow", wall=.75*cost), dict(stage="signoff", wall=.25*cost)])
    return dict(job=job, family=family, hashes=files, metrics=metrics, parent=digest(parent),
                price_input=x, remaining_s=remaining)


def _finish(c, ticket, i, **changes):
    trying = ticket["role"] != "learn"
    outcome = dict(delivered=True, verified=True, accepted=trying, kept=ticket["role"] == "active",
                   initial_s=80., charge_s=40. if trying else 0., gain=.01 if trying else 0.,
                   metrics=_args(i)["metrics"], receipt=digest(["finish", ticket["job"]]), reason="")
    return c.end(ticket, dict(outcome, **changes))["result"]


def _seed(c, count=4):
    for i, expected in enumerate(("recorded", "proposed", "validated", "promoted")[:count], 1):
        ticket, _ = c.begin(**_args(i))
        assert _finish(c, ticket, i) == expected
    s = c.snapshot()
    return s["active"] or s["trial"]


def _withdraw(c, version, generation):
    return admin.withdraw(root=c.root.parent, scope=c.scope, version=version,
                          generation=generation, reason="operator review")


def _card(c):
    with closing(c.connect()) as db:
        return c.load(db, c.snapshot()["active"])


def test_two_paid_neighbors_reduce_only_the_time_limit_after_reopen(tmp_path):
    c = _open(tmp_path)
    v = _seed(c, 3)
    assert len(c.snapshot()["prices"]) == 1
    assert c.begin(**_args(4, remaining=239.99)) is None
    ticket, _ = c.begin(**_args(4))
    assert len(ticket["forecast"]["neighbors"]) == 1 and ticket["limit_s"] == 240
    assert _finish(c, ticket, 4) == "promoted"
    c = _open(tmp_path)
    args = _args(5, remaining=180)
    full = release.resolve(_card(c), args["metrics"], remaining_s=500)
    assert full["limit_s"] == 240 and full["version"] == v
    assert c.begin(**dict(args, remaining_s=179.99)) is None
    ticket, action = c.begin(**args)
    # Two 40 s repairs on 80 s designs and two prior units of weight.
    assert ticket["forecast"]["price"] == pytest.approx(60.)
    assert ticket["forecast"]["probability"] == pytest.approx(.75)
    assert ticket["forecast"]["neighbors"] == [p["proof"] for p in c.snapshot()["prices"]]
    assert ticket["limit_s"] == 180 and action == dict(full, limit_s=180)
    assert _finish(c, ticket, 5) == "retained"
    assert c.snapshot()["spent"] == 120


@pytest.mark.parametrize("cost, expected", [(8., 180), (90., 195), (800., 240)])
def test_estimate_is_clamped_by_host_and_frozen_schedule(tmp_path, cost, expected):
    c = _open(tmp_path)
    _seed(c)
    ticket, action = c.begin(**_args(5, cost=cost))
    assert ticket["limit_s"] == action["limit_s"] == expected
    assert ticket["forecast"]["price"] == pytest.approx(.75*cost)


def test_reuse_exact_sources_only_after_activation_and_never_revote(tmp_path):
    c = _open(tmp_path)
    v = _seed(c, 3)
    files = list(reversed(_args(3)["hashes"]))
    again = _args(3, run=2, family=" CORE_3 ", files=files)
    assert c.begin(**again) is None
    assert _finish(c, c.begin(**_args(4))[0], 4) == "promoted"
    before = c.snapshot()
    assert c.begin(**_args(5, family="core3")) is None
    assert c.begin(**_args(5, files=[files[0], digest("new")])) is None
    assert c.begin(**_args(5, family="core3", files=files+[files[0]])) is None
    assert c.begin(**_args(5, family="core3", files=files[:1])) is None
    ticket, _ = c.begin(**again)
    assert ticket["version"] == v and ticket["role"] == "active" and ticket["repeat"]
    assert ticket["forecast"]["neighbors"] == [before["prices"][1]["proof"]]
    assert ticket["limit_s"] == 240
    assert _finish(c, ticket, 3) == "retained"
    after = c.snapshot()
    for key in ("prices", "observations", "wins", "sources", "layouts", "source_keys", "families"):
        assert after[key] == before[key]
    assert after["spent"] == before["spent"]+40
    assert len(after["receipts"]) == len(before["receipts"])+1
    retry, _ = c.begin(**_args(3, run=3))
    assert _finish(c, retry, 3, accepted=False, kept=False, gain=0.) == "rollback"
    assert c.snapshot()["prices"] == before["prices"]
    assert c.begin(**_args(3, run=4)) is None


def test_concurrent_same_source_reuse_has_one_reservation(tmp_path):
    c = _open(tmp_path)
    _seed(c)
    barrier = threading.Barrier(5, timeout=10)

    def run(n):
        barrier.wait()
        return c.begin(**_args(1, run=n))

    with ThreadPoolExecutor(max_workers=5) as pool:
        (ticket, _), = [pair for pair in pool.map(run, range(1, 6)) if pair]
    assert ticket["repeat"] and len(c.snapshot()["pending"]) == 1
    assert _finish(c, ticket, 1) == "retained"
    assert len(c.snapshot()["prices"]) == 2 and c.snapshot()["spent"] == 120


def test_leave_out_family_and_shared_file_before_forecasting(tmp_path):
    c = _open(tmp_path)
    _seed(c)
    _finish(c, c.begin(**_args(5))[0], 5)
    state = c.snapshot()
    # The target has 3's normalized family name and shares one file with 4.
    target = _args(6, family="Core 3", files=[digest("other"), _args(4)["hashes"][0]])
    action, forecast = cycle.priced_action(state, _card(c), target["metrics"], 500, target["price_input"])
    assert forecast["neighbors"] == [state["prices"][2]["proof"]]
    assert action["limit_s"] == 240
    state["prices"][2]["seconds"] = 1.
    with pytest.raises(ValueError):
        cycle.priced_action(state, _card(c), target["metrics"], 500, target["price_input"])


def test_pessimistic_history_can_only_shorten_time_not_cancel_or_change_action(tmp_path):
    c = _open(tmp_path)
    _seed(c)
    card = _card(c)
    state = cycle.empty_state()
    for i in (9, 10, 11):
        loss = dict(verified=True, accepted=False, gain=0., seconds=25., cpu=40.)
        state["prices"].append(pricing.observation(_args(i)["price_input"], loss, digest(i)))
    target = _args(20)
    original = release.resolve(card, target["metrics"], remaining_s=500)
    action, risk = cycle.priced_action(state, card, target["metrics"], 500, target["price_input"])
    assert risk["stop"] is True
    assert action == dict(original, limit_s=180)
    assert cycle.priced_action(state, card, target["metrics"], 500, None) == (original, None)
    assert cycle.priced_action(state, card, target["metrics"], 180, None) == (None, None)


def test_price_evidence_tampered_after_reservation_cannot_be_settled(tmp_path):
    c = _open(tmp_path)
    _seed(c)
    ticket, _ = c.begin(**_args(5))
    before = c.snapshot()
    for part, changed in (("forecast", {"neighbors": []}), ("pricing", {"cost": .01})):
        modified = dict(ticket)
        modified[part] = dict(ticket[part], **changed)
        with pytest.raises(ValueError):
            _finish(c, modified, 5)
        assert c.snapshot() == before
    assert _finish(c, ticket, 5) == "retained"


@pytest.mark.parametrize("field, value", [
    ("sources", [digest("different")]), ("family", "core999"), ("original", digest("different")),
    ("case", "wrong-job"), ("cost", 0.), ("cost", True), ("cost", float("inf")),
    ("mechanism", ""), ("mechanism", []), ("area", 40.), ("severity", -2.),
    ("symptom", "mixed"), ("endpoints", 999), ("hold", False), ("ceiling", 1.),
    ("count", False), ("rules", ["M5"]), ("unexpected", "untrusted"),
    ("symptom", None), ("severity", None),
])
def test_cannot_poison_later_forecasts_with_invalid_first_price(tmp_path, field, value):
    c = _open(tmp_path)
    _seed(c, 2)
    before = c.snapshot()
    args = _args(3)
    if value is None:
        del args["price_input"][field]
    else:
        args["price_input"][field] = value
    with pytest.raises((ValueError, KeyError, TypeError)):
        c.begin(**args)
    assert c.snapshot() == before


@pytest.mark.parametrize("changes, priced", [
    (dict(accepted=False, gain=0.), True),
    (dict(accepted=False, verified=False, gain=0.), False),
    (dict(delivered=False), False),
    (dict(charge_s=0.), False),
])
def test_only_measured_verified_deliveries_teach_including_real_losses(tmp_path, changes, priced):
    c = _open(tmp_path)
    _seed(c, 2)
    ticket, _ = c.begin(**_args(3))
    assert _finish(c, ticket, 3, **changes) == "rejected"
    rows = c.snapshot()["prices"]
    assert bool(rows) == priced
    if priced:
        assert not rows[0]["hit"] and rows[0]["seconds"] == 40.
        assert rows[0]["proof"] == digest({k: v for k, v in rows[0].items() if k != "proof"})


def test_prior_version_late_payment_cannot_teach_replacement(tmp_path):
    c = _open(tmp_path)
    old = _seed(c)
    pending, _ = c.begin(**_args(5))
    _withdraw(c, old, pending["generation"])
    assert _finish(c, c.begin(**_args(6))[0], 6) == "proposed"
    before = c.snapshot()
    assert before["trial"] and before["trial"] != old
    assert _finish(c, pending, 5, kept=False) == "stale"
    after = c.snapshot()
    assert after["spent"] == before["spent"]+40 and not after["pending"]
    for key in ("prices", "observations", "wins", "issued", "blocked", "trial", "generation"):
        assert after[key] == before[key]


def test_withdraw_races_promotion_without_crossing_scope_or_generation(tmp_path):
    a, b = _open(tmp_path), _open(tmp_path, "B")
    version = _seed(a, 3)
    assert _seed(b, 3) == version
    sibling = b.snapshot()
    ticket, _ = a.begin(**_args(4))
    barrier = threading.Barrier(2, timeout=10)

    def remove():
        barrier.wait()
        try:
            return _withdraw(a, version, ticket["generation"])["result"]
        except ValueError:
            return "changed"

    def finish():
        barrier.wait()
        return _finish(a, ticket, 4)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(remove), pool.submit(finish)
        pair = first.result(), second.result()
    state = a.snapshot()
    assert pair in (("withdrawn", "stale"), ("changed", "promoted"))
    assert state["generation"] == ticket["generation"]+1 and not state["pending"]
    assert state["spent"] == 80 and not state["trial"]
    assert state["active"] == (version if pair[1] == "promoted" else None)
    assert len(state["prices"]) == (2 if state["active"] else 1)
    assert len(state["blocked"]) == int(not state["active"])
    assert b.snapshot() == sibling
    assert _finish(b, b.begin(**_args(4))[0], 4) == "promoted"


def test_expiry_at_boundary_bills_every_ticket_once_but_blocks_one_version(tmp_path, monkeypatch):
    c = _open(tmp_path)
    v = _seed(c)
    now = [1000000.]
    monkeypatch.setattr(cycle, "time", SimpleNamespace(time=lambda: now[0]))
    stuck = [c.begin(**_args(i))[0] for i in (5, 6)]
    now[0] += cycle.LEASE_S - .01
    assert c.begin(**_args(5)) is None
    before = c.snapshot()
    assert not before["expired"] and len(before["pending"]) == 2
    now[0] = stuck[0]["started"] + cycle.LEASE_S
    barrier = threading.Barrier(3, timeout=10)

    def reap(i):
        barrier.wait()
        return c.begin(**_args(i))[0]

    with ThreadPoolExecutor(max_workers=3) as pool:
        fresh = list(pool.map(reap, (7, 8, 9)))
    state = c.snapshot()
    assert all(t["role"] == "learn" for t in fresh)
    assert sorted(state["expired"]) == sorted(t["id"] for t in stuck)
    assert state["spent"] == before["spent"] + sum(t["limit_s"] for t in stuck)
    assert state["prices"] == before["prices"]
    assert state["generation"] == before["generation"]+1 and not state["active"]
    blocked, = state["blocked"]
    assert (blocked["version"], blocked["reason"]) == (v, "lease_expired")
    with closing(c.connect()) as db:
        reaps = [json.loads(row[0]).get("reaped") for row in db.execute("SELECT body FROM journal")]
    assert len([r for r in reaps if r]) == 1
    for i, ticket in enumerate(stuck, 5):
        with pytest.raises(ValueError):
            _finish(c, ticket, i)
    assert c.snapshot() == state


def test_expired_already_withdrawn_generation_cannot_block_the_next_one(tmp_path, monkeypatch):
    c = _open(tmp_path)
    v = _seed(c)
    old, _ = c.begin(**_args(5))
    _withdraw(c, v, old["generation"])
    assert _finish(c, c.begin(**_args(6))[0], 6) == "proposed"
    before = c.snapshot()
    monkeypatch.setattr(cycle, "time", SimpleNamespace(time=lambda: old["started"] + cycle.LEASE_S + 1))
    trial, _ = c.begin(**_args(7))
    current = c.snapshot()
    assert trial["role"] == "trial" and trial["version"] == before["trial"] != v
    assert current["blocked"] == before["blocked"] and current["generation"] == before["generation"]
    assert current["expired"] == [old["id"]] and current["spent"] == before["spent"] + old["limit_s"]
