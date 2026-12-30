"""Offline tests. All physical stages are synthetic."""
import argparse
import json
import time
from unittest.mock import Mock
import pytest
from test_pipeline33 import snapshot, project
from r2g_agent import (harness_pipeline33 as worker, harness_policy35 as policy,
                       harness_closure37 as closure, harness_timing36 as timing,
                       harness_probe36 as probe, project as prep)


def measurement(project, slack=3.5, errors=0):
    path = project/"backend/RUN_0/logs"
    path.mkdir(exist_ok=True)
    (path/"5_1_grt.json").write_text(json.dumps({
        "globalroute__timing__setup__ws": slack,
        "globalroute__flow__errors__count": errors}))


def receipt(reason="no_safe_estimated_gain"):
    return dict(plan=dict(reason=reason, selection=None), trials={"light": {"rc": 0}}, denied=[])


@pytest.mark.parametrize("grt,expected", [(-10.1, None), (-10, None), (-9.9, 2), (3.5, 15), (14, 25), (14.1, None)])
def test_margin_uses_measured_optimism(grt, expected):
    assert closure.feedback(snapshot()["metrics"], grt)["margin_ps"] == expected


@pytest.mark.parametrize("key", ["many", "deep", "drc", "hold", "closed"])
def test_ineligible_parent(key):
    m = snapshot(drc=int(key == "drc"), setup={"deep": -46, "closed": 0}.get(key, -20))["metrics"]
    if key == "many":
        m["setup_violating_endpoints"] = 17
    if key == "hold":
        m.update(hold_wns=-1, hold_tns=-1, hold_violating_endpoints=1)
    assert closure.feedback(m, 0)["margin_ps"] is None


@pytest.mark.parametrize("bad", ["failed", "denied", "selected", "missing", "empty"])
def test_does_not_replace_cts_candidate_or_failed_probe(project, bad):
    r = receipt()
    if bad == "failed": r["trials"]["light"]["rc"] = 1
    if bad == "denied": r["denied"] = ["adaptive"]
    if bad == "selected": r["plan"]["selection"] = "light"
    if bad == "missing": r["plan"]["reason"] = "no_valid_measurement"
    if bad == "empty": r["trials"] = {}
    assert closure.select(project, snapshot(), r, {}) is None


@pytest.mark.parametrize("bad", [1, 0, 26, True, "2", "3;exit", 2.5])
def test_only_bounded_integer_knobs(bad):
    with pytest.raises(ValueError):
        closure.program(bad)


def test_install_exact_authorization_and_rollback(project, monkeypatch):
    original = (project/"constraints/config.mk").read_bytes()
    hook = project/"constraints/rsi37.tcl"
    measurement(project)
    approved = closure.measure(project, snapshot())
    path = project/"policy.json"
    rule = policy.setup_policy(snapshot()["metrics"])
    path.write_text(json.dumps(rule))
    monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE", str(path))
    with pytest.raises(ValueError, match="authorized"):
        closure.install(project, snapshot(), approved)
    assert not hook.exists()
    rule["allowed_timing_hooks"]["PRE_GLOBAL_ROUTE_TCL"]["rsi37.tcl"] = timing.digest(closure.program(15))
    path.write_text(json.dumps(rule))
    with worker.reversible(project):
        closure.install(project, snapshot(), approved)
        assert hook.read_text() == closure.program(15)
        assert str(hook) in (project/"constraints/config.mk").read_text()
    assert not hook.exists() and (project/"constraints/config.mk").read_bytes() == original
    measurement(project, 3.51)
    with pytest.raises(ValueError, match="changed"):
        closure.install(project, snapshot(), approved)
    assert not hook.exists()


def test_needs_grt_success_and_actual_margin(project, monkeypatch):
    measurement(project, errors=1)
    with pytest.raises(ValueError):
        closure.measure(project, snapshot())
    measurement(project)
    arm = closure.measure(project, snapshot())
    monkeypatch.setattr(timing, "verify_route", Mock())
    dest = project/"backend/RUN_0"
    for n in (150, 1, 15):
        (dest/"logs/5_1_grt.log").write_text(f"R2G_ECO_END\nrepair_timing -setup_margin {n} -hold_margin 0\n")
        if n == 15:
            closure.verify(project, dest, snapshot(), arm)
        else:
            with pytest.raises(ValueError, match="did not use"):
                closure.verify(project, dest, snapshot(), arm)


