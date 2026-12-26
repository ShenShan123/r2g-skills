"""Target acquisition, using the real JobStore and no model or EDA subprocess."""
from pathlib import Path
import time

import pytest
from r2g_agent import collection, pipeline, rtl_search
from r2g_agent.jobs import JobStore, PASSED, FAILED


def source(root, name, body=None):
    folder = root / name
    folder.mkdir()
    (folder / "rtl.v").write_text(body or ("module top; wire w_%s; endmodule\n" % name))
    return dict(path=str(folder), top="top", name=name)


@pytest.fixture
def pipe(monkeypatch):
    h = pipeline.Pipeline(JobStore(), workers=2, min_free_gb=0, ingest=False)
    # Drive the watcher explicitly to test every state transition.
    monkeypatch.setattr(h, "_watch_job", lambda jid: None)
    monkeypatch.setattr(h.pool, "submit", lambda *args, **kwargs: None)
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda p: {})
    yield h
    h.pool.shutdown()


def test_top_specific_evidence_ranking_and_stimulus(tmp_path, monkeypatch):
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {"my_sram": {"lef": "", "gds": "memory.gds"}})
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("ref: refs/heads/main")
    (tmp_path / "both.v").write_text("module timer(input t); endmodule\n"
                                    "module uart(input t); my_sram u(.T(t)); endmodule\n")
    (tmp_path / "demo.sv").write_text("module driver; uart dut(); initial #3 $finish; endmodule")
    found = rtl_search.designs_in(tmp_path, filters={"testbench": "required"})
    assert [(r["top_candidates"], r["filter"]) for r in found] == [(["uart"], "pass"), (["timer"], "reject")]
    assert found[0]["macro_layouts"] == ["my_sram"] and not found[1]["platform_macros"]
    for d in found:
        measured = rtl_search.source_metrics(tmp_path, list(tmp_path.glob("*.*v")), d["top_candidates"][0])
        for key in ("has_testbench", "rtl_loc", "platform_macros"):
            assert measured[key] == d[key]
    assert rtl_search.designs_in(tmp_path, filters={"testbench": "absent"})[0]["top_candidates"] == ["timer"]


def test_web_and_batch_share_fit_before_truncation(tmp_path):
    source(tmp_path, "short")
    source(tmp_path, "best", "module top;\n" + "wire x;\n" * 1010 + "endmodule")
    got = rtl_search.designs_in(tmp_path, limit=1, filters=dict(min_cells=10000, max_cells=200000))
    assert got[0]["rel"] == "best" and got[0]["fit_rank"] == 0


@pytest.mark.parametrize("bad", [
    {}, {"target": True, "max_attempts": 3}, {"target": 5, "max_attempts": 1},
    {"target": 1, "max_attempts": 2, "minutes_per_design": -1},
    {"target": 1, "max_attempts": 2, "repositories": ["file:///tmp/nope"]},
    {"target": 1, "max_attempts": 2, "history": 1},
])
def test_bad_budget_options(bad):
    with pytest.raises(ValueError):
        collection.validate(bad)


def test_goal_deduplicates_and_only_refills_missing_passes(pipe, tmp_path):
    rows = [source(tmp_path, name) for name in "abcde"]
    rows.append(source(tmp_path, "duplicate", (tmp_path / "a/rtl.v").read_text()))
    jid = pipe.submit(rows, output="signoff", collection=dict(target=2, max_attempts=5))
    assert not pipe.finalize_if_done(jid)
    pipe._replenish(jid)
    assert len(pipe.store.job(jid)["designs"]) == 2
    pipe.store.set_design(jid, "a", status=PASSED)
    pipe._replenish(jid)
    assert len(pipe.store.job(jid)["designs"]) == 2
    pipe.store.set_design(jid, "b", status=FAILED, detail={"filtered": {"stage": "size"}})
    pipe._replenish(jid)
    pipe.store.set_design(jid, "c", status=FAILED)
    pipe._replenish(jid)
    pipe.store.set_design(jid, "d", status=PASSED)
    assert pipe.finalize_if_done(jid)
    j = pipe.store.job(jid)
    assert [r["name"] for r in j["designs"]] == list("abcd")
    assert j["result"]["passed"] == 2 and j["result"]["filtered"] == j["result"]["failed"] == 1
    state = j["result"]["collection"]
    assert state["duplicates"] == 1 and state["reserve"] == 1 and state["stop"] == "target_reached"


