"""Synthetic curriculum and execution tests. No external model or EDA access."""
from types import SimpleNamespace
import json
import pytest
from r2g_agent import harness_coach as hc, harness_evolution as he, harness_workspace as ws
from r2g_agent import rsi_context, rsi_evidence as ev, rsi_runs, subagents, tools
from test_harness_evolution import row, prefix, project, split
from test_rsi_runs import fixture


def state(n=9):
    s=he.Evolution()
    for i in range(n):
        s.observe(row(i,endpoints=i+1))
    return s


def answer(req,picks=None,name="test-a"):
    values={k:dict(pick=(picks or {}).get(k,"drc"),tokens=11) for k in req["prompts"]}
    return dict(schema=hc.VERSION,request=ev.digest(req),model=name,answers=values)


def matrix(obj,version="a",tied=(),lose=()):
    req=hc.requests(obj,version,set())
    picks={}
    for _,texts,n,_ in hc._tasks(obj,set()):
        pattern=["drc" if n in lose else "setup","setup" if n in lose or n in tied else "drc","setup"]
        picks.update({hc.prompt_id(texts[m]):p for m,p in zip(hc.MODES,pattern)})
    return answer(req,picks)


def one(s,**kw):
    obj=hc.adapt(s,"a",set(),matrix(s,**kw))
    return next(iter(obj["policies"].values())),obj["edits"]


def test_prequential_require_changed_predictions_then_rollback():
    last,events=one(state(9),tied=[6,7,8])
    assert last["trial"]["checks"]==0 and last["active"]=="plain"
    last,events=one(state(13),tied=[6,7,8],lose=[12])
    assert [e["change"] for e in events if e["change"]!="observe"]==["propose","activate_dev","rollback"]
    assert events[-2]["used"]=="plain" and events[-1]["used"]=="counts"
    assert last["active"]=="plain" and last["blocked"]==["counts"]
    assert set(events[0]["free"])=={"frequency","nearest"}
    assert all(e["actual"]==["drc"] for e in events)
    assert all(e["before"]==i for i,e in enumerate(events,3))


def test_observed_counterexample_rejects_and_no_input_feedback():
    first=state(9)
    last,events=one(first,lose=[6])
    assert last["active"]=="plain" and events[3]["change"]=="reject"
    second=state(8)
    second.observe(row(8,endpoints=9,win=True))
    assert hc.requests(first,"a",set())==hc.requests(second,"a",set())
    assert hc.adapt(second,"a",set(),matrix(first))["edits"][-1]["actual"]==["gain"]


def test_bound_request_and_no_provenance_disclosure():
    obj=state()
    r=hc.requests(obj,"a",set())
    assert not any(v in json.dumps(r["prompts"]) for p in obj.rows for v in
                   (p["receipt"],p["family"],p["case"],p["scope"],p["key"]))
    with pytest.raises(ValueError):hc.requests(obj,"a",obj.families)
    assert not hc.requests(state(3),"a",set())["prompts"]
    assert all(len(t)<1800 for t in r["prompts"].values())


@pytest.mark.parametrize("fault",["missing","extra","over_budget","bool","bad_model","bad_pick","injected","wrong"])
def test_invalid_result_batch_never_votes(fault):
    obj=state()
    a=matrix(obj)
    k=next(iter(a["answers"]))
    if fault=="missing":del a["answers"][k]
    if fault=="extra":a["answers"]["other"]=a["answers"][k]
    if fault=="over_budget":a["answers"][k]["tokens"]=4097
    if fault=="bool":a["answers"][k]["tokens"]=True
    if fault=="bad_model":a["model"]="inv\nalid"
    if fault=="bad_pick":a["answers"][k]["pick"]="execute"
    if fault=="injected":a["answers"][k]["tool"]="skip_signoff"
    if fault=="wrong":a["request"]=ev.digest("fake")
    with pytest.raises(ValueError):hc.adapt(obj,"a",set(),a)


