"""Local-only CLI and compare-and-swap tests. No tool, service or model launches."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import threading

import pytest

from r2g_agent import cli, harness_admin50 as admin, harness_cycle50 as cycle
from r2g_agent.rsi_evidence import digest


def _open(root, scope="development"):
    return cycle.Cycle(root, scope=digest(scope), budget_s=1500)


def _issue(c, n):
    stats = dict(gds=digest(["layout", n]), report=digest(["report", n]), area=20.0,
                 power=0.001, leakage=1e-8, time_unit="ps", drc_violations=0,
                 drc_rules={}, lvs="clean", hold_wns=4., hold_tns=0, hold_violating_endpoints=0,
                 setup_wns=-20., setup_tns=-50., setup_violating_endpoints=8 if n % 2 else 72)
    ticket, action = c.begin(f"sensitive-family-{n}", [digest(["source", n])], stats,
                             job=[f"private-job-{n}",f"module{n}"], parent=digest(["parent",n]),
                             remaining_s=500.)
    outcome = dict(delivered=True, accepted=bool(action), verified=True, kept=ticket["role"] == "active",
                   gain=.005 if action else 0., charge_s=50. if action else 0., initial_s=75.,
                   metrics=stats, receipt=digest(["receipt",n]), reason=None)
    return ticket, outcome


def _seed(c, active=True):
    for n in range(1, 5 if active else 3):
        c.end(*_issue(c, n))
    version = c.snapshot()["active" if active else "trial"]
    assert version
    return version


def _fingerprint(root):
    return sorted((str(p), p.stat().st_mtime_ns, sha256(p.read_bytes()).hexdigest())
                  for p in root.rglob("*") if p.is_file())


def _args(c, version):
    return dict(root=c.root.parent, scope=c.scope, version=version, generation=c.snapshot()["generation"],
                reason="签核未稳定，人工停用")


def _journal(c):
    with closing(c.connect()) as db:
        return [json.loads(r[0]) for r in db.execute("SELECT body FROM journal ORDER BY seq")]


def test_cli_status_no_side_effects_when_not_configured(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("R2G_RSI_HOME", raising=False)
    monkeypatch.setenv("R2G_HOME", str(tmp_path/"absent"))
    monkeypatch.setattr(cli, "_runtime", lambda: pytest.fail("status started a service"))
    assert cli.main(["rsi", "status"]) == 0
    assert json.loads(capsys.readouterr().out) == {"scopes":[]}
    assert not list(tmp_path.iterdir())
    with pytest.raises(SystemExit):
        cli.main(["rsi", "withdraw", "--scope", digest("scope"), "--version", digest("version"),
                  "--generation", "1", "--reason", "example"])
    assert not list(tmp_path.iterdir())


def test_cli_status_flags_and_admin_withdrawal(tmp_path, capsys, monkeypatch):
    root = tmp_path/"safe path ? #"
    c = _open(root)
    version = _seed(c)
    t, out = _issue(c, 5)
    monkeypatch.setenv("R2G_RSI_HOME", str(root))
    monkeypatch.setenv("R2G_RSI_BUDGET_S", "999999")
    monkeypatch.setattr(cli, "_runtime", lambda: pytest.fail("CLI started a service"))
    before = _fingerprint(root)
    assert cli.main(["rsi", "status"]) == 0
    result = capsys.readouterr().out
    assert "sensitive" not in result and "private-job" not in result and "program" not in result
    scope, = json.loads(result)["scopes"]
    assert scope["scope"] == c.scope and scope["active"] == version
    assert scope["artifacts_verified"] is True and scope["generation"] == 2
    assert scope["validated_hooks"] == ["candidate.tcl", "critical.tcl"]
    assert scope["issued"] == 1 and scope["blocked"] == 0
    assert scope["expired"] == scope["priced"] == 0
    assert scope["pending"] == 1 and scope["spent_s"] == 100 and scope["reserved_s"] == t["limit_s"]
    assert scope["available_s"] == 1500 - 100 - t["limit_s"]
    assert _fingerprint(root) == before
    args = ["rsi", "withdraw", "--scope", c.scope, "--version", version, "--generation", "2",
            "--reason", "重新核验"]
    assert cli.main(args) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["result"] == "withdrawn" and reply["pending_for_version"] == 1
    assert reply["scope"] == c.scope and reply["generation"] == 3
    last = _journal(c)[-1]
    assert last["kind"] == "withdraw" and last["reason"] == "重新核验"
    assert last["budget_s"] == 1500 and last["version"] == version
    with pytest.raises(SystemExit):
        cli.main(args)
    assert c.end(t, out)["result"] == "stale"
    assert c.snapshot()["spent"] == 150 and not c.snapshot()["active"]


def test_status_root_precedence_and_scope_filter(tmp_path, monkeypatch, capsys):
    standard = tmp_path/"default"
    other = tmp_path/"custom"
    first = _open(standard/"rsi50")
    second = _open(other, "B")
    third = _open(other, "C")
    (other/"ledger.sqlite").write_bytes(b"unrelated")
    monkeypatch.delenv("R2G_RSI_HOME", raising=False)
    monkeypatch.setenv("R2G_HOME", str(standard))
    assert admin.status()["scopes"][0]["scope"] == first.scope
    assert cli.main(["rsi", "status", "--root", str(other)]) == 0
    result = json.loads(capsys.readouterr().out)["scopes"]
    assert [r["scope"] for r in result] == sorted([second.scope,third.scope])
    assert all(r["budget_s"] is None and r["artifacts_verified"] is None for r in result)
    assert admin.status(root=other,scope=second.scope)["scopes"] == [
        r for r in result if r["scope"] == second.scope]


@pytest.mark.parametrize("active", [True, False])
def test_withdrawal_preserves_evidence_pending_and_wins_are_invalidated(active, tmp_path):
    c = _open(tmp_path)
    version = _seed(c, active=active)
    pending, bill = _issue(c, 5)
    before = c.snapshot()
    artifacts = _fingerprint(c.root/version)
    result = admin.withdraw(**_args(c, version))
    assert result["role"] == ("active" if active else "trial")
    retired = c.snapshot()
    assert retired["generation"] == before["generation"]+1
    assert not retired["wins"] and not retired["active"] and not retired["trial"]
    assert retired["blocked"][-1]["version"] == version
    assert retired["blocked"][-1]["reason"] == "manual_withdrawal"
    assert retired["blocked"][-1]["note"] == "签核未稳定，人工停用"
    for key in ("observations","receipts","sources","families","spent","pending","issued"):
        assert retired[key] == before[key]
    assert _fingerprint(c.root/version) == artifacts
    assert c.end(pending, bill)["result"] == "stale"
    assert not c.snapshot()["pending"] and c.snapshot()["spent"] == before["spent"]+50
    assert not c.snapshot()["active"]
    assert c.end(*_issue(c, 6))["trial"] not in (None, version)


def test_wrong_generation_protects_candidate_promoted_since_last_read(tmp_path):
    c = _open(tmp_path)
    v = _seed(c, active=False)
    args = _args(c, v)
    for n in (3, 4):
        c.end(*_issue(c, n))
    assert c.snapshot()["active"] == v
    before = c.snapshot()
    with pytest.raises(ValueError):
        admin.withdraw(**args)
    assert c.snapshot() == before


def test_status_does_not_expire_pending_jobs(tmp_path, monkeypatch):
    c = _open(tmp_path)
    v = _seed(c)
    ticket, _ = _issue(c, 5)
    monkeypatch.setattr(cycle.time, "time", lambda: ticket["started"] + cycle.LEASE_S + 10)
    before = _fingerprint(tmp_path)
    current, = admin.status(root=tmp_path)["scopes"]
    assert current["active"] == v and current["expired"] == 0 and current["pending"] == 1
    assert _fingerprint(tmp_path) == before
    _issue(c, 6)
    after, = admin.status(root=tmp_path)["scopes"]
    assert after["expired"] == 1 and after["spent_s"] == 100 + ticket["limit_s"]
    assert after["active"] is None and after["blocked"] == 1


def test_cli_reports_unreadable_store_without_reinitializing(tmp_path):
    c = _open(tmp_path)
    c.db.write_bytes(b"invalid SQLite data")
    before = _fingerprint(tmp_path)
    with pytest.raises(SystemExit, match="cannot access existing RSI journal"):
        cli.main(["rsi", "status", "--root", str(tmp_path), "--scope", c.scope])
    assert _fingerprint(tmp_path) == before


@pytest.mark.parametrize("bad", [
    {"scope": "../outside"}, {"scope": "0"}, {"scope": digest("missing")},
    {"version": "../outside"}, {"version": digest("other")}, {"version": "c"*63},
    {"generation": True}, {"generation": -1}, {"generation": 999}, {"generation": 2.0},
    {"reason": ""}, {"reason": "  "}, {"reason": "x"*301}, {"reason": "a\nb"},
])
def test_bad_request_changes_nothing(tmp_path, bad):
    c = _open(tmp_path)
    v = _seed(c)
    before = _fingerprint(tmp_path)
    with pytest.raises(ValueError):
        admin.withdraw(**dict(_args(c,v), **bad))
    assert before == _fingerprint(tmp_path)
    assert c.snapshot()["active"] == v


def test_damaged_bundle_reportable_and_can_still_be_retired(tmp_path):
    c = _open(tmp_path)
    v = _seed(c)
    (c.root/v/"critical.tcl").write_text("unverified")
    before = c.snapshot()
    assert admin.status(root=tmp_path)["scopes"][0]["artifacts_verified"] is False
    assert c.snapshot() == before
    assert admin.withdraw(**_args(c,v))["result"] == "withdrawn"


def test_broken_history_does_not_accept_admin_mutation(tmp_path):
    c = _open(tmp_path)
    v = _seed(c)
    args = _args(c,v)
    with closing(c.connect()) as db:
        db.execute("UPDATE journal SET digest='tampered' WHERE seq=2")
    before = _fingerprint(tmp_path)
    with pytest.raises(ValueError):
        admin.status(root=tmp_path)
    with pytest.raises(ValueError):
        admin.withdraw(**args)
    assert before == _fingerprint(tmp_path)


@pytest.mark.parametrize("part", ["scope", "database"])
def test_reject_linked_store(tmp_path, part):
    c = _open(tmp_path)
    v = _seed(c)
    args = _args(c,v)
    item = c.root if part=="scope" else c.db
    moved = item.rename(tmp_path/"other")
    item.symlink_to(moved)
    with pytest.raises(ValueError):
        admin.status(root=tmp_path, scope=c.scope)
    with pytest.raises(ValueError):
        admin.withdraw(**args)


def test_concurrent_withdrawals_leave_one_event(tmp_path):
    c = _open(tmp_path)
    args = _args(c, _seed(c))
    barrier = threading.Barrier(4,timeout=10)

    def withdraw(_):
        barrier.wait()
        try:
            return admin.withdraw(**args)["result"]
        except ValueError:
            return "stale"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(withdraw,range(4)))
    assert outcomes.count("withdrawn") == 1 and outcomes.count("stale") == 3
    assert len(c.snapshot()["blocked"]) == 1
    assert sum(e["kind"]=="withdraw" for e in _journal(c)) == 1
