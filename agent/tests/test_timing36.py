"""Synthetic checks. No EDA, server or network calls."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import time
from unittest.mock import Mock

import pytest
from test_pipeline33 import project, snapshot, worker, _routed_report
from r2g_agent import (harness_pipeline33 as native, harness_policy35 as policy,
                       harness_probe36 as probe, harness_reuse33 as cache,
                       harness_timing36 as tt)


def obs(tns=-20, wns=-10, hold=1, ht=0):
    return dict(setup_tns=tns,setup_wns=wns,hold_tns=ht,hold_wns=hold)


def row(key, after, spec=None):
    options=tt.programs((spec or snapshot())["metrics"])
    return dict(source="x",program=tt.digest(options[key]),before=obs(),after=after,rc=0)


def text(m):
    return (f"tns max {m['setup_tns']}\nworst slack max {m['setup_wns']}\n"
            f"tns min {m['hold_tns']}\nworst slack min {m['hold_wns']}\n")


def output(after):
    return ("BEFORE\n"+text(obs())+"R2G_ECO_BEGIN\nOK\nR2G_ECO_END\n"
            "AFTER\n"+text(after)+"FINISH\n")


def test_measure_strict():
    assert tt.measure(output(obs(-13)))==dict(before=obs(),after=obs(-13))


@pytest.mark.parametrize("before,after",[("FINISH",""),("AFTER","AFTER\nAFTER"),
    ("tns min 0","tns min -inf"),("worst slack max -10","worst slack max nan"),
    ("R2G_ECO_END","[ERROR]"),("tns max -13","tns max -13\ntns max -15")])
def test_bad_probe_refused(before,after):
    with pytest.raises(ValueError):
        tt.measure(output(obs(-13)).replace(before,after))


@pytest.mark.parametrize("bad",[obs(-11,-12),obs(-11,-9,-1,-1),obs(-19.97)])
def test_inferior_or_small_gain_not_bought(bad):
    rows={"light":row("light",bad)}
    assert tt.choose(snapshot()["metrics"],rows)["selection"] is None


def test_replay_old_hook_as_control():
    rows={"adaptive":row("adaptive",obs(-14,-8)),"light":row("light",obs(-15,-6))}
    m=snapshot()["metrics"]
    assert tt.choose(m,rows)["selection"]=="adaptive"
    assert tt.choose(m,rows,incumbent="light")["selection"] is None
    with pytest.raises(ValueError):
        tt.choose(m,{"adaptive":rows["adaptive"]},incumbent="light")


@pytest.mark.parametrize("field,value",[("program","x"),("rc",1),("source","bad"),("before",obs(-19))])
def test_foreign_arms(field,value):
    rows={"light":row("light",obs(-15)),"adaptive":row("adaptive",obs(-12))}
    rows["adaptive"][field]=value
    with pytest.raises(ValueError):
        tt.choose(snapshot()["metrics"],rows)


def test_removal_of_hold_violation_is_not_an_allowed_setup_probe():
    m=snapshot()["metrics"]
    m.update(hold_wns=-1,hold_tns=-1,hold_violating_endpoints=1)
    with pytest.raises(ValueError):tt.programs(m)


def test_scores_and_floor():
    root=snapshot()["metrics"]
    assert tt.routed_risks(root,root,obs())==["no_score_gain"]
    assert tt.routed_risks(root,root,obs(-19.95))==["small_timing_gain"]
    assert not tt.routed_risks(root,root,obs(-19.9))
    assert not tt.routed_risks(root,root,dict(obs(0,0),setup_violating_endpoints=0))
    dirty=snapshot(drc=3)["metrics"]
    assert not tt.routed_risks(dirty,dirty,obs(-20))


def test_floor_only_for_explicit_worker():
    m=snapshot()["metrics"]
    assert tt.routed_risks(m,m,obs(-19.95),min_gain=0)==[]
    with pytest.raises(ValueError):tt.routed_risks(m,m,obs(-19),min_gain=float('nan'))


def test_hook_authorization_and_post_hook(project, monkeypatch):
    cfg=project/"constraints/config.mk"
    c=cfg.read_text()+"export POST_GLOBAL_ROUTE_TCL = preserve.tcl\n"
    cfg.write_text(c)
    m=snapshot()["metrics"]
    config=policy.trial_policy()
    f=project/"policy.json"
    monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE",str(f))
    f.write_text(json.dumps(config))
    with pytest.raises(ValueError):tt.install(project,m,"adaptive")
    assert cfg.read_text()==c and not (project/"constraints/rsi36.tcl").exists()
    config['allowed_timing_hooks']['PRE_GLOBAL_ROUTE_TCL']['rsi36.tcl']=tt.digest(tt.programs(m)['adaptive'])
    f.write_text(json.dumps(config))
    with pytest.raises(ValueError):tt.install(project,m,"light")
    tt.install(project,m,"adaptive")
    assert cfg.read_text().startswith(c)
    with pytest.raises(ValueError):tt.install(project,m,"adaptive")


def test_unknown_hook_never_overwritten(project):
    f=project/"constraints/rsi33.tcl"
    f.write_text("custom")
    cfg=project/"constraints/config.mk"
    cfg.write_text(f"\nexport PRE_GLOBAL_ROUTE_TCL = {f}\n")
    with pytest.raises(ValueError):tt.install(project,snapshot()["metrics"],"adaptive")
    assert f.read_text()=="custom"


@pytest.mark.parametrize("count",[True,None,-1,1,10])
def test_macro_refusal(worker,project,count):
    worker.store.design.return_value={"detail":{"acquisition":{"macro_count":count}}}
    p=snapshot()
    with pytest.raises(ValueError,match="macro"):
        worker.refine_signed("j","d",project,p,p,{},macro_count=count)
    assert worker._explore("j","d",project,p,{},time.time()+500)==(None,"unqualified_macro_context")
    worker._sh.assert_not_called()


def test_budget_before_eda(worker,project,monkeypatch):
    worker.store.design.return_value={"detail":{"acquisition":{"macro_count":0}}}
    monkeypatch.setattr(native,"_timing_cost",lambda *args:300)
    assert worker._explore("j","d",project,snapshot(),{},time.time()+350)[0] is None
    worker._sh.assert_not_called()


def test_control_flags():
    cmd=argparse.ArgumentParser()
    native.add_cli(cmd.add_subparsers(),lambda:None)
    args=["repair-timing","--source","rtl","--top","dut","--period-ps","400"]
    assert not cmd.parse_args(args).explore_setup and cmd.parse_args(args+["--explore-setup"]).explore_setup
    assert native.SetupExplorationPipeline.worker_policy!=native.TimingPipeline.worker_policy


def test_zero_score_does_not_launch_signoff(worker,project):
    base=snapshot()
    def route(*args,**kw):
        _routed_report(project/"backend/RUN_next",base)
        return 0
    worker._sh=Mock(side_effect=route)
    out={}
    with native.reversible(project):
        response=worker._branch("j","dut",project,base,base,base,"speed",out)
    assert response["risks"]==["no_score_gain"] and worker._sh.call_count==1
    assert out["timing_screen"]["skipped_signoff"] is True


def test_isolated_probes_and_digest_check(worker,project,monkeypatch):
    monkeypatch.setattr(probe, "verify_corner", lambda *args: None)
    monkeypatch.delenv("R2G_REPAIR_ACTION_POLICY_FILE",raising=False)
    monkeypatch.setattr(probe,"toolchain",lambda:(project,Path("/stub"),[]))
    parent=snapshot()
    parent["rtl"]={"a.v":"a"*64}
    folder=project/"backend/RUN_0/results"
    for ext in ["odb","sdc"]:(folder/("4_cts."+ext)).write_text("same")
    (project/"agent_logs").mkdir()
    def run(jid,name,stage,cmd,path,timeout):
        assert cmd[0]=="/stub" and 0<timeout<=180
        d=Path(cmd[-1]).parent
        assert (d/"db/4_cts.sdc").read_text()=="same"
        with (path/"agent_logs/repair.log").open("a") as log:
            log.write(output(obs(-12,-8) if "-setup_margin 5 " in Path(cmd[-1]).read_text() else obs(-15)))
        return 0
    worker._sh=Mock(side_effect=run)
    record=probe.probe(worker,"j","dut",project,parent,cutoff=time.time()+100)
    assert tt.recheck(project,parent,record)["selection"]=="adaptive" and worker._sh.call_count==2
    altered=deepcopy(record)
    altered["plan"]["selection"]="light"
    with pytest.raises(ValueError):tt.recheck(project,parent,altered)
    (folder/"4_cts.sdc").write_text("changed")
    with pytest.raises(ValueError):tt.recheck(project,parent,record)


def test_budget_exceeded_keeps_checked_parent(worker,project,monkeypatch):
    monkeypatch.setattr(probe, "verify_corner", lambda *args: None)
    p=snapshot()
    monkeypatch.setattr(native,"check_environment",lambda:None)
    monkeypatch.setattr(native,"observe",lambda _:p)
    monkeypatch.setattr(native,"_timing_cost",lambda *a:100)
    monkeypatch.setattr(tt,"recheck",lambda *a:{"selection":"adaptive"})
    worker._check_design_budget.side_effect=[time.time()+400,native.pipeline.DesignBudgetExpired()]
    def branch(*args,**kwargs):
        (project/"reports/verdict").write_text("candidate")
        return {"accepted":True}
    worker._branch=branch
    with pytest.raises(native.pipeline.DesignBudgetExpired):
        worker.refine_signed("j","n",project,p,p,{},macro_count=0)
    assert (project/"reports/verdict").read_text()=="RUN_0"


def test_parent_specific_policy(project, monkeypatch):
    path=project/"policy"
    m=snapshot()["metrics"]
    path.write_text(json.dumps(policy.setup_policy(m)))
    monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE",str(path))
    options=tt.programs(m)
    for action in ("light","adaptive"):
        policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL","rsi36.tcl",hook=options[action])
    for hook in (options["sizing"],options["adaptive"]+" ",tt.programs(snapshot(setup=-80)["metrics"])["adaptive"]):
        with pytest.raises(ValueError):
            policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL","rsi36.tcl",hook=hook)


def test_installed_control_requires_exact_text(project):
    cfg=project/"constraints/config.mk"
    old=project/"constraints/rsi33.tcl"
    cfg.write_text(cfg.read_text()+f"export PRE_GLOBAL_ROUTE_TCL = {old}\n")
    old.write_text(policy.light_program())
    assert tt.incumbent(project)=="light"
    old.write_text(old.read_text()+"# changed")
    with pytest.raises(ValueError):
        tt.incumbent(project)


def test_setup_filters_request_real_count(worker,project,monkeypatch):
    from r2g_agent import rtl_search
    designs=Mock(return_value=[])
    monkeypatch.setattr(rtl_search,"designs_in",designs)
    for filters in ({},{"macros":"any","testbench":"required"}):
        with pytest.raises(ValueError,match="usable root"):
            native.start_local(None,project,"dut",period_ps=400,filters=filters,explore_setup=True)
        assert designs.call_args.kwargs["filters"]==dict(filters,macros="none")
    with pytest.raises(ValueError,match="macro-free"):
        native.start_local(None,project,"dut",period_ps=400,filters={"min_macros":1},explore_setup=True)


def test_corner_change_refused(project,monkeypatch):
    run=project/"backend/RUN_0"
    (run/"logs").mkdir()
    libraries="".join("read_liberty /private/asap7/"+line.split("  ")[1]+"\n"
                      for line in probe.KIT.splitlines() if "  lib/" in line)
    for name in ["4_1_cts","6_report"]:
        (run/"logs"/(name+".log")).write_text(libraries)
    probe.verify_corner(project,run)
    with monkeypatch.context() as mp:
        mp.setenv("ASAP7_USE_VT","SLVT")
        with pytest.raises(ValueError):probe.verify_corner(project,run)
    (run/"logs/6_report.log").write_text(libraries.replace("_FF_","_TT_"))
    with pytest.raises(ValueError):probe.verify_corner(project,run)


@pytest.mark.parametrize("cost",[None,200])
def test_second_budget_guard(project,worker,monkeypatch,cost):
    base=snapshot()
    monkeypatch.setattr(native,"_resume",lambda *a:{"FROM_STAGE":"route"})
    monkeypatch.setattr(tt,"route_evidence",lambda *a:None)
    monkeypatch.setattr(probe,"verify_corner",lambda *a:None)
    monkeypatch.setattr(native,"_timing_cost",lambda p,m,signoff_only:cost if signoff_only else 0)
    def route(*args,**kw):
        _routed_report(project/"backend/RUN_next",base,finish__timing__setup__tns=-10)
        return 0
    worker._sh=Mock(side_effect=route)
    out={}
    with native.reversible(project):
        response=worker._branch("j","dut",project,base,base,base,"light",out,refinement="light",limit=210)
    assert response["risks"]==["insufficient_signoff_budget"] and worker._sh.call_count==1
    assert out["timing_screen"]["skipped_signoff"] is True


def test_price_only_future_signoff():
    price=tt.signoff_value(obs(-100),obs(-99),1800,2)
    assert price["pct_per_signoff_hour"]==pytest.approx(2) and price["worthwhile"]
    assert not tt.signoff_value(obs(-100),obs(-99),3600,2)["worthwhile"]
    assert tt.signoff_value(obs(-100),obs(-99),3600,0)["worthwhile"]
    assert tt.signoff_value(obs(-100),obs(0),7200,100)["worthwhile"]


@pytest.mark.parametrize("rate",[True,-1,float("nan"),float("inf")])
def test_invalid_rate_does_not_start_worker(rate):
    with pytest.raises(ValueError):
        native.SetupExplorationPipeline(None,min_gain_pct_per_hour=rate)


def test_rate_is_opt_in_and_part_of_recovery_policy(worker,project,monkeypatch):
    monkeypatch.setattr(native.TimingPipeline,"__init__",lambda *a:None)
    old=native.SetupExplorationPipeline(None)
    new=native.SetupExplorationPipeline(None,min_gain_pct_per_hour=2)
    assert old.worker_policy!=new.worker_policy and old.min_gain_pct_per_hour==0
    with pytest.raises(ValueError,match="explore-setup"):
        native.start_local(None,project,"dut",period_ps=400,filters={},min_gain_pct_per_hour=2)


def test_low_return_stops_after_route(worker,project,monkeypatch):
    base=snapshot()
    worker.min_gain_pct_per_hour=2.
    monkeypatch.setattr(native,"_resume",lambda *a:{"FROM_STAGE":"route"})
    monkeypatch.setattr(tt,"route_evidence",lambda *a:None)
    monkeypatch.setattr(probe,"verify_corner",lambda *a:None)
    monkeypatch.setattr(native,"_timing_cost",lambda p,m,signoff_only:3600)
    def route(*args,**kw):
        _routed_report(project/"backend/RUN_next",base,finish__timing__setup__tns=-19.8)
        return 0
    worker._sh=Mock(side_effect=route)
    out={}
    with native.reversible(project):
        response=worker._branch("j","dut",project,base,base,base,"light",out,refinement="light",limit=4200)
    assert response["risks"]==["low_gain_per_signoff_hour"] and worker._sh.call_count==1
    assert out["timing_screen"]["skipped_signoff"] and not out["signoff_value"]["worthwhile"]
    assert (project/"reports/verdict").read_text()=="RUN_0"
