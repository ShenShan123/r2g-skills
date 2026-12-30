"""Paired synthetic receipts exercise policy decisions, not EDA effectiveness."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from r2g_agent import harness_promotion as hp, rsi_evidence as ev


@pytest.fixture
def db(tmp_path, monkeypatch):
    split = tmp_path/"split"
    split.write_text(json.dumps(dict(train=["train"], protected=["holdout"], validation=["val"])))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", sha256(split.read_bytes()).hexdigest())
    root = tmp_path/"private"
    return SimpleNamespace(root=root, split=split,
                           add=lambda *rows: hp.append(root, rows, split=split),
                           read=lambda: hp.load(root, split=split),
                           ask=lambda target: hp.recommend(root, target, split=split))


def source(i):
    return dict(case=f"C{i:05}", family=ev.digest(["family", i]),
                origin=ev.Origin.from_case(dict(top=f"design{i}",
                        source_sha256={"rtl/design.v": ev.digest(i)})).as_record())


def metrics(i, tns):
    return dict(lvs="clean", drc_violations=1, drc_rules={"M5.1":1}, time_unit="ps",
                setup_wns=tns, setup_tns=tns, setup_violating_endpoints=1,
                hold_wns=1, hold_tns=0, hold_violating_endpoints=0,
                area=10, power=10, leakage=10,
                gds=ev.digest(["gds", i, tns]), report=ev.digest(["report", i, tns]))


def row(i, phase="challenge"):
    identity = source(i)
    identity["family_hash"] = identity.pop("family")
    return dict(identity, phase=phase, scope=ev.digest("scope"), context="UM|setup",
                program={"schema":"r2g-eco-1", "steps":[["setup",10,5], ["legalize"], ["estimate"]]},
                baseline=metrics(i, -10), control=metrics(i, -8), candidate=metrics(i, -4),
                receipt=ev.digest(["receipt", i]), seconds=1.5, development=[source(1)])


def trial():
    return [row(1, "discovery"), row(2), row(3), row(4)]


def test_lifecycle_and_replay(db):
    res = db.add(*trial()[:-1])
    assert not db.ask(row(5)) and not res["active"]
    res = db.add(row(4))
    assert res["added"][0]["decision"] == "activate_dev"
    assert res["active"] == 1 and not res["promotion_authorized"]
    assert db.ask(row(5))["program"] == row(1)["program"]
    assert not db.ask(row(4))
    assert not db.ask(dict(row(5), scope=ev.digest("other")))
    assert not db.ask(dict(row(5), context="UM"))
    assert not db.ask(dict(row(5), remaining_seconds=1))
    assert not db.ask(dict(row(5), remaining_seconds=None))
    assert db.ask(dict(row(5), remaining_seconds=2))["peak_seconds"] == 1.5
    assert not db.ask({})
    path = db.root/"versions"/res["current"]
    recipe, = json.loads((path/"Recipes.json").read_bytes())
    assert recipe["recipe"] == db.ask(row(5))["recipe"]
    assert recipe["proposal_sha256"] == sha256((path/"proposal.tcl").read_bytes()).hexdigest()
    assert db.read()["events"][-1]["program"] == recipe["program"]
    assert "3/3" in (path/"SKILL.md").read_text()
    assert not db.add(*trial())["added"]
    assert db.read()["seconds"] == 6
    old = db.read()
    with pytest.raises(ValueError, match="conflicting receipt"):
        db.add(row(5, "monitor"), dict(row(1, "discovery"), seconds=100))
    assert db.read() == old
    assert db.add(row(5, "monitor"))["added"][0]["decision"] == "retain"


@pytest.mark.parametrize("feature", ["family", "case", "folder", "files", "top", "dev", "seal"])
def test_dependency_exclusion(db, feature):
    r = row(5)
    if feature == "family":
        r["family_hash"] = row(3)["family_hash"]
    elif feature == "case":
        r["case"] = row(1)["case"]
    elif feature == "folder":
        r["origin"]["folders"].append(row(2)["family_hash"])
    elif feature in {"files", "top"}:
        r["origin"][feature] = row(3)["origin"][feature]
    elif feature == "dev":
        r["development"].append(source(5))
    else:
        r["candidate"]["report"] = row(2)["control"]["report"]
    decision = db.add(*trial()[:-1], r)
    assert decision["added"][-1]["decision"] == "related"
    assert not db.ask(row(6)) and decision["seconds"] == 6
    assert db.add(row(6))["active"] == 1


@pytest.mark.parametrize("change, reason", [
    ({"drc_rules":{"M6.1":1}}, "drc"),
    ({"hold_wns":-1, "hold_tns":-1, "hold_violating_endpoints":1}, "hold"),
    ({"setup_violating_endpoints":2}, "setup"),
    ({"setup_wns":-9, "setup_tns":-9}, "setup"),
    ({"area":10.51}, "area"), ({"power":10.51}, "power"), ({"leakage":10.51}, "leakage"),
    ({"lvs":"dirty"}, "incomplete"), ({"power":0}, "incomplete"), ({"report":None}, "incomplete"),
    ({"gds":row(5)["control"]["gds"]}, "unchanged_proof"),
    ({"setup_wns":-8, "setup_tns":-8}, "no_gain"),
    (None, "failed")
])
def test_rollback_and_quarantine(db, change, reason):
    before = db.add(*trial())
    r = row(5, "monitor")
    r["candidate"] = None if change is None else dict(r["candidate"], **change)
    event, = db.add(r)["added"]
    assert (event["reason"], event["decision"], event["keep"]) == (reason, "rollback", "control")
    assert not db.ask(row(6))
    assert db.add(row(6, "discovery"))["added"][0]["decision"] == "quarantined"
    state = db.read()
    assert state["seen"] == 6 and state["seconds"] == 9
    path = db.root/"versions"
    assert json.loads((path/before["current"]/"Recipes.json").read_bytes())
    assert not json.loads((path/state["current"]/"Recipes.json").read_bytes())
    assert r == json.loads((path/event["version"]/"event.json").read_bytes())["row"]


def test_separate_interventions_and_preserve_failed_attempts(db):
    failed = dict(row(1, "discovery"), candidate=None, receipt=ev.digest("first"))
    failed["program"]["steps"][0][1] += 1
    state = db.add(failed, *trial())
    assert state["seconds"] == 7.5 and state["active"] == 1
    assert [r["status"] for r in db.read()["recipes"]] == ["blocked", "active"]
    assert db.ask(row(6))["program"] == row(1)["program"]


def test_one_program_cannot_borrow_anothers_wins(db):
    first = row(1, "discovery")
    second = [row(5, "discovery"), row(6), row(7), row(8)]
    for item in second:
        item["program"]["steps"][0][1] = 11
        item["seconds"] = 3
    db.add(first, *second)
    assert db.ask(row(9))["program"] == second[0]["program"]
    assert not db.ask(dict(row(9), remaining_seconds=2))
    assert db.add(*trial()[1:])["active"] == 2
    assert db.ask(row(9))["program"] == second[0]["program"]
    assert db.ask(dict(row(9), remaining_seconds=2))["program"] == first["program"]
    bad = dict(row(9, "monitor"), candidate=None, program=second[0]["program"])
    assert db.add(bad)["active"] == 1
    assert db.ask(row(10))["program"] == first["program"]


@pytest.mark.parametrize("field", ["family_hash", "origin", "development"])
def test_protected_source(db, field):
    r = row(1, "discovery")
    if field == "family_hash":
        r[field] = sha256(b"train").hexdigest()
    elif field == "origin":
        r[field]["folders"] = [sha256(b"val").hexdigest()]
    else:
        r[field][0]["family"] = sha256(b"holdout").hexdigest()
    with pytest.raises(ValueError, match="reserved source"):
        db.add(r)
    assert not db.read()["seen"]


@pytest.mark.parametrize("which", ["event.json", "SKILL.md", "Recipes.json", "RKB.json", "proposal.tcl"])
def test_history_edits_rejected(db, which):
    rev = db.add(*trial())["added"][0]["version"]
    path = db.root/"versions"/rev/which
    path.write_text(path.read_text()+" ")
    with pytest.raises(ValueError, match="changed harness revision"):
        db.ask(row(6))


def test_missing_or_illegal_evidence(db):
    for field, value in (("phase","bad"), ("seconds",-1), ("seconds", True),
                         ("proposal_sha256", ev.digest("different script")),
                         ("program", {"schema":"r2g-eco-1", "steps":[["eval"]]})):
        with pytest.raises(ValueError):
            db.add(dict(row(1, "discovery"), **{field:value}))
    events = db.add(dict(row(1, "discovery"), development=[]), *trial()[1:])["added"]
    assert events[0]["decision"] == "reject" and not db.ask(row(6))
    db.split.write_text("{}")
    with pytest.raises(ValueError, match="changed ASAP7"):
        db.read()


def test_workspace_isolated(db):
    db.root.mkdir()
    live = db.root/"knowledge.sqlite"
    live.write_bytes(b"existing")
    with pytest.raises(ValueError, match="dedicated"):
        db.add(*trial())
    assert list(db.root.iterdir()) == [live] and live.read_bytes() == b"existing"


def test_concurrent_duplicate_receipts(db):
    with ThreadPoolExecutor(max_workers=4) as pool:
        observed = list(pool.map(lambda i: db.add(*trial()), range(4)))
    assert sorted(len(batch["added"]) for batch in observed) == [0, 0, 0, 4]
    assert db.read()["seen"] == 4


def test_timing_only_challenge_and_counterexample_on_seen_family(db):
    rows = trial()
    for r in rows:
        r["context"] = "timing_only|setup"
        for arm in ("baseline", "control", "candidate"):
            r[arm].update(drc_violations=0, drc_rules={})
        r["candidate"].update(setup_tns=0, setup_wns=1, setup_violating_endpoints=0)
    assert db.add(*rows)["active"] == 1
    assert db.ask(dict(row(8), context="timing_only|setup"))
    repeat = dict(rows[0], receipt=ev.digest("counterexample"), phase="monitor", candidate=None)
    assert db.add(repeat)["added"][0]["decision"] == "rollback"
    assert not db.ask(dict(row(8), context="timing_only|setup"))


def test_unsafe_or_mismatched_comparisons(db):
    r = row(1, "discovery")
    r["control"]["leakage"] = 12
    bad_context = dict(row(2), context="timing_only|setup")
    events = db.add(r, bad_context)["added"]
    assert [e["reason"] for e in events] == ["unsafe_control", "baseline_context"]
    assert all(e["keep"] == "baseline" for e in events)