@pytest.mark.parametrize("limit,reason", [(1, "attempt_limit"), (3, "pool_exhausted")])
def test_failure_budget_and_exhaustion(pipe, tmp_path, limit, reason):
    jid = pipe.submit([source(tmp_path, "a")], output="signoff", collection=dict(target=1, max_attempts=limit))
    pipe._replenish(jid)
    pipe.store.set_design(jid, "a", status=FAILED)
    assert pipe.finalize_if_done(jid)
    assert pipe.store.job(jid)["result"]["collection"]["stop"] == reason


def test_late_or_duplicate_watchers_do_not_admit(pipe, tmp_path):
    jid = pipe.submit([source(tmp_path, "a")], output="signoff", collection=dict(target=1, max_attempts=1))
    old = pipe.store.job(jid)["spec"]
    pipe._replenish(jid)
    assert not pipe.store.admit(jid, old, [])
    current = pipe.store.job(jid)["spec"]
    pipe.store.request_cancel(jid)
    assert not pipe.store.admit(jid, current, [])
    assert pipe.finalize_if_done(jid)
    assert pipe.store.job(jid)["result"]["collection"]["stop"] == "cancelled"


def test_download_only_the_next_authorized_repo_on_shortage(pipe, tmp_path, monkeypatch):
    urls = ["https://github.com/org/" + k for k in "abc"]
    fetched = []
    def fetch(url, filters, platform, *, usable_only, max_listed):
        assert usable_only and max_listed is None
        fetched.append(url)
        if url == urls[0]:
            raise RuntimeError("unavailable")
        row = source(tmp_path, "new")
        return dict(repo="org/b", designs=rtl_search.designs_in(Path(row["path"]), filters=filters))
    monkeypatch.setattr(rtl_search, "fetch", fetch)
    jid = pipe.submit([source(tmp_path, "first")], output="signoff",
                      collection=dict(target=1, max_attempts=2, repositories=urls))
    pipe._replenish(jid)
    assert not fetched
    pipe.store.set_design(jid, "first", status=FAILED)
    pipe._replenish(jid)
    assert not pipe.finalize_if_done(jid)
    pipe._replenish(jid)
    pipe.store.set_design(jid, "b_top", status=PASSED)
    pipe._replenish(jid)
    assert pipe.finalize_if_done(jid) and fetched == urls[:2]


@pytest.mark.parametrize("kind,excluded", [("empty", 0), ("shell", 0), ("testbench", 1)])
def test_reserve_without_eligible_design_is_not_an_attempt_or_a_failure(pipe, monkeypatch, r2g_home, kind, excluded):
    def clone(url, root):
        root.mkdir(parents=True)
        if kind == "shell":
            source(root, "empty", "module top(input a, output y); endmodule\n")
        elif kind == "testbench":
            source(root, "bare", "module top(input a, output y); assign y = a; endmodule\n")

    monkeypatch.setattr(rtl_search, "_clone", clone)
    jid = pipe.submit([], output="signoff", filters={"testbench": "required"} if kind == "testbench" else {},
                      collection=dict(target=1, max_attempts=1, repositories=["https://github.com/org/empty"]))
    pipe._replenish(jid)
    assert pipe.finalize_if_done(jid)
    job = pipe.store.job(jid)
    assert not job["designs"] and job["status"] == "done" and job["result"]["no_match"]
    state = job["result"]["collection"]
    assert state["fetched"] == 1 and state["attempts"] == 0 and state["ineligible"] == excluded
    assert not list((r2g_home / "rtl_sources").iterdir())


def test_reserve_searches_past_the_display_limit_before_deduplication(pipe, monkeypatch):
    def clone(url, root):
        root.mkdir(parents=True)
        for i in range(rtl_search.MAX_LISTED):
            source(root, "copy%02d" % i, "module top(input a, output y); assign y = a; endmodule\n")
        source(root, "last", "module other(input a, output y);\n assign y = ~a;\nendmodule\n")

    monkeypatch.setattr(rtl_search, "_clone", clone)
    jid = pipe.submit([], output="signoff",
                      collection=dict(target=2, max_attempts=2, repositories=["https://github.com/org/many"]))
    pipe._replenish(jid)
    job = pipe.store.job(jid)
    assert [d["name"] for d in job["designs"]] == ["many_top", "many_other"]
    assert job["spec"]["collection"]["duplicates"] == rtl_search.MAX_LISTED - 1
    assert all(Path(d["detail"]["source"]).is_dir() for d in job["designs"])


