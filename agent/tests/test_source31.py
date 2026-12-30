"""Synthetic R31 screen sources and physical exports. No model, site or EDA."""
from copy import deepcopy
import json

import pytest

from r2g_agent import (harness_forge as forge, harness_joint as joint, harness_lab as lab,
                       harness_physical as ph, harness_source31 as source, rsi_evidence as ev)
from test_forge27 import lab_db
from test_physical27 import exports, write


def _read(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def screen(tmp_path, monkeypatch, exports):
    old, c, _ = exports
    monkeypatch.setattr(source,"ENV",old["environment"])
    case=old["case"]
    folder=tmp_path/"screen"/case
    folder.mkdir(parents=True)
    design=case+"__unit__family"
    row=[852,case,"family",["UM"],design]
    sign=_read(c/"proof/signoff.json")
    sign["design_dir"]="/staging/screen1/runs/"+design+"__asap7__p1000"
    sign["inputs"]["original_gds_sha256"]=old["baseline"]["gds"]
    config=(c/"config.mk").read_text()
    prefix=config.partition("# >>> r2g recipe ")[0]
    menu=config+"""# >>> r2g recipe asap7_vt_swap_lvt
export ASAP7_USE_VT = $(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)
override export ADDITIONAL_LEFS = /work/repo/r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_L_side_safe_pin_window.lef
# <<< r2g recipe asap7_vt_swap_lvt
"""
    artifacts={"config.mk":prefix.encode(),"menu.mk":menu.encode(),"signoff.json":sign,
               "sta.json":(c/"sta.json").read_bytes(),"6_final.sdc":(c/"6_final.sdc").read_bytes()}
    m=dict(source="/work/"+case,case=case,cells=852,design=design,top="unit",family="family",
           files={"group/unit.v":ev.digest("RTL")},gds=old["baseline"]["gds"],
           artifacts={k:write(folder/k,v) for k,v in artifacts.items()})
    return folder,row,write(folder/"manifest.json",m)


def _project(screen):
    folder,row,digest=screen
    return source.screen(folder,row,manifest_sha=digest)


def _replace(screen, key, value):
    folder,row,_=screen
    m=_read(folder/"manifest.json")
    m["artifacts"][key]=write(folder/key,value)
    return folder,row,write(folder/"manifest.json",m)


@pytest.fixture
def staged(screen,exports,lab_db):
    p=_project(screen)
    split=lab_db[0]
    _,ctrl,trial=exports
    for folder in (ctrl,trial):
        result=_read(folder/"result.json")
        intervention=folder==trial
        program=forge.build([["setup",1,50]]) if intervention else None
        request=lab.request(p,"/work",folder.name,program,60,split=split)
        result["request"]=write(folder/"request.json",request)
        if intervention:
            result["script"]=write(folder/"eco.tcl",forge.tcl(program).encode())
        for name in ("proof/signoff.json","signoff.log","sta.json"):
            data=_read(folder/name)
            if name=="sta.json":
                data["finish__timing__setup__tns"]=-1.5 if intervention else -4.5
                data["finish__timing__setup__ws"]=-1 if intervention else -2.5
            else:
                data.update(drc="clean",drc_results=0)
                if name=="proof/signoff.json":
                    data["drc_violations"]={}
            result["artifacts"][name]=write(folder/name,data)
        write(folder/"result.json",result)
    return p,ctrl,trial,split


def test_screen_does_not_invent_signed_sibling(screen,exports):
    p=_project(screen)
    old=exports[0]
    assert p["slots"]==[] and not p["promotion_authorized"]
    assert p["origin"]==old["origin"] and p["baseline"]["sdc"]==old["baseline"]["sdc"]
    assert p["manifest"]==screen[2] and p["source_protocol"]==source.SCHEMA
    assert p["baseline"]["config_hash"]==old["baseline"]["config_hash"]
    assert source.staged_hash(p)==ev.digest((screen[0]/"menu.mk").read_text())
    assert p["receipt"]==ev.digest({k:v for k,v in p.items() if k!="receipt"})


def test_direct_receipts_and_measured_recovery(staged):
    p,c,t,split=staged
    control=ph.verify(c,p)
    row=ph.verify(t,p,control=control)
    assert row==ph.verify(t,p,control=ph.verify(c,p,compact=True),compact=True)
    assert row["project"]==control["project"]==p["receipt"]
    assert row["control"]==control["receipt"]
    assert row["binding"]==control["binding"]
    def execute(action,program,limit):
        assert action=="light" and program==row["program"] and limit==60
        return row
    result=joint.run(p,control,split=split,budget=60,limit=60,order="light",execute=execute)
    assert result["condition"]=="both" and result["improvement"]>0
    assert result["selected"]==row["receipt"] and result["spent"]==10
    assert result["previous"]==p["receipt"] and not result["promotion_authorized"]
    roots=joint.report_roots(p,control)
    assert roots["timing"] is roots["joint"] is None
    assert roots["drc"]["receipt"]==control["receipt"]


def test_legacy_request_keeps_verified_slot_contract(exports,lab_db):
    p,c,_=exports
    p["baseline"]["metrics"]=ph.verify(c,p)["metrics"]
    q=lab.request(p,"/work","control",None,60,split=lab_db[0])
    assert q==_read(c/"request.json")
    slot=p["slots"][0]
    slot["valid"]=False
    with pytest.raises(ValueError):
        lab.eligible(p,lab_db[0])
    slot["valid"]=True
    del slot["config_hash"]
    with pytest.raises(ValueError):
        lab.request(p,"/work","control",None,60,split=lab_db[0])


@pytest.mark.parametrize("bad",[None,"",ev.digest("other")])
def test_manifest_pin_required(screen,bad):
    with pytest.raises(ValueError):
        source.screen(screen[0],screen[1],manifest_sha=bad)


@pytest.mark.parametrize("key",["config.mk","menu.mk","sta.json","signoff.json","6_final.sdc"])
def test_artifacts_require_individual_pins(screen,key):
    folder,row,_=screen
    m=_read(folder/"manifest.json")
    m["artifacts"][key]=None
    with pytest.raises(ValueError):
        source.screen(folder,row,manifest_sha=write(folder/"manifest.json",m))


@pytest.mark.parametrize("key",["config.mk","menu.mk","sta.json","signoff.json","6_final.sdc"])
def test_artifacts_reject_stale_hashes(screen,key):
    f=screen[0]/key
    f.write_bytes(f.read_bytes()+b" ")
    with pytest.raises(ValueError):
        _project(screen)


@pytest.mark.parametrize("mode",["menu","clock","top","gds","header","incomplete","sta","layout","symlink"])
def test_resealed_corruption(screen,mode):
    folder=screen[0]
    if mode=="menu":
        screen=_replace(screen,"menu.mk",(folder/"menu.mk").read_bytes()+b"export EXTRA = unsafe\n")
    elif mode=="clock":
        screen=_replace(screen,"6_final.sdc",b"# create_clock -period 0.01\nset_input_delay 5.0000 port\n")
    elif mode=="header":
        screen=_replace(screen,"config.mk",b"export DESIGN_NAME = other\n")
    elif mode=="sta":
        sta=_read(folder/"sta.json")
        sta["finish__design__core__area"]=-1
        screen=_replace(screen,"sta.json",sta)
    elif mode=="symlink":
        orig=folder/"signoff.json"
        orig.rename(folder/"alt")
        orig.symlink_to(folder/"alt")
    else:
        sign=_read(folder/"signoff.json")
        if mode=="top":
            sign["top"]="different"
        elif mode=="gds":
            sign["inputs"]["original_gds_sha256"]=ev.digest("other")
        elif mode=="incomplete":
            sign["drc_group_b"]["complete"]=False
        elif mode=="layout":
            sign["design_dir"]=sign["design_dir"].replace("screen1","screen2")
        screen=_replace(screen,"signoff.json",sign)
    with pytest.raises(ValueError):
        _project(screen)


@pytest.mark.parametrize("field,value",[
    (0,1),(0,False),(1,"C00002"),(2,"other"),(3,["timing"]),(4,"C00001__unit__different")])
def test_mismatched_screen_selection(screen,field,value):
    row=deepcopy(screen[1])
    row[field]=value
    with pytest.raises(ValueError):
        source.screen(screen[0],row,manifest_sha=screen[2])


@pytest.mark.parametrize("field,value",[
    ("staged_config",ev.digest("other")),("manifest",ev.digest("wrong")),
    ("receipt",ev.digest("tampered")),("source","/other/C00001"),
    ("slots",[dict(passed=True)]),("build","different"),("environment",ev.digest("new"))])
def test_altered_project_fails_preflight_and_physical(staged,field,value):
    p,c,_,split=staged
    bad=dict(p,**{field:value})
    with pytest.raises(ValueError):
        source.staged_hash(bad)
    with pytest.raises(ValueError):
        lab.request(bad,"/work","control",None,60,split=split)
    with pytest.raises(ValueError):
        ph.verify(c,bad)


@pytest.mark.parametrize("mode",["source","config","clock","rtl","prior","stale_sdc"])
def test_no_swaps_even_with_new_worker_hashes(staged,mode):
    p,c,t,split=staged
    result=_read(c/"result.json")
    if mode=="source":
        with pytest.raises(ValueError):
            lab.request(p,"/other","control",None,60,split=split)
        q=_read(c/"request.json")
        q["source"]="/other/"+p["case"]
        result["request"]=write(c/"request.json",q)
    elif mode=="config":
        q=_read(c/"request.json")
        q["config"]=ev.digest("other")
        result["request"]=write(c/"request.json",q)
    elif mode=="clock":
        result["artifacts"]["6_final.sdc"]=write(c/"6_final.sdc",b"create_clock -period 100.0\n")
    elif mode=="rtl":
        rtl,=[k for k in result["sources"] if k.endswith("/group/unit.v")]
        result["sources"][rtl]=ev.digest("unrelated")
    elif mode=="prior":
        ctrl=ph.verify(c,p)
        ctrl["metrics"]["setup_wns"]=-.1
        with pytest.raises(ValueError):
            ph.verify(t,p,control=ctrl)
        return
    else:
        ctrl=ph.verify(c,p)
        result=_read(t/"result.json")
        result["checkpoint"]["4_cts.sdc"]=ev.digest("other")
        write(t/"result.json",result)
        with pytest.raises(ValueError):
            ph.verify(t,p,control=ctrl)
        return
    write(c/"result.json",result)
    with pytest.raises(ValueError):
        ph.verify(c,p)


@pytest.mark.parametrize("name",["family","group"])
def test_reserved_screen_sources_never_issue_requests(staged,monkeypatch,name):
    p,_,_,split=staged
    monkeypatch.setattr(ev,"ASAP7_SPLIT",write(split,dict(train=[name],protected=[],validation=[])))
    with pytest.raises(ValueError):
        lab.request(p,"/work","control",None,60,split=split)


def test_exact_rtl_path_bound_even_when_origin_fingerprint_is_identical(staged,screen):
    p,c,_,_=staged
    folder,row,_=screen
    m=_read(folder/"manifest.json")
    m["files"]["group/renamed.v"]=m["files"].pop("group/unit.v")
    other=source.screen(folder,row,manifest_sha=write(folder/"manifest.json",m))
    assert p["origin"]==other["origin"] and p["rtl"]!=other["rtl"]
    with pytest.raises(ValueError,match="source paths changed"):
        ph.verify(c,other)
