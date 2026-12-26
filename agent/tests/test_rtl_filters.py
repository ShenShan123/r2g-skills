"""Design filters in the agent: targeted search, measured fetch, and the job gate.

The filter rules themselves are rtl-acquire's (one definition, loaded by path);
these tests cover what the agent adds around them:
  * search hands the filters to the repository search and reports which
    repositories were ruled out without being downloaded;
  * fetch measures every design (RTL lines, testbench, platform macros) and
    gives a verdict per filter -- a value it could not measure is `unknown`;
  * a job with filters stops a non-matching design before the next, costlier
    stage, and that design is `filtered`, not a failure to retry or to learn from.
"""
import csv
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from r2g_agent import config, rtl_search, server, tools
from r2g_agent import project as proj
from r2g_agent.jobs import JobStore
from r2g_agent.pipeline import Pipeline


def _w(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "repo"
    _w(root / "core/cpu.v", "module cpu(input clk, output reg q);\n" + "".join(
        "  always @(posedge clk) q <= ~q; // line %d\n" % i for i in range(40)) + "endmodule\n")
    _w(root / "core/tb/cpu_tb.v", "module cpu_tb; reg clk; wire q;\n cpu dut(.clk(clk), .q(q));\n"
       " initial $finish;\nendmodule\n")
    _w(root / "uart/uart.v", "module uart(input clk, output tx);\n assign tx = clk;\nendmodule\n")
    _w(root / "mem/memtop.v", "module memtop(input clk);\n fakeram45_64x32 m0(.clk(clk));\nendmodule\n")
    return root


@pytest.fixture(autouse=True)
def catalog(monkeypatch):
    rtl_search.macro_catalog.cache_clear()
    monkeypatch.setattr(rtl_search, "macro_catalog",
                        lambda platform: {"fakeram45_64x32": {"lef": "x.lef", "lib": "x.lib"}})


# ----------------------------------------------------------------- one definition

def test_filter_rules_are_rtl_acquires_own():
    mod = rtl_search.filters_mod()
    assert Path(mod.__file__).parts[-4:] == ("rtl-acquire", "scripts", "common", "acquire_filters.py")
    assert rtl_search.filter_spec({"min_macros": 2}).macros == "required"
    with pytest.raises(ValueError):
        rtl_search.filter_spec({"min_cells": 9, "max_cells": 1})


# ----------------------------------------------------------------- search

def _fake_search(monkeypatch, rows, stdout=""):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        out = Path(cmd[cmd.index("--out-csv") + 1])
        with out.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0] if rows else ROW))
            w.writeheader()
            w.writerows(rows)
        return subprocess.CompletedProcess(cmd, 0, stdout, "")
    monkeypatch.setattr(rtl_search.subprocess, "run", run)
    return seen


ROW = {"full_name": "o/r", "repo_url": "https://github.com/o/r", "description": "d", "stars": "9",
       "size_guess": "medium", "quality_bucket": "review", "pushed_at": "t", "score": "50",
       "repo_size_kb": "120", "license": "MIT", "est_rtl_loc": "4000", "hdl_files": "12",
       "testbench_files": "3", "macro_hints": "sram.lef+x.lib", "prescreen": "unknown",
       "prescreen_reason": "rtl_loc: about 4000 lines", "filter_fit": "0.5",
       "clone_decision": "pending_review"}


def test_search_passes_filters_and_reports_what_was_ruled_out(monkeypatch):
    small = {**ROW, "full_name": "o/small", "score": "99", "prescreen": "reject",
             "prescreen_reason": "rtl_loc: all 2 HDL files together are about 80 lines, wanted >=1000",
             "clone_decision": "skip_filter", "filter_fit": "0.0"}
    seen = _fake_search(monkeypatch, [ROW, small])
    repos = rtl_search.search("uart", 5, filters={"min_rtl_loc": 1000, "testbench": "required"})
    cmd = seen["cmd"]
    assert cmd[cmd.index("--min-rtl-loc") + 1] == "1000" and cmd[cmd.index("--testbench") + 1] == "required"
    assert "--tree-cache-dir" in cmd                       # one listing cache for every search
    # the script's filter-aware order stands (a higher raw score does not jump a rejected repo up)
    assert [r["repo"] for r in repos] == ["o/r", "o/small"]
    assert repos[1]["skip"] and "80 lines" in repos[1]["screen_reason"]
    assert repos[0]["est_rtl_loc"] == 4000 and repos[0]["macro_hints"] == ["sram.lef", "x.lib"]
    assert repos[0]["license"] == "MIT" and repos[0]["skip"] is False