@pytest.mark.parametrize("second", ["broken", "usable"])
def test_empty_reserve_does_not_mask_a_later_match_or_download_failure(pipe, monkeypatch, second):
    def clone(url, root):
        if url.endswith("/broken"):
            raise RuntimeError("unavailable")
        root.mkdir(parents=True)
        if url.endswith("/usable"):
            source(root, "rtl", "module top(input a, output y); assign y = a; endmodule\n")

    monkeypatch.setattr(rtl_search, "_clone", clone)
    urls = ["https://github.com/org/" + r for r in ("empty", second)]
    jid = pipe.submit([], output="signoff", collection=dict(target=1, max_attempts=1, repositories=urls))
    pipe._replenish(jid)
    assert not pipe.finalize_if_done(jid)
    pipe._replenish(jid)
    if second == "usable":
        pipe.store.set_design(jid, "usable_top", status=PASSED)
    assert pipe.finalize_if_done(jid)
    job = pipe.store.job(jid)
    assert not job["result"].get("no_match")
    assert job["status"] == ("done" if second == "usable" else FAILED)
    assert job["result"]["collection"]["fetched"] == 2


def test_deadline_prevents_new_subprocess(pipe, tmp_path, monkeypatch):
    jid = pipe.submit([source(tmp_path, "a")], output="signoff",
                      collection=dict(target=1, max_attempts=2, minutes_per_design=1))
    pipe._replenish(jid)
    pipe.store.set_design(jid, "a", detail=dict(slot_started=time.time()-120))
    monkeypatch.setattr(pipeline.subprocess, "Popen", lambda *a, **kw: pytest.fail("started after deadline"))
    with pytest.raises(pipeline.DesignBudgetExpired):
        pipe._sh(jid, "a", "synth", ["dummy"], tmp_path)


def test_feedback_is_deduplicated_and_platform_scoped(pipe):
    store = pipe.store
    def record(i, platform, status=PASSED, **extra):
        info = dict(acquisition_key=str(i), acquisition_group=[3, False], slot_started=time.time()-15, **extra)
        jid = store.create_job("history", dict(platform=platform, output="graph", params={}),
                               [dict(name="d", detail=info)])
        store.set_design(jid, "d", status=status)
        store.set_job(jid, "done")
    def estimates():
        return collection.estimates(store.acquisition_history(dict(platform="sky130hd", output="graph")))
    for i in range(4):
        record(i, "sky130hd")
    record(1, "sky130hd")
    record(5, "sky130hd", filtered={"reason": "size"})
    record(6, "sky130hd", restarts=1)
    record(7, "nangate45")
    assert not estimates()
    # a run stopped by its time limit is a failure that cost its time, never a missing sample
    record(8, "sky130hd", status=FAILED, budget_expired=True)
    est = estimates()[3, False]
    assert (est["samples"], est["passed"]) == (5, 4)
    assert est["median_seconds"] == pytest.approx(15, abs=1)
    assert est["cost"] == pytest.approx(est["median_seconds"] * 7 / 5, rel=1e-3)


def test_bench_with_task_inputs_belongs_to_its_dut(tmp_path):
    (tmp_path / "uart.v").write_text(
        "module uart(input clk); reg q; always @(posedge clk) begin : p_received_data\n"
        "if (clk) q <= 1; end endmodule\nmodule spi(input clk); endmodule")
    (tmp_path / "tb.v").write_text(
        "module tb; task send; input [7:0] byte_in; endtask\n"
        "always begin #(PERIOD/2) clk = ~clk; end\nuart #(.WIDTH(8)) dut(); endmodule")
    rows = rtl_search.designs_in(tmp_path, filters={"testbench": "required"})
    assert [(d["top_candidates"][0], d["selectable"]) for d in rows] == [("uart", True), ("spi", False)]


