"""Authenticated synthetic paid outcomes and editor interoperability for Round 31."""
from copy import deepcopy
from math import fsum
import json

import pytest

from r2g_agent import (harness_editor31 as editor, harness_growth31 as growth,
                       harness_lab as lab, rsi_evidence as ev)
from test_conditions30 import case
from test_forge27 import lab_db
from test_rescue29 import _seal
from tools.rsi_editor_model31 import infer


@pytest.fixture
def panel(lab_db):
    split,_,items=lab_db
    ledger=growth.Ledger(split)
    rows=[case(p,kind="light",score=-40 if i>=3 else -150,extra={"setup_tns":-180+10*i})
          for i,(p,_) in enumerate(items)]
    return ledger,rows


def complete(panel):
    ledger,rows=panel
    for row in rows:
        ledger.record(*row)
    return ledger


def sample(x,*,gain=0.,seconds=10.,reason=None):
    features={k:0 for k in editor.FEATURES}
    features["tns_delta"]=x
    return dict(features=features,gain=gain,seconds=seconds,
                reason=reason or ("improved" if gain else "setup"))


def test_features_use_original_and_metal_control_only(panel):
    _,((p,ct,_),*_)=panel
    root=lab.baseline(p)
    m=ct["metrics"]
    f=growth.features(p,ct)
    assert set(f)==editor.FEATURES
    assert f["drc_violations"]==root["drc_violations"]>m["drc_violations"]
    for k in ("tns","wns"):
        assert f[k+"_delta"]==pytest.approx(m["setup_"+k]-root["setup_"+k])
    assert f["endpoints_delta"]==m["setup_violating_endpoints"]-root["setup_violating_endpoints"]
    assert f["tns_per_endpoint"]==pytest.approx(m["setup_tns"]/m["setup_violating_endpoints"])
    original=deepcopy(f)
    p["slots"][0]["unpaid"]="must never be consumed"
    assert growth.features(p,ct)==original


def test_match_boundary_and_direction():
    values=sample(-.2)["features"]
    cond=dict(feature="tns_delta",op="<=",value=-.2)
    assert growth.match(cond,values)
    assert not growth.match(dict(cond,op=">"),values)
    assert growth.match(dict(cond,op=">",value=-.21),values)
    assert not growth.match(dict(cond,value=-.21),values)


@pytest.mark.parametrize("patch",[dict(op="<"),dict(feature="gain"),dict(value=True),
                                  dict(value=float("nan")),dict(value=float("inf"))])
def test_unknown_or_future_features_rejected(patch):
    cond=dict(feature="tns_delta",op="<=",value=-.2)
    with pytest.raises(ValueError):
        growth.match(dict(cond,**patch),sample(0)["features"])


def test_fit_requires_independent_evidence_and_has_no_order_bias(panel):
    ledger,rows=panel
    assert ledger.fit() is None and ledger.tasks()=={}
    for i,row in enumerate(rows):
        ledger.record(*row)
        if i<4:
            assert ledger.fit() is None
    fit=ledger.fit()
    assert fit and fit==growth._fit(list(reversed(ledger.rows)))
    assert [growth.match(fit,r["features"]) for r in ledger.rows]==[True,True,True,False,False]
    assert all(r["gain"]>0 for r in ledger.rows[3:])
    assert all(r["gain"]==0 for r in ledger.rows[:3])


def test_fit_rejects_contaminated_or_constant_split():
    # Neither side can exclude three attempts without suppressing a win.
    assert growth._fit([sample(x,gain=.5 if x in (1,5) else 0) for x in range(7)]) is None
    assert growth._fit([sample(0,gain=.5 if i<2 else 0) for i in range(7)]) is None


def test_measured_cost_preferred_over_number_of_rejections():
    rows=[sample(x,seconds=100. if x<3 else 10.,gain=.1 if x in (3,4) else 0)
          for x in range(9)]
    assert growth._fit(rows)==dict(feature="tns_delta",op="<=",value=2.5)
    rows[8]["seconds"]=300
    assert growth._fit(rows)==dict(feature="tns_delta",op=">",value=4.5)


@pytest.mark.parametrize("reason",["failed","timeout","unchanged_proof"])
def test_site_failure_not_a_physical_negative(reason):
    rows=[sample(x,gain=.4 if x>=3 else 0) for x in range(5)]
    assert growth._fit(rows)
    rows[0].update(reason=reason,seconds=240)
    assert growth._fit(rows) is None


@pytest.mark.parametrize("score,seconds,reason",[(None,31,"failed"),(-40,241,"timeout"),(-40,240,"improved")])
def test_cost_preserved_even_if_measurement_missing_or_late(panel,score,seconds,reason):
    ledger,((p,_,_),*_)=panel
    p,ct,trial=case(p,kind="light",score=score)
    ledger.record(p,ct,_seal(trial,seconds=seconds))
    row,=ledger.rows
    assert row["seconds"]==seconds and row["reason"]==reason
    assert (row["gain"]>0)==(reason=="improved")
    stats=ledger.tasks()[row["condition"]]["stats"]["light"]
    assert stats["seconds"]==seconds and stats["n"]==1
    assert stats["wins"]==int(reason=="improved")
    assert stats["losses"]==({} if reason=="improved" else {reason:1})