def test_dispatch_only_on_enabled_worker(project, monkeypatch):
    p = snapshot()
    w = object.__new__(worker.ResidualClosurePipeline)
    w.store = Mock()
    w.store.design.return_value = {"detail":{"acquisition":{"macro_count":0}}}
    w._stage = Mock()
    monkeypatch.setattr(worker, "_resume", lambda *a: {"FROM_STAGE":"route"})
    monkeypatch.setattr(worker, "_timing_cost", lambda *a: 10)
    monkeypatch.setattr(probe, "probe", lambda *a, **kw: receipt())
    monkeypatch.setattr(timing, "recheck", lambda *a: receipt()["plan"])
    measurement(project)
    record = {}
    for enabled in (False, True):
        w.close_residual = enabled
        selected, _ = w._explore("j", "d", project, p, record, time.time()+90)
        assert selected == ("residual" if enabled else None)
    assert record["route_feedback"]["margin_ps"] == 15
    w.store.design.return_value["detail"]["acquisition"]["macro_count"] = 1
    assert w._explore("j", "d", project, p, {}, time.time()+90)[0] is None
    parser = argparse.ArgumentParser()
    worker.add_cli(parser.add_subparsers(), None)
    args = ["repair-timing","--source",str(project),"--top","dut","--period-ps","300"]
    assert not parser.parse_args(args).close_residual
    assert parser.parse_args(args+["--close-residual"]).close_residual


def test_grid_requires_matching_macro_pins(project):
    root = project/"platform"
    lef = root/"lef/fakeram7_256x32.lef"
    lef.parent.mkdir(parents=True)
    grid = root/"openRoad/pdn/grid_strategy-M1-M2-M5-M6.tcl"
    grid.parent.mkdir(parents=True)
    grid.write_text("add_pdn_connect -grid g -layers {M4 M5}\n")
    text = "".join(f"  PIN {pin}\n    USE {use} ;\n    PORT\n      LAYER M4 ;\n    END\n  END {pin}\n"
                   for pin, use in (("VDD","POWER"), ("VSS","GROUND")))
    meta = {"macros": {lef.stem: {"lef": str(lef)}}}
    for bad in (text.replace("POWER", "GROUND"), text.replace("M4", "M5")):
        lef.write_text(bad)
        with pytest.raises(ValueError):
            prep._asap7_macro_grid(project, meta, {lef.stem: 4})
    lef.write_text(text)
    assert prep._asap7_macro_grid(project, meta, {lef.stem: 4}).read_bytes() == grid.read_bytes()
    assert meta["macro_pdn"]["recipe"] == "asap7_ram_m4_m5"


def test_pin_first_is_bounded_and_loses_ties():
    metrics = snapshot()["metrics"]
    options = timing.programs(metrics)
    assert "pin_first" not in timing.programs(snapshot(setup=-45)["metrics"])
    assert 'swap sizeup unbuffer buffer' in options["pin_first"]
    before = dict(setup_wns=-10, setup_tns=-20, hold_tns=0, hold_wns=3)
    rows = {k:dict(before=before,after=dict(before,setup_tns=-12),source="parent",rc=0,
                   program=timing.digest(options[k])) for k in ["pin_first","light"]}
    assert timing.choose(metrics, rows)["selection"] == "light"
    rows["pin_first"]["after"]["setup_tns"] = -10
    assert timing.choose(metrics, rows)["selection"] == "pin_first"
    rows["pin_first"]["after"].update(hold_wns=-1,hold_tns=-1)
    assert timing.choose(metrics, rows)["selection"] == "light"


