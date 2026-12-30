"""Cross-stage evidence tests with synthetic ORFS exports. No workers or models."""
import shutil

import pytest

from r2g_agent import (harness_stage32 as stages, harness_physical as ph,
                       rsi_evidence as ev)
from test_forge27 import lab_db
from test_physical27 import exports, write
from test_source31 import screen, staged, _read


def trace(stage, base):
    log = ["read_liberty /kit/AO_RVT_FF_nldm.lib"]
    if stage == "speed":
        log += ["Using ABC speed script.", "abc -script /scripts/abc_speed.script -liberty cells.lib",
                "Running synth_odb.tcl, stage 1_synth", "Running floorplan.tcl, stage 2_1_floorplan"]
    if stage != "cts":
        log += ["Running global_place_skip_io.tcl, stage 3_1_place_gp_skip_io",
                "read_db "+base+"2_floorplan.odb", "read_sdc "+base+"2_floorplan.sdc",
                "Running global_place.tcl, stage 3_3_place_gp",
                "Running resize.tcl, stage 3_4_place_resized"]
        if stage == "place":
            log += ["Repair setup and hold violations...", "repair_timing -repair_tns 100 -verbose"]
        log.append("Running detail_place.tcl, stage 3_5_place_dp")
    cmd = ("repair_timing -setup_margin 1 -hold_margin 0 -repair_tns 50 -verbose" if stage == "cts"
           else "repair_timing -setup_margin 0 -hold_margin 0 -repair_tns 100 -verbose")
    log += ["Running cts.tcl, stage 4_1_cts", "read_db "+base+"3_place.odb",
            "read_sdc "+base+"3_place.sdc", "clock_tree_synthesis -sink_clustering_enable -repair_clock_nets",
            '[INFO CTS-0007] Net "clk" found for clock "core_clk".',
            "[INFO CTS-0008] TritonCTS found 0 clock nets.", cmd, "write_db "+base+"4_1_cts.odb",
            "Running global_route.tcl, stage 5_1_grt", "read_db "+base+"4_cts.odb",
            "read_sdc "+base+"4_cts.sdc", cmd, "Running detail_route.tcl, stage 5_2_route",
            "Running final_report.tcl, stage 6_report", base+"6_final.gds"]
    return "\n".join(log)


@pytest.mark.parametrize(("stage","needle"),[
    ("speed","abc_speed.script"), ("speed","Using ABC speed script."),
    ("place","Repair setup and hold violations..."), ("place","2_floorplan.sdc"),
    ("place","repair_timing -repair_tns 100"), ("cts","3_place.odb"),
    ("cts","3_place.sdc"), ("cts","-setup_margin 1"), ("cts","-repair_tns 50"),
    ("cts","CTS-0008"), ("speed","_RVT_FF_"), ("speed","5_2_route"),
])
def test_require_intervention_in_correct_stage(stage,needle):
    text=trace(stage,"/p/")
    assert stages._trace(stage,text,"/p/")==0
    with pytest.raises(ValueError):
        stages._trace(stage,text.replace(needle,"wrong",1),"/p/")


@pytest.fixture
def pilot(tmp_path,monkeypatch,staged):
    p,ctrl,light,_=staged
    c=p["case"]
    root=tmp_path/"bundle"
    prior=root/"R31"
    d=root/"physical"/c/"place"
    key=c+"/place"
    parent=prior/"physical"/c/"control"
    cfg=(ctrl/"config.mk").read_text().replace("# >>> r2g","export ABC_AREA = 1\n# >>> r2g",1)
    p["baseline"]["config_hash"]=ev.digest(cfg.partition("# >>> r2g")[0])
    p["receipt"]=ev.digest({k:v for k,v in p.items() if k!="receipt"})
    for path in (ctrl,light):
        row=_read(path/"result.json")
        row["config"]=write(path/"config.mk",cfg.encode())
        row["request"]=write(path/"request.json",dict(_read(path/"request.json"),limit=240))
        write(path/"result.json",row)
    control=ph.verify(ctrl,p)
    attempt=ph.verify(light,p,control=control)
    paid={c+"/control":control,c+"/light":attempt}
    shutil.copytree(ctrl,parent)
    (prior/"baseline"/c).mkdir(parents=True)
    shutil.copyfile(ctrl/"6_final.sdc",prior/"baseline"/c/"6_final.sdc")
    monkeypatch.setattr(stages,"PRIOR",write(prior/"receipts.json",paid))
    monkeypatch.setattr(stages.previous,"cohort",lambda _:({c:p},None))
    monkeypatch.setattr(stages.previous,"audit",lambda *a,**kw:paid)
    shutil.copytree(ctrl,d)
    q=dict(_read(parent/"request.json"),id="place",parent=ph._sha((parent/"result.json").read_bytes()),
           inputs={name:ev.digest(name) for name in ("2_floorplan.sdc","2_floorplan.odb")})
    r=dict(_read(parent/"result.json"),stage_worker=stages.WORKER,id="place",
           stage_args=stages.STAGES["place"][1],request=write(d/"request.json",q))
    hashes=r["artifacts"]
    r["checkpoint"]["4_cts.odb"]=ev.digest("new CTS")
    sign=_read(d/"proof/signoff.json")
    sign["design_dir"]="/new/"+key
    sign["inputs"]["original_gds_sha256"]=hashes["6_final.gds"]=write(d/"6_final.gds",b"replacement")
    hashes["proof/signoff.json"]=write(d/"proof/signoff.json",sign)
    hashes["flow.log"]=write(d/"flow.log",trace("place",sign["design_dir"]+"/work/results/asap7/unit/base/").encode())
    sta=_read(d/"sta.json")
    sta.update(finish__timing__setup__tns=-2,finish__timing__setup__ws=-1.75)
    hashes["sta.json"]=write(d/"sta.json",sta)
    def pin(row):
        monkeypatch.setattr(stages,"RESULTS",{key:write(d/"result.json",row)})
    pin(r)
    return root,d,key,r,pin