def test_search_without_filters_adds_no_filter_flags(monkeypatch):
    seen = _fake_search(monkeypatch, [{**ROW, "prescreen": "", "filter_fit": ""}])
    repos = rtl_search.search("uart", 5)
    assert not [a for a in seen["cmd"] if a in ("--min-rtl-loc", "--macros", "--testbench", "--min-cells")]
    assert repos[0]["screen"] is None and repos[0]["fit"] is None


def test_search_tool_refuses_a_bad_filter_before_searching(monkeypatch):
    monkeypatch.setattr(rtl_search.subprocess, "run", lambda *a, **k: pytest.fail("searched"))
    assert "error" in tools.search_rtl("uart", filters={"min_cells": 9, "max_cells": 1})


# ----------------------------------------------------------------- fetch

def test_designs_carry_measured_values(repo):
    ds = {d["rel"]: d for d in rtl_search.designs_in(repo)}
    assert ds["core"]["rtl_loc"] == 42 and ds["core"]["has_testbench"] is True
    assert ds["core"]["testbench_files"] == ["core/tb/cpu_tb.v"]
    assert ds["uart"]["rtl_loc"] == 3 and ds["uart"]["has_testbench"] is False
    # a platform macro is bound by the flow, so the design is complete and can be submitted
    assert ds["mem"]["platform_macros"] == ["fakeram45_64x32"] and ds["mem"]["self_contained"]
    assert ds["core"]["filter"] is None                     # no filter asked for: no verdict invented
    assert ds["core"]["predicted_cells_range"][0] < ds["core"]["predicted_cells"] < ds["core"]["predicted_cells_range"][1]


def test_fetch_verdicts_are_per_filter_and_rejects_sort_last(repo):
    ds = rtl_search.designs_in(repo, filters={"min_rtl_loc": 10, "testbench": "required"})
    by = {d["rel"]: d for d in ds}
    assert by["core"]["filter"] == "pass"
    assert by["uart"]["filter"] == "reject"
    assert {r["criterion"] for r in by["uart"]["filter_reasons"] if r["verdict"] == "reject"} == {
        "rtl_loc", "testbench"}
    assert ds[0]["rel"] == "core" and ds[-1]["filter"] == "reject"


def test_cells_and_macro_counts_are_not_claimed_before_synthesis(repo):
    by = {d["rel"]: d for d in rtl_search.designs_in(repo, filters={"min_cells": 100, "macros": "required"})}
    # no platform macro instantiated => 0 hard macros, decided without synthesis
    assert by["core"]["filter"] == "reject"
    # instantiates one: the count and the cells are exact only after synthesis
    assert by["mem"]["filter"] == "unknown"
    assert {r["criterion"]: r["basis"] for r in by["mem"]["filter_reasons"]} == {
        "macros": "predicted", "cells": "predicted"}


def test_fetch_refuses_a_bad_filter_before_cloning(monkeypatch):
    monkeypatch.setattr(rtl_search.subprocess, "run", lambda *a, **k: pytest.fail("cloned"))
    with pytest.raises(ValueError):
        rtl_search.fetch("https://github.com/o/r", filters={"testbench": "sometimes"})


def test_source_metrics_finds_a_testbench_outside_the_design_folder(repo):
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    _w(repo / "sim/uart_tb.v", "module uart_tb; reg clk; uart dut(.clk(clk)); initial $finish; endmodule\n")
    m = rtl_search.source_metrics(repo / "uart", [str(repo / "uart/uart.v")], "uart")
    assert m["rtl_loc"] == 3 and m["has_testbench"] is True and m["testbench_files"] == ["sim/uart_tb.v"]
    m = rtl_search.source_metrics(repo / "mem", [str(repo / "mem/memtop.v")], "memtop")
    assert m["macro_refs"] == ["fakeram45_64x32"] and m["has_testbench"] is False