@pytest.fixture
def spread(project,monkeypatch):
    from r2g_agent import backend
    for key in ("R2G_REPAIR_ACTION_POLICY_FILE","PLACE_DENSITY","PLACE_DENSITY_LB_ADDON"):
        monkeypatch.delenv(key,raising=False)
    example=dict(top="dut",platform="sky130hd",sizing={"binding":"macros","macros":{"count":2}})
    (project/"metadata.json").write_text(json.dumps(example))
    (project/"constraints/config.mk").write_text("export DIE_AREA = 0 0 1500 1500\n")
    run=project/"backend/RUN_0"
    (run/"run-meta.json").write_text(json.dumps(dict(design_name="dut",platform="sky130hd",
        run_tag=run.name,make_status=124,finish_completed=False)))
    (run/"flow.log").write_text("Minimum Feasible Density 0.0800\nPlacement target density: 0.6036\n"
                                "[INFO DRT-0199]   Number of violations = 8611.\n")
    (run/"stage_log.jsonl").write_text("".join(json.dumps(dict(stage=name,elapsed_s=t,status=code))+"\n"
        for name,t,code in [("place",92,0),("cts",12,0),("route",1200,124)]))
    return project,run,lambda budget=1600:backend.macro_spread(project,run,remaining=budget)


@pytest.mark.parametrize("bad",["density","short","no_macros","wrong_design","clock","policy","clean","crowded"])
def test_macro_retry_does_not_overreach(spread,monkeypatch,bad):
    project, run, choose=spread
    assert choose()["config_edits"] == {"PLACE_DENSITY_LB_ADDON":"0.20"}
    if bad=="density":monkeypatch.setenv("PLACE_DENSITY","0.5")
    if bad=="policy":monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE","fixed.json")
    if bad=="short":
        assert choose(1494) is None
        return
    edits=dict(no_macros=(project/"metadata.json",'"count": 2','"count": 0'),
               wrong_design=(run/"run-meta.json",'dut','other'),
               clock=(run/"stage_log.jsonl",'route','cts'),
               clean=(run/"flow.log",'8611','0'),crowded=(run/"flow.log","0.0800","0.7000"))
    if bad in edits:
        path,old,new=edits[bad]
        path.write_text(path.read_text().replace(old,new))
    assert choose() is None


@pytest.mark.parametrize("case", ["success","stale","incomplete","no_gds","timeout","unchanged","foreign","no_clean"])
def test_macro_retry_restores_on_error(spread,case):
    project,run,choose=spread
    w=object.__new__(worker.TimingPipeline)
    w._stage=Mock()
    w.store=Mock()
    def retry(*a, **kw):
        if case=="timeout":return 124
        if case=="stale":return 0
        d=run.parent/"RUN_1"
        (d/"final").mkdir(parents=True)
        (d/"run-meta.json").write_text(json.dumps(dict(run_tag=d.name,make_status=0,platform="sky130hd",
            design_name="dut",finish_completed=case!="incomplete")))
        floor=dict(parent_run="RUN_X" if case=="foreign" else run.name,source="recorded",verified=True,
                   sha256="same",parent_sha256="same")
        (d/"resume_meta.json").write_text(json.dumps(dict(from_stage="place",enforced=True,
            no_clean=case=="no_clean",parent_lineage={"floorplan":floor})))
        (d/"stage_log.jsonl").write_text("".join(json.dumps(dict(stage=k,status=0))+"\n"
                            for k in ["place","cts","route","finish"]))
        (d/"flow.log").write_text("Placement target density: "+("0.6036" if case=="unchanged" else "0.27"))
        if case!="no_gds":(d/"final/6_final.gds").write_bytes(b"fixture")
        return 0
    w._sh=Mock(side_effect=retry)
    cfg=project/"constraints/config.mk"
    original=cfg.read_bytes()
    rc={"success":0,"timeout":124}.get(case,1)
    assert w._retry_macro_placement("jid","dut",project,"sky130hd",4,choose())==rc
    env=w._sh.call_args.kwargs["env"]
    assert env["FROM_STAGE"]=="place" and env["R2G_RESUME_NO_CLEAN"]=="0" and "finish" in env["ORFS_STAGES"]
    assert (cfg.read_bytes()==original)==(rc!=0)
    assert (choose() is None)==(rc==0)


@pytest.mark.parametrize("extra", ["", ',"globalroute__timing__setup__ws":3.5', ',"globalroute__flow__errors__count":0'])
def test_iterative_grt_counters_are_not_terminal_metrics(project, extra):
    measurement(project)
    path=project/"backend/RUN_0/logs/5_1_grt.json"
    raw=path.read_text()
    key="globalroute__global_route__fastroute__run_s"
    path.write_text('{"%s":2,"%s":5,' % (key,key)+raw[1:-1]+extra+"}")
    if extra:
        with pytest.raises(ValueError):closure.measure(project,snapshot())
    else:
        assert closure.measure(project,snapshot())["margin_ps"]==15


