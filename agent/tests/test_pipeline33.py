"""R33 native worker contracts. All physical stages and measurements are synthetic."""
import argparse
from copy import deepcopy
from unittest.mock import Mock

import pytest

from r2g_agent import harness_pipeline33 as native


def snapshot(i=0, setup=-20, drc=0):
    metrics = dict(lvs="clean", gds=str(i)*64, report="abcdef"[i]*64, time_unit="ps",
                   drc_rules={"M5.S.5": drc} if drc else {}, drc_violations=drc,
                   area=1, power=1, leakage=.2, setup_tns=setup, setup_wns=setup/2,
                   setup_violating_endpoints=2 if setup else 0, hold_wns=1,
                   hold_tns=0, hold_violating_endpoints=0)
    return dict(run=f"RUN_{i}", metrics=metrics, geometry={"die": 1}, sdc="s", applied="s2",
                rtl={"a.v": "source"}, strict=False,
                diagnosis=dict(mechanism="logic_depth", evidence={}, recommendation={"action":"speed"}))


@pytest.mark.parametrize("metric,reason", [
    ({"drc_violations": 1}, "physical_first"), ({"hold_tns": -1}, "hold_requires_review"),
    ({"setup_tns": 0}, "clean")])
def test_skip_ineligible(metric, reason):
    snap = snapshot()
    snap["metrics"].update(metric)
    assert native.plan(snap, native.CAP) == (None, reason)