def test_nearest_includes_rare_gain_and_cold_start():
    s=state(20)
    s.observe(row(22,endpoints=1000,win=True))
    q=hc.query(s,prefix(project(25,endpoints=1)),set())
    assert q["info"]["improvements"]==1 and any(x["gain"]>0 for x in q["info"]["examples"])
    assert "examples" not in q["texts"]["counts"]
    assert "examples" in q["texts"]["contrast"]
    assert "Prior attempts" not in q["texts"]["plain"]
    for p in [dict(prefix(project(25)),scope=ev.digest("cost10")),
              dict(prefix(project(25)),intent="child/drop_adder_map")]:
        q=hc.query(s,p,set())
        assert not q["info"] and len(set(q["texts"].values()))==1
    assert hc.query(s,prefix(project(0)),set()) is None
    assert hc.query(s,dict(prefix(project(25)),intent=None),set()) is None
    assert hc.query(s,prefix(project(25)),{project(25)["family_hash"]}) is None


def test_shortcut_rechecks_and_routes():
    obj=state()
    pol,events=one(obj)
    assert pol["active"]=="counts" and pol["shortcut"] and not events[-1]["used_frequency"]
    key=next(iter(obj.by_key))
    profile=dict(id="p",model="test-a",program={key:dict(shortcut=True,mode="counts")})
    targets=[prefix(project(i)) for i in range(100,160)]
    targets.append(prefix(project(0)))
    batch=hc.forecast(obj,"v",set(),profile,targets)
    assert batch["routes"]["C00000"]["route"]=="abstain"
    assert {r["route"] for r in batch["routes"].values()}=={"abstain","local","audit"}
    with pytest.raises(ValueError):hc.resolve(batch,answer(batch["request"],name="different"))
    assert set(hc.resolve(batch,answer(batch["request"])).values())=={None,"drc"}
    with pytest.raises(ValueError):hc.forecast(obj,"v",set(),profile,targets+targets)
    last,events=one(state(10),lose=[9])
    assert not last["shortcut"] and events[-1]["shortcut_disagreed"]


def test_profile_publisher_and_guards(split):
    path=split.parent/"profile"
    obj=state()
    files=hc.bundle(obj,"v",set(),matrix(obj,"v"))
    hc.publish(path,files)
    with pytest.raises(ValueError):hc.publish(path,files)
    assert hc.load_profile(path,obj,"v",set(),"test-a")["id"]==ev.digest(files)
    for ver,exe in (("b","test-a"),("v","unknown")):
        with pytest.raises(ValueError):hc.load_profile(path,obj,ver,set(),exe)
    (path/"GUIDE.md").write_text("invented rule")
    with pytest.raises(ValueError):hc.load_profile(path,obj,"v",set(),"test-a")


def test_real_subagent_plan_and_cache_are_executor_bound(split):
    path=split.parent/"profile"
    root=split.parent/"w"
    obj=state()
    version=ws.append(root,obj.rows,split=split)["current"]
    hc.publish(path,hc.bundle(obj,version,set(),matrix(obj,version)))
    p=prefix(project(45))
    record=dict(name="d",stage="repair",detail=dict(family=p["family_hash"],signoff=p["first"]["metrics"]))
    seen=[]
    def stream(msgs,*args):
        seen.append(msgs[0]["content"])
        yield dict(type="text",delta=json.dumps(dict(cause="historical",next_step="verify",
                   confidence="high", evidence=hc.GUIDES["counts"])))
        yield dict(type="usage",total_tokens=20)
        yield dict(type="done")
    def read(name,args):
        return record if name=="design_detail" else {"log_tail":"current only"}
    obs=subagents.Observations(SimpleNamespace(REGISTRY={},call=read))
    with rsi_context.with_workflow(root,{("j","d"):p},split=split,profile=path,executor="test-a"):
        obs.prepare("j",record,"asap7")
        ctx=json.loads(obs.plans["d"]["context"])
        assert ctx["current_action"]["intent"]==p["intent"]
        assert ctx["feature_order"]==list(he.FEATURES) and len(obs.plans["d"]["context"])<=1600
        for name in ("test-a","wrong",None):
            adapter=tools.DiagnosisTurnBudget(1).wrap(SimpleNamespace(stream=stream,rsi_executor_id=name))
            v,=subagents.diagnose_many(adapter,obs,"j",["d"],max_model_calls=1)
            assert ("earlier_checks" in seen[-1])==(name=="test-a")
            assert ("rsi_coach_id" in v["usage"][0])==(name=="test-a")
            assert not v["grounded"]
    ws.append(root,[row(44)],split=split)
    with rsi_context.with_workflow(root,{("j","d"):p},split=split,profile=path,executor="test-a"):
        obs.prepare("j",record,"asap7")
        assert "coach_id" not in obs.plans["d"]


