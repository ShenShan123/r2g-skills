"""Synthetic tests of the R29 development overlay. No EDA or model is called."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_forge as forge, harness_memory29 as mem, rsi_evidence as ev
from test_harness_promotion import db, metrics, row, source


def observation(i, phase="challenge", *, program=None, **kw):
    identity = row(i, phase)
    program = program or identity["program"]
    record = dict(identity, program=program, project=ev.digest(["project", i]),
                  control_receipt=ev.digest(["control", i]),
                  proposal_sha256=sha256(forge.tcl(program).encode()).hexdigest())
    return dict(record, **kw)


def target(i=20):
    r = row(i)
    b = r["baseline"]
    return dict(case=r["case"], family_hash=r["family_hash"], scope=r["scope"], origin=r["origin"],
                receipt=ev.digest(["project", i]), slots=None,
                baseline=dict(metrics=b, gds=b["gds"], report=b["report"]))


@pytest.fixture
def memory(db):
    return mem.Memory(db.split)


def audit(m):
    return json.loads(m.render()["audit.json"])


def test_independent_trial_reuse_and_replay(memory, db):
    a, b = observation(1, "discovery"), observation(2)
    assert memory.observe(a)
    prefix = memory.revision
    assert not memory.observe(deepcopy(a)) and memory.revision == prefix
    program = a["program"]
    assert memory.propose(target()) == [program] and not memory.recommend(target())
    files = memory.render()
    assert not json.loads(files["Recipes.json"])
    trial, = json.loads(files["Proposals.json"])
    assert trial["status"] == "provisional" and not trial["promotion_authorized"]
    assert files[trial["script"]] == forge.tcl(program)
    assert trial["proposal_sha256"] == sha256(files[trial["script"]].encode()).hexdigest()
    assert memory.observe(b)
    assert not memory.propose(target()) and memory.recommend(target()) == [program]
    assert prefix != memory.revision
    files = memory.render()
    recipe, = json.loads(files["Recipes.json"])
    assert recipe["script"] == trial["script"] and recipe["witnesses"] == [a["receipt"], b["receipt"]]
    assert recipe["status"] == "supported" and "setup 10 5" in files["SKILL.md"]
    assert not json.loads(files["Proposals.json"])
    ledger = audit(memory)
    assert not ledger["promotion_authorized"] and ledger["seconds"] == 3 and ledger["seen"] == 2
    assert ledger["events"][-1]["parent"] == prefix
    copy = mem.Memory(db.split)
    for r in (a,b):
        copy.observe(r)
    assert copy.render() == files
    a["program"]["steps"].clear()
    memory.recommend(target())[0]["steps"].clear()
    assert memory.render() == files


@pytest.mark.parametrize("why", ["family", "file", "top", "folder", "seal", "project", "control",
                                "development", "seen_in_development", "second_discovery"])
def test_related_success_cannot_promote(memory, why):
    a, b = observation(1, "discovery"), observation(2)
    if why == "family":
        b["family_hash"] = a["family_hash"]
    elif why == "file":
        b["origin"]["files"] += a["origin"]["files"]
    elif why == "top":
        b["origin"]["top"] = a["origin"]["top"]
    elif why == "folder":
        a["origin"]["folders"].append(b["family_hash"])
    elif why == "seal":
        b["candidate"]["gds"] = a["control"]["gds"]
    elif why == "project":
        b["project"] = a["project"]
    elif why == "control":
        b["control_receipt"] = a["control_receipt"]
    elif why == "development":
        b["development"].append(source(2))
    elif why == "seen_in_development":
        a["development"].append(source(2))
    else:
        b["development"].append(source(2))
        b["phase"] = "discovery"
    memory.observe(a)
    memory.observe(b)
    assert not memory.recommend(target())
    assert memory.propose(target()) == [a["program"]]
    assert audit(memory)["seconds"] == 3


def test_later_alias_bridge_withdraws_credit_and_blocks_target_cluster(memory):
    a, b = observation(1, "discovery"), observation(2)
    for item in (a, b):
        memory.observe(item)
    assert memory.recommend(target())
    bridge = observation(3, program=forge.build([["buffer", 4]]))
    bridge["origin"]["files"] += a["origin"]["files"]
    bridge["origin"]["top"] = b["origin"]["top"]
    bridge["development"].append(source(17))
    memory.observe(bridge)
    assert not memory.recommend(target())
    assert a["program"] in memory.propose(target())
    assert not memory.propose(target(17))
    assert audit(memory)["events"][-1]["rollback"] == [audit(memory)["events"][0]["recipe"]]


def test_late_link_to_an_unmeasured_development_source_retracts_a_vote(memory):
    a = observation(1, "discovery", development=[source(1), source(17)])
    b = observation(2)
    memory.observe(a)
    memory.observe(b)
    assert memory.recommend(target()) == [a["program"]]
    alias = observation(17, program=forge.build([["power", 4]]))
    alias["origin"]["files"] += b["origin"]["files"]
    memory.observe(alias)
    assert not memory.recommend(target())
    assert a["program"] in memory.propose(target())
    assert audit(memory)["events"][-1]["rollback"] == [audit(memory)["events"][0]["recipe"]]


@pytest.mark.parametrize("field", ["scope", "context", "top", "report", "receipt", "dev"])
def test_target_filter_applies_before_returning_program(memory,field):
    memory.observe(observation(1, "discovery"))
    memory.observe(observation(2, development=[source(1), source(19)]))
    p = target()
    if field == "scope":
        p["scope"] = ev.digest("another")
    elif field == "context":
        p["baseline"]["metrics"].update(drc_rules={}, drc_violations=0)
    elif field == "top":
        p["origin"]["top"] = target(1)["origin"]["top"]
    elif field == "report":
        p["baseline"]["report"] = observation(2)["candidate"]["report"]
    elif field == "receipt":
        p["receipt"] = observation(1)["project"]
    else:
        p = target(19)
    assert not memory.recommend(p) and not memory.propose(p)
    prefix = dict(target(), context="UM|setup")
    del prefix["baseline"]
    assert memory.recommend(prefix) == [row(1)["program"]]


@pytest.mark.parametrize("bad,reason", [
    (None, "failed"), (metrics(5, -9), "setup"), (metrics(5, -8), "no_gain"),
    (dict(metrics(5, -4), power=11), "power"), (dict(metrics(5, -4), leakage=11), "leakage"),
    (dict(metrics(5, -4), setup_violating_endpoints=2), "setup"),
    (dict(metrics(5, -4), drc_rules={"M6.1":1}), "drc")
])
def test_monitor_rolls_back_only_contradicted_intervention(memory,bad,reason):
    first = forge.build([["setup", 11, 5]])
    second = forge.build([["setup", 10, 5]])
    for i in (1, 2):
        memory.observe(observation(i, "discovery" if i == 1 else "challenge", program=first))
    for i in (3, 4):
        memory.observe(observation(i, "discovery" if i == 3 else "challenge", program=second))
    assert memory.recommend(target()) == [first, second]
    withdrawn = json.loads(memory.render()["Recipes.json"])[1]["script"]
    memory.observe(observation(5, "monitor", candidate=bad, family_hash=row(3)["family_hash"]))
    assert memory.recommend(target()) == [first] and not memory.propose(target())
    assert withdrawn not in memory.render() and "已停用" in memory.render()["SKILL.md"]
    event = audit(memory)["events"][-1]
    assert event["rollback"] == [event["recipe"]] and event["reason"] == reason
    memory.observe(observation(6, "discovery"))
    assert memory.recommend(target()) == [first] and audit(memory)["seconds"] == 9


def test_unsafe_controls_are_billed_without_positive_or_negative_votes(memory):
    memory.observe(observation(1, "discovery", control=metrics(1,-11)))
    assert not memory.propose(target())
    memory.observe(observation(2))
    memory.observe(observation(3))
    assert memory.recommend(target()) == [row(2)["program"]]
    assert audit(memory)["events"][0]["reason"] == "unsafe_control"
    assert audit(memory)["seconds"] == 4.5


def test_invalid_observations_are_atomic_and_holdout_sources_are_never_used(memory):
    memory.observe(observation(1, "discovery"))
    before = memory.render()
    held = sha256(b"holdout").hexdigest()
    reserved = dict(source(3), family=held)
    for change in (dict(phase="unknown"), dict(seconds=0), dict(seconds=float("inf")), dict(project=False),
                   dict(proposal_sha256=ev.digest("drift")), dict(control_receipt=""), dict(development=[]),
                   dict(development=[reserved]), dict(family_hash=held), dict(program={"script":"exec"}),
                   dict(context="other"), dict(scope="bad"), dict(receipt=observation(1)["receipt"])):
        with pytest.raises(ValueError):
            memory.observe(dict(observation(2), **change))
        assert memory.render() == before
    for p in ({}, dict(target(),family_hash=held), dict(target(),context="unknown")):
        with pytest.raises(ValueError):
            memory.propose(p)