# ----------------------------------------------------------------- API

def _client():
    server.STATE.clear()
    server.init_runtime(config.Config())
    return TestClient(server.app)


def test_api_search_and_fetch(monkeypatch, repo):
    c = _client()
    monkeypatch.setattr(rtl_search, "search", lambda kw, n, stars, filters, platform="nangate45": [
        {"repo": "o/r", "skip": False, "screen": "unknown"}, {"repo": "o/s", "skip": True, "screen": "reject"},
        {"repo": "o/t", "skip": False, "screen": "not_checked"}])
    r = c.post("/api/rtl/search", json={"keyword": "uart", "filters": {"min_macros": 1}})
    assert r.status_code == 200
    body = r.json()
    assert body["filters"] == {"macros": "required", "min_macros": 1}
    assert body["skipped_without_download"] == 1 and body["screened"] == 2
    monkeypatch.setattr(rtl_search, "fetch", lambda url, filters, platform: {
        "repo": "o/r", "designs": rtl_search.designs_in(repo, filters=filters, platform=platform)})
    r = c.post("/api/rtl/fetch", json={"url": "https://github.com/o/r", "filters": {"min_rtl_loc": 10}})
    assert r.status_code == 200 and {d["rel"]: d["filter"] for d in r.json()["designs"]}["uart"] == "reject"


@pytest.mark.parametrize("body", [
    {}, {"keyword": ""}, {"keyword": "  \t  "},
    {"filters": {"min_cells": 2000, "testbench": "required"}, "platform": "sky130hd"},
])
def test_search_without_a_topic_does_not_fetch(monkeypatch, body):
    seen = _fake_search(monkeypatch, [ROW])
    monkeypatch.setattr(rtl_search, "fetch", lambda *a, **k: pytest.fail("download"))
    response = _client().post("/api/rtl/search", json=body)
    assert response.status_code == 200
    assert response.json()["repos"][0]["repo"] == "o/r"
    cmd = seen["cmd"]
    assert not any(arg.startswith("--keyword") for arg in cmd)
    assert cmd[cmd.index("--platform") + 1] == body.get("platform", "nangate45")
    if body.get("filters"):
        assert cmd[cmd.index("--min-cells") + 1] == "2000"
        assert cmd[cmd.index("--testbench") + 1] == "required"


def test_search_tool_accepts_filters_alone_and_keeps_a_topic_literal(monkeypatch):
    seen = _fake_search(monkeypatch, [ROW])
    schema = tools.REGISTRY["search_rtl"]["spec"]["parameters"]
    assert "keyword" not in schema["required"]
    assert tools.call("search_rtl", {"filters": {"max_rtl_loc": 500}})["repos"]
    assert "--max-rtl-loc" in seen["cmd"]
    assert not any(arg.startswith("--keyword") for arg in seen["cmd"])
    assert tools.call("search_rtl", {"keyword": " --help "})["repos"]
    assert "--keyword=--help" in seen["cmd"] and "--help" not in seen["cmd"]


def test_auto_result_cap_and_partial_query_failure(monkeypatch):
    failure = "[discover][warning] backend query failed: error_type=RateLimited"
    seen = _fake_search(monkeypatch, [ROW, {**ROW, "full_name": "o/second"}], failure)
    rows = rtl_search.search(count=1)
    assert len(rows) == 1 and rows[0]["partial_search"] is True
    cmd = seen["cmd"]
    assert cmd[cmd.index("--prescreen-limit") + 1] == "1"
    _fake_search(monkeypatch, [], failure)
    with pytest.raises(RuntimeError, match="限流"):
        rtl_search.search()


