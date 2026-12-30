"""Model upgrades can make suggestions, never mark their own work correct."""
from contextlib import contextmanager
from copy import deepcopy
import json
from types import SimpleNamespace

import httpx
import pytest

from r2g_agent import config, harness_evolution as he, harness_models as hm, harness_workspace as ws
from r2g_agent import rsi_evidence as ev
from r2g_agent.llm.openai_compat import OpenAICompatAdapter
from test_harness_evolution import project, row, split

RULE=dict(group=0,when=[["setup_endpoints",">",4]],focus="drc")
VERSION=ev.digest("version")


@pytest.fixture
def history():
    obj=he.Evolution()
    obj.observe(row(0,win=True,endpoints=2))
    for i in range(1,7):
        obj.observe(row(i))
    return obj


class Simulated:
    def __init__(self, scheduler="serial", body=None, *, fault=None):
        self.body=body if body is not None else json.dumps(dict(scheduler=scheduler,rules=[RULE]))
        self.fault=fault

    def stream(self,messages,tools,system):
        self.sent=(messages,tools,system)
        yield dict(type="thinking",delta="must not be retained")
        yield dict(type="text",delta=self.body)
        if self.fault=="tool":
            yield dict(type="tool_call",name="write")
        if self.fault=="error":
            raise OSError("must not be retained")
        if self.fault!="unknown":
            yield dict(type="usage",usage_reported=True,stream_complete=True,
                       total_tokens=50000 if self.fault=="over" else 157)
        if self.fault!="interrupted":
            yield dict(type="done",stop_reason="length" if self.fault=="length" else "stop")


def test_packet_and_billing(history):
    fake=Simulated()
    r=hm.propose(history,VERSION,fake,"a")
    assert r["total_tokens"]==157 and r["status"]=="challenger" and r["calls"]==1
    assert "must not be retained" not in str(r) and fake.sent[1]==[]
    for obs in history.rows:
        assert not any(s in str(fake.sent) for s in (obs["family"],obs["case"],obs["receipt"],obs["scope"]))
    assert r["compiled"][0]["support"]==6
    q=project(11)
    apply=hm.evaluator(history,VERSION,r)
    assert apply(dict(q,first=q["slots"][0])) == dict(order="defer",focus="drc")
    assert apply(dict(q,first=q["slots"][0],scope=ev.digest("x"))) is None


@pytest.mark.parametrize("fault",["tool","over","unknown","interrupted","error","length"])
def test_model_failures_never_authorize(history,fault):
    rec=hm.propose(history,VERSION,Simulated(fault=fault),"x")
    assert rec["status"]=="abstain" and "failure" in rec and "must not be retained" not in str(rec)
    with pytest.raises(ValueError):
        hm.evaluator(history,VERSION,rec)


@pytest.mark.parametrize("edit",[
    {"group":True},{"focus":"invented"},{"focus":"hold"},{"when":[]},{"when":[["seconds",">",2]]},
    {"when":[["gain",">",0]]},{"when":[["markers_left","==",0]]},{"when":[["score_bp","<=",False]]},
    {"exec":"os.system"},{"when":[["setup_endpoints",">",100000]]},
])
def test_refuse_invalid_or_harmful_model_edits(history,edit):
    with pytest.raises(ValueError):
        hm.compile_rules(history,dict(scheduler="serial",rules=[dict(RULE,**edit)]))


def test_models_are_bound_to_the_training_input(history):
    r=hm.propose(history,VERSION,Simulated(),"x")
    with pytest.raises(ValueError):
        hm.evaluator(history,ev.digest("changed"),r)
    edited=deepcopy(r)
    edited["compiled"][0]["focus"]="setup"
    with pytest.raises(ValueError):
        hm.evaluator(history,VERSION,edited)
    history.observe(row(8))
    with pytest.raises(ValueError):
        hm.evaluator(history,VERSION,r)