def test_resume_between_waves_and_before_first_admission(pipe, tmp_path, monkeypatch):
    rows = [source(tmp_path, name) for name in "ab"]
    cfg = dict(target=1, max_attempts=2)
    a = pipe.submit(rows, output="signoff", collection=cfg)
    b = pipe.submit(rows, output="signoff", collection=cfg)
    pipe.store.set_job(a, "pending")
    pipe._replenish(b)
    pipe.store.set_design(b, "a", status=FAILED)
    # A status query cannot start any new work.
    pipe.recover(resume=False)
    assert not pipe.store.job(a)["designs"] and len(pipe.store.job(b)["designs"]) == 1
    import threading
    seen = {jid: threading.Event() for jid in (a, b)}
    def tick(jid):
        pipe._replenish(jid)
        seen[jid].set()
    monkeypatch.setattr(pipe, "_watch_job", tick)
    pipe.recover(resume=True)
    assert all(flag.wait(3) for flag in seen.values())
    assert [r["name"] for r in pipe.store.job(a)["designs"]] == ["a"]
    assert [r["name"] for r in pipe.store.job(b)["designs"]] == ["a", "b"]


def test_feedback_changes_order_only_for_measured_ties(pipe, tmp_path, monkeypatch):
    rows = [dict(source(tmp_path, name), metrics={"rtl_loc": n, "macro_refs": []})
            for name, n in [("slow", 32), ("cold", 128), ("fast", 512)]]
    def history(spec):
        return [{"detail": dict(acquisition_group=collection.bucket(n, []), elapsed_seconds=t,
                                acquisition_key=str(i)), "status": PASSED}
                for n, t in ((32, 100), (512, 10)) for i in range(5)]
    monkeypatch.setattr(pipe.store, "acquisition_history", history)
    def order(enabled):
        spec = dict(platform="sky130hd", sources=[], collection=collection.validate(
            dict(target=1, max_attempts=3, history=enabled)))
        collection.extend(spec, rows, pipe.store)
        return [s["name"] for s in spec["sources"]]
    assert order(True) == ["fast", "cold", "slow"]
    assert order(False) == ["slow", "cold", "fast"]


def test_a_platform_without_macros_settles_the_macro_filter_soundly(tmp_path, monkeypatch):
    # No catalog: the binder binds nothing, so the netlist holds exactly 0 hard macros.
    # macros=none used to read "unknown" here and filtered every design on such a platform.
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {})
    row = source(tmp_path, "design")
    d, = rtl_search.designs_in(Path(row["path"]), filters={"macros": "none"})
    assert d["filter"] == "pass" and d["selectable"]
    d, = rtl_search.designs_in(Path(row["path"]), filters={"macros": "required"})
    assert d["filter"] == "reject" and not d["selectable"]


def test_collection_skips_unresolved_evidence_before_admission(tmp_path, monkeypatch):
    # an unverifiable testbench requirement still keeps a candidate out of the pool
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {})
    row = source(tmp_path, "design")
    d, = rtl_search.designs_in(Path(row["path"]), filters={"testbench": "required"})
    assert d["filter"] != "pass" and not d["selectable"]


def test_expired_running_command_is_reaped_and_replaced(pipe, tmp_path):
    import sys
    jid = pipe.submit([source(tmp_path, name) for name in "ab"], output="signoff",
                      collection=dict(target=1, max_attempts=2, minutes_per_design=1))
    pipe._replenish(jid)
    pipe.store.set_design(jid, "a", detail=dict(slot_started=time.time()-59.5))
    with pytest.raises(pipeline.DesignBudgetExpired):
        pipe._sh(jid, "a", "synth", [sys.executable, "-c", "import time; time.sleep(10)"], tmp_path)
    assert (jid, "a") not in pipe._procs
    pipe.store.set_design(jid, "a", status=FAILED, detail={"budget_expired": True})
    pipe._replenish(jid)
    assert [r["name"] for r in pipe.store.job(jid)["designs"]] == ["a", "b"]