@pytest.mark.parametrize("accept",[False,True])
def test_signed_api_uses_same_residual_plan_and_rollback(project, monkeypatch, accept):
    p=snapshot()
    w=object.__new__(worker.ResidualClosurePipeline)
    monkeypatch.setattr(worker,"site",lambda:None)
    monkeypatch.setattr(worker,"check_environment",lambda:None)
    monkeypatch.setattr(worker,"_timing_cost",lambda *args:10)
    monkeypatch.setattr(probe,"verify_corner",lambda *args:None)
    monkeypatch.setattr(timing,"recheck",lambda *args:receipt()["plan"])
    w._check_design_budget=Mock(return_value=time.time()+400)
    measurement(project)
    file=project/"policy.json"
    file.write_text(json.dumps(policy.closure_policy(project,p)))
    monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE",str(file))
    policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL","rsi36.tcl",hook=timing.programs(p["metrics"])["pin_first"])
    marker=project/"reports/verdict"
    monkeypatch.setattr(worker,"observe",lambda path:dict(p,run=marker.read_text()))
    def branch(*args, **kw):
        assert kw["refinement"]=="residual"
        out=args[-1]
        closure.install(project,p,out["route_feedback"])
        out["candidate"]=dict(p,run="RUN_1")
        marker.write_text("RUN_1")
        return {"accepted":accept}
    w._branch=branch
    r=w.refine_signed("j","dut",project,p,p,receipt(),macro_count=0)
    assert r["accepted"]==accept and r["selected"]==marker.read_text()==("RUN_1" if accept else "RUN_0")
    assert (project/"constraints/rsi37.tcl").exists()==accept


def sta_path(owner="clkbuf_2_2__f_clk", capture="clkbuf_2_1__f_clk"):
    return dict(violated=True,startpoint="FF",text=f"""
  12 1 3 9 20 ^ {owner}/Y (BUFx2_ASAP7_75t_R)
       2 1 21 ^ FF/CLK (DFF)
   1 1 2 4 25 ^ FF/Q (DFF)
   2 1 2 5 30 ^ _101_/Y (INVx1_ASAP7_75t_R)
   3 1 2 5 35 ^ _102_/Y (AND4x1_ASAP7_75t_R)
   1 1 2 5 40 ^ _103_/Y (INVx1_ASAP7_75t_R)
         data arrival time
  11 1 2 8 15 ^ {capture}/Y (BUFx2_ASAP7_75t_R)
""")


def test_bounded_path_targets_and_ties():
    m=snapshot()["metrics"]
    light=timing.programs(m)["light"]
    clocks=closure._targets(sta_path(),"clock_skew",light)
    assert list(clocks)==["path_clock_3","path_clock_4"]
    assert not closure._targets(sta_path(capture="clkbuf_2_2__f_clk"),"clock_skew",light)
    assert not closure._targets(sta_path(),"high_fanout",light)
    gates=closure._targets(sta_path(),"logic_depth",light)
    assert len(gates)==2 and "findInst _102_" in gates["path_gate_0"] and "findInst _101_" in gates["path_gate_1"]
    assert all("swapMaster" in t and "isDoNotTouch" in t and "isFixed" in t and t.count("R2G_ECO_END")==1
               and "set_clock" not in t for t in [*clocks.values(),*gates.values()])
    b=dict(setup_tns=-20,setup_wns=-10,hold_tns=0,hold_wns=2)
    rows={key:dict(rc=0,program=timing.digest(t),source="cts",before=b,after=dict(b,setup_tns=-8))
          for key,t in dict(light=light,**clocks).items()}
    rows["path_clock_3"]["after"].update(setup_tns=0,setup_wns=1,hold_tns=-.1,hold_wns=-.1)
    assert timing.choose(m,rows,targets=clocks)["selection"]=="light"
    rows["path_clock_4"]["after"].update(setup_tns=-1,setup_wns=-1)
    assert timing.choose(m,rows,targets=clocks)["selection"]=="path_clock_4"
    with pytest.raises(ValueError):timing.choose(m,rows)
    rows["path_clock_4"]["program"]="altered"
    with pytest.raises(ValueError):timing.choose(m,rows,targets=clocks)


