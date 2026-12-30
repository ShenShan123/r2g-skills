"""Ordinary Runtime and real SQLite release transitions, with synthetic EDA receipts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from r2g_agent import (harness_admin50 as admin, harness_cycle50 as cycle,
                       harness_forge as forge, harness_release50 as release,
                       harness_runtime50 as runtime)
from r2g_agent.rsi_evidence import digest


def parent(i):
    n = 8 if i % 2 else 96
    metrics = dict(gds=digest([i, "gds"]), report=digest([i, "report"]), area=30., power=.05,
                   leakage=1.e-5, time_unit="ps", drc_violations=0, drc_rules={}, lvs="clean",
                   setup_wns=-20., setup_tns=-10.*n, setup_violating_endpoints=n,
                   hold_wns=4., hold_tns=0., hold_violating_endpoints=0)
    return dict(metrics=metrics, run="RUN_initial", geometry=dict(core=50, die=60),
                sdc=digest("sdc"), applied=digest("applied"), rtl={"core.v": digest(["src", i])},
                diagnosis=dict(mechanism="high_fanout", evidence={}))


def signed(snap):
    return dict(run=snap["run"], report=snap["metrics"]["report"], gds=snap["metrics"]["gds"],
                rules=334, drc=0, lvs="CORRECT", edges_ps=[0., 125.], drc_s=3., lvs_s=1.)


def route(p, program, *, shadow=False, change="", authorize=None):
    snap = deepcopy(p)
    snap["run"] = "RUN_shadow" if shadow else "RUN_primary"
    metrics = snap["metrics"]
    factor = .25 if shadow else .5
    metrics.update(setup_tns=metrics["setup_tns"]*factor, setup_wns=-20.*factor,
                   gds=digest([p, snap["run"]]), report=digest([snap["run"], p]))
    if not shadow and change == "regression":
        metrics.update(setup_wns=-25.)
    if not shadow and change == "closed":
        metrics.update(setup_tns=0., setup_wns=1., setup_violating_endpoints=0)
    if shadow:
        if change == "wns":
            metrics.update(setup_wns=-11.)  # better than the parent, worse than the incumbent
        if change == "no_gain":
            metrics.update(setup_tns=p["metrics"]["setup_tns"]*.6)
        if change == "power":
            metrics.update(power=.1)
    verdict = runtime.native.decide(p, p, snap)
    keep = bool(authorize and verdict["accepted"] and authorize(snap))
    arm = dict(verdict, verified=True, kept=keep, candidate=snap, parent=digest(p),
               original=signed(p), signoff=signed(snap), seconds=30. if shadow else 40.,
               stages=[dict(command="run_orfs.sh", rc=0, seconds=14.),
                       dict(command="run_signoff.sh", rc=0, seconds=10.)],
               superseded=False, hook=runtime.branch.timing.digest(forge.tcl(program)),
               checkpoint=digest([p, "cts"]), checkpoint_sdc=digest([p, "sdc"]))
    if shadow:
        if change == "slow":
            arm["seconds"] = 41.
        if change == "script":
            arm["hook"] = digest("different script")
        if change == "cts":
            arm["checkpoint"] = digest("different checkpoint")
        if change == "clock":
            arm["signoff"]["edges_ps"] = [0., 150.]
        if change == "unverified":
            arm.update(verified=False, accepted=False, candidate=None, gain=0.)
        if change == "signature":
            arm["signoff"]["report"] = digest("stale")
    return dict(arm, proof=digest(arm))


class Tasks:
    def __init__(self, tmp, patch, budget=4000):
        catalog = tmp/"families.json"
        catalog.write_text(json.dumps({
            str(i):dict(top=f"top{i}", family=f"cohort{i}", hashes=list(parent(i)["rtl"].values()))
            for i in range(1, 30)}))
        for key, value in dict(HOME=tmp/"state", MODE="auto", BUDGET_S=budget,
                               CHALLENGE59=1, FAMILIES=catalog, PROPOSER="family51").items():
            patch.setenv("R2G_RSI_"+key, str(value))
        self.host = runtime.Runtime()
        self.root = tmp
        self.c = cycle.Cycle(self.host.root, scope=runtime.scope_id(125., targeted=True, challenge=True),
                             budget_s=budget, targeted=True, challenge=True)
        patch.setattr(runtime.native, "observe", lambda _: self.current)
        patch.setattr(runtime.branch, "_signed", lambda path, snap, ps: signed(snap))
        patch.setattr(runtime.branch, "run", self.execute)
        (tmp/"reports").mkdir()
        (tmp/"reports"/"drc.json").write_text(json.dumps(dict(status="clean", total_violations=0)))
        (tmp/"reports"/"lvs.json").write_text(json.dumps(dict(status="clean", mismatch_count=0)))

    def execute(self, pipe, jid, name, path, p, program, *, keep, keep_if_active=None, **kwargs):
        assert p == self.current
        def permit(snap):
            self.current = snap
            return keep_if_active()
        self.calls.append((keep, kwargs["limit_s"]))
        shadow = keep_if_active is None
        assert not (shadow and keep)
        arm = route(p, program, change=self.change, shadow=shadow, authorize=permit if keep else None)
        if not arm["kept"]:
            self.current = p
        return arm

    def run(self, i, change=""):
        self.change, self.calls, self.current = change, [], parent(i)
        detail = dict(acquisition=dict(macro_count=0), top=f"top{i}")
        row = dict(name=f"top{i}", status="passed", stage="done", detail=detail)
        store = SimpleNamespace(design=lambda *_: row, event=lambda *_: None,
                                job=lambda *_:dict(spec=dict(params=dict(period_ns=.125))),
                                set_design=lambda *_, **kw:detail.update(deepcopy(kw["detail"])))
        pipe = SimpleNamespace(store=store, _stage=lambda *_:None, _check_cancel=lambda *_:None,
                               _check_design_budget=lambda *_:None)
        with self.host.observe(pipe, f"jid{i}", f"top{i}", self.root, "asap7", "signoff"):
            self.host.command("flow", 60.)
            self.host.command("signoff", 20.)
            self.host.after_signoff()
        return detail["rsi50"]

    def setup(self, n=6):
        for i, expected in enumerate(("recorded", "proposed", "validated", "promoted",
                                      "retained", "retained", "retained", "challenger_promoted")[:n], 1):
            assert self.run(i)["transition"]["result"] == expected
        return self.c.snapshot()["active"]

    def begin(self, i, remaining=980.):
        p = parent(i)
        pair = self.c.begin(f"cohort{i}", list(p["rtl"].values()), p["metrics"],
                            parent=digest(p), job=[f"jid{i}", f"top{i}"], remaining_s=remaining,
                            signed_digest=digest(signed(p)))
        if pair:
            return (*pair, p)

    def end(self, task, *, permit=True, change="", mutation=None):
        ticket, action, p = task
        def authorize(snap):
            if permit:
                return self.c.authorize(ticket, digest(snap))
            return True  # fabricated claim without a permit
        a = route(p, action["program"], change=change, authorize=authorize)
        b = route(p, action["shadow59"]["program"], shadow=True, change=change) if "shadow59" in action else None
        outcome = dict(delivered=True, verified=True, accepted=a["accepted"], gain=a["gain"], kept=a["kept"],
                       initial_s=60., charge_s=a["seconds"], receipt=digest(ticket), metrics=p["metrics"],
                       reason="", parent59=p, primary59=a, shadow59=b)
        if mutation:
            mutation(outcome)
        return self.c.end(ticket, outcome)

    def status(self):
        return admin.status(root=self.host.root, scope=self.c.scope)["scopes"][0]


@pytest.fixture
def tasks(tmp_path, monkeypatch):
    return Tasks(tmp_path, monkeypatch)


def test_full_runtime_challenges_retains_layout_promotes_then_restores(tasks):
    incumbent = tasks.setup()
    c = tasks.c
    assert tasks.status()["spent_s"] == 160.
    challenger = tasks.status()["challenge59"]["challenger"]
    assert challenger != incumbent
    with closing(c.connect()) as db:
        old, new = c.load(db, incumbent), c.load(db, challenger)
    assert new["challenge_of"] == release.controls(old)
    assert release.controls(new) == dict(release.controls(old), version=challenger)
    assert {r["family"] for r in new["evidence"]} == {"cohort5", "cohort6"}
    assert all(r["metrics"]["setup_wns"] == -10 for r in new["evidence"])
    assert all(new["files"][k] != old["files"][k] for k in ("candidate.tcl","critical.tcl"))
    r = tasks.run(7)
    assert tasks.calls == [(False, tasks.calls[0][1]), (True, tasks.calls[0][1])]
    assert r["selected"] == "RUN_primary" and r["delivered"] and not r["shadow59"]["kept"]
    assert tasks.host.advice(r)["version"] == incumbent
    assert tasks.status()["challenge59"]["validated_hooks"] == ["candidate.tcl"]
    r2 = tasks.run(8)
    assert r2["transition"]["result"] == "challenger_promoted"
    assert r2["selected"] == "RUN_primary" and tasks.host.advice(r) is None
    assert tasks.status()["active"] == challenger and tasks.status()["spent_s"] == 300.
    assert tasks.status()["challenge59"]["shadow_spent_s"] == 60.
    assert tasks.status()["challenge59"]["fallback"] == [incumbent]
    r3 = tasks.run(9, "regression")
    assert r3["transition"]["result"] == "restored" and r3["selected"] == "RUN_initial"
    assert tasks.status()["active"] == incumbent and tasks.status()["spent_s"] == 340.
    assert tasks.status()["blocked"] == 1 and not tasks.status()["challenge59"]["fallback"]
    assert tasks.host.advice(r) is None  # old-generation guidance stays revoked
    assert tasks.run(10)["ticket"]["version"] == incumbent


@pytest.mark.parametrize("change", ["slow","wns","power","no_gain","script","cts","clock",
                                    "signature","unverified"])
def test_malformed_costlier_or_worse_challenger_cannot_replace_incumbent(tasks, change):
    incumbent = tasks.setup()
    r = tasks.run(7, change)
    assert r["transition"]["challenge59"] == "rejected"
    assert r["selected"] == "RUN_primary" and tasks.status()["active"] == incumbent
    assert tasks.status()["challenge59"]["rejected"] == 1
    assert tasks.status()["spent_s"] == 200. + (41 if change == "slow" else 30)


def test_repeated_sources_and_solved_cases_cannot_trigger_evolution(tasks):
    tasks.setup(4)
    for i in (1, 2, 5, 6):
        r = tasks.run(i, "closed" if i > 2 else "")
        assert r["ticket"]["repeat"] == (i <= 2)
    assert tasks.status()["challenge59"]["residuals"] == 0
    assert tasks.status()["challenge59"]["challenger"] is None
    tasks.run(7)
    tasks.run(8)
    replay = tasks.run(8)
    assert "shadow59" not in replay["ticket"] and replay["ticket"]["repeat"]
    assert tasks.status()["challenge59"]["validated_hooks"] == []


def test_duplicate_hook_is_not_raced_and_last_bill_gates_promotion(tasks):
    old = tasks.setup()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pair = list(pool.map(tasks.begin, [7, 9]))
    first, duplicate = sorted(pair, key=lambda x:"shadow59" not in x[0])
    assert "shadow59" in first[0] and "shadow59" not in duplicate[0]
    assert tasks.begin(9) is None
    second = tasks.begin(8)
    assert tasks.status()["reserved_s"] == 5*240
    assert tasks.end(second)["result"] == tasks.end(first)["result"] == "retained"
    assert tasks.status()["active"] == old
    assert tasks.end(duplicate)["result"] == "challenger_promoted"
    assert tasks.status()["active"] != old
    assert tasks.status()["reserved_s"] == 0 and tasks.status()["spent_s"] == 340.
    with pytest.raises(ValueError):
        tasks.end(duplicate, permit=False)


def test_both_reservations_are_enforced_for_budget_and_design_deadline(tmp_path, monkeypatch):
    tasks = Tasks(tmp_path, monkeypatch, budget=1120)
    tasks.setup()
    short = tasks.begin(7, remaining=479.)
    assert "shadow59" not in short[0]
    two = tasks.begin(8)
    assert "shadow59" in two[0]
    one = tasks.begin(9)
    assert "shadow59" not in one[0] and tasks.status()["available_s"] == 0
    assert tasks.begin(10) is None
    for t in (short,two,one):
        tasks.end(t)
    assert tasks.status()["spent_s"] == 310 and not tasks.status()["reserved_s"]


def test_inadequate_total_budget_defers_proposal(tmp_path, monkeypatch):
    tasks = Tasks(tmp_path, monkeypatch, budget=1119)
    tasks.setup()
    assert tasks.status()["challenge59"]["residuals"] == 2
    assert tasks.status()["challenge59"]["challenger"] is None


def test_missing_arm_or_wrong_permit_is_billed_and_cannot_teach(tasks):
    tasks.setup()
    pair = tasks.begin(7)
    assert tasks.end(pair, mutation=lambda out:out.pop("shadow59"))["challenge59"] == "rejected"
    assert tasks.status()["spent_s"] == 160+40+240
    assert tasks.end(tasks.begin(8), permit=False)["result"] == "rollback"
    assert tasks.status()["spent_s"] == 480 and not tasks.status()["active"]


def test_withdrawal_in_flight_charges_both_and_invalidates_fallback(tasks):
    active = tasks.setup(8)
    tasks.run(9)
    tasks.run(10)
    t = tasks.begin(11)
    assert "shadow59" in t[0]
    before = tasks.status()
    admin.withdraw(root=tasks.host.root, scope=tasks.c.scope, version=active,
                   generation=before["generation"], reason="explicit stop")
    assert tasks.end(t)["result"] == "stale"
    after = tasks.status()
    assert after["spent_s"] == before["spent_s"]+70
    assert not after["active"] and not after["challenge59"]["fallback"]
    assert not after["challenge59"]["challenger"] and not after["reserved_s"]


def test_expired_pair_bills_both_full_caps_and_restores_last_good(tasks, monkeypatch):
    active = tasks.setup(8)
    old = tasks.status()["challenge59"]["fallback"][0]
    tasks.run(9)
    tasks.run(10)
    ticket, _, _ = tasks.begin(11)
    assert "shadow59" in ticket
    before = tasks.status()
    monkeypatch.setattr(cycle, "time", SimpleNamespace(time=lambda:ticket["started"]+cycle.LEASE_S+1))
    following = tasks.begin(12)
    assert following[0]["version"] == old != active
    assert tasks.status()["spent_s"] == before["spent_s"]+480
    assert tasks.status()["challenge59"]["shadow_spent_s"] == 60+240


def test_damaged_backup_is_never_restored(tasks):
    tasks.setup(8)
    backup = tasks.status()["challenge59"]["fallback"][0]
    (tasks.c.root/backup/"candidate.tcl").write_text("changed")
    assert tasks.run(9, "regression")["transition"]["result"] == "rollback"
    assert tasks.status()["active"] is None and tasks.status()["blocked"] == 2


def test_optional_policy_is_isolated_and_pinned(tasks, monkeypatch):
    tasks.setup()
    assert tasks.c.scope != runtime.scope_id(125., targeted=True)
    for budget, targeted, challenge in ((4000,True,False), (5000,True,True), (4000,False,True)):
        other = cycle.Cycle(tasks.host.root, scope=tasks.c.scope, budget_s=budget,
                            targeted=targeted, challenge=challenge)
        with pytest.raises(ValueError, match="different challenge"):
            with other.transaction({}):
                pass
    monkeypatch.setenv("R2G_RSI_CHALLENGE59","invalid")
    with pytest.raises(ValueError, match="unsupported challenge"):
        runtime.Runtime()


def resign(arm):
    arm["proof"] = digest({k:v for k,v in arm.items() if k != "proof"})


def test_challenger_cannot_shorten_recorded_time_below_paid_commands(tasks):
    tasks.setup()
    def truncate(out):
        out["shadow59"]["seconds"] = 1
        resign(out["shadow59"])
    history = tasks.status()["challenge59"]
    verdict = tasks.end(tasks.begin(7), mutation=truncate)
    assert verdict["challenge59"] == "rejected" and verdict["shadow_charge_s"] == 240.
    after = tasks.status()["challenge59"]
    assert after["settled"] == 7 and after["initial_s"] == history["initial_s"]+60.
    assert after["settled_wall_s"] == history["settled_wall_s"]+60.+40.+240.


def test_matching_fake_parent_on_both_arms_cannot_change_clock(tasks):
    tasks.setup()
    def change_clock(out):
        for name in ("shadow59", "primary59"):
            arm = out[name]
            arm["original"]["edges_ps"] = arm["signoff"]["edges_ps"] = [0., 150.]
            resign(arm)
    verdict = tasks.end(tasks.begin(7), mutation=change_clock)
    assert verdict["result"] == "rollback" and not tasks.status()["active"]
    assert tasks.status()["spent_s"] == 230.


def test_superseded_challenger_cannot_vote_for_its_successor(tasks):
    tasks.setup()
    first, second = tasks.begin(7), tasks.begin(8)
    failed = first[0]["shadow59"]["version"]
    assert failed == second[0]["shadow59"]["version"]
    assert tasks.end(first, change="slow")["challenge59"] == "rejected"
    tasks.run(9)
    tasks.run(10)
    successor = tasks.status()["challenge59"]["challenger"]
    assert successor and successor != failed
    before = tasks.status()["spent_s"]
    assert tasks.end(second)["challenge59"] == "superseded"
    summary = tasks.status()
    assert summary["spent_s"] == before+70
    assert summary["challenge59"]["challenger"] == successor
    assert summary["challenge59"]["validated_hooks"] == []


def test_second_promotion_and_two_successive_restorations(tasks):
    initial = tasks.setup()
    tasks.run(7)
    second = tasks.run(8)["transition"]["active"]
    tasks.run(9)
    tasks.run(10)
    tasks.run(11)
    third = tasks.run(12)["transition"]["active"]
    assert len({initial, second, third}) == 3
    assert tasks.status()["challenge59"]["fallback"] == [initial, second]
    assert tasks.run(13, "regression")["transition"]["active"] == second
    assert tasks.run(14, "regression")["transition"]["active"] == initial
    assert tasks.status()["challenge59"]["fallback"] == []
    assert tasks.status()["spent_s"] == 600.


def test_damaged_active_artifact_restores_approved_previous_version(tasks):
    active = tasks.setup(8)
    previous = tasks.status()["challenge59"]["fallback"][0]
    (tasks.c.root/active/"SKILL.md").write_text("altered")
    assert tasks.begin(9) is None
    assert tasks.status()["active"] == previous
    assert tasks.begin(9)[0]["version"] == previous


def test_broken_challenger_does_not_quarantine_incumbent(tasks):
    active = tasks.setup()
    candidate = tasks.status()["challenge59"]["challenger"]
    (tasks.c.root/candidate/"recipe.json").write_text("invalid")
    r = tasks.run(7)
    assert "shadow59" not in r["ticket"] and r["transition"]["active"] == active
    assert tasks.status()["challenge59"]["rejected"] == 1


def test_failed_challenger_publication_does_not_erase_payment(tasks, monkeypatch):
    active = tasks.setup(5)
    original = cycle.Cycle._save
    def fail(self, db, card):
        original(self, db, card)
        raise OSError("injected after insert")
    with monkeypatch.context() as patch:
        patch.setattr(cycle.Cycle, "_save", fail)
        assert tasks.run(6)["transition"]["challenge59"] == "proposal_not_saved"
    assert tasks.status()["active"] == active and tasks.status()["spent_s"] == 160.
    assert tasks.status()["issued"] == 1 and not tasks.status()["pending"]
    with closing(tasks.c.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM releases").fetchone() == (1,)
    assert tasks.run(7)["transition"]["challenge59"] == "proposed"


def test_rejected_trial_cannot_submit_another_candidate_as_negative_evidence(tasks):
    tasks.setup(4)
    work = tasks.begin(5)
    before = tasks.c.snapshot()
    def alter(out):
        out["conflict"] = dict(hook=work[0]["hook"], program=work[1]["program"],
                               metrics=parent(12)["metrics"])
    assert tasks.end(work, change="regression", mutation=alter)["result"] == "rollback"
    after = tasks.c.snapshot()
    assert after["blocked"][-1]["reason"] == "invalid_evidence"
    assert after["observations"] == before["observations"]
    assert after["spent"] == before["spent"]+40.


def test_real_negative_conflict_remains_available_for_family51(tasks):
    tasks.setup(4)
    row = tasks.run(5, "regression")
    latest = tasks.c.snapshot()["observations"][-1]
    assert latest["conflict"]["metrics"] == row["result"]["candidate"]["metrics"]
    assert latest["conflict"]["program"] == row["action"]["program"]