def test_parameterized_inline_generate_and_sibling_tops(tmp_path, monkeypatch):
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda _: {"sram": {"lef": "", "gds": "m.gds"}})
    (tmp_path / "dut.sv").write_text("module automatic chip(input a); generate if (USE) begin : bank "
                                    "sram #(.N(WIDTH)) store(.A(a)); end endgenerate endmodule "
                                    "module other(input b); unrelated missing(); endmodule")
    a, b = rtl_search.designs_in(tmp_path, filters={"macro_layout": "gds"})
    assert a["top_candidates"] == ["chip"] and a["selectable"] and a["macro_refs"] == ["sram"]
    assert b["top_candidates"] == ["other"] and b["missing_modules"] == ["unrelated"]
    assert not b["selectable"] and not b["macro_refs"]


def test_batch_inspection_does_not_select_the_simulation_driver(tmp_path):
    from r2g_agent import batch
    (tmp_path / "dut.v").write_text("module dut(input a); endmodule")
    (tmp_path / "exercise.v").write_text("module exercise; dut dut_i(); initial #4 $finish; endmodule")
    inspection = batch.inspect(tmp_path)
    assert inspection["top"] == "dut" and inspection["candidates"] == ["dut"]
    assert batch.sources(batch.scan(tmp_path))[0]["top"] == "dut"


def test_hdl_filename_alone_cannot_hide_a_real_design(tmp_path):
    (tmp_path / "self_test.v").write_text(
        "module self_test(input a,output b); assign b=a; endmodule\n")
    (tmp_path / "tb.v").write_text("module bench; self_test uut(); initial #5 $finish; endmodule")
    row, = rtl_search.designs_in(tmp_path, filters={"testbench": "required"})
    assert row["top_candidates"] == ["self_test"] and row["selectable"]
    assert row["testbench_files"] == ["tb.v"]


@pytest.mark.parametrize("mode,order,expected", [
    ("required", [0, 1], "with_driver"), ("required", [1, 0], "with_driver"),
    ("absent", [1, 0], "bare"), ("absent", [0, 1], "bare"),
])
def test_same_rtl_different_external_bench_keeps_eligible_copy(pipe, tmp_path, mode, order, expected):
    copies = []
    for name in ("bare", "with_driver"):
        checkout = tmp_path / name
        (checkout / ".git").mkdir(parents=True)
        (checkout / ".git/HEAD").write_text("ref: refs/heads/main")
        row = source(checkout, "rtl", "module top(input a); endmodule")
        if name == "with_driver":
            (checkout / "top_tb.v").write_text("module top_tb; top dut(); initial $finish; endmodule")
        copies.append(dict(row, name=name))
    jid = pipe.submit([copies[i] for i in order], output="signoff", filters={"testbench": mode},
                      collection={"target": 1, "max_attempts": 1})
    spec = pipe.store.job(jid)["spec"]
    assert spec["collection"]["duplicates"] == 1
    assert [row["name"] for row in spec["sources"]] == [expected]


def test_budget_expiry_during_ingest_is_not_swallowed(pipe, tmp_path, monkeypatch):
    # _ingest swallows ordinary errors into a soft failure; a budget expiry must end the design
    monkeypatch.setattr(pipe, "ingest", True)
    monkeypatch.setattr(pipe, "_sh", lambda *a, **k: (_ for _ in ()).throw(pipeline.DesignBudgetExpired()))
    monkeypatch.setattr(pipeline.knowledge, "env", lambda: {"R2G_KNOWLEDGE_DB": str(tmp_path / "k.sqlite")})
    with pytest.raises(pipeline.DesignBudgetExpired):
        pipe._ingest("j", "d", tmp_path)


