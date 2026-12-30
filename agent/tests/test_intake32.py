"""Pure acquisition and evidence checks. No worker tree, downloads or EDA."""
from hashlib import sha256
import json
from pathlib import Path

import pytest
from r2g_agent import harness_intake32 as api
from r2g_agent import pipeline, rsi_acquisition as acq, rsi_evidence as ev, rtl_search
from r2g_agent.jobs import JobStore


def save(p, data):
    p.parent.mkdir(exist_ok=True, parents=True)
    raw = json.dumps(data, sort_keys=True).encode()
    p.write_bytes(raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def handoff(tmp_path, monkeypatch):
    split = tmp_path / "split.json"
    monkeypatch.setattr(ev, "ASAP7_SPLIT", save(split,dict(train=["train"], protected=["lock"], validation=[])))
    request = acq.plan_acquisition([dict(kind="sparse", context="UM|setup", families=["seen"])],
                                   platform="asap7")["requests"][0]
    return dict(request=request, split=split, repository="https://github.com/org/novel",
                filters=dict(testbench="absent", min_rtl_loc=1, max_rtl_loc=50,
                             min_cells=250, max_cells=350, macros="none"))


@pytest.mark.parametrize("name",["lock","LOCK","train","seen","Seen.git"])
def test_reject_related_repository(handoff,name):
    with pytest.raises(ValueError,match="reserved"):
        api.plan(**dict(handoff, repository="https://github.com/fork/"+name))


@pytest.mark.parametrize("changes",[dict(output="signoff"),dict(output="wrong"),dict(max_attempts=0),
                                     dict(minutes=-2),dict(filters={"macros": "wrong"}),
                                     dict(params={"period_ns": 0}),dict(repository="file:///tmp/rtl")])
def test_reject_bad_admission(handoff,changes):
    with pytest.raises(ValueError):
        api.plan(**dict(handoff, **changes))


def test_exact_user_filters_can_only_narrow_discovery(handoff):
    handoff["request"] = acq.plan_acquisition(
        [dict(kind="sparse",context="UM|setup",families=[],cells=300,has_testbench=False,macro_count=0)],
        platform="asap7")["requests"][0]
    cfg=api.plan(**handoff)["job"]
    assert cfg["filters"]["min_cells"]==250 and cfg["filters"]["max_cells"]==350
    for bad in (dict(testbench="required"),dict(macros="required"),dict(min_cells=500)):
        with pytest.raises(ValueError):
            api.plan(**dict(handoff,filters=bad))


@pytest.mark.parametrize("host",["memlab-gpu2","memlab-gpu2.local","192.0.2.208","unknown"])
def test_never_create_execution_worker_on_controller(handoff,monkeypatch,host):
    monkeypatch.setattr(api.socket,"gethostname",lambda:host)
    with pytest.raises(ValueError,match="controller 208"):
        api.DatasetPipeline(None,ticket=api.plan(**handoff),split=handoff["split"])


def worker(handoff, monkeypatch, store):
    # Fake site identity, environment and process boundary. The real controller stays offline.
    monkeypatch.setattr(api.socket,"gethostname",lambda:"memlab-gpu")
    monkeypatch.setattr(pipeline.platforms,"require_available",lambda *_:None)
    monkeypatch.setattr(rtl_search,"macro_catalog",lambda *_:{})
    monkeypatch.setattr(pipeline.Pipeline,"_sh",lambda *_a,**_k:pytest.fail("external command"))
    monkeypatch.setattr(pipeline.Pipeline,"_capture_view",lambda *_:None)
    monkeypatch.setattr(pipeline.Pipeline,"_watch_job",lambda *_:None)
    app=api.DatasetPipeline(store,ticket=api.plan(**handoff),split=handoff["split"])
    monkeypatch.setattr(app.pool,"submit",lambda *_:None)
    return app


def test_real_reserve_and_filtered_source_admitted_to_graph_handoff(handoff,monkeypatch,tmp_path):
    store=JobStore()
    app=worker(handoff,monkeypatch,store)
    src=tmp_path/"fixture"
    src.mkdir()
    (src/"top.v").write_text("module top(input clk, output y); assign y=clk; endmodule\n")
    def fetch(url, filters, platform, **kwargs):
        assert url==handoff["repository"] and kwargs["usable_only"] and platform=="asap7"
        return dict(repo="org/novel",designs=rtl_search.designs_in(src,filters=filters,platform=platform))
    monkeypatch.setattr(rtl_search,"fetch",fetch)
    try:
        jid=app.start()
        assert not store.job(jid)["designs"]
        app._replenish(jid)
        job=store.job(jid)
        d,=job["designs"]
        assert job["spec"]["output"]=="graph" and job["spec"]["session_id"]==app._ticket["receipt"]
        assert job["spec"]["collection"]["history"] is False
        assert d["detail"]["requested_top"]=="top" and d["detail"]["acquisition_key"]
        assert app.workers==1 and not app.ingest
        (src/"top.v").write_text("module changed; endmodule\n")
        with pytest.raises(ValueError,match="source changed"):
            app._run_design_inner(jid,d["name"],src,"top",Path(d["project"]),"asap7")
    finally:
        app.pool.shutdown()


def test_refuse_unrelated_recovery_before_reserve_download(handoff,monkeypatch):
    store=JobStore()
    app=worker(handoff,monkeypatch,store)
    monkeypatch.setattr(rtl_search,"fetch",lambda *_a,**_k:pytest.fail("unexpected fetch"))
    try:
        spec=store.job(app.start())["spec"]
        spec["collection"]["repositories"]=["https://github.com/org/different"]
        jid=store.create_job("other",spec,[])
        with pytest.raises(ValueError,match="wrong recovered job"):
            app._replenish(jid)
    finally:
        app.pool.shutdown()


def evidence(path, *, first, output="graph", change=None):
    run="RUN_1" if first else "RUN_2"
    gds=ev.digest(run)
    docs={"drc.json":dict(status="fail" if first else "clean",total_violations=int(first),
                         engine="calibre",rules_expected=334,rules_executed=334-int(first),
                         slow_check_skipped_after_violations=first,gds_sha256=gds,
                         categories={"M5.S.4":dict(count=1)} if first else {}),
          "lvs.json":dict(status="clean",mismatch_count=0,tool="calibre",verdict="CORRECT",gds_sha256=gds),
          "timing_check.json":dict(tier="moderate",tns=-85.,wns=-11.5,hold_tns=0,hold_wns=1,time_unit_ns=.001)}
    if change:
        change(docs)
    reports=path/"reports"
    files={k:dict(sha256=save(reports/k,v),present=True,run_tag=run) for k,v in docs.items()}
    sdc=save(path/"constraints/constraint.sdc","test fixture")
    save(reports/"signoff_manifest.json",dict(platform="asap7",reports=files,strict_clean=False,
           constraint=dict(sdc_sha256=sdc),
           confirming_run=dict(run_tag=run,consensus=True,gds_sha256=gds)))
    if first:
        return
    gate=dict(status="pass_with_caveats",blockers=[],caveats=["timing=violated"],
              checks=dict(artifact_digest=dict(status="bound",actual_gds_sha256=gds)))
    save(reports/"signoff_gate.json",gate)
    check=dict(results=[dict(check="stub",ok=True)],passed=1)
    if output=="graph":
        man=dict(design="top",status="ok",variants={"b":{}},platform="asap7",signoff_health=gate)
        save(reports/"graph_dataset.json",man)
        save(path/"dataset/graph_manifest.json",man)
        (path/"dataset/b_graph.pt").write_bytes(b"fixture")
        save(reports/"verify.json",dict(check,design="top",skipped=[],failed=0))
    else:
        save(reports/"image_dataset.json",dict(status="ok",run_dir=str(path/"backend"/run),
                                                verify=dict(passed=1,total=1,failed_checks=[])))
        save(path/"images/verify.json",dict(check,status="ok",total=1))
        for f in ("features.npz","labels.npz","image_meta.json"):
            (path/"images"/f).write_bytes(b"fixture")


def detail():
    return dict(top="top",requested_top="top",acquisition_key=ev.digest("rtl"),sizing=dict(cells=300),
                acquisition=dict(cells=300,rtl_loc=25,has_testbench=False,macro_count=0))


@pytest.mark.parametrize("output",["graph","image"])
def test_real_worker_callbacks_preserve_pre_repair_root_and_caveats(handoff,output,monkeypatch,tmp_path):
    store=JobStore()
    app=worker(dict(handoff,output=output),monkeypatch,store)
    try:
        jid=store.create_job("test",{},[dict(name="top",detail=detail())])
        store.set_design(jid,"top",project=str(tmp_path))
        evidence(tmp_path,first=True)
        app._fail_soft(jid,"top","signoff","DRC 1")
        first=store.design(jid,"top")["detail"]["intake32"]
        assert first["baseline"]["context"]=="UM|setup"
        evidence(tmp_path,first=False,output=output)
        app._ok(jid,"top","verify","verified")
        final=store.design(jid,"top")["detail"]["delivery32"]
        assert final["intake"]==first["receipt"] and not final["promotion_authorized"]
        assert final["final"]["context"]=="timing_only|setup" and not final["final"]["strict_clean"]
        assert final["dataset"]["checks"]==1 and final["dataset"]["caveats"]==["timing=violated"]
        with monkeypatch.context() as replay:
            replay.setattr(api,"_snapshot",lambda *_:dict(final["final"],gds=first["baseline"]["gds"]))
            with pytest.raises(ValueError,match="unchanged layout"):
                app._ok(jid,"top","verify","stale")
        first["baseline"]["run"]="RUN_2"
        store.set_design(jid,"top",detail={"intake32":first})
        with pytest.raises(ValueError,match="baseline"):
            app._ok(jid,"top","verify","stale")
    finally:
        app.pool.shutdown()


@pytest.mark.parametrize("criterion,value",[("cells",None),("cells",True),("cells",301),("macro_count",None),
    ("macro_count",False),("macro_count",1),("rtl_loc",None),("rtl_loc",55),("has_testbench",None),
    ("has_testbench",0),("has_testbench",True)])
def test_no_estimates_or_unknown_as_zero(handoff,tmp_path,criterion,value):
    evidence(tmp_path,first=True)
    d=detail()
    d["acquisition"][criterion]=value
    with pytest.raises(ValueError):
        api._source(api.plan(**handoff),d,api._snapshot(tmp_path,"asap7"))


@pytest.mark.parametrize("change",[lambda d:d["drc.json"].update(total_violations=0),
    lambda d:d["lvs.json"].update(gds_sha256="bad"),lambda d:d["lvs.json"].update(verdict="SKIPPED"),
    lambda d:d["drc.json"].update(rules_executed=309),lambda d:d["timing_check.json"].update(tns=0),
    lambda d:d["timing_check.json"].update(tier="unconstrained"),
    lambda d:d["timing_check.json"].update(tier="invalid")])
def test_baseline_rejects_mismatches(tmp_path,change):
    evidence(tmp_path,first=True,change=change)
    with pytest.raises(ValueError):
        api._snapshot(tmp_path,"asap7")


@pytest.mark.parametrize("filename,patch",[("reports/verify.json",dict(passed=0,results=[])),
    ("reports/verify.json",dict(skipped=["missing"])),("reports/verify.json",dict(design="other")),
    ("reports/verify.json",dict(results=[dict(ok=1)])),("reports/signoff_gate.json",dict(blockers=["lvs"])),
    ("dataset/graph_manifest.json",dict(design="other")),("reports/image_dataset.json",dict(run_dir="/other")),
    ("images/verify.json",dict(total=0))])
def test_reject_incomplete_dataset(tmp_path,filename,patch):
    kind="image" if "image" in filename else "graph"
    evidence(tmp_path,first=False,output=kind)
    raw=tmp_path/filename
    save(raw,dict(json.loads(raw.read_bytes()),**patch))
    with pytest.raises(ValueError):
        api._verified(tmp_path,kind,api._snapshot(tmp_path,"asap7"))


@pytest.mark.parametrize("output",["graph","image"])
def test_real_pipeline_through_archive_with_stub_tool_boundaries(handoff,monkeypatch,tmp_path,output):
    """Exercise the real reserve, prepare, size, signoff, repair and package transitions."""
    import tarfile
    from r2g_agent import package
    store=JobStore()
    app=worker(dict(handoff,output=output),monkeypatch,store)
    src=tmp_path/"mock-repo"
    src.mkdir()
    v=src/"top.v"
    v.write_text("module top(input clk, output y); assign y=clk; endmodule\n")
    def fetch(url, filters, platform, **kw):
        return dict(repo="org/novel",designs=rtl_search.designs_in(src,filters=filters,platform=platform))
    def create(_src, project, platform, **kw):
        project.mkdir(parents=True,exist_ok=False)
        return dict(profile_changed=[],top="top",files=[v],frontend_fixes=[],missing_data_files=[])
    done=[]
    def commands(job,name,stage,cmd,path,**kwargs):
        done.append(stage)
        if stage=="synth":
            run=path/"backend/RUN_1"
            for sub in ("results","reports_orfs"):
                (run/sub).mkdir(parents=True)
            (run/"reports_orfs/synth_stat.txt").write_text("fixture")
            (run/"results/1_2_yosys.v").write_text(
                "module top(input clk, output y); BUF u1(.A(clk), .Y(y)); endmodule\n")
        elif stage=="signoff":
            evidence(path,first=True)
        elif stage=="repair":
            # The capture must be durable before the repairing shell overwrites drc.json.
            assert store.design(job,name)["detail"]["intake32"]["baseline"]["context"]=="UM|setup"
            evidence(path,first=False,output=output)
        return 0
    monkeypatch.setattr(rtl_search,"fetch",fetch)
    monkeypatch.setattr(app,"_sh",commands)
    monkeypatch.setattr(pipeline,"graph_python",lambda:None)
    monkeypatch.setattr(api.project,"create",create)
    monkeypatch.setattr(api.project,"apply_sizing",lambda *_:dict(cells=300,die_side_um=50,
                        binding="area",period_ns=1,period_source="tiers"))
    try:
        jid=app.start()
        app._replenish(jid)
        d,=store.job(jid)["designs"]
        app._run_design_inner(jid,d["name"],src,"top",Path(d["project"]),"asap7",output)
        d,=store.job(jid)["designs"]
        assert done==["synth","flow","signoff","repair","graph"]+(["verify"] if output=="graph" else [])
        assert d["status"]=="passed" and d["detail"]["delivery32"]["dataset"]["output"]==output
        assert d["detail"]["intake32"]["source"]["macro_count"]==0
        with tarfile.open(package.package_job(store,jid)) as ar:
            files=ar.getnames()
            assert any(f.endswith("index.json") for f in files)
            assert any(f.endswith("b_graph.pt" if output=="graph" else "labels.npz") for f in files)
    finally:
        app.pool.shutdown()


@pytest.mark.parametrize("file",["dataset/b_graph.pt","images/labels.npz","images/features.npz"])
def test_missing_payload(tmp_path,file):
    output="image" if file.startswith("images") else "graph"
    evidence(tmp_path,first=False,output=output)
    (tmp_path/file).unlink()
    with pytest.raises(ValueError):
        api._verified(tmp_path,output,api._snapshot(tmp_path,"asap7"))


def test_wrong_drc_and_changed_constraints(tmp_path):
    evidence(tmp_path,first=False)
    (tmp_path/"constraints/constraint.sdc").write_text("different")
    with pytest.raises(ValueError,match="mismatch"):
        api._snapshot(tmp_path,"asap7")
    evidence(tmp_path,first=False)
    (tmp_path/"reports/drc.json").write_text("{}")
    with pytest.raises(ValueError,match="mismatch"):
        api._snapshot(tmp_path,"asap7")


@pytest.mark.parametrize("fault", ["none", "pin", "drc", "file", "row", "omit", "swap", "def"])
def test_external_graph_rejects_false_release_and_drift(tmp_path, monkeypatch, fault):
    # Keep the immutable real export outside the test installation.
    for key in api._EXTERNAL_FILES:
        save(tmp_path/key, {})
    graph = tmp_path/"graph"
    reports = graph/"reports"
    base = "/devcase/backend/RUN_1/results/"
    names = ["6_final." + k for k in ("gds","odb","v","sdc","def")]
    files = {k:ev.digest(k) for k in names}
    (graph/"sources.sha256").write_text("".join(v+"  "+base+k+"\n" for k,v in files.items()))
    fp = dict(path=base+"6_final.def",sha256=files["6_final.def"])
    if fault == "file":
        files["6_final.sdc"] = ev.digest("")
    save(tmp_path/"physical/C02463/speed/result.json",
         dict(case="C02463",id="speed",top="sample",ok=True,artifacts=files))
    health = dict(binding=dict(def_fingerprint=fp),drc=dict(status="clean" if fault=="drc" else "missing"),
                  lvs=dict(status="missing"),orfs=dict(status="unknown"),artifact_digest=dict(status="unknown"))
    gate = dict(status="dirty",mode="warn",blockers=["drc","lvs","orfs"],checks=health)
    save(reports/"signoff_gate.json",gate)
    for stage in ("features","labels"):
        save(reports/(stage+"_stats.json"),dict(design="sample",platform="asap7",
             provenance=dict(def_fingerprint={} if fault=="def" else fp)))
    parts = {k:dict(path="/devcase/dataset/"+k+"_graph.pt") for k in "bcdef"}
    manifest = dict(design="sample",platform="asap7",status="ok",dataset_tier="research",
                    signoff_health=gate,variants=parts)
    save(reports/"graph_dataset.json",manifest)
    save(graph/"dataset/graph_manifest.json",manifest)
    (graph/"tensors.sha256").write_text("".join(
        ev.digest(k)+"  dataset/"+k+"_graph.pt\n" for k in ("bcde" if fault=="omit" else "bcdef")))
    failed = "signoff.gate verdict pass (manifest signoff_health)"
    rows = [dict(check=str(i),ok=True) for i in range(287)]
    rows.append(dict(check="tensor" if fault=="swap" else failed,ok=fault=="row"))
    save(reports/"verify.json",dict(design="sample",skipped=[],passed=287,failed=1,results=rows))
    monkeypatch.setattr(api,"_EXTERNAL_PIN",ev.digest(
        {k:sha256((tmp_path/k).read_bytes()).hexdigest() for k in api._EXTERNAL_FILES}))
    if fault == "pin":
        (graph/"verifier.log").write_text("changed")
    if fault != "none":
        with pytest.raises(ValueError):
            api.external_graph(tmp_path)
        return
    r = api.external_graph(tmp_path)
    assert r["graph_generated"] and r["passed"] == 287 and r["total"] == 288
    assert not r["publishable"] and not r["verification_passed"] and not r["tensors_reverified"]
    assert r["blockers"] == ["drc","lvs","orfs"] and len(r["tensor_sha256"]) == 5


@pytest.mark.parametrize("env", [{"R2G_DEF":"x"},{"R2G_ODB":"x"},{"R2G_SPEF":"x"},
                                 {"R2G_SIGNOFF_GATE":"warn"},{"R2G_SIGNOFF_GATE":"off"}])
def test_refuse_overridden_extraction_before_any_command(tmp_path,monkeypatch,handoff,env):
    app=worker(handoff,monkeypatch,JobStore())
    try:
        with pytest.raises(ValueError,match="weakened gate"):
            app._sh(1,"d","graph",[],tmp_path,env=env)
    finally:
        app.pool.shutdown()


def test_check_latest_signoff_before_extraction(tmp_path,monkeypatch,handoff):
    app=worker(handoff,monkeypatch,JobStore())
    try:
        for key in ("R2G_DEF","R2G_ODB","R2G_SPEF","R2G_SIGNOFF_GATE"):
            monkeypatch.delenv(key,raising=False)
        evidence(tmp_path,first=True)
        with pytest.raises(ValueError,match="unresolved DRC"):
            app._sh(1,"d","graph",[],tmp_path)
        evidence(tmp_path,first=False)
        monkeypatch.setattr(pipeline.Pipeline,"_sh",lambda *args,**kw:42)
        assert app._sh(1,"d","graph",[],tmp_path)==42
    finally:
        app.pool.shutdown()
