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
    assert F.presynth_decision(forbid, has)["basis"] == "predicted"
    # ...a prediction, so --filter-verify-predicted lets the netlist decide instead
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
    assert cal.high < F.PRIOR_CELLS_PER_LOC[2]


def test_fit_rank_puts_likely_passes_first():
    spec = SPEC({"min_cells": 4000, "max_cells": 8000})
    near, far = {"rtl_loc": 1500}, {"rtl_loc": 20}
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
    assert F.prescreen_repo(SPEC({"testbench": "required"}), no_tb)["verdict"] == F.REJECT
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
    assert r["summary"]["not_run_target_reached"] == 1
    assert r["ledger"]["d_ram"]["basis"] == "predicted"         # known macro user: not synthesized


def test_verify_predicted_lets_the_netlist_decide(corpus):
    r = corpus("--macros", "none", "--filter-verify-predicted")
    assert "d_ram" in r["runs"]
    assert (r["ledger"]["d_ram"]["stage"], r["ledger"]["d_ram"]["basis"]) == ("post_synth", "exact")
    assert r["ledger"]["d_ram"]["macro_count"] == "2"


def test_fit_order_runs_the_likeliest_candidate_first(corpus):
    # ~4 cells/line: big (32 lines) is the nearest to 100..200 cells, so it goes first
    r = corpus("--min-cells", "100", "--max-cells", "200")
    assert r["runs"][0] == "d_big"


def test_bad_filter_stops_the_round_before_any_work(corpus, monkeypatch, tmp_path, capsys):
    from execute import expand_candidates as E
    monkeypatch.setattr(sys, "argv", ["expand_candidates.py", "--candidate-csv",
                                      str(tmp_path / "cands.csv"), "--out-root", str(tmp_path / "o2"),
                                      "--min-cells", "9", "--max-cells", "3"])
    assert E.main() == 2 and "bad filter" in capsys.readouterr().err