def test_budget_and_review():
    snap = snapshot()
    assert native.plan(snap, native.CAP-1) == (None, "budget")
    assert native.plan(snap, native.CAP) == ("speed", "logic_depth")
    snap["diagnosis"].update(mechanism="unknown", recommendation={"action": None})
    assert native.plan(snap, native.CAP)[0] == "light"
    snap["diagnosis"]["evidence"]["invalid"] = True
    assert native.plan(snap, native.CAP) == (None, "path_review")
    for bad in (-1, True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            native.plan(snap, bad)


@pytest.mark.parametrize("field", ["run", "sdc", "geometry", "rtl", "applied"])
def test_selection_identity(field):
    base, trial = snapshot(), snapshot(1, -10)
    trial[field] = base[field] if field == "run" else "wrong"
    with pytest.raises(ValueError):
        native.decide(base, base, trial)


@pytest.mark.parametrize("key,value,risk", [
    ("setup_wns", -11, "setup_wns"), ("power", 1.06, "power"),
    ("setup_violating_endpoints", 3, "setup_violating_endpoints"),
    ("gds", "0"*64, "unchanged_proof")])
def test_selection_requires_more_than_tns(key, value, risk):
    base, trial = snapshot(), snapshot(1, -15)
    trial["metrics"][key] = value
    decision = native.decide(base, base, trial)
    assert not decision["accepted"] and risk in decision["risks"]


@pytest.fixture
def project(tmp_path):
    for name in ("constraints", "reports", "backend/RUN_0/results"):
        (tmp_path/name).mkdir(parents=True)
    (tmp_path/"metadata.json").write_text('{"top":"dut"}')
    (tmp_path/"constraints/config.mk").write_text("export ABC_AREA = 1\n")
    (tmp_path/"reports/verdict").write_text("RUN_0")
    (tmp_path/"backend/.r2g_signoff_run").write_text("RUN_0")
    (tmp_path/"backend/RUN_0/results/1_1_yosys_canonicalize.rtlil").write_text("same")
    return tmp_path


@pytest.mark.parametrize("with_pointer", [True, False])
def test_failed_trial_preserves_prior_evidence(project, with_pointer):
    pointer = project/"backend/.r2g_signoff_run"
    if not with_pointer:
        pointer.unlink()
    with pytest.raises(OSError):
        with native.reversible(project):
            native.isolate_signoff(project)
            assert not pointer.exists() and not list((project/"reports").iterdir())
            pointer.write_text("RUN_1")
            (project/"backend/RUN_1").mkdir()
            native.configure(project, "speed", {})
            raise OSError("interrupted")
    assert pointer.exists() == with_pointer
    if with_pointer:
        assert pointer.read_text() == "RUN_0"
    assert (project/"reports/verdict").read_text() == "RUN_0"
    assert "AREA = 1" in (project/"constraints/config.mk").read_text()
    assert not (project/"backend/RUN_1").exists()
    assert len(list((project/".rsi33").glob("*/RUN_1"))) == 1


def test_stop_unconfirmed_does_not_rename_active_files(project):
    with pytest.raises(native.pipeline.StopUnconfirmed):
        with native.reversible(project):
            (project/"backend/RUN_1").mkdir()
            (project/"reports/verdict").write_text("busy")
            raise native.pipeline.StopUnconfirmed()
    assert (project/"backend/RUN_1").is_dir()
    assert (project/"reports/verdict").read_text() == "busy"


@pytest.mark.parametrize("extension", [".sdc", ".odb"])
def test_resume_only_if_both_hashes_match(project, monkeypatch, extension):
    monkeypatch.setenv("ORFS_ROOT", str(project))
    lookup = project/"flow/results/asap7/dut"/project.name
    lookup.mkdir(parents=True)
    for ext in (".sdc", ".odb"):
        for root in (lookup, project/"backend/RUN_0/results"):
            (root/("4_cts"+ext)).write_text("same")
    assert native._resume(project, snapshot(), "light") == {"FROM_STAGE": "route"}
    assert native._resume(project, snapshot(), "speed") == {}
    (lookup/("4_cts"+extension)).write_text("different")
    assert native._resume(project, snapshot(), "light") == {}


def test_do_not_replace_existing_route_hook(project):
    hook = project/"constraints/rsi33.tcl"
    hook.write_text("keep")
    with pytest.raises(ValueError):
        native.configure(project, "light", {"mechanism":"unknown"})
    assert hook.read_text() == "keep"


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(native, "site", lambda: None)
    app = object.__new__(native.TimingPipeline)
    app.store = Mock()
    app._sh = Mock(side_effect=AssertionError("unexpected physical job"))
    app._stage = Mock()
    app._fail = Mock()
    app._check_design_budget = Mock(return_value=None)
    return app


def test_lvs_fails_before_planning(worker, project):
    assert not worker._repair_after_signoff("j", "n", project, "asap7", {"lvs": "error"})
    worker._fail.assert_called_once()
    worker._sh.assert_not_called()


def test_default_clean_does_not_request_timing(worker, project):
    assert native.pipeline.Pipeline._repair_after_signoff(
        worker, "j", "n", project, "asap7", {"dual_clean": True})
    worker._sh.assert_not_called()


def test_wrong_worker_cannot_resume(worker, project):
    worker.store.job.return_value = {"spec": {}}
    with pytest.raises(ValueError):
        worker._run_design_inner("j", "n", project, "dut", project, "asap7")
    worker._sh.assert_not_called()


@pytest.mark.parametrize("physical,trial,problem,selected,ok", [
    (None, -10, "", 2, True), (None, -25, "", 0, True),
    (None, -10, "rtl", 0, True), (None, -10, "mapping", 0, True),
    (None, -10, "signoff", 0, True), (None, 0, "", 2, True),
    (-15, -17, "", 1, True), (-25, -22, "", 0, False), (-25, -10, "", 2, True),
    (-15, -10, "expired", 1, False), (-15, -10, "late", 1, False),
    (-25, -10, "expired", 0, False), (-25, -10, "late", 0, False),
    (-15, -10, "missing_evidence", 0, False)])
def test_native_branch(worker, project, monkeypatch, physical, trial, problem, selected, ok):
    """A failed or inferior child must not displace the last safe selection."""
    baseline = snapshot(drc=int(physical is not None))
    rows = {"RUN_0": baseline, "RUN_2": snapshot(2, trial)}
    if physical is not None:
        rows["RUN_1"] = snapshot(1, physical)
    verdict = project/"reports/verdict"
    pointer = project/"backend/.r2g_signoff_run"

    def measure(path):
        assert path == project and verdict.read_text() == pointer.read_text()
        return deepcopy(rows[verdict.read_text()])

    def signoff(path):
        clean = not measure(path)["metrics"]["drc_violations"]
        return dict(dual_clean=clean, lvs="clean", drc="clean" if clean else "dirty")

    def observe(path):
        if problem == "missing_evidence" and pointer.read_text() == "RUN_1":
            raise ValueError("missing SPEF")
        return measure(path)

    monkeypatch.setattr(native, "observe", observe)
    monkeypatch.setattr(native.pipeline, "signoff_verdict", signoff)
    monkeypatch.setattr(native.pipeline.Pipeline, "_ok", Mock())
    worker.stage_timeout = 300

    def fake_stage(jid, name, stage, cmd, path, env, timeout):
        assert stage == "repair" and path == project
        if cmd[1].endswith("/run_signoff.sh"):
            assert not pointer.exists() and not verdict.exists()
            pointer.write_text("RUN_2")
            verdict.write_text("RUN_2")
            return int(problem == "signoff")
        if cmd[1].endswith("/fix_signoff.sh"):
            target = "RUN_1"
            pointer.write_text(target)
            verdict.write_text(target)
        else:
            assert cmd[1].endswith("/run_orfs.sh") and 0 < timeout <= native.CAP
            assert not pointer.exists() and not verdict.exists()
            assert "ABC_AREA = 0" in (path/"constraints/config.mk").read_text()
            if problem == "expired":
                raise native.pipeline.DesignBudgetExpired()
            target = "RUN_2"
        run = path/"backend"/target
        (run/"results").mkdir(parents=True)
        (run/"results/1_1_yosys_canonicalize.rtlil").write_text(
            "changed" if problem == "rtl" else "same")
        (run/"flow.log").write_text(
            "Using ABC area script." if problem == "mapping" else "Using ABC speed script.")
        return 0

    worker._sh.side_effect = fake_stage
    if problem in ("expired", "late", "missing_evidence"):
        if problem == "late":
            worker._check_design_budget.side_effect = [None, native.pipeline.DesignBudgetExpired()]
        error = ValueError if problem == "missing_evidence" else native.pipeline.DesignBudgetExpired
        with pytest.raises(error):
            worker._repair_after_signoff("j", "n", project, "asap7", signoff(project))
        assert pointer.read_text() == verdict.read_text() == f"RUN_{selected}"
        assert not (project/"backend/RUN_2").exists()
        saved = [c.kwargs["detail"][native.EVIDENCE] for c in worker.store.set_design.call_args_list
                 if native.EVIDENCE in c.kwargs.get("detail", {})][-1]
        assert saved["selected"] == f"RUN_{selected}" and not saved["accepted"]
        published = [c.kwargs["detail"]["signoff"] for c in worker.store.set_design.call_args_list
                     if "signoff" in c.kwargs.get("detail", {})]
        assert published[-1] == signoff(project)
        assert not any(v["dual_clean"] for v in published) or selected == 1
        return
    assert worker._repair_after_signoff("j", "n", project, "asap7", signoff(project)) == ok
    assert pointer.read_text() == verdict.read_text() == f"RUN_{selected}"
    record = worker.store.set_design.call_args.kwargs["detail"][native.EVIDENCE]
    assert record["selected"] == pointer.read_text()
    assert record["accepted"] == (selected == 2)
    assert record["timing_closed"] == (trial == 0)
    assert not record["closed"] and not record["promotion_authorized"]
    assert worker._sh.call_count == 2 + int(physical is not None)


def test_wrong_delivery_run_blocked(worker, project, monkeypatch):
    worker.store.design.return_value = {"project": project, "detail": {native.EVIDENCE: {"selected":"RUN_0"}}}
    monkeypatch.setattr(native.intake, "_snapshot", lambda *_: {"run": "RUN_1"})
    with pytest.raises(ValueError, match="wrong dataset origin"):
        worker._ok("j", "n", "verify", "done")


def test_cli_control_host_refused(monkeypatch, project):
    parser = argparse.ArgumentParser()
    native.add_cli(parser.add_subparsers(), lambda: None)
    args = parser.parse_args(["repair-timing","--source",str(project),"--top","dut","--period-ps","253.8"])
    assert args.dataset == "graph" and args.minutes == 12
    monkeypatch.setattr(native.socket, "gethostname", lambda: "memlab-gpu2")
    with pytest.raises(ValueError, match="203"):
        args.operation(args)


def test_local_acquisition_bound_to_one_filtered_top(project, monkeypatch):
    from r2g_agent import rtl_search
    monkeypatch.setattr(native, "site", lambda: None)
    candidate = dict(path=str(project), top_candidates=["dut"], selectable=True)
    discover = Mock(return_value=[candidate])
    monkeypatch.setattr(rtl_search, "designs_in", discover)
    app = Mock()
    app.submit.return_value = "j"
    monkeypatch.setattr(native, "TimingPipeline", Mock(return_value=app))
    (project/"dut.v").write_text("module dut(); endmodule")
    filters = {"macros":"none", "testbench":"absent"}
    assert native.start_local(None, project, "dut", period_ps=250, filters=filters) == (app, "j")
    discover.assert_called_once_with(project, limit=None, filters=filters, platform="asap7")
    kw = app.submit.call_args.kwargs
    assert kw["params"] == {"period_ns": .25} and kw["filters"] == filters
    assert kw["collection"] == dict(target=1, max_attempts=1, minutes_per_design=12, history=False)
    candidate["selectable"] = False
    with pytest.raises(ValueError):
        native.start_local(None, project, "dut", period_ps=250, filters=filters)
    app.submit.assert_called_once()


@pytest.mark.parametrize("key", ["FROM_STAGE", "ORFS_STAGES", "R2G_DEF", "R2G_SPEF", "R2G_ODB",
                                  "PRE_GLOBAL_ROUTE_TCL", "R2G_SIGNOFF_GATE"])
def test_ambient_override_refused_on_start_and_recovery(worker, monkeypatch, project, key):
    monkeypatch.setenv(key, "warn")
    with pytest.raises(ValueError, match="overrides"):
        native.TimingPipeline(worker.store)
    with pytest.raises(ValueError, match="overrides"):
        worker._run_design_inner("j", "n", project, "dut", project, "asap7")
    worker.store.job.assert_not_called()
    worker._sh.assert_not_called()


@pytest.mark.parametrize("change", [{"platform":"gf180"}, {"output":"image"}, {"worker_policy":"another"}])
def test_recovery_cannot_change_job(worker, monkeypatch, project, change):
    monkeypatch.setattr(native, "check_environment", lambda: None)
    spec = dict(worker_policy=worker.worker_policy, platform="asap7", output="graph")
    worker.store.job.return_value = {"spec": {**spec, **change}}
    with pytest.raises(ValueError, match="wrong platform or recovery"):
        worker._run_design_inner("j", "n", project, "dut", project, "asap7")
    worker.store.set_design.assert_not_called()


def test_recovery_clears_previous_measurement(worker, monkeypatch, project):
    monkeypatch.setattr(native, "check_environment", lambda: None)
    worker.store.job.return_value = {"spec": dict(worker_policy=worker.worker_policy,
                                                   platform="asap7", output="graph")}
    run = Mock()
    monkeypatch.setattr(native.pipeline.Pipeline, "_run_design_inner", run)
    worker._run_design_inner("j", "n", project, "dut", project, "asap7")
    run.assert_called_once_with("j", "n", project, "dut", project, "asap7", "graph")
    worker.store.set_design.assert_called_once_with(
        "j", "n", detail={native.EVIDENCE:None, "delivery33":None})


@pytest.mark.parametrize("ticks,timeouts,message", [
    ([0, 240], [], "preparation timeout"),
    ([0, 30, 240], [210], "implementation timeout"),
    ([0, 30, 210, 241], [210, 30], "signoff failed or late")])
def test_setup_flow_and_signoff_share_one_budget(worker, monkeypatch, project, ticks, timeouts, message):
    monkeypatch.setattr(native, "time", Mock(monotonic=Mock(side_effect=ticks)))
    def simulate(jid, name, stage, cmd, path, **kwargs):
        if cmd[1].endswith("/run_orfs.sh"):
            (path/"backend/RUN_trial").mkdir()
        return 0
    worker._sh = Mock(side_effect=simulate)
    base = snapshot()
    with native.reversible(project), pytest.raises(ValueError, match=message):
        worker._branch("j", "n", project, base, base, base, "speed", {})
    assert [call.kwargs["timeout"] for call in worker._sh.call_args_list] == timeouts
    assert (project/"backend/.r2g_signoff_run").read_text() == "RUN_0"


def test_stale_signoff_pointer_refused(project, monkeypatch):
    folder = project/"backend/RUN_0/results"
    gds, routed = folder/"6_final.gds", folder/"6_final.def"
    gds.write_text("layout")
    routed.write_text("routed")
    stamp = dict(run="RUN_0", gds=native.cache.file_digest(gds))
    monkeypatch.setattr(native.intake, "_snapshot", lambda *_: stamp)
    (project/"backend/.r2g_signoff_run").write_text('{"run_tag":"RUN_OLD"}')
    with pytest.raises(ValueError, match="stale signoff pointer"):
        native.observe(project)
    gds.write_text("changed")
    with pytest.raises(ValueError, match="current layout"):
        native.observe(project)


@pytest.mark.parametrize("key", ["gds", "manifest", "sdc", None])
def test_delivery_binds_selected_artifacts(worker, project, monkeypatch, key):
    chosen = snapshot()
    chosen["spef"] = "original-spef"
    monkeypatch.setattr(native, "bound_spef", lambda *_: "original-spef")
    detail = {native.EVIDENCE: dict(selected=chosen["run"], original=chosen)}
    worker.store.design.return_value = {"project": project, "detail": detail}
    worker.store.job.return_value = {"spec": {"output": "graph"}}
    stamp = dict(run=chosen["run"], gds=chosen["metrics"]["gds"], sdc=chosen["sdc"],
                 manifest=chosen["metrics"]["report"])
    monkeypatch.setattr(native.intake, "_snapshot", lambda *_: stamp)
    check = Mock(return_value={"checks": 297})
    monkeypatch.setattr(native.intake, "_verified", check)
    if key:
        stamp[key] = "new"
        with pytest.raises(ValueError, match="changed dataset evidence"):
            worker._ok("j", "n", "verify", "done")
        check.assert_not_called()
    else:
        worker._ok("j", "n", "verify", "done")
        check.assert_called_once_with(project, "graph", stamp)


def test_no_redundant_repair_design(project):
    native.configure(project, "light", {"mechanism": "high_fanout"})
    script = (project/"constraints/rsi33.tcl").read_text()
    assert "repair_design" not in script
    assert "repair_timing" in script and "-repair_tns 50" in script


def test_rcx_and_signoff_side_effects(project):
    old = project/"backend/RUN_0/rcx"
    old.mkdir()
    (old/"6_final.spef").write_bytes(b"parent")
    for name in ("drc", "rcx"):
        (project/name).mkdir()
        (project/name/"6_final.spef").write_bytes(b"parent")
    before = native.bound_spef(project, "RUN_0")
    with native.reversible(project):
        native.isolate_signoff(project)
        for name in ("drc", "rcx", "lvs"):
            assert not (project/name).exists()
            (project/name).mkdir()
            (project/name/"6_final.spef").write_bytes(b"trial")
        with pytest.raises(ValueError, match="parasitics"):
            native.bound_spef(project, "RUN_0")
    assert not (project/"lvs").exists()
    assert (project/"drc/6_final.spef").read_bytes() == b"parent"
    assert before == native.bound_spef(project, "RUN_0")


def test_stale_clean_reports_cannot_hide_shell_failure(worker, project, monkeypatch):
    worker.stage_timeout = 300
    monkeypatch.setattr(native.pipeline, "signoff_verdict", lambda _:dict(dual_clean=True, drc="clean", lvs="clean"))
    worker._sh = Mock(return_value=2)
    assert not native.pipeline.Pipeline._repair_after_signoff(
        worker, "j", "n", project, "asap7", dict(dual_clean=False))
    worker._fail.assert_called_once()
    assert worker._fail.call_args.args[4]["repair_exit"] == 2
    assert worker.store.set_design.call_args.kwargs["detail"]["signoff"]["dual_clean"] is False


@pytest.mark.parametrize("action", ["light", "speed", "place", "cts"])
def test_timing_policy_rechecked_before_writes(project, monkeypatch, action):
    import json
    policy=project/"policy.json"
    monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE",str(policy))
    valid=native.policy.trial_policy()
    invalid=deepcopy(valid)
    invalid["allowed_string_knobs"]={}
    invalid["allowed_timing_hooks"]["PRE_GLOBAL_ROUTE_TCL"]["rsi33.tcl"]="changed"
    cfg=project/"constraints/config.mk"
    original=cfg.read_bytes()
    for text in ("", "[]", json.dumps(invalid)):
        policy.write_text(text)
        with pytest.raises(ValueError):
            native.configure(project,action,{})
        assert cfg.read_bytes()==original
        assert not (project/"constraints/rsi33.tcl").exists()
    policy.write_text(json.dumps(valid))
    native.configure(project,action,{})
    assert cfg.read_bytes()!=original


def _routed_report(run,base,**overrides):
    import json
    (run/"results").mkdir(parents=True,exist_ok=True)
    (run/"logs").mkdir(exist_ok=True)
    sdc=run/"results/6_final.sdc"
    sdc.write_text("test")
    base.update(applied=native.cache.file_digest(sdc),geometry=dict(core=1,die=2))
    metrics={"finish__flow__errors__count":0,"finish__design__core__area":1,
             "finish__design__die__area":2,"finish__design__instance__area__stdcell":1,
             "finish__power__total":1,"finish__power__leakage__total":.2}
    for phase in ["setup","hold"]:
        for src,target in [("ws","wns"),("tns","tns")]:
            metrics["finish__timing__"+phase+"__"+src]=base["metrics"][phase+"_"+target]
        metrics["finish__timing__drv__"+phase+"_violation_count"]=base["metrics"][phase+"_violating_endpoints"]
    metrics.update(overrides)
    (run/"logs/6_report.json").write_text(json.dumps(metrics))


def test_screen_checks_both_original_and_retained_without_acceptance(project):
    run=project/"backend/RUN_test"
    base=snapshot()
    _routed_report(run,base)
    screen=native._screen_timing(run,base,base)
    assert not screen["risks"] and "accepted" not in screen
    assert "setup_tns" in native._screen_timing(run,base,snapshot(1,-10))["risks"]
    (run/"results/6_final.sdc").write_text("different period")
    with pytest.raises(ValueError):
        native._screen_timing(run,base,base)


def test_bad_route_never_spends_calibre_budget(worker,project):
    base=snapshot()
    out={}
    def route(*args,**kwargs):
        assert args[3][1].endswith("/run_orfs.sh")
        _routed_report(project/"backend/RUN_next",base,finish__power__total=1.25,
                       finish__timing__hold__tns=-1,finish__timing__setup__ws=-35)
        return 0
    worker._sh=Mock(side_effect=route)
    with native.reversible(project):
        decision=worker._branch("j","n",project,base,base,base,"speed",out)
    assert worker._sh.call_count==1
    assert decision["screened"] and not decision["accepted"]
    assert set(decision["risks"])=={"power","hold_tns","setup_wns"}
    assert "candidate" not in out and out["timing_screen"]["skipped_signoff"]
    assert not (project/"backend/RUN_next").exists()


def test_missing_cts_pair_is_a_miss(project,monkeypatch):
    monkeypatch.setenv("ORFS_ROOT",str(project))
    src=project/"flow/results/asap7/dut"/project.name
    src.mkdir(parents=True)
    for ext in (".sdc",".odb"):
        (src/("4_cts"+ext)).write_text("same")
    (project/"backend/RUN_0/results/4_cts.odb").write_text("same")
    assert not native._resume(project,snapshot(),"light")


def test_cost_must_be_for_current_signed_layout(project):
    import json
    base=snapshot()
    run=project/"backend/RUN_0"
    (run/"drc").mkdir()
    (run/"lvs").mkdir()
    (run/"stage_log.jsonl").write_text("".join(json.dumps(dict(stage=s,elapsed_s=t,status=0))+"\n"
                                              for s,t in [("route",30),("finish",3)]))
    g=base["metrics"]["gds"]
    drc=dict(gds_sha256=g,rules_executed=334,total_violations=0,
             groups={k:dict(wall_s=v,complete=True) for k,v in [("A",9),("B",300)]})
    (run/"drc/drc_result.json").write_text(json.dumps(drc))
    (run/"lvs/calibre_lvs_result.json").write_text(json.dumps(dict(gds_sha256=g,verdict="CORRECT",wall_s=7)))
    assert native._timing_cost(project,base)==349
    assert native._timing_cost(project,dict(base,metrics=snapshot(1)["metrics"])) is None