@pytest.mark.parametrize("path,body", [
    ("/api/rtl/search", {"keyword": None}),
    ("/api/rtl/search", {"keyword": 5}),
    ("/api/rtl/search", {"keyword": []}),
    ("/api/rtl/search", {"filters": {"min_cells": 30, "max_cells": 2}}),
    ("/api/rtl/search", {"platform": "wrong"}),
    ("/api/rtl/search", {"keyword": "uart", "filters": {"min_cells": -1}}),
    ("/api/rtl/search", {"keyword": "uart", "filters": {"bogus": 1}}),
    ("/api/rtl/search", {"keyword": "uart", "filters": "x"}),
    ("/api/rtl/search", {"keyword": "uart", "count": "many"}),
    ("/api/rtl/fetch", {"url": ""}),
    ("/api/rtl/fetch", {"url": "https://github.com/o/r", "usable_only": "false"}),
    ("/api/rtl/fetch", {"url": "https://github.com/o/r", "platform": "tsmc5"}),
    ("/api/rtl/fetch", {"url": "https://example.com/o/r"}),
    ("/api/rtl/fetch", {"url": "https://github.com/o/r", "filters": {"macros": "many"}}),
])
def test_api_bad_requests_are_400_not_500(monkeypatch, path, body):
    monkeypatch.setattr(rtl_search.subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    assert _client().post(path, json=body).status_code == 400


def test_api_job_refuses_bad_filters():
    r = _client().post("/api/jobs", json={"designs": [{"example": "counter8"}], "filters": {"min_cells": "x"}})
    assert r.status_code == 400 and "filters" in r.json()["detail"]


# ----------------------------------------------------------------- the job gate

STAT = """
=== %(top)s ===

   Number of cells:                 %(cells)d
     %(cells)d   100.0   %(cells)d   100.0 cells

   Chip area for module '\\%(top)s': 100.000000
"""


def _gate_run(tmp_path, monkeypatch, src: Path, top: str, filters: dict, cells: int, netlist: str):
    """Drive one design through the pipeline with synthesis replaced by a canned
    result. Returns (design row, events, stages a command was run for)."""
    store = JobStore()
    pipe = Pipeline(store, ingest=False, cores_per_design=2, min_free_gb=0)
    ran: list[str] = []

    def fake_sh(jid, name, stage, cmd, project, env=None, **kw):
        ran.append(stage)
        if stage != "synth":
            raise RuntimeError("reached %s" % stage)       # place-and-route must not start
        run = project / "backend" / "RUN_1"
        (run / "reports_orfs").mkdir(parents=True, exist_ok=True)
        (run / "results").mkdir(exist_ok=True)
        (run / "reports_orfs" / "synth_stat.txt").write_text(STAT % {"top": top, "cells": cells})
        (run / "results" / "1_2_yosys.v").write_text(netlist)
        return 0

    monkeypatch.setattr(pipe, "_sh", fake_sh)
    monkeypatch.setattr(pipe, "_capture_view", lambda *a: None)
    try:
        jid = store.create_job("gate", {"platform": "nangate45", "params": {},
                                        "filters": rtl_search.filter_spec(filters).to_dict(drop_defaults=True)},
                               [{"name": "dut"}])
        pdir = tmp_path / "ws" / "dut"
        store.set_design(jid, "dut", project=str(pdir))
        try:
            pipe._run_design_inner(jid, "dut", src, top, pdir, "nangate45")
        except RuntimeError as e:
            ran.append(str(e))
        return store.design(jid, "dut"), store.events(jid), ran
    finally:
        pipe.pool.shutdown()


NETLIST = "module %s(clk);\n input clk;\n INV_X1 u0 (.A(clk));\n%sendmodule\n"


def test_source_filters_stop_a_design_before_synthesis(tmp_path, monkeypatch, repo):
    d, events, ran = _gate_run(tmp_path, monkeypatch, repo / "uart", "uart",
                               {"min_rtl_loc": 100, "testbench": "required"}, 50, NETLIST % ("uart", ""))
    assert ran == []                                         # not even synthesis ran
    assert d["status"] == "failed" and d["detail"]["filtered"]["stage"] == "prepare"
    assert {r["criterion"] for r in d["detail"]["filtered"]["reasons"]} == {"rtl_loc", "testbench"}
    assert d["detail"]["acquisition"]["rtl_loc"] == 3
    kinds = [e["kind"] for e in events if e["design"] == "dut"]
    assert "filtered" in kinds and "fail" not in kinds       # set aside, not failed


def test_cell_filter_stops_a_design_before_place_and_route(tmp_path, monkeypatch, repo):
    d, events, ran = _gate_run(tmp_path, monkeypatch, repo / "core", "cpu",
                               {"min_cells": 1000}, 120, NETLIST % ("cpu", ""))
    assert ran == ["synth"]
    f = d["detail"]["filtered"]
    assert f["stage"] == "size" and f["reasons"][0]["criterion"] == "cells"
    assert "120" in f["reasons"][0]["detail"] and f["measured"]["cells"] == 120
    assert f["unverified"] is False


def test_macro_filter_counts_instances_in_the_netlist(tmp_path, monkeypatch, repo):
    two = " fakeram45_64x32 m0 (.clk(clk));\n fakeram45_64x32 m1 (.clk(clk));\n"
    d, _, ran = _gate_run(tmp_path, monkeypatch, repo / "core", "cpu", {"macros": "none"}, 500,
                          NETLIST % ("cpu", two))
    assert ran == ["synth"] and d["detail"]["filtered"]["measured"]["macro_count"] == 2
    assert d["detail"]["filtered"]["reasons"][0]["criterion"] == "macros"


def test_a_matching_design_continues_to_place_and_route(tmp_path, monkeypatch, repo):
    d, events, ran = _gate_run(tmp_path, monkeypatch, repo / "core", "cpu",
                               {"min_cells": 100, "max_cells": 1000, "macros": "none",
                                "testbench": "required", "min_rtl_loc": 10}, 500, NETLIST % ("cpu", ""))
    assert ran[:2] == ["synth", "flow"]                      # the gate let it through
    assert "filtered" not in (d.get("detail") or {})
    assert d["detail"]["acquisition"] == {**d["detail"]["acquisition"], "cells": 500, "macro_count": 0}


def test_a_job_without_filters_measures_and_gates_nothing(tmp_path, monkeypatch, repo):
    d, _, ran = _gate_run(tmp_path, monkeypatch, repo / "uart", "uart", {}, 5, NETLIST % ("uart", ""))
    assert ran[:2] == ["synth", "flow"] and "acquisition" not in (d.get("detail") or {})


def test_retry_does_not_rerun_filtered_designs_by_default(tmp_path, monkeypatch, repo):
    server.STATE.clear()
    server.init_runtime(config.Config())
    store = tools.RT.store
    jid = store.create_job("j", {"platform": "nangate45", "filters": {"min_cells": 1000}},
                           [{"name": "small"}, {"name": "broken"}])
    store.set_design(jid, "small", status="failed", detail={"source": str(repo / "uart"),
                                                            "filtered": {"stage": "size"}})
    store.set_design(jid, "broken", status="failed", detail={"source": str(repo / "core"), "top": "cpu"})
    store.set_job(jid, "failed")
    seen = {}
    monkeypatch.setattr(tools.RT.pipeline, "submit",
                        lambda sources, **kw: seen.update(sources=sources, **kw) or "new")
    r = tools.retry_designs(jid)
    assert r["designs"] == ["broken"]
    assert seen["filters"] == {"min_cells": 1000}            # the retry keeps the job's filters


def test_missing_requested_macro_skips_synthesis(tmp_path, monkeypatch, repo):
    d, _, ran = _gate_run(tmp_path, monkeypatch, repo / "core", "cpu",
                          {"macros": "required"}, 500, NETLIST % ("cpu", ""))
    assert not ran
    assert d["detail"]["filtered"]["stage"] == "prepare"
    assert d["detail"]["filtered"]["reasons"][0]["criterion"] == "macros"


def test_fetch_usable_only_propagates_from_ui_and_tool(monkeypatch):
    calls = []

    def fetch(url, filters, platform, *, usable_only):
        calls.append((url, filters, platform, usable_only))
        return {"designs": []}

    monkeypatch.setattr(rtl_search, "fetch", fetch)
    args = {"url": "https://github.com/x/y", "filters": {"min_cells": 10}, "platform": "sky130hd"}
    assert _client().post("/api/rtl/fetch", json=dict(args, usable_only=True)).json() == {"designs": []}
    assert tools.call("fetch_rtl", args) == {"designs": []}
    assert tools.call("fetch_rtl", dict(args, usable_only=False)) == {"designs": []}
    assert calls == [(args["url"], args["filters"], args["platform"], mode) for mode in (True, True, False)]
