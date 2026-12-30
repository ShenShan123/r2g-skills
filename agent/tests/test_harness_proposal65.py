"""Synthetic and archived-grammar checks. No model, network, or EDA invocations."""
import importlib.util
import json
from pathlib import Path
import subprocess
import time

import pytest

from r2g_agent import harness_proposal65 as m, harness_structural55 as h, rsi_evidence as ev
import test_harness_structure55_58 as earlier
from test_harness_structure55_58 import design


def row(family, **kw):
    x = dict(family=family, cells=11000, period=125, setup_tns=-100., setup_wns=-10.,
             setup_violating_endpoints=20, signed=dict.fromkeys(m.PAIR, False))
    return dict(x, **kw)


def batch(rows=None, **kw):
    limits = dict(max_cases=3, budget_s=1530, model_s=30, probe_s=500)
    return m.plan([row("a"),row("b")] if rows is None else rows, **dict(limits, **kw))


def test_exact_lab_grammar_and_no_overlap_with_live_menu():
    g = earlier.archived("genome","3af5646c29a5b41c171bed896e457f6474af471bb8b53c45a5f443d3b3695c7a")
    assert (h.SEEDS[0], h.LEARNED[0]) == m.PAIR
    assert len(set(m.NOVEL)) == 8 and set(m.NOVEL).isdisjoint(h.ACTIONS)
    for i, (adder, booth, dc, rounds, mapper) in enumerate(m.CODES):
        spec = dict(g.BASE, adder=("fa","ks","hc","sk","bk")[adder], booth=booth,
                    pre="dc2" if dc else "none", rounds=rounds, mapper="nf" if mapper else "map9")
        key = g.key(spec)
        assert m.NOVEL[i] == key
        assert h.program(key,lab65=True) == (g.env(spec),g.script(spec))
        with pytest.raises(ValueError):
            h.program(key)
        with pytest.raises(ValueError):
            h.operator(dict(R2G_STRUCTURAL_MODE="shadow", R2G_STRUCTURAL_SECONDS="60",
                            R2G_STRUCTURAL_KEY=key))
    for bad in (h.SEEDS[0],"ks_none0_nf_b1_d120",m.NOVEL[0]+"\n","ks;clock"):
        with pytest.raises(ValueError):
            h.program(bad,lab65=True)


@pytest.mark.parametrize("bad",[
    dict(apply=True), dict(key=h.SEEDS[0]), dict(lab65=False), dict(lab65=1),
    dict(record={"search":{}}), dict(pins="auto"), dict(pins="xor")])
def test_shadow_only_before_any_tool_call(monkeypatch,bad):
    monkeypatch.setattr(h.port.native, "site", lambda:pytest.fail("unexpected preflight"))
    opts = dict(key=m.NOVEL[0],pins="both",lab65=True,deadline=time.monotonic()+100)
    with pytest.raises(ValueError):
        h.execute(None,"job","top",None,**dict(opts,**bad))


@pytest.mark.parametrize("fault,status",[(None,"eligible"),("wrong_mapping","failed"),
                                          ("proof","failed"),("screen","screened")])
def test_shadow_real_guard_path_and_rollback(design,monkeypatch,fault,status):
    key = m.NOVEL[3]
    old_writer = earlier.write_run
    def writer(path,tag,ignored):
        run = old_writer(path,tag)
        script = h.program(key, lab65=True)[1]
        if fault == "wrong_mapping":
            script = h.program(m.NOVEL[0], lab65=True)[1]
        earlier.put(run/"logs/1_2_yosys.log",
                    f"R2G_STRUCTURAL {key}\nabc -liberty kit -D 125 -script {script}\n")
        return run
    monkeypatch.setattr(earlier,"write_run",writer)
    pipe, calls = earlier.simulate(design,monkeypatch,fault)
    result = h.execute(pipe,"job","top",design.path,key=key,pins="both",lab65=True,
                       deadline=time.monotonic()+100)
    assert result["status"] == status, result.get("error")
    assert not result["applied"] and result["lab65"] and design.pointer.read_text() == "RUN_old"
    assert design.cfg.read_bytes() == design.original
    assert not (design.path/"backend/RUN_new").exists()
    if status == "eligible":
        assert calls == ["flow","proof","signoff","audit"]
    else:
        assert "signoff" not in calls


