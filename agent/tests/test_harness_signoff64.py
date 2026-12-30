"""R64 prefix accounting and ordinary worker integration. External tools are simulated."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from r2g_agent import harness_signoff64 as s, harness_structural55 as h, pipeline, rsi_evidence as ev
import test_harness_structure55_58 as fixtures
from test_harness_structure55_58 import design


FIRST, LEADER = s.KEYS


def context(i, **changes):
    return dict(dict(family="family"+str(i), rtl=[ev.digest(["rtl",i])], area=30.,
                     delay=.16, drc=False, hold=False), **changes)


def trial(i, key=FIRST, status="screened", *, cpu=300., gain=.2):
    paid = dict(status=status, gain=gain if status=="accepted" else 0. if status=="rejected" else None,
                closed=False if status in s.SIGNED else None, cpu_s=cpu, receipt=ev.digest([i,key]))
    return dict(context=context(i), paid={key:paid})


def skipped(i):
    return dict(context=context(i),paid={})


def dry():
    return [trial(i,s.KEYS[i%2]) for i in range(4)]


def test_context_uses_only_normalized_family_rtl_and_parent_features(design):
    m=design.parent["metrics"]
    hashes=[ev.digest(i) for i in (2,1,2)]
    ctx=s.context(" FAM-ily_3",hashes,m,125.)
    assert ctx==context(3,rtl=sorted(set(hashes)))
    for family,files,metrics,period in [
        ("...",hashes,m,125),("ok",[],m,125),("ok",["not-a-digest"],m,125),
        ("ok",hashes,m,0),("ok",hashes,dict(m,lvs="failed"),125),
        ("ok",hashes,dict(m,setup_tns=0.,setup_wns=0.,setup_violating_endpoints=0),125)]:
        with pytest.raises(ValueError):
            s.context(family,files,metrics,period)


def test_separate_signoff_reach_conditional_gain_and_paid_cost():
    prefix=[trial(0,status="accepted",cpu=90),trial(1,status="rejected",cpu=120),
            trial(2,cpu=30),trial(3,status="failed",cpu=45),skipped(4)]
    before=deepcopy(prefix)
    d=s.choose(context(5),prefix)
    assert prefix==before and d["prefix"]==ev.digest(prefix)
    assert (d["reason"],d["key"],d["matched"],d["history"])==("cold",LEADER,3,5)
    a=d["estimates"][FIRST]
    assert (a["valid"],a["signed"])==(3,2)
    assert a["reach"]==pytest.approx(3/5)
    assert a["conditional_gain"]==pytest.approx((.25+.2)/3)
    # Four purchases, three usable observations. Tool failures add cost,
    # never a measurement that would dilute the effective cost denominator.
    assert a["cost_cpu_s"]==pytest.approx((30+90+120+30+45)/4)
    assert a["priority"]==pytest.approx(a["reach"]*a["conditional_gain"]/a["cost_cpu_s"])
    assert d["estimates"][LEADER]["signed"]==0


def test_ranks_by_gain_per_paid_cost_and_no_lookahead():
    assert s.choose(context(99),[])["key"]==FIRST
    first=trial(1,status="accepted",cpu=200)
    both=deepcopy(first)
    both["paid"].update(trial(1,LEADER,"accepted",cpu=200)["paid"])
    assert s.choose(context(99),[both])["key"]==FIRST
    both["paid"][LEADER]["cpu_s"]=70
    d=s.choose(context(99),[both])
    assert (d["key"],d["reason"])==(LEADER,"rank")
    assert s.choose(context(99),[first])["prefix"]==ev.digest([first])
    both["paid"][LEADER]["gain"]=.01
    both["paid"][LEADER]["cpu_s"]=200
    assert s.choose(context(99),[both])["key"]==FIRST


def test_cold_start_does_not_force_repurchase_of_a_failed_action():
    first=trial(0,FIRST,"failed",cpu=3600)
    d=s.choose(context(1),[first])
    assert (d["key"],d["reason"])==(LEADER,"cold")
    assert d["estimates"][FIRST]["paid"]==1 and not d["estimates"][FIRST]["valid"]
    good=trial(1,LEADER,"accepted",cpu=120)
    d=s.choose(context(2),[first,good])
    assert d["key"]==LEADER and d["reason"]!="cold"
    assert d["estimates"][FIRST]["signed"]==0


def test_outage_pauses_two_requests_then_retries_and_recovers():
    p=[trial(i,s.KEYS[i%2],"failed") for i in range(3)]
    assert s.choose(context(3),p[:2])["key"] in s.KEYS
    assert s.choose(context(3),p,pause=False)["key"] in s.KEYS
    for i in (3,4):
        d=s.choose(context(i),p)
        assert d["key"] is None and d["reason"]=="unavailable"
        assert d["matched"]==0 and not any(x["signed"] for x in d["estimates"].values())
        p.append(skipped(i))
    retry=s.choose(context(5),p)
    assert retry["key"] in s.KEYS
    p.append(trial(5,retry["key"],"accepted"))
    assert s.choose(context(6),p)["key"] in s.KEYS


def test_failed_sibling_does_not_turn_a_valid_measurement_into_an_outage():
    p=[trial(i,s.KEYS[i%2],"failed") for i in range(3)]
    p[0]["paid"].update(trial(0,LEADER,"rejected")["paid"])
    d=s.choose(context(3),p)
    assert d["key"] in s.KEYS and d["matched"]==1


@pytest.mark.parametrize("working,broken",[(FIRST,LEADER),(LEADER,FIRST)])
def test_cheap_crashes_never_raise_priority_or_starve_the_working_arm(working,broken):
    p=[trial(0,working,"accepted",cpu=1200)]
    p[0]["context"]["area"]=500.
    target=context(99,area=500.)
    start=s.choose(target,p)["estimates"][broken]
    for i in (1,2,3):
        failed=trial(i,broken,"failed",cpu=2.)
        failed["context"]["area"]=500.
        p.append(failed)
        d=s.choose(target,p)
        a=d["estimates"][broken]
        assert a["cost_cpu_s"]==500.+i*2 and a["priority"]<start["priority"]
        assert a["valid"]==a["signed"]==0 and a["paid"]==i
        if i>=2:
            assert d["key"]==working
            assert s.choose(target,p,pause=False)["key"]==broken
        start=a


def test_outage_retry_still_skips_the_twice_failed_action():
    p=[trial(0,FIRST,"failed",cpu=1200),trial(1,LEADER,"failed",cpu=2),
       trial(2,LEADER,"failed",cpu=2)]
    assert s.choose(context(3),p)["reason"]=="unavailable"
    p.extend([skipped(3),skipped(4)])
    assert s.choose(context(5),p)["key"]==FIRST
    assert s.choose(context(5),p,pause=False)["key"]==LEADER


@pytest.mark.parametrize("drc,score,closed,ok",[
    (False,.55,True,True),(False,.001,True,False),(False,.550001,False,False),
    (True,1.,True,True),(True,.55,True,False),(True,.45,False,True),(True,.449999,False,False)])
def test_signed_gain_is_compatible_with_r55_drc_and_timing_weights(drc,score,closed,ok):
    r=trial(0,status="accepted",gain=score)
    r["context"]["drc"]=drc
    r["paid"][FIRST]["closed"]=closed
    if ok:
        s.validate([r])
    else:
        with pytest.raises(ValueError):
            s.validate([r])


@pytest.mark.parametrize("status",["failed","screened"])
@pytest.mark.parametrize("bad",[dict(gain=0.),dict(closed=False),dict(closed=True,gain=.55),
                                dict(signed=True),dict(gain=.05)])
def test_unverified_outcome_never_gets_a_quality_label(status,bad):
    r=trial(1,status=status)
    r["paid"][FIRST].update(bad)
    with pytest.raises(ValueError):
        s.validate([r])


@pytest.mark.parametrize("changes",[
    dict(status="eligible"),dict(status="closed"),dict(closed=0),dict(closed=None),dict(gain=0.),
    dict(gain=True),dict(gain=-.1),dict(gain=float("nan")),dict(gain=1.01),dict(cpu_s=0),
    dict(cpu_s=float("inf")),dict(cpu_s=True),dict(cpu_s=1.e-320),dict(receipt="f"*63),dict(receipt="A"*64),
    dict(status="rejected",gain=.1),dict(status="rejected",closed=True,gain=0.),
    dict(status="rejected",gain=False),dict(extra="unpaid")])
def test_invalid_signed_records(changes):
    r=trial(0,status="accepted")
    r["paid"][FIRST].update(changes)
    with pytest.raises(ValueError):
        s.choose(context(1),[r])


@pytest.mark.parametrize("changes",[
    dict(family="duplicate-id"),dict(family=None),dict(rtl=[]),dict(rtl=["x"]),
    dict(rtl=["a"*64]*2),dict(rtl=["b"*64,"a"*64]),dict(area=True),
    dict(area=0),dict(area=1.e-320),dict(delay=float("inf")),dict(delay=-1.),dict(drc=0),dict(hold=None),
    dict(target_gain=1)])
def test_malformed_context_on_either_side(changes):
    bad=context(0,**changes)
    with pytest.raises(ValueError):
        s.choose(bad,[])
    with pytest.raises(ValueError):
        s.choose(context(1),[dict(trial(0),context=bad)])


def test_malformed_prefix_and_receipt_reuse():
    row=trial(1)
    other=trial(2,LEADER)
    other["paid"][LEADER]["receipt"]=row["paid"][FIRST]["receipt"]
    for bad in ([row,other], [dict(row,extra=0)], [dict(row,paid=[])],
                [dict(row,paid={"oracle":{}})], (row,), [None], [row]*2049):
        with pytest.raises(ValueError):
            s.validate(bad)
    with pytest.raises(ValueError):
        s.choose(context(3),[],pause=1)


@pytest.mark.parametrize("kind",["family","shared_rtl"])
def test_no_family_or_source_leakage_even_from_explicit_passes(kind):
    r=skipped(1)
    x=context(2)
    if kind=="family":
        x["family"]=r["context"]["family"]
    else:
        x["rtl"]=sorted(x["rtl"]+r["context"]["rtl"])
    with pytest.raises(ValueError):
        s.validate([r,dict(trial(2),context=x)])
    with pytest.raises(ValueError):
        s.choose(x,[r])


def test_pause_two_similar_requests_then_pay_for_sentinel_and_resume_on_gain():
    p=dry()
    assert s.choose(context(4),p,pause=False)["reason"]=="rank"
    d=s.choose(context(4),p)
    assert d["key"] is None and d["reason"]=="pause"
    assert all(x["signed"]==0 for x in d["estimates"].values())
    p.extend([skipped(4),dict(skipped(5),context=context(5,hold=True))])
    assert s.choose(context(6),p)["reason"]=="pause"
    p.append(skipped(6))
    sentinel=s.choose(context(7),p)
    assert sentinel["reason"]=="sentinel" and sentinel["key"] in s.KEYS
    assert sentinel["matched"]==4
    p.append(trial(7,sentinel["key"],"accepted"))
    assert s.choose(context(8),p)["reason"]=="rank"


@pytest.mark.parametrize("changes",[
    dict(hold=True),dict(drc=True),dict(area=60.001),dict(area=14.99),dict(delay=.30001)])
def test_new_context_can_still_buy_after_a_dry_prefix(changes):
    d=s.choose(context(99,**changes),dry())
    assert d["matched"]==0 and d["key"] in s.KEYS


def test_pause_thresholds_require_coverage_valid_evidence_and_paid_cost():
    assert s.choose(context(8,area=60,delay=.3),dry())["reason"]=="pause"
    for last in (trial(3,FIRST),trial(3,LEADER,status="failed",cpu=1.e5),
                 trial(3,LEADER,cpu=299.99),trial(3,LEADER,"accepted"),skipped(3)):
        d=s.choose(context(8),dry()[:3]+[last])
        assert d["reason"]!="pause" and d["key"] in s.KEYS


def profile(design,history=None):
    key=ev.digest(sorted(set(design.parent["rtl"].values())))
    return dict(schema=s.SCHEMA,targets={key:"target"},history=[trial(0)] if history is None else history)


def env(design, obj, **changes):
    path=design.path.parent/"signoff64.json"
    fixtures.put(path,obj)
    return fixtures.environment(**dict(dict(KEY="signoff64",PINS="both",PROFILE=str(path),
                                            DIGEST=ev.digest(obj)),**changes))


@pytest.mark.parametrize("bad",["schema","method","empty","target","family","history","duplicate",
                                "symlink","relative","digest","oversize","pins","mixed"])
def test_bad_profile_or_operator_rejected_before_start(design,bad):
    obj=profile(design)
    if bad=="schema":obj["schema"]="unsupported"
    if bad=="method":obj["command"]="other"
    if bad=="empty":obj["targets"]={}
    if bad=="target":obj["targets"]={"bad":"target"}
    if bad=="family":obj["targets"]={ev.digest(0):"target!"}
    if bad=="history":obj["history"][0]["paid"][FIRST]["closed"]=False
    opts=env(design,obj)
    src=Path(opts["R2G_STRUCTURAL_PROFILE"])
    if bad=="duplicate":
        src.write_text('{"schema":'+json.dumps(s.SCHEMA)+','+src.read_text()[1:])
    if bad=="symlink":
        alias=src.with_name("linked")
        alias.symlink_to(src)
        opts["R2G_STRUCTURAL_PROFILE"]=str(alias)
    if bad=="relative":opts["R2G_STRUCTURAL_PROFILE"]=src.name
    if bad=="digest":opts["R2G_STRUCTURAL_DIGEST"]=ev.digest({})
    if bad=="oversize":
        with src.open("ab") as f:
            f.truncate(8*1024**2+1)
    if bad=="pins":opts["R2G_STRUCTURAL_PINS"]="xor"
    if bad=="mixed":opts.update(R2G_RSI_MODE="auto",R2G_STRUCTURAL_SCOPE="registered_mixed")
    with pytest.raises(ValueError):
        h.operator(opts)


@pytest.mark.parametrize("bad",["switch_action","new_parent","wrong_pins","foreign_action"])
def test_selection_is_bound_to_the_original_layout_and_paired_pins(design,monkeypatch,bad):
    opts=h.operator(env(design,profile(design)))
    record={}
    key=s.select(design.path,opts,record)
    assert key==LEADER and record["signoff64"]["source"]==ev.digest(design.parent)
    monkeypatch.setattr(h.port,"invoke",lambda *_:pytest.fail("purchased invalid arm"))
    if bad=="new_parent":
        design.parent["run"]="unexpected"
    if bad=="foreign_action":
        key=record["signoff64"]["key"]=h.STATIC[0]
    with pytest.raises(ValueError):
        h.execute(None,"jid","top",design.path,record=record,deadline=time.monotonic()+100,
                  key=FIRST if bad=="switch_action" else key,pins="xor" if bad=="wrong_pins" else "both")


@pytest.mark.parametrize("mode",["shadow","apply","screen","pause","changed","unknown","family",
                                 "same_file","no_setup","unsigned","clock"])
def test_ordinary_worker_uses_pinned_profile_and_never_commits_unaudited_result(
        design,monkeypatch,mode):
    obj=profile(design,dry() if mode=="pause" else None)
    if mode=="unknown":obj["targets"]={ev.digest("other"):"target"}
    if mode=="family":obj["history"][0]["context"]["family"]="target"
    if mode=="same_file":obj["history"][0]["context"]["rtl"]=list(design.parent["rtl"].values())
    if mode=="no_setup":
        design.parent["metrics"].update(setup_tns=0.,setup_wns=0.,setup_violating_endpoints=0)
    if mode=="unsigned":
        def reject(*args):
            raise ValueError("missing parent signature")
        monkeypatch.setattr(h.port.branch,"_signed",reject)
    if mode=="clock":
        (design.path/"constraints/constraint.sdc").write_text("set _per 150\n")
    variables=env(design,obj,MODE="shadow" if mode=="shadow" else "apply")
    for k,v in variables.items():monkeypatch.setenv(k,v)
    monkeypatch.delenv("R2G_REQUIRE_ACYCLIC_SYNTH",raising=False)
    records,claims,ordinary=[],[],[]
    def update(*args,**kw):
        if "structural55" in kw.get("detail",{}):records.append(kw["detail"])
    def claim(*args):
        claims.append(args)
        return True
    store=SimpleNamespace(job=lambda *_:{},set_design=update,event=lambda *_:None,
                          claim_structural55=claim)
    fake,calls=fixtures.simulate(design,monkeypatch,"screen" if mode=="screen" else None)
    pipe=pipeline.Pipeline(store,ingest=False)
    try:
        expected=h.operator(variables)
        assert pipe.worker_policy=="rsi55-"+ev.digest([None,expected])
        if mode=="changed":
            fixtures.put(Path(expected["profile"]),profile(design,[]))
        meta=dict(top="top",profile_changed=[],files=["core.v"],frontend_fixes=[],
                  missing_data_files=[],macros={})
        monkeypatch.setattr(pipeline.proj,"create",lambda *_a,**_k:meta)
        monkeypatch.setattr(pipeline.proj,"apply_sizing",lambda *_:dict(
            cells=11000,die_side_um=100,binding="area",period_ns=.125,period_source="fixed"))
        monkeypatch.setattr(pipeline.frontend,"case_collisions",lambda *_:[])
        monkeypatch.setattr(pipeline,"latest_run",lambda _:design.base)
        pipe._filter_spec=lambda *_:None
        pipe._stage=pipe._ok=pipe._ingest=pipe._check_design_budget=pipe._check_cancel=lambda *_:None
        pipe._repair_after_signoff=lambda *args:ordinary.append(args[-1]) or True
        pipe._sh=lambda *a,**kw:fake._sh(*a,**kw) if a[2]=="equivalence56" else 0
        pipe._run_design_inner("jid","top",design.path,"top",design.path,"asap7",output="signoff")
    finally:
        pipe.pool.shutdown(wait=True)
    assert len(records)==len(claims)==len(ordinary)==1 and ordinary[0]==records[0]["signoff"]
    r=records[0]["structural55"]
    assert r["applied"] is (mode=="apply") and (design.pointer.read_text()=="RUN_new")==r["applied"]
    if mode in ("apply","shadow","screen","pause"):
        d=r["signoff64"]
        assert d["profile"]==ev.digest(obj) and d["prefix"]==ev.digest(obj["history"])
        assert d["source"]==ev.digest(design.parent)
        if mode=="pause":
            assert d["reason"]=="pause" and d["key"] is None and not calls
        else:
            assert d["key"]==r["key"]==LEADER and r["pins"]=="both"
            if mode=="screen":
                assert calls==["flow"] and r["status"]=="screened"
                assert not any(k in r for k in ("signed","decision","audit","candidate"))
            else:
                assert calls==["flow","proof","signoff","audit"] and r["status"]=="eligible"
    else:
        assert not calls and r["status"]=="skipped" and "signoff64" not in r
        if mode!="no_setup":assert r["error"]
