"""Synthetic on-disk verification fixtures. No tool or network invocation."""
from pathlib import Path
from hashlib import sha256
import json

import pytest

from r2g_agent import harness_branch50 as b, pipeline


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (value if isinstance(value,str) else json.dumps(value)).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def make_run(path, name, defect=None):
    run = path/"backend"/name
    new = name != "RUN_base"
    gds = write(run/"results/6_final.gds", name+"-gds")
    deffile = write(run/"results/6_final.def", name+"-def")
    write(run/"results/6_final.sdc", "old" if defect != "sdc" else "new")
    write(run/"results/1_2_yosys.v","netlist")
    write(run/"results/4_cts.sdc","constraint")
    lineage = {}
    links = {"synth":"1_synth.odb", "floorplan":"2_floorplan.odb",
             "place":"3_place.odb", "cts":"4_cts.odb"}
    for stage, f in links.items():
        h = write(run/"results"/f, f)
        lineage[stage] = dict(verified=True, source="recorded", artifact=f,
                              sha256=h, parent_sha256=h)
    if defect == "cts":
        lineage["cts"]["parent_sha256"]="9"*64
    write(run/"resume_meta.json", dict(from_stage="route", enforced=True, reused_stages=list(links),
                                       parent_lineage=lineage))
    write(run/"run-meta.json", dict(run_tag=name,make_status=0,finish_completed=True))
    write(run/"flow.log", "R2G_ECO_BEGIN\nR2G_ECO_END\n" * (2 if defect=="marker" else 1))
    libs = "".join("read_liberty /tmp/asap7/"+line.split("  ")[1]+"\n"
                   for line in b.probe.KIT.splitlines() if "  lib/" in line)
    for log in ("4_1_cts","6_report"):
        write(run/"logs"/(log+".log"), libs if defect!="corner" else "wrong")
    write(run/"reports_orfs/6_finish.rpt",
          " 0 0 clock core_clk (rise edge)\n 125 "+("130" if defect=="clock" else "125")+
          " clock core_clk (rise edge)\n")
    power = 1.06 if defect == "power" else 1.
    wns = -5. if defect == "setup" else -3.
    tns = -9. if new else -12.
    sta=dict(finish__design__core__area=4.,finish__design__die__area=6.,
             finish__power__total=power,finish__power__leakage__total=.5,
             finish__design__instance__area__stdcell=2.,finish__flow__errors__count=0)
    hold = -1 if defect=="hold" else 0
    for phase, worst, total in (("setup",wns,tns),("hold",hold,hold)):
        sta["finish__timing__"+phase+"__ws"] = worst
        sta["finish__timing__"+phase+"__tns"] = total
        sta["finish__timing__drv__"+phase+"_violation_count"] = int(total < 0)
    write(run/"logs/6_report.json", sta)
    write(run/"rcx/6_final.spef",name)
    write(path/"rcx/6_final.spef",name)
    write(path/"backend/.r2g_signoff_run",
          dict(run_tag=name,gds_sha256=gds,def_sha256=deffile,run_dir=str(run)))
    count=int(defect=="drc")
    groups={"A":dict(complete=True,exit=0,wall_s=1.,rules_executed=333)}
    if not count and defect!="group":
        groups["B"]=dict(complete=True,exit=0,wall_s=1.,rules_executed=1)
    proof=dict(run_tag=name,gds_sha256=gds,def_sha256=deffile)
    common=dict(run_tag=name,gds_sha256=gds,provenance=proof,wall_s=1.)
    if defect=="lineage":
        proof=dict(proof,run_tag="RUN_other")
    reports={
        "lvs.json":dict(common,tool="calibre",status="clean",verdict="CORRECT",
                        mismatch_count=int(defect=="lvs"),deck_sha256=b.LVS),
        "drc.json":dict(common,engine="calibre",status="fail" if count else "clean",total_violations=count,
                         rules_expected=334,rules_executed=334-count,groups=groups,
                         categories={"M5.S.4":{"count":1}} if count else {},
                         drc_mode="full_signoff_flat",slow_check_skipped_after_violations=bool(count),
                         deck_sha256=b.DRC if defect!="deck" else "0"*64),
        "timing_check.json":dict(tier="minor",time_unit_ns=.001,tns=tns,wns=wns,hold_wns=hold,hold_tns=hold)}
    manifest=dict(platform="asap7",strict_missing=[],strict_clean=False,
                  confirming_run=dict(proof,consensus=True),
                  constraint=dict(sdc_sha256=b.cache.file_digest(path/"constraints/constraint.sdc"),
                                  final_timing_tier="minor",final_timing_wns=wns,
                                  relaxations=["relaxed"] if defect=="relaxed" else []),
                  reports={k:dict(present=True,sha256=write(path/"reports"/k,v),run_tag=name)
                           for k,v in reports.items()})
    write(path/"reports/signoff_manifest.json",manifest)