def test_requires_two_distinct_valid_misses_and_reserves_model_budget():
    rows = [row("a"),row("b",signed={m.INITIAL:False,m.LEADER:True}),
            row("c",signed={m.INITIAL:False,m.LEADER:None}),row("d",signed={}),
            row("e",setup_tns=0.,setup_wns=0.,setup_violating_endpoints=0)]
    p = batch(rows)
    assert p["status"] == ["not_recurring","already_closed","incomplete_pair","incomplete_pair","no_setup"]
    assert not p["selected"]
    rows.append(row("f"))
    assert not batch(rows,budget_s=529)["selected"]
    p = batch(rows,budget_s=530)
    assert [x["index"] for x in m.offline(p)] == [0]
    assert p["status"][-1] == "budget" and not p["auto_release"] and not p["auto_execute"]
    with pytest.raises(ValueError):
        batch(rows+[row(" A ")])
    with pytest.raises(ValueError):
        batch(rows, max_cases=True)


def test_synthesis_is_only_an_alternative_trigger_and_has_separate_threshold():
    paid = {m.INITIAL:[.03,33], m.LEADER:[.099,44]}
    rows = [row(f,paid=paid) for f in "abc"]
    for x in rows:
        del x["signed"]
    rows[2]["paid"] = dict(paid, **{m.LEADER:[.10,55]})
    p = batch(rows)
    assert p["status"] == ["propose","propose","probe_hit"]
    assert m.offline(p)[0]["key"] == m.NOVEL[1]
    assert "Signoff is unknown" in m.prompt(p)
    rows[2]["signed"] = {k:False for k in m.PAIR}
    assert batch(rows)["status"] == ["incomplete_pair","incomplete_pair","not_recurring"]


@pytest.mark.parametrize("kw",[
    dict(cells=True),dict(setup_tns=float("nan")),dict(period=float("inf")),dict(setup_wns=0),
    dict(setup_violating_endpoints=0),dict(paid={"other":[0,1]}),dict(paid={m.LEADER:[0,-1]}),
    dict(signed={m.INITIAL:0}),dict(features=["command"]*10)])
def test_invalid_prefix(kw):
    with pytest.raises(ValueError):
        batch([row("x",**kw)])


def test_costs_failures_pauses_controls_and_disjoint_history():
    def past(f,i,kind="failed",cpu=20):
        return dict(family=f,key=m.NOVEL[i],status=kind,cpu_s=cpu)
    hist = [past("old1",0),past("old2",0,"rejected")]
    p = batch(history=hist)
    assert p["prior"][m.NOVEL[0]]["cpu_s"] == 40 and 0 not in p["menu"]
    with pytest.raises(ValueError):
        m.parse(p,json.dumps(dict(choices=[m.CODES[0],[]])))
    for extra in (past("old1",0),past("B",1),past("foo",1,cpu=0)):
        with pytest.raises(ValueError):
            batch(history=hist+[extra])
    hist += [past(f,i,"accepted",10*i) for i in (2,3) for f in ("old3","old4")]
    assert all(d["key"] == m.NOVEL[2] for d in m.offline(batch(history=hist)))
    hist.append(past("old5",2,cpu=100))
    assert all(d["key"] == m.NOVEL[3] for d in m.offline(batch(history=hist)))
    assert batch(history=[past(f,i) for i in range(8) for f in ("p","q")])["status"] == ["paused"]*2


def test_anonymous_numeric_prompt_and_frozen_control():
    hidden = "/private/SECRET; write SDC"
    p = batch([row(hidden,features=[.2]*10,notes=hidden),row("abc",setup_violating_endpoints=40)])
    text = m.prompt(p)
    assert "private" not in text and "SECRET" not in text and "abc" not in text
    assert [x["key"] for x in m.offline(p)] == [m.NOVEL[7],m.NOVEL[4]]
    p["selected"][0]["control"] = 3
    with pytest.raises(ValueError):
        m.prompt(p)


