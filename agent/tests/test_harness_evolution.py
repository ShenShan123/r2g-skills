"""Decision-time boundaries, counterexamples, restart and real prompt delivery."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from r2g_agent import harness_evolution as he, harness_workspace as ws, harness_replay as hr
from r2g_agent import rsi_evidence as ev, rsi_context, subagents
from r2g_agent.harness_dispatch import Dispatch, Request

UM = "asap7_upper_metal_skip"
LVT = "asap7_vt_swap_lvt"


def project(i, *, win=False, endpoints=15, seconds=10, rules=2):
    def measured(index, drc, setup, ids):
        m = dict(lvs="clean", drc_violations=drc, drc_rules={"M5.S":drc} if drc else {},
                 setup_tns=setup, setup_wns=setup/3, hold_tns=0, hold_wns=1,
                 setup_violating_endpoints=endpoints if setup else 0, hold_violating_endpoints=0)
        return dict(run="RUN_%03d"%index, parent=ev.ROOT, recipes=ids, score=0.,
                    metrics=m, control=False, valid=True, passed=True, seconds=seconds,
                    closed=ev.closed(m), abnormal=[])
    b = measured(1, rules, -100, [])
    a = measured(2, 0, -50, [UM,LVT])
    c = measured(3, 0 if win else rules, -20 if win else -50, [LVT])
    for arm in a,c:
        arm["score"] = ev.grade(b["metrics"], arm["metrics"])
    return dict(case=f"C{i:05}", family_hash=ev.digest(["f",i]), intent="root/"+LVT, tag="UM", cells=100+i, scope=ev.digest(1),
                baseline=b, slots=[a,c], receipt=ev.digest(["receipt",i]), control=None, aliases=[],
                identities=[ev.digest(["id",i])], abnormal=[],
                origin=ev.Origin.from_case(dict(top=f"mod{i}", source_sha256={"rtl/a.v":ev.digest(i)})).as_record())


def prefix(p):
    return dict(first=p["slots"][0], **{k:p[k] for k in ("baseline","case","family_hash","origin","scope","intent")})


def row(i, **kwargs):
    return he.observation(project(i, **kwargs))


@pytest.fixture
def split(tmp_path, monkeypatch):
    path = tmp_path/"split"
    path.write_text(json.dumps({"train":["protected"],"protected":[],"validation":[]}))
    monkeypatch.setattr(ev, "ASAP7_SPLIT", ws.sha256(path.read_bytes()).hexdigest())
    return path


def test_challenge_then_rollback_never_gets_its_own_vote():
    obj = he.Evolution()
    for i in range(5):
        obj.observe(row(i))
        assert not obj.decision(prefix(project(90)))
    obj.observe(row(5))
    rule, = obj.rules.values()
    assert rule["status"] == "active"
    assert not set(rule["donors"]).intersection(rule["challenges"])
    assert obj.decision(prefix(project(90)))["order"] == "defer"
    assert not obj.decision(prefix(project(0)))
    assert not obj.observe(row(0))
    assert len(obj.events) == 6
    obj.observe(row(6, win=True))
    assert obj.events[-1]["outcome"] == "rollback"
    assert not obj.decision(prefix(project(90)))
    assert not obj.rules
    assert "return 'defer'" not in obj.render()["dispatch.py"]
    assert 'C00006' in obj.render()["rkb.json"]


def test_reject_and_refine_instead_of_repeating_bad_rule():
    obj = he.Evolution()
    for i in range(3):
        obj.observe(row(i))
    frozen = next(iter(obj.rules.values()))["id"]
    obj.observe(row(3, endpoints=3, win=True))
    rule, = obj.rules.values()
    assert obj.events[-1]["outcome"] == "reject"
    assert rule["tests"] == [["setup_endpoints",">",3]] and rule["id"] != frozen
    assert not rule["challenges"]
    obj.observe(row(4, endpoints=3))
    assert not rule["challenges"]
    for i in range(5,8):
        obj.observe(row(i))
    excluded = prefix(project(19,endpoints=2))
    assert obj.decision(excluded) is None
    target = prefix(project(90))
    plan, hint = ws.enrich(obj, target, rsi_context.context_plan(target["first"]["metrics"], []))
    assert hint["status"] == "active"
    assert len(plan["context"]) <= 1600 and he.QUESTIONS["drc"] in plan["context"]
    assert {x["outcome"] for x in plan["examples"]} == {"positive","negative"}
    # Unit-test equivalence of our internally generated pure script. The
    # runtime never executes a file supplied by a user or workspace.
    sandbox = {"__builtins__":{}}
    exec(obj.render()["dispatch.py"], sandbox)
    assert sandbox["review"](*he.fingerprint(target)) == ("defer", "drc")
    assert sandbox["review"](*he.fingerprint(excluded)) == ("normal", None)


def test_conjunction_only_when_both_conditions_needed():
    rows = [row(1,endpoints=3,win=True),row(2,rules=1,win=True)] + [row(i) for i in range(3,6)]
    rule = he.discover(rows)
    assert len(rule["tests"]) == 2
    assert [he.matches(rule["tests"], r["features"]) for r in rows] == [False,False,True,True,True]


@pytest.mark.parametrize("k", ["family", "receipt", "identities", "origin", "case"])
def test_donor_is_unique(k):
    a, b = row(1), row(2)
    obj = he.Evolution()
    obj.observe(a)
    b[k] = a[k]
    with pytest.raises(ValueError):
        obj.observe(b)
    assert len(obj.rows) == 1


def test_unknowns_and_third_probe_are_excluded():
    p = project(1)
    expected = he.observation(p)
    p.update(control=dict(score=1., report=ev.digest("report"), gds=ev.digest("gds")),
             abnormal=["RUN_004: failed probe"])
    p["identities"].extend((p["control"]["report"],p["control"]["gds"]))
    assert he.observation(p) == expected
    p["abnormal"].append("worker failed")
    assert he.observation(p) is None
    p["abnormal"] = []
    p["slots"][1]["passed"] = False
    assert he.observation(p) is None
    p["slots"].pop()
    assert he.observation(p) is None


def test_no_history_for_changed_scope_or_unknown_source():
    obj = he.Evolution()
    for i in range(6):
        obj.observe(row(i))
    t = prefix(project(20))
    assert obj.decision(t)
    assert not obj.decision(dict(t, scope=ev.digest("other")))
    assert not obj.decision(dict(t, origin=ev.Origin().as_record()))
    assert not obj.decision(dict(t, origin=row(4)["origin"]))
    t["first"]["metrics"]["setup_tns"] = -30
    with pytest.raises(ValueError):
        obj.decision(t)


@pytest.mark.parametrize("file", ["rkb.json","dispatch.py","event.json","WORKFLOW.md","rules.json"])
def test_restart_idempotence_and_tampering(split, file):
    root = split.parent/"store"
    result = ws.append(root,[row(i) for i in range(6)],split=split)
    assert result["active"] == 1
    again = ws.append(root,[row(5)],split=split)
    assert not again["added"] and again["current"] == result["current"]
    bundle = root/"versions"/result["current"]
    (bundle/file).write_text("malformed")
    with pytest.raises(ValueError):
        ws.load(root)
    with pytest.raises(ValueError):
        ws.append(root,[row(7)],split=split)
    assert (root/"HEAD").read_text().strip() == again["current"]


def test_duplicate_writers_and_atomic_conflict(split):
    root = split.parent/"store"
    def submit(i):
        return ws.append(root,[row(i)],split=split)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(submit, range(6)))
    obj, rev = ws.load(root,audit=True)
    assert sorted(r["seen"] for r in results) == list(range(1,7))
    assert obj.decision(prefix(project(90)))
    with pytest.raises(ValueError):
        ws.append(root,[row(6), row(0,win=True)],split=split)
    assert ws.load(root)[1] == rev
    submit(6)
    assert len(ws.load(root)[0].rows) == 7
    protected = dict(row(7),family=ws.sha256(b"protected").hexdigest())
    with pytest.raises(ValueError):
        ws.append(root,[protected],split=split)
    split.write_text("{}")
    with pytest.raises(ValueError):
        submit(7)


def test_subagent_prompt_scoped_to_request(split):
    root = split.parent/"store"
    ws.append(root,[row(i) for i in range(6)],split=split)
    p = prefix(project(10))
    detail = dict(family=p["family_hash"], signoff=p["first"]["metrics"])
    record = dict(name="d",stage="repair",detail=detail)
    def read(name,args):
        return record if name=="design_detail" else {"log_tail":"evidence in this design"}
    seen = []
    def stream(messages,specs,system):
        seen.append(messages[0]["content"])
        yield dict(type="text",delta=json.dumps(dict(stage="repair",cause="timing",confidence="high",
                                                      evidence=he.QUESTIONS["drc"])))
        yield dict(type="done")
    obs = subagents.Observations(SimpleNamespace(REGISTRY={},call=read))
    with rsi_context.with_workflow(root,{("j","d"):p},split=split) as version:
        obs.prepare("j",record,"asap7")
        verdict, = subagents.diagnose_many(SimpleNamespace(stream=stream),obs,"j",["d"],max_model_calls=1)
        assert he.QUESTIONS["drc"] in seen[0] and not verdict["grounded"]
        assert verdict["usage"][0]["rsi_workflow_version"] == version
        obs.prepare("other",record,"asap7")
        assert "workflow_version" not in obs.plans["d"]
        obs.prepare("j",record,"gf180")
        assert "workflow_version" not in obs.plans["d"]
    obs.prepare("j",record,"asap7")
    assert "workflow_version" not in obs.plans["d"]


def test_controller_overlays_guide_without_changing_recipes(split,monkeypatch):
    root = split.parent/"store"
    update = ws.append(root,[row(i) for i in range(6)],split=split)
    monkeypatch.setenv("R2G_RSI_WORKSPACE",str(root))
    monkeypatch.setenv("R2G_RSI_SPLIT",str(split))
    p = prefix(project(8))
    m = p["first"]["metrics"]
    view = SimpleNamespace(case=p["case"],family=p["family_hash"],origin=ev.Origin.read(p["origin"]),
                           first=UM+"+"+LVT,default=LVT,m=m,scope=p["scope"])
    plan = rsi_context.context_plan(m,[])
    changed, result = ws.controller_context(view,p["baseline"]["metrics"],plan)
    assert result["version"] == update["current"]
    assert result["queue_only"] and "review_question" in changed["context"]
    (root/"versions"/update["current"]/"dispatch.py").write_text("arbitrary")
    same, error = ws.controller_context(view,p["baseline"]["metrics"],plan)
    assert same == plan and error["abstain"] == "ValueError"


@pytest.mark.parametrize("mode", Dispatch.modes)
def test_replay_ledger_truncation_and_retention(mode):
    items = [project(10), project(12,win=True)]
    items[0]["control"] = {"score":1.}
    part = hr.replay(items,mode,12)
    assert part["summary"]["seconds"] == 12 and part["summary"]["slots"] == 1
    assert part["purchases"][-1]["status"] == "truncated"
    assert part["summary"]["improved"] == 1
    full = hr.replay(items,mode)
    assert full["summary"]["seconds"] == 40
    assert full["results"]["C00010"]["run"] == "RUN_002"
    assert full["results"]["C00012"]["run"] == "RUN_003"
    assert not hr.differences(full,part)["lost"]


def test_replay_advisor_receives_a_copy_of_observed_prefix_only():
    obj = he.Evolution()
    for i in range(6):
        obj.observe(row(i))
    batch = [project(9),project(10)]
    plain = hr.replay(batch,"serial",20)
    fresh = hr.replay(batch,"serial",20,advisor=obj.decision)
    assert fresh["summary"]["covered"] == 2 and plain["summary"]["covered"] == 1
    assert hr.differences(fresh,plain)["ahead"] == ["C00010"]
    def bad(prefix):
        assert "slots" not in prefix and "receipt" not in prefix and "control" not in prefix
        prefix["first"]["score"] = 1.
        return None
    assert hr.replay(batch,"serial",20,advisor=bad) == plain
    with pytest.raises(ValueError):
        hr.replay(batch,"serial",20,advisor=lambda p:"cancel")
    assert hr.replay(batch,"serial",20,advisor=lambda p:dict(order="defer",status="trial")) == plain


def test_dispatch_is_causal():
    policy = Dispatch("adaptive")
    q = Request("A","UM",200,0,1.)
    other = Request("B","UM",400,0,1.)
    assert policy.estimate(q) == Dispatch("fixed").estimate(q)
    policy.observe(q,.5,35)
    assert policy.estimate(other)["donors"] == 1
    assert policy.estimate(q)["donors"] == 0
    with pytest.raises(ValueError):
        policy.observe(q,.8,35)
    with pytest.raises(ValueError):
        policy.observe(other,1.1,35)


def test_first_pass_failure_records_without_voting_on_an_untried_second():
    obj = he.Evolution()
    for i in range(3):
        p = project(i)
        p["slots"].pop()
        a = p["slots"][0]
        a["metrics"].update(hold_tns=-3,hold_wns=-1,hold_violating_endpoints=3)
        a.update(score=None,valid=False)
        assert he.observation(p) is None
        obj.observe(he.episode(p))
        assert not obj.rules and obj.events[-1]["outcome"] == "initial_only"
    p = project(99)
    identity = dict(case=p["case"], scope=p["scope"], family=p["family_hash"], origin=p["origin"])
    assert ws.first_watch(obj,identity,p["baseline"]["metrics"],[UM,LVT]) == ["hold_tns"]
    assert not ws.first_watch(obj,identity,p["baseline"]["metrics"],[LVT])
    assert not ws.first_watch(obj,dict(identity,case="C00001"),p["baseline"]["metrics"],[UM,LVT])


def test_intervention_and_diagnostic_refresh_are_independent():
    obj = he.Evolution()
    for i in range(6):
        obj.observe(he.episode(project(i)))
    before = deepcopy(obj.rules)
    t = prefix(project(22))
    assert obj.decision(t)["question"] == "drc"
    for i in range(6,13):
        p = project(i)
        arm = p["slots"][1]
        arm["metrics"].update(drc_violations=0,drc_rules={},setup_tns=-90)
        arm["score"] = ev.grade(p["baseline"]["metrics"],arm["metrics"])
        obj.observe(he.episode(p))
    assert obj.rules == before
    assert obj.decision(t)["question"] == "setup"
    assert not obj.decision(dict(t,intent="child/"+LVT))
    assert not obj.decision(dict(t,intent="root/"+LVT+"+backend_aware_synth_retune"))
    assert not obj.decision(dict(t,intent=None))
    assert "7/13" in obj.render()["WORKFLOW.md"]


def test_stale_endpoints_reject_diagnostic_hints(split):
    root = split.parent/"store"
    ws.append(root,[row(i) for i in range(6)],split=split)
    q = prefix(project(66))
    m = dict(q["first"]["metrics"],family=q["family_hash"],platform="asap7")
    plan = rsi_context.context_plan(m,[])
    with rsi_context.with_workflow(root,{("j","d"):q},split=split):
        assert rsi_context.workflow_plan("j","d",dict(m,setup_violating_endpoints=1),plan) == plan
        assert rsi_context.workflow_plan("j","d",m,plan) != plan


def test_lost_pointer_is_not_an_empty_library(split):
    root = split.parent/"store"
    ws.append(root,[row(1)],split=split)
    (root/"HEAD").unlink()
    with pytest.raises(ValueError,match="missing harness HEAD"):
        ws.append(root,[row(2)],split=split)


def test_no_unrecognized_metadata_reaches_advisor():
    p = project(9)
    p["slots"][0]["metrics"]["future_outcome"] = "private"
    p["slots"][0]["transcript"] = "private"
    def safe(prefix):
        assert "private" not in json.dumps(prefix)
    hr.replay([p],"serial",advisor=safe)


def test_index_matches_pairwise_source_guard():
    obj = he.Evolution()
    a = row(1)
    obj.observe(a)
    probe = row(2)
    for thing in (probe, dict(probe,family=a["family"]), dict(probe,case=a["case"]),
                  dict(probe,origin=dict(probe["origin"],folders=[a["family"]])),
                  dict(probe,origin=dict(probe["origin"],top=a["origin"]["top"])),
                  dict(probe,origin=dict(probe["origin"],files=a["origin"]["files"]))):
        assert obj.related(thing) == he.overlaps(thing,a)