@pytest.mark.parametrize("owner,master,size",[
    ("_99_;puts", "INVx1",2), ("top/_32_", "INVx1",2), ("_32_", "INVx1",3),
    ("_11_", "BUFx2",3),("clkbuf_2_3__f_clk", "AND4x1",2), ("_11_", "DFF",2),
    ("_11_", "AND4x1",True), ("clkbuf_2_3__f_clk", "BUFx2","4;exit")
])
def test_refuse_untrusted_path_names(owner,master,size):
    with pytest.raises(ValueError):closure._resize(owner,master+"_ASAP7_75t_R",size,"light")


def test_rederive_protected_targets_on_install(project,monkeypatch):
    from r2g_agent import harness_diagnosis33 as diag
    p=snapshot()
    path=project/"backend/RUN_0/reports_orfs/6_finish.rpt"
    path.parent.mkdir(exist_ok=True)
    path.write_text("frozen")
    p["path_report"]=timing.digest("frozen")
    monkeypatch.setattr(diag,"diagnose",lambda _:p["diagnosis"])
    monkeypatch.setattr(diag,"_paths",lambda _:({"max":dict(sta_path(),slack=-10)},False))
    targets=closure.targeted(project,p)
    assert len(targets)==2
    path.write_text("changed")
    with pytest.raises(ValueError,match="mismatch"):
        timing.install(project,p["metrics"],"path_gate_1",parent=p)
    assert not (project/"constraints/rsi36.tcl").exists()


@pytest.mark.parametrize("setup,hold,wns,rc,run",[
    (0,-.36,-.23,0,True),(0,-.36,-.23,1,False),(0,-.6,-.6,0,False),
    (0,-1.1,-.3,0,False),(-.3,-.36,-.2,0,False),(0,0,.2,0,False)])
def test_hold_rescue_requires_measured_small_loss(setup,hold,wns,rc,run):
    row=dict(rc=rc,after=dict(setup_tns=setup,setup_wns=.7,hold_tns=hold,hold_wns=wns))
    arms={"path_clock_4":row, "path_clock_3":row}
    assert closure.hold_rescue("path_clock_3_hold",arms)==run
    assert not closure.hold_rescue("path_clock_4_hold",arms)
    assert not closure.hold_rescue("path_gate_0_hold",arms)
    assert closure.hold_rescue("path_clock_4_hold",{"path_clock_4":row})==run


def test_hold_rescue_is_bound_to_first_trial():
    m=snapshot()["metrics"]
    name="path_clock_3"
    rescue=name+"_hold"
    before=dict(setup_wns=-8,setup_tns=-11,hold_wns=2,hold_tns=0)
    programs={name:"original",rescue:"rescue"}
    after=dict(setup_wns=.5,setup_tns=0,hold_wns=1,hold_tns=0)
    rows={k:dict(rc=0,source="parent",program=timing.digest(v),before=before,after=dict(after)) for k,v in programs.items()}
    with pytest.raises(ValueError,match="unjustified"):timing.choose(m,rows,targets=programs)
    rows[name]["after"].update(hold_wns=-.2,hold_tns=-.5)
    assert timing.choose(m,rows,targets=programs)["selection"]==rescue
    del rows[name]
    with pytest.raises(ValueError,match="unjustified"):timing.choose(m,rows,targets=programs)


def test_safe_standalone_keeps_priority_even_in_combined_receipt():
    m=snapshot()["metrics"]
    b=dict(setup_wns=-7,setup_tns=-10,hold_wns=1,hold_tns=0)
    plans={k:k for k in ("path_clock_3","path_clock_3_hold","path_clock_4")}
    rows={k:dict(rc=0,program=timing.digest(t),source="p",before=b,
                 after=dict(b,setup_wns=1,setup_tns=0)) for k,t in plans.items()}
    rows["path_clock_3"]["after"].update(hold_wns=-.2,hold_tns=-.4)
    rows["path_clock_4"]["after"].update(setup_wns=-.5,setup_tns=-.5)
    assert timing.choose(m,rows,targets=plans)["selection"]=="path_clock_4"
    rows["path_clock_4"]["after"].update(setup_wns=-11,setup_tns=-20)
    assert timing.choose(m,rows,targets=plans)["selection"]=="path_clock_3_hold"