def test_two_distinct_protection_floors_and_raw_checks(pilot):
    root,d,key,_,_=pilot
    full=stages.study(root,root/"physical")
    assert full==stages.study(root)
    t=full["trials"][key]
    assert t["vs_original"]["accepted"] and not t["vs_protected"]["accepted"]
    assert "setup_wns" in t["vs_protected"]["risks"]
    assert t["clock_nets"]==0 and full["gain"]==0 and not full["promotion_authorized"]
    (d/"6_final.gds").unlink()
    assert full==stages.study(root)
    with pytest.raises(ValueError):
        stages.study(root,root/"physical")


@pytest.mark.parametrize("file",["config.mk","request.json","result.json","6_final.sdc","flow.log",
                                 "signoff.log","proof/signoff.json","sta.json"])
def test_tampered_or_missing_receipt_rejected(pilot,file):
    root,d,_,_,_=pilot
    f=d/file
    f.write_bytes(f.read_bytes()+b" ")
    with pytest.raises(ValueError):
        stages.study(root)
    f.unlink()
    with pytest.raises(ValueError):
        stages.study(root)


@pytest.mark.parametrize("mode",["wrong_parent","bad_input","sdc","raw","tool","worker","args","netlist",
                                "lvs","drc","partial_signoff","source","extra","cost","stale"])
def test_resealed_semantic_drift(pilot,mode):
    root,d,key,r,pin=pilot
    if mode in ("wrong_parent","bad_input"):
        q=_read(d/"request.json")
        if mode=="wrong_parent":
            q["parent"]=ev.digest("other parent")
        else:
            q["inputs"]={"3_place.odb":ev.digest("wrong input")}
        r["request"]=write(d/"request.json",q)
    elif mode in ("sdc","raw","netlist"):
        k={"sdc":"6_final.sdc","raw":"6_final.gds","netlist":"6_final.v"}[mode]
        r["artifacts"][k]=write(d/k,b"drift")
    elif mode in ("lvs","drc","partial_signoff"):
        k="proof/signoff.json"
        s=_read(d/k)
        if mode=="lvs":
            s["lvs_detail"]["verdict"]="INCORRECT"
        elif mode=="drc":
            s["drc_rules_reported"]=333
        else:
            s["drc_group_b"]["complete"]=False
        r["artifacts"][k]=write(d/k,s)
    elif mode=="source":
        del r["sources"][next(iter(r["sources"]))]
    elif mode=="extra":
        (d.parent/"cts").mkdir()
    elif mode=="cost":
        r["seconds"]=0
    elif mode=="stale":
        (root/"R31"/"baseline"/key.split("/")[0]/"6_final.sdc").write_bytes(b"different")
    elif mode=="args":
        r["stage_args"]=["finish"]
    else:
        r["stage_worker" if mode=="worker" else "binary"]=ev.digest("untrusted")
    pin(r)
    with pytest.raises(ValueError):
        stages.study(root,root/"physical")


@pytest.mark.parametrize(("seconds","ok","risk"),[(7,False,"failed"),(242,False,"timeout"),(241,True,"timeout")])
def test_failed_and_late_jobs_always_charged(pilot,seconds,ok,risk):
    root,d,key,r,pin=pilot
    r.update(ok=ok,seconds=seconds)
    if not ok:
        r["error"]="worker deadline or execution failure"
    pin(r)
    out=stages.study(root)
    assert out["seconds"]==seconds and out["gain"]==0 and not out["improved"]
    assert out["trials"][key]["vs_protected"]["risks"]==[risk]
