"""Acquisition filters (scripts/common/acquire_filters.py) and their four stages.

What these tests pin down, in the order the stages run:

  0 query         a filter adds only qualifiers that cannot exclude a valid repo
  1 file listing  a repository is ruled out WITHOUT a clone only on a sound basis;
                  a truncated / unavailable listing is `unknown`, never a verdict
  2 source        exact RTL lines / testbench / platform-macro references decide
                  before synthesis; an unmeasured source criterion is not a pass
  3 netlist       exact cells + hard-macro instances decide before the graph

and the bookkeeping rule that makes the filters safe to use at all: a filtered
design is not a failure -- it never enters index.csv and never leaves a design
directory the index rebuilder could read as synth_failed.
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from common import acquire_filters as F  # noqa: E402

SPEC = F.FilterSpec.from_dict


# ----------------------------------------------------------------- the spec

def test_empty_spec_is_inactive_and_emits_no_flags():
    spec = SPEC({})
    assert not spec.active and spec.to_cli() == [] and spec.describe() == "no filters"


def test_count_range_implies_macro_mode_and_back():
    assert SPEC({"min_macros": 2}).macros == "required"
    assert SPEC({"max_macros": 0}).macros == "none"
    none = SPEC({"macros": "none"})
    assert (none.min_macros, none.max_macros) == (None, 0)
    assert SPEC({"macros": "required"}).min_macros == 1


@pytest.mark.parametrize("bad", [
    {"min_cells": 10, "max_cells": 5}, {"macros": "none", "min_macros": 1},
    {"macros": "required", "max_macros": 0}, {"min_rtl_loc": -1}, {"testbench": "maybe"},
    {"min_cels": 5}, {"min_cells": "many"}, {"min_cells": 1.5}, {"min_cells": True},
])
def test_bad_spec_is_refused_not_ignored(bad):
    with pytest.raises(ValueError):
        SPEC(bad)


def test_cli_round_trip_preserves_the_spec():
    import argparse
    spec = SPEC({"min_rtl_loc": 200, "max_rtl_loc": 9000, "min_cells": 1000, "max_cells": 50000,
                 "min_macros": 2, "max_macros": 8, "testbench": "required"})
    parser = argparse.ArgumentParser()
    F.add_cli_args(parser)
    assert F.FilterSpec.from_args(parser.parse_args(spec.to_cli())) == spec
    for one in ({"macros": "none"}, {"macros": "required"}, {"testbench": "absent"}):
        assert F.FilterSpec.from_args(parser.parse_args(SPEC(one).to_cli())) == SPEC(one)


# ----------------------------------------------------------------- RTL lines

def test_rtl_loc_ignores_comments_and_blank_lines():
    text = "module m;\n\n// note\n/* block\n   comment */ wire a;\n  assign a = 1; // tail\nendmodule\n"
    assert F.count_rtl_loc(text) == 4
    assert F.count_rtl_loc("-- c\nentity e is\n\nend e;\n", vhdl=True) == 2


# ----------------------------------------------------------------- testbenches

@pytest.fixture()
def repo(tmp_path):
    def w(rel, text):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p
    w("rtl/uart.v", "module uart(input clk); endmodule\n")
    w("rtl/wrap.v", "module wrap(input clk); uart u0(.clk(clk)); endmodule\n")
    w("rtl/fifo.v", "module fifo(input clk); endmodule\n")
    w("tb/uart_tb.v", "module uart_tb; reg clk; uart #(.W(8)) dut (.clk(clk)); initial $finish; endmodule\n")
    w("tb/tb_other.v", "module tb_other; other dut(); initial $finish; endmodule\n")
    w("sim/Makefile", "TOPLEVEL_LANG = verilog\nTOPLEVEL = wrap\nMODULE = test_wrap\n")
    return tmp_path


def test_testbench_must_drive_the_design_itself(repo):
    index = F.TestbenchIndex(repo)
    uart = index.for_top("uart", [repo / "rtl/uart.v"])
    assert uart["has_testbench"] is True and uart["files"] == ["tb/uart_tb.v"]
    # a testbench elsewhere in the repository does not make fifo a tested design
    fifo = index.for_top("fifo", [repo / "rtl/fifo.v"])
    assert fifo["has_testbench"] is False and "tb/uart_tb.v" in fifo["unrelated"]


def test_a_plain_wrapper_is_not_a_testbench_but_a_cocotb_toplevel_is(repo):
    index = F.TestbenchIndex(repo)
    # wrap.v instantiates uart with no stimulus and no testbench name: not counted
    assert "rtl/wrap.v" not in index.for_top("uart", [repo / "rtl/uart.v"])["files"]
    wrap = index.for_top("wrap", [repo / "rtl/wrap.v"])
    assert wrap["has_testbench"] is True and wrap["kind"] == "cocotb"


def test_unscanned_or_truncated_repository_is_unknown_not_absent(repo, tmp_path):
    assert F.TestbenchIndex(tmp_path / "nope").for_top("uart")["has_testbench"] is None
    truncated = F.TestbenchIndex(repo, max_files=1)
    assert truncated.status == "truncated"
    assert truncated.for_top("fifo")["has_testbench"] is None


# ----------------------------------------------------------------- hard macros

def _fake_orfs(root: Path) -> Path:
    plat = root / "flow" / "platforms" / "nangate45"
    (plat / "lef").mkdir(parents=True)
    (plat / "lib").mkdir(parents=True)
    (plat / "lef" / "fakeram45_64x32.lef").write_text(
        "VERSION 5.7 ;\nMACRO fakeram45_64x32\n  CLASS BLOCK ;\n  SIZE 10 BY 10 ;\nEND fakeram45_64x32\n")
    (plat / "lib" / "fakeram45_64x32.lib").write_text("library(x){ cell(fakeram45_64x32){} }\n")
    # a standard-cell LEF and a BLOCK with no liberty are not bindable macros
    (plat / "lef" / "stdcells.lef").write_text("MACRO INV_X1\n  CLASS CORE ;\nEND INV_X1\n")
    (plat / "lib" / "stdcells.lib").write_text("library(s){ cell(INV_X1){} }\n")
    (plat / "lef" / "orphan.lef").write_text("MACRO orphan\n  CLASS BLOCK ;\nEND orphan\n")
    return root


def test_macro_catalog_is_class_block_with_a_liberty(tmp_path):
    catalog = F.load_macro_catalog("nangate45", _fake_orfs(tmp_path))
    assert set(catalog) == {"fakeram45_64x32"}
    assert F.load_macro_catalog("nangate45", tmp_path / "missing") == {}
    assert F.macro_refs({"fakeram45_64x32", "sub"}, {"sub"}, catalog) == ["fakeram45_64x32"]


def test_netlist_census_counts_macro_instances_through_hierarchy(tmp_path):
    netlist = tmp_path / "n.v"
    netlist.write_text(
        "/* gen */\nmodule sub(a); INV_X1 u(.A(a)); fakeram45_64x32 m (.clk(a)); endmodule\n"
        "(* top = 1 *)\nmodule top(a);\n input a;\n wire \\x[3] ;\n sub s0 (.a(a));\n"
        " sub s1 (.a(a));\n NAND2_X1 _1_ (\n .A1(a));\n DFF_X1 \\r[0]$_DFF_ (.D(a));\nendmodule\n")
    census = F.netlist_census(netlist, "top", {"fakeram45_64x32"})
    assert census == {"top": "top", "cells": 6, "std_cells": 4, "macro_count": 2,
                      "macros": {"fakeram45_64x32": 2}}
    assert F.netlist_census(netlist, None, set())["top"] == "top"     # top inferred


def test_an_empty_netlist_is_an_error_not_a_zero_cell_design(tmp_path):
    (tmp_path / "e.v").write_text("// truncated\n")
    with pytest.raises(ValueError):
        F.netlist_census(tmp_path / "e.v", "top", set())


# ----------------------------------------------------------------- stage 2/3 verdicts

def test_exact_source_criteria_decide_before_synthesis():
    spec = SPEC({"min_rtl_loc": 100, "testbench": "required"})
    small = F.presynth_decision(spec, {"rtl_loc": 20, "has_testbench": True})
    assert small["action"] == "skip" and small["basis"] == "exact"
    no_tb = F.presynth_decision(spec, {"rtl_loc": 500, "has_testbench": False})
    assert no_tb["action"] == "skip" and no_tb["reasons"][0]["criterion"] == "testbench"
    assert F.presynth_decision(spec, {"rtl_loc": 500, "has_testbench": True})["action"] == "run"


def test_an_unmeasured_source_criterion_is_never_a_pass():
    spec = SPEC({"testbench": "required"})
    blind = F.presynth_decision(spec, {"rtl_loc": 500, "has_testbench": None})
    assert blind["action"] == "skip" and blind["basis"] == "unverified"


def test_macro_rules_are_sound_where_they_can_be():
    need = SPEC({"macros": "required"})
    # nothing instantiated that could be bound => exactly 0 macros, no synthesis needed
    none = F.presynth_decision(need, {"rtl_loc": 300, "macro_refs": [], "closure_complete": True})
    assert none["action"] == "skip" and none["basis"] == "exact"
    assert F.presynth_decision(need, {"rtl_loc": 300, "macro_refs": ["fakeram45_64x32"]})["action"] == "run"
    forbid = SPEC({"macros": "none"})
    has = {"rtl_loc": 300, "macro_refs": ["fakeram45_64x32"]}
    assert F.presynth_decision(forbid, has)["action"] == "run"
    # A dead macro may be removed even when the flag is off.
    assert F.presynth_decision(forbid, has, verify_predicted=True)["action"] == "run"
    # macros not checked at all (no catalog) is unknown; synthesis settles it
    assert F.presynth_decision(forbid, {"rtl_loc": 300, "macro_refs": None})["action"] == "run"


def test_cells_are_only_predicted_before_synthesis_and_exact_after():
    spec = SPEC({"min_cells": 5000, "max_cells": 20000})
    # the prior band is wide on purpose: an 8-line multiplier really is ~3100 cells
    assert F.presynth_decision(spec, {"rtl_loc": 8})["action"] == "run"
    huge = F.presynth_decision(spec, {"rtl_loc": 2_000_000})
    assert huge["action"] == "skip" and huge["basis"] == "predicted"
    assert F.post_synth_verdict(spec, 7000, 0)["verdict"] == F.PASS
    assert F.post_synth_verdict(spec, 100, 0)["verdict"] == F.REJECT
    assert F.post_synth_verdict(spec, None, 0)["verdict"] == F.UNKNOWN
    macros = SPEC({"min_macros": 2, "max_macros": 4})
    assert F.post_synth_verdict(macros, 10, 3)["verdict"] == F.PASS
    assert F.post_synth_verdict(macros, 10, 1)["verdict"] == F.REJECT
    assert F.post_synth_verdict(macros, 10, None)["verdict"] == F.UNKNOWN


def test_predictor_narrows_only_on_enough_measured_designs():
    assert F.CellPredictor.calibrate([(100, 400)] * 5).source == "prior"
    pairs = [(100 * (i + 1), 400 * (i + 1) + i) for i in range(40)]
    cal = F.CellPredictor.calibrate(pairs)
    assert cal.source == "calibrated" and cal.samples == 40
    assert cal.low < 4.0 < cal.high and cal.high / cal.low >= 9.9     # never tighter than a decade
    assert cal.low > F.PRIOR_CELLS_PER_LOC[0] and cal.typical == pytest.approx(4.0, abs=0.1)
    # the upper rule-out bound is never learned from a sample: replication has no ceiling
    assert cal.high == F.PRIOR_CELLS_PER_LOC[2]


def test_fit_rank_puts_likely_passes_first():
    spec = SPEC({"min_cells": 4000, "max_cells": 8000})
    near, far = {"rtl_loc": 450}, {"rtl_loc": 20}       # 450 lines x the measured median 13.5 = 6075
    assert F.fit_rank(spec, near) == 0.0 < F.fit_rank(spec, far)


# ----------------------------------------------------------------- stage 0/1: no clone

def test_query_qualifiers_cannot_exclude_a_valid_repository():
    assert F.github_qualifiers(SPEC({})) == ["size:<=512000"]
    quals = F.github_qualifiers(SPEC({"min_rtl_loc": 100_000}))
    # 100k lines cannot fit in a pack smaller than ~195 KB
    assert "size:>=195" in quals
    # a maximum never becomes a size cap: a big repository can hold a small design
    assert all(not q.startswith("size:<=") or q == "size:<=512000"
               for q in F.github_qualifiers(SPEC({"max_rtl_loc": 10})))


TREE = [("rtl/a.v", 3300), ("rtl/b.v", 660), ("tb/a_tb.v", 500), ("docs/x.v", 99999),
        ("README.md", 100), ("macros/sram_1rw.lef", 10)]


def test_tree_summary_separates_design_testbench_and_docs():
    tree = F.summarize_tree(TREE)
    assert tree["hdl_files"] == 2 and tree["hdl_bytes"] == 3960
    assert tree["testbench_file_count"] == 1 and tree["macro_hints"] == ["macros/sram_1rw.lef"]


def test_prescreen_rejects_only_on_a_sound_basis():
    tree = F.summarize_tree(TREE)                      # ~120 lines, at most 330
    assert F.prescreen_repo(SPEC({"min_rtl_loc": 5000}), tree)["verdict"] == F.REJECT
    # 200 lines is plausible from the byte count, so it is NOT rejected from a listing
    assert F.prescreen_repo(SPEC({"min_rtl_loc": 200}), tree)["verdict"] == F.UNKNOWN
    no_tb = F.summarize_tree([e for e in TREE if "tb" not in e[0]])
    assert F.prescreen_repo(SPEC({"testbench": "required"}), no_tb)["verdict"] == F.UNKNOWN
    assert F.prescreen_repo(SPEC({"testbench": "required"}), tree)["verdict"] == F.UNKNOWN
    # macros are never decided from file names
    assert F.prescreen_repo(SPEC({"macros": "none"}), tree)["verdict"] == F.UNKNOWN
    assert F.prescreen_repo(SPEC({"min_rtl_loc": 1}), F.summarize_tree([("a.md", 1)]))["verdict"] == F.REJECT


def test_a_truncated_listing_proves_nothing():
    tree = F.summarize_tree([e for e in TREE if "tb" not in e[0]], truncated=True)
    for spec in ({"min_rtl_loc": 5000}, {"testbench": "required"}):
        assert F.prescreen_repo(SPEC(spec), tree)["verdict"] == F.UNKNOWN


def test_prescreen_rows_skips_clone_and_caches_listings(tmp_path):
    from acquire import discover_repo_manifest_candidates as D
    rows = [{"backend": "github", "full_name": "o/small", "pushed_at": "t1", "branch": "main",
             "score": 90, "stars": 9, "clone_decision": "pending_review"},
            {"backend": "github", "full_name": "o/big", "pushed_at": "t1", "branch": "main",
             "score": 80, "stars": 8, "clone_decision": "pending_review"},
            {"backend": "gitlab", "full_name": "g/x", "pushed_at": "t1", "branch": "main",
             "score": 70, "stars": 7, "clone_decision": "pending_review"}]
    calls = []

    def fetch(full_name, branch):
        calls.append(full_name)
        size = 400 if full_name == "o/small" else 400_000
        return [("rtl/top.v", size)], False, 50

    spec = SPEC({"min_rtl_loc": 1000})
    counts = D.prescreen_rows(rows, spec, limit=10, cache_dir=tmp_path / "c", fetch_tree=fetch)
    by = {r["full_name"]: r for r in rows}
    assert by["o/small"]["clone_decision"] == "skip_filter" and by["o/small"]["prescreen"] == "reject"
    assert by["o/big"]["clone_decision"] == "pending_review" and by["o/big"]["prescreen"] == "unknown"
    assert by["g/x"]["prescreen"] == "not_checked"             # other backend: unknown, kept
    assert counts["rejected"] == 1 and calls == ["o/small", "o/big"]
    calls.clear()
    D.prescreen_rows(rows, spec, limit=10, cache_dir=tmp_path / "c", fetch_tree=fetch)
    assert calls == []                                          # second round: no API call at all


def test_clone_order_puts_screened_first_then_unscreened_then_rejects():
    from acquire import discover_repo_manifest_candidates as D
    row = lambda name, pre, fit, score: {"full_name": name, "prescreen": pre, "filter_fit": fit,
                                         "score": score, "stars": 1}
    rows = [row("rej", "reject", 0.0, 99), row("unseen", "not_checked", "", 95),
            row("low", "unknown", 0.1, 90), row("high", "pass", 0.8, 10)]
    assert [r["full_name"] for r in sorted(rows, key=D.filter_order_key)] == ["high", "low", "unseen", "rej"]


def test_prescreen_stops_at_the_rate_limit_without_guessing(tmp_path):
    from acquire import discover_repo_manifest_candidates as D
    rows = [{"backend": "github", "full_name": f"o/r{i}", "pushed_at": "t", "branch": "main",
             "score": 9 - i, "stars": 1, "clone_decision": "pending_review"} for i in range(3)]

    def fetch(full_name, branch):
        if full_name != "o/r0":
            raise D.RateLimited("403")
        return [("a.v", 10)], False, 40

    D.prescreen_rows(rows, SPEC({"min_rtl_loc": 1000}), limit=3, cache_dir=tmp_path, fetch_tree=fetch)
    assert [r["prescreen"] for r in rows] == ["reject", "not_checked", "not_checked"]
    assert all(r["clone_decision"] == "pending_review" for r in rows[1:])


def _env(root: Path) -> dict:
    env = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONEXECUTABLE", "PYTHONPATH"):
        env.pop(name, None)
    env.update({"R2G_ACQUIRE_ROOT": str(root / "acq"), "R2G_ACQUIRE_WORKSPACE": str(root / "workspace"),
                "R2G_ACQUIRE_OUT": str(root / "external"), "R2G_ACQUIRE_SEED_ROOT": str(root / "orfs"),
                "R2G_ACQUIRE_SKIP_INGEST": "1"})
    return env


def test_clone_step_never_downloads_a_filtered_repository(tmp_path):
    manifest = tmp_path / "m.csv"
    manifest.write_text("source_type,repo_url,dest_name,branch,depth,clone_decision,prescreen_reason\n"
                        "git,https://invalid.invalid/o/r,r,main,1,skip_filter,rtl_loc: too small\n")
    subprocess.run([sys.executable, str(SCRIPTS / "acquire" / "clone_repo_manifest.py"),
                    "--repo-manifest-csv", str(manifest), "--downloads-root", str(tmp_path / "dl")],
                   env=_env(tmp_path), check=True, capture_output=True, text=True)
    summary = list(csv.DictReader((tmp_path / "m_clone_summary.csv").open()))
    assert summary[0]["status"] == "skipped_filter" and "too small" in summary[0]["detail"]
    assert not (tmp_path / "dl" / "r").exists()


# ----------------------------------------------------------------- stage 2: discovery

def _downloads(root: Path) -> Path:
    repo = root / "downloads" / "repo_a"
    (repo / "rtl").mkdir(parents=True)
    (repo / "tb").mkdir()
    body = "\n".join(f"  wire signal_{i};" for i in range(60))
    for name in ("alpha_controller", "beta_controller"):
        (repo / "rtl" / f"{name}.v").write_text(
            f"module {name}(input wire clk, output wire done);\n{body}\nassign done = clk;\nendmodule\n")
    (repo / "tb" / "alpha_controller_tb.v").write_text(
        "module alpha_controller_tb; reg clk; wire d;\n alpha_controller dut(.clk(clk), .done(d));\n"
        " initial $finish;\nendmodule\n")
    return root / "downloads"


def _discover(root: Path, *flags: str) -> tuple[list[dict], list[dict], str]:
    out = root / "candidates.csv"
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "acquire" / "discover_download_candidates.py"),
         "--downloads-root", str(root / "downloads"), "--out-csv", str(out),
         "--scan-state-json", str(root / "scan.json"), "--no-sync-upstream", *flags],
        env=_env(root), check=True, capture_output=True, text=True)
    filtered = root / "candidates_filtered.csv"
    return (list(csv.DictReader(out.open())),
            list(csv.DictReader(filtered.open())) if filtered.exists() else [], done.stdout)


def test_discovery_records_metrics_and_filters_before_synthesis(tmp_path):
    _downloads(tmp_path)
    rows, filtered, _ = _discover(tmp_path, "--testbench", "required")
    assert [r["expected_top"] for r in rows] == ["alpha_controller"]
    assert rows[0]["rtl_loc"] == "63" and rows[0]["has_testbench"] == "yes"
    assert rows[0]["testbench_files"] == "tb/alpha_controller_tb.v"
    assert [(r["expected_top"], r["basis"]) for r in filtered] == [("beta_controller", "exact")]
    assert "testbench" in filtered[0]["filter_reason"]


def test_a_changed_filter_rescans_instead_of_losing_candidates(tmp_path):
    _downloads(tmp_path)
    first, _, _ = _discover(tmp_path, "--testbench", "required")
    assert len(first) == 1
    # same repository, unchanged files, different filter: the candidate the first
    # filter ruled out must come back, not be lost behind "unchanged, skip"
    second, _, out = _discover(tmp_path, "--testbench", "absent")
    assert [r["expected_top"] for r in second] == ["beta_controller"]
    assert "skipped_unchanged_repo_count 0" in out


def test_discovery_without_filters_keeps_everything_and_still_measures(tmp_path):
    _downloads(tmp_path)
    rows, filtered, _ = _discover(tmp_path)
    assert {r["expected_top"] for r in rows} == {"alpha_controller", "beta_controller"}
    assert filtered == [] and all(r["rtl_loc"] == "63" and r["filter_static"] == "" for r in rows)


# ----------------------------------------------------------------- stage 2+3: expansion

NETLISTS = {
    "cnt": "module cnt(clk);\n input clk;\n DFF_X1 r0 (.CK(clk));\n INV_X1 u0 (.A(clk));\nendmodule\n",
    "big": "module big(clk);\n input clk;\n" + "".join(
        f" NAND2_X1 u{i} (.A1(clk));\n" for i in range(40)) + "endmodule\n",
    "ram": "module ram(clk);\n input clk;\n fakeram45_64x32 m0 (.clk(clk));\n"
           " fakeram45_64x32 m1 (.clk(clk));\n INV_X1 u0 (.A(clk));\nendmodule\n",
}


@pytest.fixture()
def corpus(tmp_path, monkeypatch):
    """A three-candidate round with synthesis replaced by canned netlists.
    `runs` records which designs were actually synthesized."""
    from execute import expand_candidates as E
    orfs = _fake_orfs(tmp_path / "orfs_root")
    src = tmp_path / "src" / "rtl"
    src.mkdir(parents=True)
    (tmp_path / "src" / "tb").mkdir()
    (src / "cnt.v").write_text("module cnt(input clk);\n reg q;\n always @(posedge clk) q <= ~q;\nendmodule\n")
    (src / "big.v").write_text("module big(input clk);\n" + "".join(
        f" wire w{i};\n" for i in range(30)) + "endmodule\n")
    (src / "ram.v").write_text("module ram(input clk);\n fakeram45_64x32 m0(.clk(clk));\n"
                               " fakeram45_64x32 m1(.clk(clk));\nendmodule\n")
    (tmp_path / "src" / "tb" / "big_tb.v").write_text(
        "module big_tb; reg clk; big dut(.clk(clk)); initial $finish; endmodule\n")
    cands = tmp_path / "cands.csv"
    with cands.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "design", "priority", "expected_top", "source_path", "rtl_files",
                    "include_dirs", "notes"])
        for name in ("cnt", "big", "ram"):
            w.writerow(["local", f"d_{name}", "high", name, src / f"{name}.v", src / f"{name}.v", "", ""])
    runs: list[str] = []

    def fake_synthesize(project, design, top):
        runs.append(design)
        out = project / "netlist.v"
        out.write_text(NETLISTS[top])
        return 0, out, None

    def fake_graph(netlist, out_pt, design, config_mk, cell_stats_json):
        out_pt.write_text("pt")
        cells = netlist.read_text().count(" (.")
        cell_stats_json.write_text(json.dumps({"cells": cells, "comb_cells": cells, "seq_cells": 0,
                                               "nets": 1}))
        return "ok", ""

    monkeypatch.setattr(E, "synthesize", fake_synthesize)
    monkeypatch.setattr(E, "graph_convert", fake_graph)
    monkeypatch.setattr(E, "graph_python", lambda: "")
    monkeypatch.setattr(E, "ingest_project", lambda project: "skipped_by_env")
    monkeypatch.setattr(E, "cleanup_orfs_design_artifacts", lambda design, top: None)
    monkeypatch.setattr(E, "synth_log_from", lambda run_dir, dest: {})
    monkeypatch.setattr(E, "acquire_platform", lambda: "nangate45")
    monkeypatch.setenv("ORFS_ROOT", str(orfs))
    E._BOUND_MACROS.clear()
    out_root = tmp_path / "out"

    def run(*flags: str) -> dict:
        runs.clear()
        monkeypatch.setattr(sys, "argv", ["expand_candidates.py", "--candidate-csv", str(cands),
                                          "--out-root", str(out_root),
                                          "--projects-root", str(tmp_path / "proj"), *flags])
        assert E.main() == 0
        index = {r["design"]: r for r in csv.DictReader((out_root / "index.csv").open())}
        ledger_path = out_root / "_filtered" / "filtered.csv"
        ledger = ({r["design"]: r for r in csv.DictReader(ledger_path.open())}
                  if ledger_path.exists() else {})
        summary_path = out_root / "_filtered" / "filter_summary.json"
        return {"index": index, "ledger": ledger, "runs": list(runs), "out": out_root,
                "summary": json.loads(summary_path.read_text()) if summary_path.exists() else {},
                "proj": tmp_path / "proj"}
    return run


def test_no_filters_runs_everything_and_records_the_metrics(corpus):
    r = corpus()
    assert sorted(r["runs"]) == ["d_big", "d_cnt", "d_ram"] and r["ledger"] == {}
    assert {d: (row["status"], row["rtl_loc"], row["macro_count"]) for d, row in r["index"].items()} == {
        "d_cnt": ("success", "4", "0"), "d_big": ("success", "32", "0"), "d_ram": ("success", "4", "2")}


def test_platform_macros_are_bound_so_the_design_can_synthesize(corpus):
    r = corpus()
    config = (r["proj"] / "d_ram" / "constraints" / "config.mk").read_text()
    assert "ADDITIONAL_LIBS" in config and "fakeram45_64x32.lib" in config
    assert "ADDITIONAL_LEFS" in config and "fakeram45_64x32.lef" in config
    assert "ADDITIONAL_LIBS" not in (r["proj"] / "d_cnt" / "constraints" / "config.mk").read_text()
    meta = json.loads((r["out"] / "d_ram" / "design_meta.json").read_text())
    assert meta["platform_macros"] == ["fakeram45_64x32"]
    assert meta["acquisition_metrics"]["macros"] == {"fakeram45_64x32": 2}


def test_sound_macro_rule_skips_synthesis_entirely(corpus):
    r = corpus("--macros", "required")
    assert r["runs"] == ["d_ram"]                       # 2 of 3 synthesis runs never happened
    assert r["index"]["d_ram"]["macro_count"] == "2"
    assert {d: (row["stage"], row["basis"]) for d, row in r["ledger"].items()} == {
        "d_cnt": ("pre_synth", "exact"), "d_big": ("pre_synth", "exact")}
    assert r["summary"]["synthesis_runs_avoided"] == 2 and r["summary"]["accepted"] == 1


def test_a_filtered_design_is_not_a_failure_anywhere(corpus):
    r = corpus("--min-cells", "10")
    # cnt (2 cells) and ram (3 cells) are measured and set aside, not failed
    assert set(r["index"]) == {"d_big"} and r["index"]["d_big"]["status"] == "success"
    assert {d: (row["stage"], row["basis"], row["cells"]) for d, row in r["ledger"].items()} == {
        "d_cnt": ("post_synth", "exact", "2"), "d_ram": ("post_synth", "exact", "3")}
    # no design directory is left where the index rebuilder would read "synth_failed"
    assert not (r["out"] / "d_cnt").exists() and (r["out"] / "_filtered" / "d_cnt").is_dir()
    assert not (r["out"] / "d_cnt" / "netlist_graph.pt").exists()
    rebuilt = r["out"] / "rebuilt.csv"
    subprocess.run([sys.executable, str(SCRIPTS / "publish" / "rebuild_external_index_from_dirs.py"),
                    "--root", str(r["out"]), "--index", str(rebuilt)],
                   env=_env(r["out"].parent), check=True, capture_output=True, text=True)
    rows = list(csv.DictReader(rebuilt.open()))
    assert [(x["design"], x["status"], x["rtl_loc"]) for x in rows] == [("d_big", "success", "32")]


def test_a_later_round_reuses_the_measured_numbers(corpus):
    corpus("--min-cells", "10")
    again = corpus("--min-cells", "20")
    # cnt and ram were measured last round: decided from the ledger, no synthesis
    assert again["runs"] == [] and again["summary"]["skipped_cached"] == 2
    assert again["ledger"]["d_cnt"]["basis"] == "cached"
    # a filter they now pass runs them for real
    relaxed = corpus("--max-cells", "5")
    assert sorted(relaxed["runs"]) == ["d_cnt", "d_ram"]
    assert relaxed["index"]["d_cnt"]["status"] == "success" and "d_cnt" not in relaxed["ledger"]


def test_testbench_filter_is_exact_before_synthesis(corpus):
    r = corpus("--testbench", "required")
    assert r["runs"] == ["d_big"] and r["index"]["d_big"]["has_testbench"] == "yes"
    assert all(row["basis"] == "exact" and row["criterion"] == "testbench"
               for row in r["ledger"].values())


def test_target_stops_the_round_after_the_fewest_synthesis_runs(corpus):
    r = corpus("--macros", "none", "--target-accepted", "1")
    assert len(r["runs"]) == 1 and r["summary"]["accepted"] == 1
    assert r["summary"]["not_run_target_reached"] == 2
    assert "d_ram" not in r["ledger"]  # deferred, not wrongly rejected


def test_verify_predicted_lets_the_netlist_decide(corpus):
    r = corpus("--macros", "none", "--filter-verify-predicted")
    assert "d_ram" in r["runs"]
    assert (r["ledger"]["d_ram"]["stage"], r["ledger"]["d_ram"]["basis"]) == ("post_synth", "exact")
    assert r["ledger"]["d_ram"]["macro_count"] == "2"


def test_fit_order_runs_the_likeliest_candidate_first(corpus):
    # ~13.5 cells/line (the measured median): big (32 lines, ~430 predicted) is the
    # only one inside 300..600 cells, so it goes first
    r = corpus("--min-cells", "300", "--max-cells", "600")
    assert r["runs"][0] == "d_big"


def test_bad_filter_stops_the_round_before_any_work(corpus, monkeypatch, tmp_path, capsys):
    from execute import expand_candidates as E
    monkeypatch.setattr(sys, "argv", ["expand_candidates.py", "--candidate-csv",
                                      str(tmp_path / "cands.csv"), "--out-root", str(tmp_path / "o2"),
                                      "--min-cells", "9", "--max-cells", "3"])
    assert E.main() == 2 and "bad filter" in capsys.readouterr().err


# ----------------------------------------------------------------- hard macros: one rule, a targeted search

def _macro_orfs(root: Path) -> Path:
    """An ORFS tree whose one macro has real pins, a footprint and no GDS."""
    plat = root / "flow" / "platforms" / "nangate45"
    (plat / "lef").mkdir(parents=True)
    (plat / "lib").mkdir(parents=True)
    pins = "".join("  PIN %s\n    DIRECTION %s ;\n    USE %s ;\n  END %s\n" % (n, d, u, n) for n, d, u in [
        ("rd_out[0]", "OUTPUT", "SIGNAL"), ("rd_out[1]", "OUTPUT", "SIGNAL"), ("addr_in[0]", "INPUT", "SIGNAL"),
        ("we_in", "INPUT", "SIGNAL"), ("clk", "INPUT", "SIGNAL"), ("VSS", "INOUT", "GROUND"),
        ("VDD", "INOUT", "POWER")])
    (plat / "lef" / "fakeram45_64x32.lef").write_text(
        "VERSION 5.7 ;\nMACRO fakeram45_64x32\n  CLASS BLOCK ;\n  SIZE 57.57 BY 49.0 ;\n%sEND fakeram45_64x32\n" % pins)
    (plat / "lib" / "fakeram45_64x32.lib").write_text("library(x){ cell(fakeram45_64x32){} }\n")
    return root


def test_lef_footprint_and_pins_are_read_in_order(tmp_path):
    catalog = F.load_macro_catalog("nangate45", _macro_orfs(tmp_path))
    entry = catalog["fakeram45_64x32"]
    assert "gds" not in entry                                   # an abstract macro: LEF + liberty only
    info = F.lef_macro_info(entry["lef"], "fakeram45_64x32")
    assert (info["width"], info["height"]) == (57.57, 49.0)
    assert [p["name"] for p in info["pins"]][:3] == ["rd_out[0]", "rd_out[1]", "addr_in[0]"]
    assert {p["name"]: p["use"] for p in info["pins"]}["VDD"] == "POWER"
    assert F.lef_macro_info(entry["lef"], "nope") is None


def test_a_bundled_model_of_the_macro_still_means_the_hard_macro(tmp_path):
    """Repositories ship a behavioural model under the macro's own name so the
    design simulates. Same name + every signal pin => the design means the macro;
    a module that merely shares the name keeps the design macro-free."""
    catalog = F.load_macro_catalog("nangate45", _macro_orfs(tmp_path))
    top = tmp_path / "top.v"
    top.write_text("module top(input clk); wire [1:0] q;\n"
                   " fakeram45_64x32 u_mem (.clk(clk), .rd_out(q), .addr_in(1'b0), .we_in(1'b0));\nendmodule\n")
    assert F.bundle_macro_refs([top], catalog) == ["fakeram45_64x32"]          # undefined: bound

    model = tmp_path / "sram_model.v"
    model.write_text("module fakeram45_64x32(output reg [1:0] rd_out, input [0:0] addr_in,\n"
                     "  input we_in, input clk);\n  always @(posedge clk) rd_out <= 0;\nendmodule\n")
    assert F.bundle_macro_refs([top, model], catalog) == ["fakeram45_64x32"]   # a model: still the macro

    model.write_text("module fakeram45_64x32(input a, output b); assign b = a; endmodule\n")
    assert F.bundle_macro_refs([top, model], catalog) == []                    # a namesake: its own logic

    model.write_text("// uses fakeram45_64x32 in the real chip\nmodule other(input a); endmodule\n")
    top.write_text("module top(input clk); other o(.a(clk)); endmodule\n")
    assert F.bundle_macro_refs([top, model], catalog) == []                    # named in a comment only
    assert F.bundle_macro_refs([top], {}) == []


def test_a_bundled_macro_model_is_kept_out_of_synthesis(tmp_path):
    """Binding says "hard macro"; synthesis has to agree. Given the model, Yosys
    elaborates it instead of the liberty black box and the netlist has no macro."""
    catalog = F.load_macro_catalog("nangate45", _macro_orfs(tmp_path))
    MODEL = ("module fakeram45_64x32(output reg [1:0] rd_out, input [0:0] addr_in,\n"
             "  input we_in, input clk);\n  // endmodule in a comment must not end the cut\n"
             "  always @(posedge clk) rd_out <= 0;\nendmodule\n")
    src = tmp_path / "src"; src.mkdir()
    top, model, mixed = src / "top.v", src / "sram_model.v", src / "mems.v"
    top.write_text("module top(input clk); wire [1:0] q;\n"
                   " fakeram45_64x32 u_mem (.clk(clk), .rd_out(q), .addr_in(1'b0), .we_in(1'b0));\nendmodule\n")
    model.write_text("`timescale 1ns/1ps\n// behavioural model\n" + MODEL)
    mixed.write_text("module wrap(input clk); endmodule\n(* blackbox *) " + MODEL + "module tail(input a); endmodule\n")
    out = tmp_path / "proj" / "rtl_without_macro_models"

    kept, cut = F.without_macro_models([top, model, mixed], catalog, ["fakeram45_64x32"], out)
    assert kept == [top, out / "mems.v"]                                   # the model-only file is gone
    assert [(Path(c["file"]).name, c["action"]) for c in cut] == [("sram_model.v", "dropped"), ("mems.v", "module_removed")]
    text = (out / "mems.v").read_text()
    assert "module wrap" in text and "module tail" in text and "rd_out" not in text and "blackbox" not in text
    assert "rd_out" in mixed.read_text() and model.is_file()               # the source tree is not edited
    # what is left still binds the macro, and no longer defines it
    assert F.bundle_macro_refs(kept, catalog) == ["fakeram45_64x32"]

    # a project's private copy is cut in place
    kept2, _ = F.without_macro_models([top, mixed], catalog, ["fakeram45_64x32"])
    assert kept2 == [top, mixed] and "rd_out" not in mixed.read_text()

    # a namesake with other pins is the design's own logic: untouched; so is everything when nothing is bound
    mixed.write_text("module fakeram45_64x32(input a, output b); assign b = a; endmodule\n")
    assert F.without_macro_models([top, mixed], catalog, ["fakeram45_64x32"], out) == ([top, mixed], [])
    assert F.without_macro_models([top, model], catalog, [], out) == ([top, model], [])


def test_the_macro_search_asks_for_the_family_name_itself():
    assert F.macro_family("fakeram45_64x32") == "fakeram45"
    assert F.macro_family("sky130_sram_1rw1r_64x256_8") == "sky130_sram"
    assert F.macro_families({"fakeram45_64x32": {}, "fakeram45_256x16": {}}) == ["fakeram45"]
    queries = F.macro_search_queries("risc-v", ["fakeram45"], ["size:<=512000"])
    assert queries == [("risc-v fakeram45 in:name,description,readme size:<=512000", "fakeram45"),
                       ("fakeram45 in:name,description,readme size:<=512000", "fakeram45")]
    assert all("language:" not in q for q, _ in queries)        # such repos are often filed as Tcl
    assert len(F.macro_search_queries("fakeram45", ["fakeram45"])) == 1       # no doubled word
    assert len(F.macro_search_queries("", ["fakeram45"])) == 1


def test_a_repository_that_names_the_macro_family_is_cloned_first():
    from acquire import discover_repo_manifest_candidates as D
    row = lambda name, ev, pre, fit, score: {"full_name": name, "macro_evidence": ev, "prescreen": pre,
                                             "filter_fit": fit, "score": score, "stars": 1}
    rows = [row("popular", "", "pass", 0.9, 99), row("names_macro", "fakeram45", "unknown", 0.2, 10),
            row("rejected", "fakeram45", "reject", 0.0, 50)]
    assert [r["full_name"] for r in sorted(rows, key=D.filter_order_key)] == ["names_macro", "popular", "rejected"]


def test_macro_hint_is_a_memory_file_not_any_file_called_macros():
    hinted = F.summarize_tree([("rtl/top.v", 4000), ("rtl/sram_macros.v", 900), ("sw/test_macros.h", 300)])
    assert hinted["macro_hints"] == ["rtl/sram_macros.v"]
    assert F.summarize_tree([("rtl/top.v", 4000), ("sw/test_macros.h", 300)])["macro_hints"] == []


def test_the_cell_estimate_is_the_measured_one_and_says_how_wide_it_is():
    low, typical, high = F.PRIOR_CELLS_PER_LOC
    assert (low, typical, high) == (0.03, 13.5, 5000.0)         # 92 measured designs, see the module
    pred = F.CellPredictor()
    assert pred.band(1000) == (30, 13500, 5000000)              # rule-out bounds: wide on purpose
    assert pred.likely(1000) == (3000, 42000)                   # what a person is shown
    verdict = F.static_verdict(SPEC({"min_cells": 2000, "max_cells": 50000}), {"rtl_loc": 1000})
    cells = [r for r in verdict["reasons"] if r["criterion"] == "cells"][0]
    assert cells["verdict"] == F.UNKNOWN and cells["likely_cells"] == [3000, 42000]
    # 100 lines cannot reach a million cells even at 5000 per line: skipped unsynthesized
    assert F.static_verdict(SPEC({"min_cells": 1_000_000}), {"rtl_loc": 100})["verdict"] == F.REJECT
    # ...but 1336 lines can (a real 168-element array did: 1.41 M cells), so that is not claimed
    assert F.static_verdict(SPEC({"min_cells": 1_000_000}), {"rtl_loc": 1336})["verdict"] == F.UNKNOWN
    pairs = [(100, 100 * r) for r in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10) * 4]
    cal = F.CellPredictor.calibrate(pairs)
    assert cal.source == "calibrated" and cal.likely_low <= cal.typical <= cal.likely_high


def test_a_repeated_search_costs_no_api_call_and_a_refusal_is_retried(tmp_path, monkeypatch):
    import urllib.error
    from acquire import discover_repo_manifest_candidates as D
    calls = []

    def flaky(url, headers=None):
        calls.append(url)
        if len(calls) < 3:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, None)
        return {"items": [{"full_name": "o/r"}]}

    monkeypatch.setattr(D, "json_get", flaky)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    monkeypatch.setattr(D, "SEARCH_CACHE_DIR", tmp_path / "search")
    assert D.github_search("fakeram45", per_page=5, page=1) == [{"full_name": "o/r"}]
    assert len(calls) == 3                                      # two refusals, then an answer
    assert D.github_search("fakeram45", per_page=5, page=1) == [{"full_name": "o/r"}]
    assert len(calls) == 3                                      # the repeat came from the cache
    D.github_search("other", per_page=5, page=1)
    assert len(calls) == 4                                      # a different query is a real call

    def refused(url, headers=None):
        raise urllib.error.HTTPError(url, 429, "slow down", {}, None)

    monkeypatch.setattr(D, "json_get", refused)
    with pytest.raises(D.RateLimited):
        D.github_search("third", per_page=5, page=1)

    def broken(url, headers=None):
        raise urllib.error.HTTPError(url, 500, "server error", {}, None)

    monkeypatch.setattr(D, "json_get", broken)
    with pytest.raises(urllib.error.HTTPError):                 # not a rate limit: not swallowed
        D.github_search("fourth", per_page=5, page=1)


def test_only_a_real_private_checkout_is_a_testbench_scan_root(tmp_path):
    """An empty `.git` entry in a shared directory (another user left one in
    /tmp on 2026-12-19) must not make that directory "the repository"."""
    repo = tmp_path / "shared" / "repo"
    src = repo / "rtl" / "a.v"
    src.parent.mkdir(parents=True)
    src.write_text("module a; endmodule\n")
    assert F.enclosing_checkout(src) is None
    (tmp_path / "shared" / ".git").mkdir()                      # a bare entry: not a checkout
    assert F.enclosing_checkout(src) is None
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    assert F.enclosing_checkout(src) == repo.resolve()
    # a worktree / submodule keeps a gitfile instead of a directory
    sub = repo / "sub"
    sub.mkdir()
    (sub / ".git").write_text("gitdir: ../.git/modules/sub\n")
    assert F.enclosing_checkout(sub / "x.v") == sub.resolve()
    # a real .git in a sticky world-writable directory is still not ours to scan
    pub = tmp_path / "pub"
    (pub / ".git").mkdir(parents=True)
    (pub / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    pub.chmod(0o1777)
    assert F.enclosing_checkout(pub / "d" / "x.v") is None


def test_filename_only_hints_must_not_decide_either_mode(tmp_path):
    tree = F.summarize_tree([("uart.v", 200), ("Makefile", 150), ("runner.py", 200)])
    for mode in ("absent", "required"):
        assert F.prescreen_repo(SPEC({"testbench": mode}), tree)["verdict"] == F.UNKNOWN
    (tmp_path / "Makefile").write_text("TOPLEVEL=uart\n")
    assert not F.TestbenchIndex(tmp_path).for_top("uart")["has_testbench"]
    (tmp_path / "Makefile").write_text("COCOTB_TOPLEVEL=uart\ninclude $(shell cocotb-config --makefiles)/Makefile.sim\n")
    assert F.TestbenchIndex(tmp_path).for_top("uart")["kind"] == "cocotb"


def test_wrapper_name_prefix_and_oversized_tb(tmp_path):
    f = tmp_path / "ram.sv"
    f.write_text('module wrapper(input logic a); ram dut(); if (0) $error("no macro"); endmodule')
    assert not F.TestbenchIndex(tmp_path).for_top("ram")["has_testbench"]
    f.write_text('module driver; ram_ctrl dut(); initial $finish; endmodule')
    index = F.TestbenchIndex(tmp_path)
    assert not index.for_top("ram")["has_testbench"]
    assert index.for_top("ram_ctrl")["has_testbench"]
    assert F.TestbenchIndex(tmp_path, max_bytes=10).for_top("ram_ctrl")["has_testbench"] is None


def test_macro_evidence_is_exact_and_follows_synthesized_top(tmp_path):
    spec = SPEC(dict(macro_layout="gds", min_macro_types=2))
    assert spec.macros == "required"
    assert F.post_synth_verdict(spec, 4, 3)["verdict"] == F.UNKNOWN
    assert F.post_synth_verdict(spec, 4, 3, masters={"a": 3}, physical=["a"])["verdict"] == F.REJECT
    for physical, verdict in [(["a"], F.REJECT), (["a", "b"], F.PASS)]:
        assert F.post_synth_verdict(spec, 4, 3, masters={"a": 1, "b": 2}, physical=physical)["verdict"] == verdict
    with pytest.raises(ValueError):
        SPEC(dict(macros="none", macro_layout="gds"))
    with pytest.raises(ValueError):
        SPEC(dict(max_macros=1, min_macro_types=2))
    p = tmp_path / "netlist.v"
    p.write_text("module other(); endmodule")
    with pytest.raises(ValueError):
        F.netlist_census(p, "missing", [])


def test_changed_source_at_same_path_invalidates_filter_ledger(corpus):
    result = corpus("--min-cells", "10")
    p = Path(result["ledger"]["d_cnt"]["source_path"])
    p.write_text(p.read_text() + "\n// changed\n")
    rerun = corpus("--min-cells", "20")
    assert rerun["runs"] == ["d_cnt"]


def test_in_place_rtl_update_invalidates_cached_rejection(corpus, tmp_path):
    corpus("--min-cells", "10")
    path = tmp_path / "src/rtl/cnt.v"
    path.write_text(path.read_text().replace("reg q;", "reg q;\n wire update;"))
    again = corpus("--min-cells", "10")
    assert again["runs"] == ["d_cnt"] and again["summary"]["skipped_cached"] == 1
    assert again["ledger"]["d_cnt"]["rtl_loc"] == "5"


def test_changed_manifest_evidence_remeasured_on_actual_files(tmp_path):
    from execute import expand_candidates as E
    f = tmp_path / "rtl" / "timer.v"
    f.parent.mkdir()
    f.write_text("module timer(input clk);\nendmodule\n")
    args = {"rtl_loc": "10000", "has_testbench": "yes"}
    m = E.candidate_metrics(args, [f], "timer", {}, {}, need_testbench=True)
    assert m["rtl_loc"] == 2 and m["has_testbench"] is False


def test_macro_type_priority_and_cell_ties():
    spec = SPEC({"min_macro_types": 2, "macro_layout": "gds", "min_cells": 100})
    best = dict(macro_refs=["sram", "rom"], macro_layouts=["sram", "rom"], rtl_loc=60)
    assert F.priority(spec, best) < F.priority(spec, dict(best, rtl_loc=70))
    assert F.priority(spec, best) < F.priority(spec, dict(best, macro_layouts=["sram"]))
    assert F.priority(spec, best) < F.priority(spec, dict(best, macro_refs=["rom"]))


def test_a_filename_hint_or_unknown_size_cannot_rule_out_a_design():
    spec = SPEC({"min_rtl_loc": 20})
    for tree in [[("self_test.v", 501)], [("a.v", None)], [("a.v", 1), ("tb/src.v", 700)]]:
        assert F.prescreen_repo(spec, F.summarize_tree(tree))["verdict"] == F.UNKNOWN


def test_no_macro_catalog_means_exactly_zero_hard_macros():
    # the binder binds nothing without a catalog, so both macro modes are decided soundly
    metrics = {"rtl_loc": 300, "macro_refs": None, "closure_complete": True}
    none = F.static_verdict(SPEC({"macros": "none"}), metrics)["reasons"]
    need = F.static_verdict(SPEC({"macros": "required"}), metrics)["reasons"]
    assert [(r["verdict"], r["basis"]) for r in none if r["criterion"] == "macros"] == [(F.PASS, "sound")]
    assert [(r["verdict"], r["basis"]) for r in need if r["criterion"] == "macros"] == [(F.REJECT, "sound")]
    assert F.presynth_decision(SPEC({"macros": "required"}), metrics)["action"] != "run"
    # ...and after synthesis the census of an unbound netlist is 0, not unknown
    assert F.post_synth_verdict(SPEC({"macros": "none"}), 500, 0, masters={})["verdict"] == F.PASS


# ----------------------------------------------------------------- topic-free discovery

def _discover_repos(tmp_path, monkeypatch, args, search):
    from acquire import discover_repo_manifest_candidates as D
    out = tmp_path / "repos.csv"
    monkeypatch.setattr(D, "github_search", search)
    monkeypatch.setattr(D, "SEARCH_CACHE_DIR", None)
    monkeypatch.setattr(sys, "argv", ["discover", "--out-csv", str(out),
        "--out-md", str(tmp_path / "repos.md"), "--downloads-root", str(tmp_path / "downloads"), *args])
    D.main()
    assert not (tmp_path / "downloads").exists()
    with out.open() as stream:
        return list(csv.DictReader(stream))


def _hit(name, desc="", stars=300):
    return dict(full_name="org/"+name, name=name, description=desc, stargazers_count=stars,
                html_url="https://github.com/org/"+name, default_branch="main")


@pytest.mark.parametrize("args", [[], ["--keyword", " \t"]])
def test_auto_discovery_merges_both_languages_and_favors_designs(tmp_path, monkeypatch, args):
    queries = []

    def search(q, **kw):
        queries.append(q)
        return [_hit("a", "Verilog simulator"), _hit("b", "Verilog CPU core"), _hit("c", stars=2)]

    rows = _discover_repos(tmp_path, monkeypatch, args, search)
    assert [q.split()[0] for q in queries] == ["language:Verilog", "language:SystemVerilog"]
    assert [r["full_name"] for r in rows] == ["org/b", "org/a"]
    assert all(r["prescreen"] == "" for r in rows)
    assert "keywords: automatic" in (tmp_path / "repos.md").read_text()


@pytest.mark.parametrize("args,expected", [
    (["--keyword", "   ", "--keyword", " uart "], ["uart language:Verilog"]),
    (["--keyword", "axi", "--language", ""], ["axi"]),
    (["--language", "SystemVerilog"], ["language:SystemVerilog"]),
])
def test_explicit_topic_or_language_stays_narrow(tmp_path, monkeypatch, args, expected):
    queries = []
    _discover_repos(tmp_path, monkeypatch, args, lambda q, **kw: queries.append(q) or [])
    assert [q.split(" size:")[0] for q in queries] == expected


def test_filter_only_uses_one_macro_query_and_one_shared_listing_budget(tmp_path, monkeypatch):
    from acquire import discover_repo_manifest_candidates as D
    queries, listings = [], []

    def search(q, **kw):
        queries.append(q)
        return [_hit("mem", stars=1)] if "fakeram45" in q else [_hit("cpu"), _hit("other")]

    def tree(name, branch):
        listings.append(name)
        return [("rtl/design.v", 20000), ("tb/design_tb.v", 1000)], False, 45

    monkeypatch.setattr(D, "github_tree", tree)
    rows = _discover_repos(tmp_path, monkeypatch,
                     ["--min-rtl-loc", "1000", "--testbench", "required", "--macros", "required",
                      "--macro-term", "fakeram45", "--prescreen-limit", "1"], search)
    assert len(queries) == 3 and queries[0].startswith("fakeram45 in:")
    assert all("size:>=" in q for q in queries)
    assert listings == ["org/mem"] and rows[0]["macro_evidence"] == "fakeram45"
    assert len(rows) == 3 and sum(r["prescreen"] == "not_checked" for r in rows) == 2


def test_listing_limit_does_not_hide_later_cached_results(tmp_path):
    from acquire import discover_repo_manifest_candidates as D
    spec = SPEC({"min_rtl_loc": 1000})
    rows = [dict(backend="github", full_name="org/"+n, pushed_at="t", branch="main")
            for n in ("new", "cached", "later")]
    D.prescreen_rows(rows[1:2], spec, limit=1, cache_dir=tmp_path,
                     fetch_tree=lambda *_: ([("tiny.v", 10)], False, 40))
    calls = []

    def refused(name, branch):
        calls.append(name)
        raise D.RateLimited("403")

    counts = D.prescreen_rows(rows, spec, limit=3, cache_dir=tmp_path, fetch_tree=refused)
    assert calls == ["org/new"] and counts["cached"] == 1
    assert [r["prescreen"] for r in rows] == ["not_checked", "reject", "not_checked"]
    assert rows[2]["prescreen_reason"].startswith("listing budget spent")


def test_expansion_still_requires_a_topic_or_explicit_automatic_mode(tmp_path, monkeypatch):
    import search_and_expand_until_target as batch
    monkeypatch.setattr(batch, "current_targets", lambda *_: (0, 0))
    calls = []

    def fake_run(cmd):
        calls.append(cmd)
        Path(cmd[cmd.index("--out-csv")+1]).write_text("full_name\n")

    monkeypatch.setattr(batch, "run", fake_run)
    for opts in ([], ["--keyword", " "], ["--keyword", "uart", "--auto-discover"]):
        monkeypatch.setattr(sys, "argv", ["expand", *opts])
        with pytest.raises(SystemExit):
            batch.main()
    assert not calls
    monkeypatch.setattr(sys, "argv", ["expand", "--auto-discover", "--work-root", str(tmp_path),
                                     "--scan-state-json", str(tmp_path/"state.json"), "--min-cells", "400"])
    batch.main()
    assert len(calls) == 1 and "--min-cells" in calls[0]
    assert not any(x.startswith("--keyword") for x in calls[0])
