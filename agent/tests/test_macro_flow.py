"""Hard macros in the agent's full flow, and the job bookkeeping around filters.

rtl-acquire decides WHICH designs contain platform macros (one rule,
acquire_filters.bundle_macro_refs). These tests cover what the agent adds so
such a design can be placed, routed and signed off:

  * the project config binds the macro's LEF + liberty (and GDS when the
    platform ships one; an abstract macro is allowed an empty GDS cell);
  * the die is sized for the macros: their area leaves the standard-cell term,
    their halo footprint is added, and the core is never narrower than the
    largest macro -- while a design without macros is sized exactly as before;
  * a job in which every design was set aside by the filters is `done` with
    `no_match`, not `failed`, and filtered designs are counted on their own;
  * a repository download is all-or-nothing, so an abandoned request cannot
    leave a half-written checkout that later reads as "0 designs".
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from r2g_agent import config, housekeeping, platforms, rtl_search, server, tools
from r2g_agent import project as proj
from r2g_agent.jobs import JobStore
from r2g_agent.pipeline import Pipeline

PINS = [("rd_out[0]", "OUTPUT", "SIGNAL"), ("rd_out[1]", "OUTPUT", "SIGNAL"), ("addr_in[0]", "INPUT", "SIGNAL"),
        ("we_in", "INPUT", "SIGNAL"), ("clk", "INPUT", "SIGNAL"), ("VSS", "INOUT", "GROUND"), ("VDD", "INOUT", "POWER")]


def _macro(plat: Path, name: str, w: float, h: float, gds: bool = False) -> None:
    pins = "".join("  PIN %s\n    DIRECTION %s ;\n    USE %s ;\n  END %s\n" % (n, d, u, n) for n, d, u in PINS)
    (plat / "lef").mkdir(parents=True, exist_ok=True)
    (plat / "lib").mkdir(parents=True, exist_ok=True)
    (plat / "lef" / (name + ".lef")).write_text(
        "VERSION 5.7 ;\nMACRO %s\n  CLASS BLOCK ;\n  SIZE %s BY %s ;\n%sEND %s\n" % (name, w, h, pins, name))
    (plat / "lib" / (name + ".lib")).write_text("library(x){ cell(%s){} }\n" % name)
    if gds:
        (plat / "gds").mkdir(exist_ok=True)
        (plat / "gds" / (name + ".gds")).write_bytes(b"\x00\x06\x00\x02")


@pytest.fixture()
def orfs(tmp_path, monkeypatch):
    """A flow directory with two bindable macros: one abstract, one with a GDS."""
    flow = tmp_path / "orfs" / "flow"
    plat = flow / "platforms" / "nangate45"
    _macro(plat, "fakeram45_64x32", 60.0, 50.0)
    _macro(plat, "fakeram45_256x16", 80.0, 40.0, gds=True)
    (plat / "config.mk").write_text("export MACRO_PLACE_HALO ?= 22.4 15.12\n")
    monkeypatch.setattr(housekeeping, "orfs_flow_dir", lambda: flow)
    rtl_search.macro_catalog.cache_clear()
    yield flow
    rtl_search.macro_catalog.cache_clear()


def _w(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


MEM_TOP = ("module memtop(input clk, output [1:0] q);\n"
           "  fakeram45_64x32 m0 (.clk(clk), .rd_out(q), .addr_in(1'b0), .we_in(1'b0));\n"
           "  fakeram45_64x32 m1 (.clk(clk), .rd_out(), .addr_in(1'b0), .we_in(1'b0));\n"
           "  fakeram45_256x16 m2 (.clk(clk), .rd_out(), .addr_in(1'b0), .we_in(1'b0));\n"
           "endmodule\n")


# ----------------------------------------------------------------- binding

def test_a_macro_design_gets_its_lef_and_liberty_bound(tmp_path, orfs):
    src = tmp_path / "src"
    _w(src / "memtop.v", MEM_TOP)
    meta = proj.create(src, tmp_path / "p", "nangate45", top="memtop")
    assert set(meta["macros"]) == {"fakeram45_64x32", "fakeram45_256x16"}
    assert (meta["macros"]["fakeram45_64x32"]["width"], meta["macros"]["fakeram45_64x32"]["height"]) == (60.0, 50.0)
    cfg = (tmp_path / "p" / "constraints" / "config.mk").read_text()
    lines = {l.split("=", 1)[0].replace("export", "").strip(): l.split("=", 1)[1].strip()
             for l in cfg.splitlines() if "=" in l}
    assert lines["ADDITIONAL_LEFS"].split() == [str(orfs / "platforms/nangate45/lef" / (n + ".lef"))
                                                for n in ("fakeram45_256x16", "fakeram45_64x32")]
    assert [Path(p).name for p in lines["ADDITIONAL_LIBS"].split()] == ["fakeram45_256x16.lib", "fakeram45_64x32.lib"]
    # the abstract macro may be an empty GDS cell; the one with a layout is merged
    assert lines["GDS_ALLOW_EMPTY"] == "fakeram45_64x32"
    assert [Path(p).name for p in lines["ADDITIONAL_GDS"].split()] == ["fakeram45_256x16.gds"]


def test_a_design_without_macros_gets_no_macro_lines(tmp_path, orfs):
    src = tmp_path / "src"
    _w(src / "top.v", "module top(input a, output b); assign b = a; endmodule\n")
    meta = proj.create(src, tmp_path / "p", "nangate45", top="top")
    assert meta["macros"] == {}
    cfg = (tmp_path / "p" / "constraints" / "config.mk").read_text()
    assert "ADDITIONAL_" not in cfg and "GDS_ALLOW_EMPTY" not in cfg


def test_a_bundled_simulation_model_does_not_hide_the_macro(tmp_path, orfs):
    """Real repositories ship `module fakeram45_64x32 ...` so the design simulates.
    The flow must still place the hard macro, not synthesize the model to flops."""
    src = tmp_path / "src"
    _w(src / "memtop.v", MEM_TOP.replace("  fakeram45_256x16 m2 (.clk(clk), .rd_out(), .addr_in(1'b0), .we_in(1'b0));\n", ""))
    _w(src / "sram_model.v", "module fakeram45_64x32(output reg [1:0] rd_out, input addr_in, input we_in, input clk);\n"
                             "  always @(posedge clk) rd_out <= 2'b0;\nendmodule\n")
    _w(src / "glue.v", "module glue(input a, output b); assign b = a; endmodule\n"
                       "module fakeram45_256x16(output reg [1:0] rd_out, input addr_in, input we_in, input clk);\n"
                       "  always @(posedge clk) rd_out <= 2'b0;\nendmodule\n")
    meta = proj.create(src, tmp_path / "p", "nangate45", top="memtop")
    assert list(meta["macros"]) == ["fakeram45_64x32"]
    # ... which means the model must not reach Yosys: it would be elaborated in
    # place of the liberty black box (a real sky130 accelerator: 730 cells, 0 macros)
    files = [Path(f).name for f in meta["files"]]
    assert "sram_model.v" not in files and "memtop.v" in files and "glue.v" in files
    cfg = (tmp_path / "p" / "constraints" / "config.mk").read_text()
    assert "sram_model.v" not in cfg.split("VERILOG_FILES")[1].splitlines()[0]
    assert [f["recipe"] for f in meta["frontend_fixes"]] == ["macro_model_not_synthesized"]
    # a model of a macro the design does not instantiate is left alone
    assert "fakeram45_256x16" in Path(next(f for f in meta["files"] if f.endswith("glue.v"))).read_text()


# ----------------------------------------------------------------- sizing

def test_macro_demand_counts_netlist_instances_with_their_halo(tmp_path, orfs):
    src = tmp_path / "src"
    _w(src / "memtop.v", MEM_TOP)
    meta = proj.create(src, tmp_path / "p", "nangate45", top="memtop")
    netlist = _w(tmp_path / "n.v", "module memtop(clk);\n input clk;\n INV_X1 u0 (.A(clk));\n"
                 " fakeram45_64x32 m0 (.clk(clk));\n fakeram45_64x32 m1 (.clk(clk));\n"
                 " fakeram45_256x16 m2 (.clk(clk));\nendmodule\n")
    d = proj.macro_demand(meta, netlist)
    assert d["count"] == 3 and d["masters"] == {"fakeram45_64x32": 2, "fakeram45_256x16": 1}
    assert d["area_um2"] == 2 * 60 * 50 + 80 * 40
    assert d["halo_um"] == [22.4, 15.12]
    assert d["halo_area_um2"] == pytest.approx(2 * (60 + 44.8) * (50 + 30.24) + (80 + 44.8) * (40 + 30.24), abs=0.01)
    assert d["max_side_um"] == pytest.approx(124.8)
    # the source names a macro that synthesis removed: nothing to size for
    gone = _w(tmp_path / "g.v", "module memtop(clk);\n input clk;\n INV_X1 u0 (.A(clk));\nendmodule\n")
    assert proj.macro_demand(meta, gone) is None
    assert proj.macro_demand({**meta, "macros": {}}, netlist) is None


def test_the_die_has_room_for_the_macros_and_is_unchanged_without_them():
    p = platforms.get("nangate45")
    plain = platforms.die_for(p, 20000.0, 40)
    assert platforms.die_for(p, 20000.0, 40, None) == plain              # no macro: exactly as before
    macro = {"area_um2": 15000.0, "halo_area_um2": 60000.0, "max_side_um": 124.8}
    sized = platforms.die_for(p, 20000.0, 40, macro)
    assert sized["binding"] == "macros" and sized["core_side_um"] > plain["core_side_um"]
    # room for every macro with its halo at the packing factor, plus the logic
    assert sized["core_side_um"] ** 2 >= 60000.0 / platforms.MACRO_PACKING
    # one huge macro in a tiny design: the core is at least 1.25x its side
    big = {"area_um2": 90000.0, "halo_area_um2": 100.0, "max_side_um": 400.0}
    assert platforms.die_for(p, 90500.0, 10, big)["core_side_um"] >= 500
    assert platforms.die_for(p, 90500.0, 10, big)["binding"] == "macros"
    # the macros' own area is not ALSO sized as standard cells at 50 % utilization
    assert platforms.die_for(p, 15000.0, 4, macro)["core_side_um"] == platforms.die_for(p, 0.0, 4, {
        **macro, "area_um2": 0.0})["core_side_um"]


# ----------------------------------------------------------------- job status

def _job(store: JobStore, designs: dict) -> str:
    jid = store.create_job("j", {"platform": "nangate45", "output": "signoff"}, [{"name": n} for n in designs])
    for name, (status, detail) in designs.items():
        store.set_design(jid, name, status=status, detail=detail)
    store.set_job(jid, "running")
    return jid


@pytest.fixture()
def pipe():
    store = JobStore()
    p = Pipeline(store, ingest=False, cores_per_design=2, min_free_gb=0)
    yield p
    p.pool.shutdown()


FILTERED = {"filtered": {"stage": "size", "reasons": [{"criterion": "cells"}]}}


def test_a_job_where_nothing_matched_is_done_not_failed(pipe):
    jid = _job(pipe.store, {"a": ("failed", FILTERED), "b": ("failed", FILTERED)})
    assert pipe.finalize_if_done(jid)
    j = pipe.store.job(jid)
    assert j["status"] == "done"
    assert j["result"] == {"passed": 0, "total": 2, "failed": 0, "filtered": 2, "no_match": True}
    assert "2 个不符合筛选条件" in [e for e in pipe.store.events(jid) if e["kind"] == "done"][-1]["message"]


def test_a_real_failure_still_fails_the_job_and_is_counted_apart(pipe):
    jid = _job(pipe.store, {"a": ("failed", FILTERED), "b": ("failed", {"error": "route"})})
    pipe.finalize_if_done(jid)
    j = pipe.store.job(jid)
    assert j["status"] == "failed" and "no_match" not in j["result"]
    assert (j["result"]["failed"], j["result"]["filtered"]) == (1, 1)


def test_a_pass_beside_filtered_designs_is_a_plain_done(pipe):
    jid = _job(pipe.store, {"a": ("passed", {}), "b": ("failed", FILTERED)})
    pipe.finalize_if_done(jid)
    j = pipe.store.job(jid)
    assert j["status"] == "done" and "no_match" not in j["result"]
    assert (j["result"]["passed"], j["result"]["failed"], j["result"]["filtered"]) == (1, 0, 1)


def test_job_lists_count_filtered_designs_on_their_own(pipe):
    jid = _job(pipe.store, {"a": ("passed", {}), "b": ("failed", FILTERED), "c": ("failed", {"error": "x"})})
    row = [j for j in pipe.store.jobs() if j["id"] == jid][0]
    assert row["counts"] == {"passed": 1, "filtered": 1, "failed": 1}


def test_the_batch_summary_keeps_filtered_designs_out_of_the_failures(pipe):
    jid = _job(pipe.store, {"a": ("passed", {}), "b": ("failed", FILTERED), "c": ("failed", {"error": "x"})})
    summary = tools._batch_summary(pipe.store.job(jid))
    text = json.dumps(summary, ensure_ascii=False)
    assert summary["counts"] == {"passed": 1, "filtered": 1, "failed": 1}, text
    named = [n for _, group in summary["failure_reasons"] for n in group["examples"]]
    assert named == ["c"], text                                 # the filtered design is not a failure reason


# ----------------------------------------------------------------- network

@pytest.mark.parametrize("value", ["http://127.0.0.1:2080", "socks5h://proxy.lan:1080", "https://p.example:443/", ""])
def test_a_proxy_address_is_saved(value):
    assert config.apply_update(config.Config(), {"proxy": value}).proxy == value.strip()


@pytest.mark.parametrize("value", ["127.0.0.1:2080", "ftp://x:1", "http://user:pw@host:1", "http://a b:1", 7])
def test_a_bad_proxy_address_is_refused(value):
    with pytest.raises(ValueError):
        config.apply_update(config.Config(), {"proxy": value})


def test_the_saved_proxy_reaches_search_and_clone(monkeypatch):
    monkeypatch.setattr(config, "load", lambda: config.Config(proxy="http://127.0.0.1:2080"))
    env = rtl_search._net_env()
    assert env["https_proxy"] == env["HTTP_PROXY"] == "http://127.0.0.1:2080"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    monkeypatch.setattr(config, "load", lambda: config.Config())
    monkeypatch.delenv("https_proxy", raising=False)
    assert "https_proxy" not in rtl_search._net_env()


def _fake_git(monkeypatch, *, fail: bool = False, files: int = 1):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        dest = Path(cmd[-1])
        (dest / ".git").mkdir(parents=True)
        if fail:
            (dest / "half.v").write_text("module half")          # what an interrupted download leaves
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: unable to access: TLS connection reset")
        for i in range(files):
            (dest / ("m%d.v" % i)).write_text("module m%d; endmodule\n" % i)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(rtl_search.subprocess, "run", run)
    return calls


def test_a_failed_download_leaves_nothing_behind(tmp_path, monkeypatch):
    _fake_git(monkeypatch, fail=True)
    dest = tmp_path / "srcs" / "o__r"
    with pytest.raises(RuntimeError) as e:
        rtl_search._clone("https://github.com/o/r", dest)
    assert "克隆失败" in str(e.value)
    assert not dest.exists() and list(dest.parent.iterdir()) == []   # no checkout, no .part directory


def test_a_download_that_times_out_leaves_nothing_behind(tmp_path, monkeypatch):
    def run(cmd, **kw):
        (Path(cmd[-1]) / ".git").mkdir(parents=True)             # 100 MB of objects on the real thing
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(rtl_search.subprocess, "run", run)
    dest = tmp_path / "srcs" / "o__r"
    with pytest.raises(RuntimeError) as e:
        rtl_search._clone("https://github.com/o/r", dest)
    assert "克隆超时" in str(e.value) and list(dest.parent.iterdir()) == []


def test_a_dead_servers_partial_download_is_swept(tmp_path, monkeypatch):
    dest = tmp_path / "srcs" / "o__r"
    dead = subprocess.Popen(["true"]); dead.wait()
    gone = dest.with_name("o__r.part-%d-1" % dead.pid)
    mine = dest.with_name("o__r.part-%d-1" % os.getpid())        # another request of this server: still running
    other = dest.with_name("o__rx.part-%d-1" % dead.pid)         # a different repository
    for d in (gone, mine, other):
        (d / ".git").mkdir(parents=True)
    _fake_git(monkeypatch, files=1)
    rtl_search._clone("https://github.com/o/r", dest)
    assert sorted(p.name for p in dest.parent.iterdir()) == sorted(["o__r", mine.name, other.name])


def test_a_half_written_checkout_is_never_reused(tmp_path, monkeypatch):
    dest = tmp_path / "srcs" / "o__r"
    (dest / ".git").mkdir(parents=True)                          # an abandoned earlier request
    (dest / "half.v").write_text("module half")
    calls = _fake_git(monkeypatch, files=2)
    rtl_search._clone("https://github.com/o/r", dest)
    assert len(calls) == 1 and not (dest / "half.v").exists()
    assert sorted(p.name for p in dest.glob("*.v")) == ["m0.v", "m1.v"]
    assert (dest / ".r2g_clone_complete").read_text().strip() == "https://github.com/o/r"
    rtl_search._clone("https://github.com/o/r", dest)            # complete: no second download
    assert len(calls) == 1
    assert [p.name for p in dest.parent.iterdir()] == ["o__r"]


def test_search_accepts_only_a_known_platform(monkeypatch):
    from fastapi.testclient import TestClient
    server.STATE.clear()
    server.init_runtime(config.Config())
    seen = {}
    monkeypatch.setattr(rtl_search, "search",
                        lambda keyword, count=8, min_stars=5, filters=None, platform="nangate45":
                        seen.update(platform=platform) or [])
    client = TestClient(server.app)
    assert client.post("/api/rtl/search", json={"keyword": "uart", "platform": "sky130hd"}).status_code == 200
    assert seen["platform"] == "sky130hd"
    assert client.post("/api/rtl/search", json={"keyword": "uart", "platform": "nope"}).status_code == 400


# ----------------------------------------------------------------- recovered macro-placer error

def test_a_recovered_macro_placer_error_is_not_reported_as_the_failure(tmp_path):
    """macro_place_fallback.tcl catches a failed rtl_macro_placer and places the
    macros in rows; OpenROAD's "[ERROR MPL-0045]" is in the log all the same."""
    logs = tmp_path / "backend" / "RUN_1" / "logs" / "sky130hd"
    logs.mkdir(parents=True)
    recovered = ("[ERROR MPL-0045] Cannot find a balanced partitioning for the clusters.\n"
                 "r2g: rtl_macro_placer stopped: MPL-0045\n"
                 "r2g: MACRO PLACEMENT FALLBACK -- 2 macros placed in rows (shelf packing), not by rtl_macro_placer\n")
    (logs / "2_2_floorplan_macro.log").write_text(recovered)
    assert Pipeline._last_error(tmp_path) == "见日志"                 # nothing failed here
    (logs / "2_2_floorplan_macro.log").write_text(recovered + "[ERROR PDN-0185] Insufficient width to add straps\n")
    assert Pipeline._last_error(tmp_path).startswith("[ERROR PDN-0185]")
    (logs / "2_2_floorplan_macro.log").write_text(recovered.replace(
        "r2g: MACRO PLACEMENT FALLBACK -- 2 macros placed in rows (shelf packing), not by rtl_macro_placer",
        "r2g: no fallback placement: the macros do not fit"))
    assert Pipeline._last_error(tmp_path).startswith("[ERROR MPL-0045]")   # not recovered: still the reason
