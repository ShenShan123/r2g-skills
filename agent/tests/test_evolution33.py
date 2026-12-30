"""Offline replay unit tests. No editor, EDA service, or user database."""
from copy import deepcopy
import json

import pytest

from r2g_agent import harness_evolution33 as r

scope = r.ev.digest("environment")
ref = r.ev.digest("light")
model = "frozen@" + r.ev.digest("weights")


def source(n):
    return dict(case=f"C{n:05d}", family=r.ev.digest(["family", n]),
                origin=dict(top=r.ev.digest(["top", n]), folders=[], files=[r.ev.digest(["file", n])]))


def draft(kind="guide", identity=model):
    train = [source(n) for n in range(3)]
    labels = [t["case"] for t in train]
    data = {"guide":[dict(features=[n]*10,eligible=False) for n in range(3)],
            "recipe":dict(feature="drc",op="gt",value=.5,training=labels,examples=labels),
            "script":{"both":r.forge.build([["buffer",10],["setup",10,1]])}}
    return r.propose(kind,data[kind],train,scope=scope,model=identity,parent=ref)


def review(d, **kwargs):
    return r.Review(d, expected=d["version"], reference=ref, **dict(dict(training_s=1),**kwargs))


def put(journal, n, *, src=None, **kw):
    record = dict(receipt=r.ev.digest(n),model=model,scope=scope,
                  old=1,new=1,seconds_old=15.,seconds_new=13.)
    journal.record(src or source(n), **dict(record, **kw))


def view(journal):
    return journal.verdict(model=model, scope=scope)


@pytest.mark.parametrize("layer", ["guide", "recipe", "script"])
def test_draft_is_pinned_and_reviewable(layer):
    d = draft(layer)
    r.verify(json.loads(json.dumps(d)), d["version"])
    assert not d["promotion_authorized"]
    d["files"][next(iter(d["files"]))] += "unauthorized"
    with pytest.raises(ValueError):
        r.verify(d,d["version"])


@pytest.mark.parametrize("field", ["scope","parent","version","model","training","promotion_authorized"])
def test_changed_lineage(field):
    d = draft()
    expected = d["version"]
    d[field] = {"training":[source(1),source(5),source(6)], "promotion_authorized":True}.get(field, r.ev.digest(42))
    with pytest.raises(ValueError):
        r.verify(d,expected)


@pytest.mark.parametrize("kind,data",[
    ("script",{"both":{"schema":"r2g-eco-1","steps":[["exec","abc"]]}}),
    ("script",{"../both":r.previous.growth.LIGHT}),
    ("script",{"both":{"schema":"r2g-eco-1","steps":[["setup",True,10],["legalize"],["estimate"]]}}),
    ("guide",[dict(features=["instructions"]*10,eligible=True)]),
    ("guide",[dict(features=[4]*10,eligible=1)]),
    ("recipe",dict(feature="score",op="gt",value=.5,training=["C00000"],examples=[])),
])
def test_avoid_freeform_content(kind,data):
    with pytest.raises(ValueError):
        r.propose(kind,data,[source(0)],scope=scope,model=model,parent=ref)


@pytest.mark.parametrize("field", ["case","family","files","top","folder"])
def test_no_reuse_even_with_renaming(field):
    a, b = source(0), source(4)
    if field in ("family","case"):
        b[field] = a[field]
    elif field == "folder":
        b["origin"]["folders"] = [a["family"]]
    else:
        b["origin"][field] = a["origin"][field]
    with pytest.raises(ValueError,match="recycled"):
        put(review(draft()),4,src=b)


def test_receipt_and_source_must_be_new():
    j = review(draft())
    put(j,4)
    with pytest.raises(ValueError):
        put(j,4,src=source(5))
    with pytest.raises(ValueError):
        put(j,5,src=source(4))
    assert len(view(j)["pairs"]) == 1


def test_one_loss_immediately_revokes_review():
    j = review(draft())
    for i in range(3,6):
        put(j,i)
    before = view(j)
    assert before["status"] == "review" and before["cost"]["net_if_buying_examples_s"] == 5
    assert before["selected"] == ref and not before["promotion_authorized"]
    put(j,6,new=0,seconds_new=0)
    after = view(j)
    assert after["status"] == "withdrawn" and after["lost"] == ["C00006"]
    assert after["selected"] == ref and not after["promotion_authorized"]
    after["pairs"].clear()
    assert len(view(j)["pairs"]) == 4


def test_information_cost_reverses_apparent_savings():
    j = review(draft(),training_s=7.,reference_s=.5,proposal_s=1.)
    for n in range(3,6):
        put(j,n)
    v = view(j)
    assert v["status"] == "defer" and v["reasons"] == ["cost_not_recovered"]
    assert v["cost"]["marginal_saved_s"] == 5.5 and v["cost"]["net_if_buying_examples_s"] == -1.5