class FakePipeline:
    def __init__(self):
        self.calls=[]
        self.defect=None

    def _check_cancel(self,jid):
        pass

    def _check_design_budget(self,jid,name):
        pass

    def _sh(self,jid,name,stage,cmd,project,env,timeout):
        self.calls.append((cmd,env,timeout))
        assert stage=="repair" and cmd[2:]==[str(project),"asap7"] and timeout>0
        if len(self.calls)==1:
            assert env["FROM_STAGE"]=="route"
            assert Path(env["R2G_ORFS_REAL_MAKE"]).read_text()==b._ANCHOR
            assert env["RSI50_ODB"]==b.cache.file_digest(project/"backend/RUN_base/results/4_cts.odb")
            assert env["RSI50_SDC"]==b.cache.file_digest(project/"backend/RUN_base/results/4_cts.sdc")
            make_run(project,"RUN_trial",self.defect)
            if self.defect=="script":
                write(project/"constraints/rsi50.tcl","oops")
            if self.defect=="route":
                return 1
            if isinstance(self.defect,type):
                raise self.defect()
        else:
            assert not env
            if self.defect=="config":
                write(project/"constraints/config.mk","oops")
            if self.defect=="signoff":
                return 1
        return 0


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(b.native,"site",lambda:None)
    monkeypatch.setenv("ORFS_ROOT",str(tmp_path/"orfs"))
    for key in ("ASAP7_USE_VT","LIB_FILES","CORNER","CORNERS","LIB_MODEL","R2G_REPAIR_ACTION_POLICY_FILE",
                "FROM_STAGE","ORFS_STAGES","PRE_GLOBAL_ROUTE_TCL","POST_GLOBAL_ROUTE_TCL","R2G_SIGNOFF_GATE"):
        monkeypatch.delenv(key,raising=False)
    path=tmp_path/"trial"
    write(path/"metadata.json",{"top":"design"})
    write(path/"constraints/config.mk","export DESIGN_NAME = design\n")
    write(path/"constraints/constraint.sdc","fixed")
    write(path/"rtl/top.v","net")
    make_run(path,"RUN_base")
    for suffix in ("odb","sdc"):
        f="4_cts."+suffix
        write(tmp_path/"orfs/flow/results/asap7/design/trial"/f,(path/"backend/RUN_base/results"/f).read_text())
    return FakePipeline(),path,b.native.observe(path)


def execute(setup, *, keep=False, program=None, period=125):
    pipe,path,old=setup
    p=b.forge.build([["setup",1,50]]) if program is None else program
    return b.run(pipe,"job","design",path,old,p,limit_s=60,keep=keep,period_ps=period)


@pytest.mark.parametrize("keep",[True, False])
def test_signed_win_with_separate_selection(setup,keep):
    pipe,path,parent=setup
    result=execute(setup,keep=keep)
    assert result["verified"] and result["accepted"] and result["kept"]==keep
    assert result["gain"]>0 and result["seconds"]>0 and result["signoff"]["rules"]==334
    assert result["proof"]==b.ev.digest({k:v for k,v in result.items() if k!="proof"})
    assert len(pipe.calls)==2 and pipe.calls[1][2]<pipe.calls[0][2]
    assert b.native.observe(path)==(result["candidate"] if keep else parent)
    assert (path/"constraints/rsi50.tcl").exists()==keep


@pytest.mark.parametrize("defect",["power","setup","hold","drc"])
def test_signed_rejection(setup,defect):
    pipe,path,old=setup
    pipe.defect=defect
    result=execute(setup,keep=True)
    assert result["verified"] and not result["accepted"] and not result["kept"]
    assert result["gain"]==0 and result["risks"]
    assert b.native.observe(path)==old


@pytest.mark.parametrize("defect",["cts","sdc","clock","deck","lvs","group","lineage","marker","script","config",
                                   "route","signoff","corner","relaxed"])