def test_actual_adapter_wire_without_a_network_request(history,monkeypatch):
    payload=json.dumps(dict(scheduler="adaptive",rules=[RULE]))
    @contextmanager
    def local(*args,**kwargs):
        assert not kwargs["json"].get("tools")
        chunks=[dict(choices=[dict(delta=dict(content=payload),finish_reason="stop")]),
                dict(choices=[],usage=dict(prompt_tokens=404,completion_tokens=70,total_tokens=474))]
        lines=["data: "+json.dumps(d) for d in chunks]+["data: [DONE]"]
        yield SimpleNamespace(status_code=200,iter_lines=lambda:iter(lines))
    monkeypatch.setattr(httpx,"stream",local)
    adapter=OpenAICompatAdapter(config.ModelConfig(provider="custom",model="dry").resolved(),"hidden")
    r=hm.propose(history,VERSION,adapter,"custom/openai/dry")
    assert r["status"]=="challenger" and r["total_tokens"]==474 and "hidden" not in str(r)


def test_race_rejects_in_sample_or_alias_problems(history,split):
    item=hm.propose(history,VERSION,Simulated(),"fixture")
    for p in (project(1),dict(project(90),aliases=["related"]),dict(project(90),abnormal=["missing"])):
        with pytest.raises(ValueError):
            hm.race(history,VERSION,[item],[p],budget=25,split=split)


def test_race_budgets_and_measured_losses(history,split):
    prior=hm.propose(history,VERSION,Simulated(),"incumbent")
    other=hm.propose(history,VERSION,Simulated("adaptive"),"next")
    rows=[project(i,win=i==12) for i in range(11,18)]
    result=hm.race(history,VERSION,[prior,other],rows,budget=70,split=split,incumbent="incumbent")
    assert not result["promotion_authorized"] and result["status"]=="retain"
    assert result["results"][1]["vs_incumbent_model"]["gain"]==0
    for r in result["results"]:
        assert not r["eligible_for_review"] and r["summary"]["seconds"]==70
        assert any(s["gain_at_risk"] for s in r["advice"])
    with pytest.raises(ValueError,match="duplicate model"):
        hm.race(history,VERSION,[prior,prior],rows,budget=70,split=split)


def test_export_by_default_is_offline(tmp_path,split,monkeypatch):
    root=tmp_path/"history"
    ws.append(root,[row(i) for i in range(4)],split=split)
    monkeypatch.setattr(config,"load",lambda:pytest.fail("should not look up model credentials"))
    a=SimpleNamespace(workspace=root,operation_name="propose",call_model=False,output=tmp_path/"packet")
    hm.run_cli(a)
    assert json.loads(a.output.read_text())["model_calls"]==0
    with pytest.raises(FileExistsError):
        hm.run_cli(a)


def test_new_model_can_reorder_initial_jobs_without_later_information(split):
    obj=he.Evolution()
    for i in range(5):
        obj.observe(he.episode(project(i)))
    proposal=dict(scheduler="round_robin",first=dict(scope=0,weights=[1,-5,0,0]),rules=[])
    item=hm.propose(obj,VERSION,Simulated(body=json.dumps(proposal)),"new")
    assert item["status"]=="challenger"
    batch=[project(i) for i in range(31,36)]
    ordered=hm.arrange(item["compiled"],batch)
    assert ordered==batch[::-1]
    bare=[{k:p[k] for k in ("scope","case","baseline","cells")} for p in batch]
    assert hm.arrange(item["compiled"],bare)==bare[::-1]
    result=hm.race(obj,VERSION,[item],batch,budget=20,split=split)
    assert len(result["results"][0]["arrival_changes"])==4
    assert result["status"]=="retain"
    bare[1]["scope"]=ev.digest("new_build")
    assert hm.arrange(item["compiled"],bare)[1]==bare[1]


@pytest.mark.parametrize("weights",[[True,3,4,5],[1,2,3,1001],[0,0,0,0],[1,1],["eval",0,0,1]])
def test_no_unsafe_first_priority(weights):
    obj=he.Evolution()
    for i in range(5):
        obj.observe(he.episode(project(i)))
    with pytest.raises(ValueError):
        hm.compile_rules(obj,dict(scheduler="serial",first=dict(scope=0,weights=weights),rules=[]))