def test_more_cases_do_not_rescue_unversioned_model():
    j = review(draft(identity="default"))
    for n in range(3,10):
        put(j,n,model="default")
    v = j.verdict(model="default",scope=scope)
    assert v["status"] == "defer" and "unversioned_model" in v["reasons"]


@pytest.mark.parametrize("field", ["scope","model"])
def test_model_or_environment_upgrade_needs_fresh_validation(field):
    j = review(draft())
    for n in range(3,6):
        put(j,n)
    options = dict(scope=scope,model=model)
    options[field] = r.ev.digest("other model")
    v = j.verdict(**options)
    assert v["status"] == "revalidate" and v["verified_votes"] == 0
    with pytest.raises(ValueError):
        put(j,7,**options)


@pytest.mark.parametrize("field,value",[
    ("old",.3), ("new",True), ("seconds_new",0.), ("seconds_old",float("nan")),
    ("seconds_old",float("inf")), ("receipt",""), ("seconds_new",-1)
])
def test_bad_cost_or_credit(field,value):
    with pytest.raises(ValueError):
        put(review(draft()),8,**{field:value})


def test_script_on_confirmed_worsening_gets_new_unverified_child():
    d = draft("script")
    j = review(d)
    for n in range(3,5):
        put(j,n,condition="both",old=.5,new=.6,hazards=["setup_wns"])
    before = view(j)
    assert before["status"] == "withdrawn" and not before["ahead"] and not before["lost"]
    child = r.script_successor(d,j,expected=d["version"],tried=[])
    assert child["parent"] == d["version"] and child["version"] != d["version"]
    assert len(child["training"]) == 5
    assert "repair_tns 100" in child["files"]["both.tcl"]
    assert "repair_design" not in child["files"]["both.tcl"]
    # A retired measurement may inform the next version but cannot vote for it.
    with pytest.raises(ValueError,match="recycled"):
        put(review(child),4,condition="both")
    distinct = r.script_successor(d,j,expected=d["version"],tried=list(child["payload"].values()))
    assert "repair_tns 75" in distinct["files"]["both.tcl"]


def test_timeout_does_not_teach_a_timing_rule():
    d = draft("script")
    j = review(d)
    for n in (3,4):
        put(j,n,condition="both",old=.2,new=.2,seconds_new=240,hazards=["timeout"])
    assert r.script_successor(d,j,expected=d["version"],tried=[]) is None
    assert view(j)["cost"]["proposal_s"] == 480


def test_sparse_script_never_absorbs_evidence_from_other_conditions():
    d = draft("script")
    payload = dict(d["payload"],tns_only=r.forge.build([["setup",1,20]]))
    j = review(r.propose("script",payload,d["training"],scope=scope,model=model,parent=ref))
    for n in (3,4,5):
        put(j,n,condition="both")
    assert view(j)["reasons"] == ["sparse_script_coverage"]


def test_plain_reference_without_positive_examples_is_inconclusive():
    j = review(draft())
    for n in range(4,11):
        put(j,n,old=0,new=0,seconds_new=0)
    assert view(j)["reasons"] == ["insufficient_support"]


def budget(draft, **changes):
    options = dict(expected=draft["version"], model=model, scope=scope, pool=[source(i) for i in range(3,15)],
                   budget_s=40, per_pair_s=10, learning_s=5, max_saving_s=6)
    return r.trial_budget(draft,**dict(options,**changes))


def test_confirmations_do_not_pay_for_themselves():
    d = draft()
    ok = budget(d)
    assert ok["feasible"] and ok["reserve_s"] == 30 and ok["optimistic_s"] == 54
    assert not ok["promotion_authorized"]
    assert budget(d,budget_s=34)["reasons"] == ["budget"]
    assert budget(d,max_saving_s=3)["reasons"] == ["no_payback"]
    assert budget(d,model="next")["reasons"] == ["model_or_scope"]
    assert "too_few_families" in budget(d,pool=[])["reasons"]
    with pytest.raises(ValueError):
        budget(d,pool=[source(0)])


def test_challenge_becomes_training_only_for_child():
    d = draft()
    j = review(d)
    put(j,4,new=0)
    child = r.propose("guide",d["payload"]+[dict(features=[4]*10,eligible=True)],
                      d["training"]+[source(4)],scope=scope,model=model,parent=d["version"])
    assert child["parent"] == d["version"]
    with pytest.raises(ValueError):
        budget(child,pool=[source(4)])
    assert view(j)["verified_votes"] == 0