def test_a_candidate_the_testbench_gate_must_reject_is_never_admitted(pipe, tmp_path, monkeypatch):
    # it cannot pass the prepare gate, so it would only burn an attempt -- and while it sat in
    # the reserve the next authorized repository was not fetched
    fetched = []
    def fetch(url, filters, platform, *, usable_only, max_listed):
        assert usable_only and max_listed is None
        fetched.append(url)
        checkout = tmp_path / "repo"
        (checkout / ".git").mkdir(parents=True)
        (checkout / ".git/HEAD").write_text("ref: refs/heads/main")
        row = source(checkout, "rtl", "module top(input a); endmodule")
        (Path(row["path"]) / "top_tb.v").write_text("module top_tb; top dut(); initial $finish; endmodule")
        return dict(repo="org/b", designs=rtl_search.designs_in(Path(row["path"]), filters=filters))
    monkeypatch.setattr(rtl_search, "fetch", fetch)
    bare = source(tmp_path, "bare", "module top(input a); endmodule")       # no testbench anywhere
    jid = pipe.submit([bare], output="signoff", filters={"testbench": "required"},
                      collection=dict(target=1, max_attempts=2, repositories=["https://github.com/org/b"]))
    spec = pipe.store.job(jid)["spec"]
    assert spec["sources"] == [] and spec["collection"]["ineligible"] == 1
    pipe._replenish(jid)
    job = pipe.store.job(jid)
    assert fetched == ["https://github.com/org/b"]
    assert [d["name"] for d in job["designs"]] == ["b_top"]               # the bare copy never ran
    assert collection.state(job)["ineligible"] == 1


def test_only_ineligible_candidates_finish_without_fake_failures(pipe, tmp_path):
    jid = pipe.submit([source(tmp_path, "bare")], output="signoff",
                      filters={"testbench": "required"}, collection=dict(target=1, max_attempts=1))
    pipe._replenish(jid)
    assert pipe.finalize_if_done(jid)
    job = pipe.store.job(jid)
    assert job["result"]["collection"]["stop"] == "pool_exhausted"
    assert job["result"]["collection"]["ineligible"] == 1
    assert job["result"]["collection"]["attempts"] == 0
    assert job["status"] == "done" and job["result"]["no_match"]
    assert job["result"]["failed"] == job["result"]["filtered"] == 0


def test_graceful_recovery_retains_deadline_but_excludes_downtime_from_history(pipe, tmp_path):
    jid = pipe.submit([source(tmp_path, "a")], output="signoff",
                      collection=dict(target=1, max_attempts=1, minutes_per_design=1))
    pipe._replenish(jid)
    since = time.time() - 120
    pipe.store.set_design(jid, "a", status="running", detail={
        "owner": "999999999:1", "slot_started": since, "graceful_stop": True})
    pipe.recover(resume=True)
    detail = pipe.store.design(jid, "a")["detail"]
    assert detail["restarts"] == 0 and detail["slot_started"] == since
    with pytest.raises(pipeline.DesignBudgetExpired):
        pipe._sh(jid, "a", "synth", ["unused"], tmp_path)
    pipe.store.set_design(jid, "a", status=FAILED, detail={"budget_expired": True})
    records = [pipe.store.design(jid, "a")]
    group = detail["acquisition_group"]
    records.extend(dict(status=PASSED, detail=dict(acquisition_key=str(n),
                        acquisition_group=group, elapsed_seconds=10)) for n in range(4))
    assert not collection.estimates(records)


def test_ineligible_pool_does_not_hide_a_failed_reserve_download(pipe, tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("fixture")
    monkeypatch.setattr(rtl_search, "fetch", fail)
    jid = pipe.submit([source(tmp_path, "bare")], output="signoff",
                      filters={"testbench": "required"}, collection=dict(
                          target=1, max_attempts=1, repositories=["https://github.com/org/missing"]))
    pipe._replenish(jid)
    assert pipe.finalize_if_done(jid)
    job = pipe.store.job(jid)
    assert job["status"] == FAILED and not job["result"].get("no_match")
    assert job["spec"]["collection"]["fetch_errors"] == 1


def test_filtered_attempt_does_not_hide_a_failed_reserve_download(pipe, tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("fixture")

    monkeypatch.setattr(rtl_search, "fetch", fail)
    jid = pipe.submit([source(tmp_path, "small")], output="signoff", filters={"min_cells": 5000},
                      collection=dict(target=1, max_attempts=2, repositories=["https://github.com/org/missing"]))
    pipe._replenish(jid)
    pipe.store.set_design(jid, "small", status=FAILED, detail={"filtered": {"stage": "size"}})
    pipe._replenish(jid)
    assert pipe.finalize_if_done(jid)
    job = pipe.store.job(jid)
    assert job["status"] == FAILED and not job["result"].get("no_match")
    assert job["result"]["collection"]["fetch_errors"] == 1
    assert job["result"]["filtered"] == 1 and job["result"]["failed"] == 0
