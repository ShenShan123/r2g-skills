"""Synthetic paired observations exercise priors, not physical efficacy."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_forge as forge, harness_transfer28 as transfer, rsi_evidence as ev
from test_harness_promotion import metrics, row, source


@pytest.fixture
def split(tmp_path, monkeypatch):
    path = tmp_path/"split.json"
    path.write_text(json.dumps(dict(train=["train"], protected=["protected"], validation=["val"])))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", sha256(path.read_bytes()).hexdigest())
    return path


def target(i=100):
    r = row(i)
    return {k:r[k] for k in ("case", "family_hash", "origin", "context", "scope")}


def regression(i):
    return dict(row(i), candidate=metrics(i,-9))


SETUP = forge.build([["setup", 10, 5]])
OTHER = forge.build([["setup", 11, 5]])
BUFFER = forge.build([["buffer", 10]])


def test_frozen_and_learning_arms_share_seed_and_bill(split):
    base = transfer.Policy([row(1)],enabled=True,split=split)
    frozen, active = base.fork(enabled=False), base.fork(enabled=True)
    old = frozen.render()
    for policy in frozen,active:
        assert policy.observe(row(2))
        assert not policy.observe(row(2))
        assert policy.seen == 2 and policy.seed_seconds == policy.seconds == 1.5
        assert not json.loads(policy.render()["audit.json"])["promotion_authorized"]
    assert frozen.revision == base.revision != active.revision
    assert base.seen == 1 and base.seconds == 0
    new = frozen.render()
    assert [k for k in old if old[k]!=new[k]] == ["audit.json"]
    assert len(frozen.cards(target())) == 1 and len(active.cards(target())) == 2
    assert frozen.rank(target(),[BUFFER,SETUP]) == [BUFFER,SETUP]
    assert active.rank(target(),[BUFFER,SETUP]) == [SETUP,BUFFER]
    assert active.rank(target(),[BUFFER,OTHER]) == [BUFFER,OTHER]
    clone = active.fork()
    assert clone.render() == active.render()
    clone.observe(regression(3))
    assert clone.rank(target(),[BUFFER,SETUP]) == [BUFFER,SETUP]
    assert active.rank(target(),[BUFFER,SETUP]) == [SETUP,BUFFER]
    assert active.revision == transfer.Policy([row(1),row(2)],enabled=True,split=split).revision


def test_negative_sequence_tie_and_counterexample(split):
    policy = transfer.Policy([regression(1)],enabled=True,split=split,exact=False)
    pool = [SETUP,OTHER,BUFFER,SETUP]
    assert policy.rank(target(),pool) == pool
    policy.observe(dict(regression(2),program=OTHER))
    ranked = policy.rank(target(),pool)
    assert ranked == [BUFFER,SETUP,OTHER,SETUP] and ranked[1] is SETUP
    assert pool == [SETUP,OTHER,BUFFER,SETUP]
    assert json.loads(policy.render()["policy.json"])["rules"][0]["defer"] == {"setup":2}
    policy.observe(row(3))
    assert policy.rank(target(),pool) == pool
    assert not json.loads(policy.render()["policy.json"])["rules"][0]["defer"]


@pytest.mark.parametrize("relation",["case","family","file","folder","top","shared_report",
                                     "shared_gds","control_receipt","project"])
def test_related_evidence_never_supplies_two_votes(relation,split):
    a,b = row(1),row(2)
    if relation=="case":
        b["case"] = a["case"]
    elif relation=="family":
        b["family_hash"] = a["family_hash"]
    elif relation=="file":
        b["origin"]["files"] += a["origin"]["files"]
    elif relation=="folder":
        a["origin"]["folders"].append(b["family_hash"])
    elif relation=="top":
        b["origin"]["top"] = a["origin"]["top"]
    elif relation=="shared_report":
        a["candidate"]["report"] = b["control"]["report"]
    elif relation=="shared_gds":
        b["candidate"]["gds"] = a["control"]["gds"]
    else:
        a[relation] = b[relation] = ev.digest(relation)
    policy = transfer.Policy([a,b],enabled=True,split=split)
    assert len(policy.cards(target()))==1
    assert policy.rank(target(),[BUFFER,SETUP]) == [BUFFER,SETUP]
    assert policy.seed_seconds == 3


def test_alias_bridge_and_development_sources_mask_whole_cluster(split):
    a,b,c = row(1),row(2),regression(3)
    c["origin"]["files"] += a["origin"]["files"]
    c["origin"]["top"] = b["origin"]["top"]
    c["development"].append(source(17))
    policy = transfer.Policy([a,b],enabled=True,split=split)
    assert len(policy.cards(target()))==2
    policy.observe(c)
    card, = policy.cards(target())
    assert card["reason"] == "setup"
    assert card["revisit"] == ["setup_tns","setup_wns"]
    assert policy.cards(target(2)) == policy.cards(target(17)) == []
    assert policy.rank(target(),[SETUP,BUFFER]) == [SETUP,BUFFER]
    assert policy.rank(target(),[BUFFER,SETUP]) == [BUFFER,SETUP]


@pytest.mark.parametrize("k",["case","family_hash","folder","file","top","development","scope","context"])
def test_target_exclusion_applies_to_cards_and_rank(split,k):
    p = transfer.Policy([row(1),row(2)],enabled=True,split=split)
    t = target()
    if k in ("case","family_hash"):
        t[k] = row(2)[k]
    elif k=="folder":
        t["origin"]["folders"].append(row(2)["family_hash"])
    elif k=="file":
        t["origin"]["files"] = row(2)["origin"]["files"]
    elif k=="top":
        t["origin"]["top"] = row(2)["origin"]["top"]
    elif k=="development":
        t = target(1)
    elif k=="scope":
        t["scope"] = ev.digest("other")
    else:
        t["context"] = "timing_only|setup"
    assert len(p.cards(t)) == (0 if k in ("development","scope","context") else 1)
    assert p.rank(t,[BUFFER,SETUP]) == [BUFFER,SETUP]


def test_invalid_controls_and_missing_paid_attempts(split):
    policy = transfer.Policy([],enabled=True,split=split)
    for i in (1,2):
        policy.observe(dict(row(i),control=metrics(i,-11)))
    assert all(c["reason"]=="unsafe_control" for c in policy.cards(target()))
    assert policy.rank(target(),[SETUP,BUFFER]) == [SETUP,BUFFER]
    for i in (3,4):
        policy.observe(dict(row(i),candidate=None))
    assert policy.seconds==6 and policy.seen==4
    assert [r["reason"] for r in policy.cards(target())][-2:] == ["failed","failed"]
    assert policy.rank(target(),[SETUP,BUFFER]) == [BUFFER,SETUP]


@pytest.mark.parametrize("field",["seed","target","source","development"])
def test_protected_sources_are_never_visible(split,field):
    bad = row(5)
    if field=="development":
        bad["development"][0]["family"] = sha256(b"protected").hexdigest()
    elif field=="source":
        bad["origin"]["folders"].append(sha256(b"val").hexdigest())
    else:
        bad["family_hash"] = sha256(b"train").hexdigest()
    policy = transfer.Policy([],enabled=False,split=split)
    with pytest.raises(ValueError,match="reserved"):
        if field=="seed":
            transfer.Policy([bad],enabled=True,split=split)
        elif field=="target":
            policy.cards(bad)
        else:
            policy.observe(bad)
    assert policy.seconds==policy.seen==0


def test_isolation_and_content_addressing(split):
    current = row(1)
    policy = transfer.Policy([current],enabled=True,split=split)
    before = policy.render()
    current["program"]["steps"].clear()
    c = policy.cards(target())[0]
    assert set(c) == {"case","context","scope","features","reason","revisit","program","seconds"}
    assert c["program"] == SETUP
    c["features"]["setup_wns"] = 0
    c["program"]["steps"].clear()
    assert policy.render() == before
    invalid = [dict(row(1),seconds=3),dict(row(2),context="UM"),
               dict(row(2),development=[]),dict(row(2),seconds=False),
               dict(row(2),proposal_sha256=ev.digest("mismatch")),dict(row(2),phase="unknown"),
               dict(row(2),seconds=float("nan")),dict(row(2),origin={}),dict(row(2),program={})]
    for item in invalid:
        with pytest.raises(ValueError):
            policy.observe(deepcopy(item))
        assert before == policy.render()
    with pytest.raises(ValueError):
        policy.rank(target(),[SETUP,forge.build([["buffer",10]])|{"script":"untrusted"}])