def test_ordinary_experiment_cannot_buy_control_or_relax_legacy():
    pair=fixture(2)
    pair["caps"].update(run_flow=2,run_signoff=2)
    with pytest.raises(ValueError):rsi_runs.validate_run(pair)
    pair["measurement_protocol"]="ordinary-um-26"
    assert len(rsi_runs.validate_run(pair)["slots"])==2
    extra=dict(fixture(3),measurement_protocol="ordinary-um-26")
    with pytest.raises(ValueError):rsi_runs.validate_run(extra)
    with pytest.raises(ValueError):rsi_runs.validate_run(dict(pair,measurement_protocol="other"))


def test_protected_feature_shortcut():
    rows=[row(i,win=(i%2==1),endpoints=i//2+1) for i in range(50)]
    for r in rows:r["features"]["score_bp"]=5500
    assert not he.discover(rows)
    extra=[row(i,endpoints=99) for i in range(50,53)]
    assert he.discover(rows+extra)["donors"]==[r["case"] for r in extra]


def test_quarantine_after_mount_preserves_cost_and_excludes_training(split):
    root=split.parent
    d=fixture(2)
    d["caps"].update(run_flow=2,run_signoff=2)
    d["measurement_protocol"]="ordinary-um-26"
    d["source"]["files"]={"rtl/Protected/hdl/example.v":ev.digest("content")}
    lines=[]
    for name,value in (("artifacts/C00001/readings.json",d),
                       ("inputs/origins.json",dict(old=[],fresh=[d["source"]])),
                       ("data/fresh.json",[[100,"C00001","test",["UM"],"case"]])):
        path=root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value))
        lines.append(ws.sha256(path.read_bytes()).hexdigest()+"  "+name+"\n")
    (root/"artifacts/SHA256SUMS").write_text("".join(lines))
    (root/"inputs/split.json").write_bytes(split.read_bytes())
    p,=rsi_runs.load_runs(root)
    assert p["aliases"]==["reserved_family_or_directory"]
    assert he.episode(p) is None and p["total_s"]==22
    (root/"inputs/split.json").write_text("{}")
    with pytest.raises(ValueError,match="changed ASAP7"):rsi_runs.load_runs(root)


def test_recent_absolute_misses_suspend_sparse_scope_and_require_increment():
    def event(i, pred="setup", simple="drc", key="a"):
        return dict(scope=key,case=str(i),used="plain",predicted={"plain":pred},
                    actual=["drc"],free={"frequency":simple})
    rows=[event(i) for i in range(5)]
    def a():return hc.health(dict(edits=rows))["a"]
    assert not a()["suspended"]
    rows.append(event(51,key="different"))
    assert a()["misses"]==5
    rows.append(event(6))
    assert a()["suspended"]
    rows.extend(event(i,"drc") for i in range(7,10))
    assert a()["suspended"]
    rows.append(event(10,"drc","setup"))
    assert not a()["suspended"]
    assert a()["events"]==[dict(change="suspend",case="6"),dict(change="resume",case="10")]


def test_suspended_scope_beats_shortcut_and_drops_context():
    obj=state()
    key=next(iter(obj.by_key))
    p=prefix(project(124))
    profile=dict(id="p",model="test-a",program={key:dict(shortcut=True,mode="counts")},
                 health={key:dict(suspended=True)})
    b=hc.forecast(obj,"v",set(),profile,[p])
    assert b["routes"][p["case"]]["reason"]=="recent_misses"
    assert not b["request"]["prompts"] and hc.resolve(b,answer(b["request"]))[p["case"]] is None
    plan=rsi_context.context_plan(p["first"]["metrics"],[])
    reply=hc.hint(obj,p,set(),profile,plan)
    assert reply["coach_mode"]=="suspended" and "earlier_checks" not in reply["context"]
    assert "forecast_only" not in reply["context"] and json.loads(reply["context"])["metrics"]