def test_incomplete_trial_is_billed_without_credit(setup,defect):
    pipe,path,old=setup
    pipe.defect=defect
    result=execute(setup,keep=True)
    assert result["error"] and not result["accepted"] and not result["verified"]
    assert result["seconds"]>0 and result["gain"]==0
    assert b.native.observe(path)==old and not (path/"backend/RUN_trial").exists()


@pytest.mark.parametrize("fault",[pipeline.Cancelled,pipeline.ShuttingDown,
                                  pipeline.DesignBudgetExpired,pipeline.StopUnconfirmed])
def test_control_signals_propagate(setup,fault):
    pipe,path,old=setup
    pipe.defect=fault
    with pytest.raises(fault):
        execute(setup,keep=True)
    if fault is pipeline.StopUnconfirmed:
        assert (path/"backend/RUN_trial").exists()
    else:
        assert b.native.observe(path)==old


@pytest.mark.parametrize("invalid",["hook","program","command","policy","resume","budget","clock"])
def test_refusal_before_launch(setup,invalid,monkeypatch):
    pipe,path,old=setup
    program=b.forge.build([["setup",1,50]])
    if invalid=="hook":
        write(path/"constraints/rsi50.tcl","preexisting")
    elif invalid=="policy":
        monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE",str(path/"missing"))
    elif invalid=="resume":
        monkeypatch.setenv("ORFS_ROOT",str(path/"wrong"))
    elif invalid=="program":
        program=b.forge.build([["power",1]])
    elif invalid=="command":
        program["steps"][0][2]="99; etc"
    if invalid in ("budget","clock"):
        with pytest.raises(ValueError):
            b.run(pipe,"job","design",path,old,program,limit_s=0 if invalid=="budget" else 60,period_ps=130)
    else:
        assert not execute(setup,program=program)["verified"]
    assert not pipe.calls and b.native.observe(path)==old


def test_parallel_shadow_and_adoption_do_not_share_paths(setup,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    first,path,old=setup
    other=tmp_path/"separate"
    write(other/"metadata.json",{"top":"design"})
    write(other/"constraints/config.mk","export DESIGN_NAME = design\n")
    write(other/"constraints/constraint.sdc","fixed")
    write(other/"rtl/top.v","net")
    make_run(other,"RUN_base")
    for suffix in ("odb","sdc"):
        f="4_cts."+suffix
        write(tmp_path/"orfs/flow/results/asap7/design/separate"/f,
              (other/"backend/RUN_base/results"/f).read_text())
    second=FakePipeline()
    sibling=second,other,b.native.observe(other)
    with ThreadPoolExecutor(2) as pool:
        shadow=pool.submit(execute,setup)
        active=pool.submit(execute,sibling,keep=True)
    assert shadow.result()["accepted"] and active.result()["kept"]
    assert b.native.observe(path)==old
    assert b.native.observe(other)==active.result()["candidate"]
    assert first.calls[0][1]["R2G_ORFS_REAL_MAKE"]!=second.calls[0][1]["R2G_ORFS_REAL_MAKE"]


def test_broken_restoration_is_fatal(setup,monkeypatch):
    from contextlib import contextmanager
    original=b.native.reversible

    @contextmanager
    def broken_restore(path):
        with original(path) as values:
            yield values
        write(path/"rtl/top.v","changed")

    monkeypatch.setattr(b.native,"reversible",broken_restore)
    with pytest.raises(RuntimeError,match="failed to restore"):
        execute(setup)


@pytest.mark.parametrize("keep,status,defect",[(True,True,None),(True,False,None),(True,None,None),
                                              (True,1,None),(False,False,None),(True,False,"hold")])
def test_recheck_release_after_signoff(setup,keep,status,defect):
    pipe,path,old=setup
    pipe.defect=defect
    called=[]

    def active():
        assert len(pipe.calls)==2 and b.native.observe(path)["run"]=="RUN_trial"
        called.append(True)
        return status

    result=b.run(pipe,"job","design",path,old,b.forge.build([["setup",1,50]]),
                 limit_s=60,keep=keep,keep_if_active=active)
    eligible=keep and defect is None
    assert bool(called)==eligible and result["verified"]
    assert result["superseded"]==(eligible and status is not True)
    assert result["accepted"]==(defect is None)
    assert result["kept"]==(eligible and status is True)
    assert b.native.observe(path)==(result["candidate"] if result["kept"] else old)