@pytest.mark.parametrize("raw",[
    '{"choices":[[],[]],"clock":150}', '{"choices":[[],[]],"choices":[[],[]]}',
    '{"choices":["shell",[]]}','{"choices":[[true,0,0,0,1],[]]}',
    '{"choices":[[1,0,0,0,1.0],[]]}','{"choices":[[1,0,0,0,0],[]]}',
    '{"choices":[[1,0,0,0,1]]}', '{}','X'*1025])
def test_disallowed_model_outputs_rejected(raw):
    with pytest.raises(ValueError):
        m.parse(batch(),raw)


@pytest.fixture
def cli():
    file = Path(__file__).resolve().parents[2]/"experiments/rsi63/model65.py"
    if not file.is_file():
        pytest.skip("requires development scripts")
    spec = importlib.util.spec_from_file_location("lab_cli65",file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("fault",["ok","invalid_answer","invalid_usage","transport_error","timeout"])
def test_paid_failures_restart_audit_and_no_raw_storage(cli,monkeypatch,tmp_path,fault):
    p = batch()
    calls = []
    def stub(engine,text,deadline):
        calls.append((engine,text))
        payload = dict(input_tokens=100,output_tokens=23,cached_tokens=5,
                       text=json.dumps(dict(choices=[m.CODES[0],[]])))
        if fault == "invalid_usage":
            payload["cached_tokens"] = -1
        if fault == "invalid_answer":
            payload["text"] = "SECRET"
        if fault == "transport_error":
            raise OSError("SECRET")
        if fault == "timeout":
            raise subprocess.TimeoutExpired("SECRET",1)
        return "codex-cli 1.2.3", payload
    monkeypatch.setattr(cli,"_ask",stub)
    report = cli.run(p,tmp_path,"codex")
    assert report["status"] == fault and report["seconds"] > 0
    assert report == cli.run(p,tmp_path,"codex") == cli.run(p,tmp_path,"codex",audit=True)
    assert calls == [("codex",m.prompt(p))]
    assert not any("SECRET" in f.read_text() for f in tmp_path.iterdir())
    if fault == "ok":
        a,b = report["decisions"]
        assert a["key"] == m.NOVEL[0] and a["same"] and not a["auto_execute"]
        assert b["status"] == "abstained" and b["key"] is None
    else:
        assert all(d["key"] is None for d in report["decisions"])
        if fault == "invalid_answer":
            assert report["usage"]["output_tokens"] == 23
    with pytest.raises(ValueError):
        m.proposal(batch(probe_s=499),cli.load(tmp_path/"codex.json"))
    (tmp_path/"codex-proposals.json").write_text("[]")
    with pytest.raises(ValueError):
        cli.run(p,tmp_path,"codex",audit=True)


def test_interrupted_collection_does_not_spend_again(cli,monkeypatch,tmp_path):
    monkeypatch.setattr(cli,"_ask",lambda *_:pytest.fail("unexpected call"))
    assert cli.run(batch([]),tmp_path,"deepseek")["status"] == "no_call"
    assert not list(tmp_path.iterdir())
    (tmp_path/"deepseek.started").write_text("{}")
    with pytest.raises(FileExistsError):
        cli.run(batch(),tmp_path,"deepseek")


def test_changed_plan_or_receipt_cannot_be_replayed(cli,monkeypatch,tmp_path):
    p = batch()
    usage = dict(input_tokens=100,cached_tokens=20,output_tokens=10,usd=0.01)
    monkeypatch.setattr(cli,"_ask",lambda *_: ("OpenRouter",dict(usage,text='{"choices":[[],[]]}')))
    cli.run(p,tmp_path,"deepseek")
    r = cli.load(tmp_path/"deepseek.json")
    assert r["usage"] == usage and r["request"] == ev.digest(m.prompt(p))
    with pytest.raises(ValueError):
        m.proposal(p,dict(r,answer=dict(choices=[m.CODES[0],[]])))
    for bad in (dict(seconds=40),dict(engine="codex"),dict(request=""),dict(usage=None)):
        changed = dict(r,**bad)
        changed["proof"] = ev.digest({k:v for k,v in changed.items() if k != "proof"})
        with pytest.raises(ValueError):
            m.proposal(p,changed)
    with pytest.raises(ValueError):
        cli.run(batch(max_cases=1),tmp_path,"deepseek",audit=True)