def test_ledger_tasks_redacted_and_raw_billing_not_repeated(panel):
    ledger=complete(panel)
    tasks=ledger.tasks()
    assert "learned" in tasks
    assert tasks["learned"]["condition"]==ledger.fit()
    assert tasks["learned"]["stats"]["light"]["n"]==3
    rows=ledger.rows
    cost=fsum(row["seconds"] for row in rows)
    assert cost==fsum(task["stats"]["light"]["seconds"] for key,task in tasks.items() if key!="learned")
    # A cut and a symptom may describe the same already paid design.
    assert fsum(task["stats"]["light"]["seconds"] for task in tasks.values())>cost
    for task in tasks.values():
        serial=json.dumps(task)+editor.prompt(task)
        for r in rows:
            assert all(r[k] not in serial for k in ("case","receipt","control"))
        code=iter("WKS02050E")
        receipt=infer(task,"stub",lambda _: (75,lambda choices:next(code,"")))
        edit=editor.accept(task,receipt,model="stub")
        assert edit["route"]=="skip" and edit["promotion_authorized"] is False
        assert edit["condition"]==task["condition"]


def test_caller_cannot_edit_history_after_feedback(panel):
    ledger,rows=panel
    p,ct,r=rows[0]
    ledger.record(p,ct,r)
    original=ledger.rows
    external=ledger.rows
    external[0]["features"]["tns_delta"]=9999
    external[0]["source"]["case"]="changed"
    external.clear()
    p["origin"].clear()
    ct["metrics"]["setup_tns"]=0
    r["seconds"]=0
    assert ledger.rows==original


def test_no_duplicate_or_second_vote_from_same_case(panel):
    ledger,((p,ct,r),*_)=panel
    ledger.record(p,ct,r)
    for changed in (r,_seal(r,id="another")):
        with pytest.raises(ValueError):
            ledger.record(p,ct,changed)
    assert len(ledger.rows)==1


@pytest.mark.parametrize("change",["family","origin","case","scope"])
def test_alias_or_wrong_scope_rejected_before_purchase(panel,change):
    ledger,(a,b,*_)=panel
    ledger.record(*a)
    p,ct,_=b
    key="family_hash" if change=="family" else change
    p=deepcopy(p)
    p[key]=ev.digest("another platform") if change=="scope" else a[0][key]
    p,ct,_=case(p,kind="light")
    with pytest.raises(ValueError,match="independent|incompatible"):
        ledger.independent(p,ct)
    assert len(ledger.rows)==1


@pytest.mark.parametrize("change",["tamper_cost","tamper_control","wrong_program","safe_control",
                                   "reserved_id","mismatched_parent","wrong_design"])
def test_bad_trial_is_atomic(panel,change):
    ledger,((p,ct,r),other,*_)=panel
    if change=="tamper_cost":
        r["seconds"]-=1
    elif change=="tamper_control":
        ct["seconds"]+=10
    elif change=="wrong_program":
        p,ct,r=case(p,kind="default")
    elif change=="safe_control":
        p,ct,r=case(p,"safe",kind="light")
    elif change=="reserved_id":
        r=_seal(r,id="original")
    elif change=="mismatched_parent":
        r=_seal(r,control=other[1]["receipt"])
    else:
        r=other[2]
    with pytest.raises(ValueError):
        ledger.record(p,ct,r)
    assert ledger.rows==[] and ledger.scope is None


def test_intervention_payload_is_validated_beyond_label(panel):
    ledger,((p,ct,trial),*_)=panel
    forged=deepcopy(trial["program"])
    forged["steps"][0][1]=True
    # Python equality alone would accept True in place of margin 1.
    assert forged==growth.LIGHT
    with pytest.raises(ValueError):
        ledger.record(p,ct,_seal(trial,program=forged))
    assert not ledger.rows


def test_each_symptom_carries_only_its_own_paid_measurements(panel):
    ledger,rows=panel
    symptoms=("tns_only","wns_only","both","endpoints")
    for i,(p,_,_) in enumerate(rows[:4]):
        p,ct,trial=case(p,symptoms[i],kind="light",score=-40)
        ledger.record(p,ct,_seal(trial,seconds=30+i))
    groups=ledger.tasks()
    assert set(groups)==set(symptoms)
    for i,label in enumerate(symptoms):
        q=groups[label]
        assert q["condition"]==label
        assert q["stats"]["light"]["seconds"]==30+i
        assert q["stats"]["light"]["wins"]==q["stats"]["light"]["n"]==1


@pytest.mark.parametrize("field",["project","control_gds","control_report",
                                  "trial_gds","trial_report","trial_to_root","root_to_control"])
def test_distinct_sources_cannot_reuse_physical_evidence(panel,field):
    ledger,(first,second,*_)=panel
    ledger.record(*first)
    before=ledger.rows
    source,control,trial=first
    p,ct,r=deepcopy(second)
    if field=="project":
        p["receipt"]=source["receipt"]
        p,ct,r=case(p,kind="light")
    elif field=="trial_to_root":
        p["baseline"]["report"]=trial["metrics"]["report"]
    elif field.startswith("trial_"):
        key=field.removeprefix("trial_")
        r=_seal(r,metrics=dict(r["metrics"],**{key:trial["metrics"][key]}))
    else:
        key="gds" if field=="root_to_control" else field.removeprefix("control_")
        ref=source["baseline"][key] if field=="root_to_control" else control["metrics"][key]
        ct=_seal(ct,metrics=dict(ct["metrics"],**{key:ref}))
        r=_seal(r,control=ct["receipt"])
    if field not in ("trial_gds","trial_report"):
        with pytest.raises(ValueError):
            ledger.independent(p,ct)
    with pytest.raises(ValueError):
        ledger.record(p,ct,r)
    assert ledger.rows==before
