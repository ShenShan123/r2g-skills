"""Check package-aware file ordering and fallback selection without launching EDA."""
import json
from pathlib import Path

import pytest

from r2g_agent import frontend, project


def _create(tmp_path, files, *, only=None):
    source = tmp_path / "src"
    staged = tmp_path / "rtl"
    source.mkdir()
    staged.mkdir()
    for name, text in files.items():
        (source / name).write_text(text)
        (staged / name).write_text(text)
    paths = [staged / name for name in files]
    result, fixes, missing = frontend.fix_sources(
        paths, source, staged, only=None if only is None else {staged / name for name in only})
    assert missing == []
    for name in files:
        assert (staged / name).read_bytes() == (source / name).read_bytes()
    return [p.name for p in result], fixes


def test_package_before_consumer_in_both_frontends(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    rtl = {"a_user.sv": "import colors::*;\nmodule paint(input colors::color_t a); endmodule\n",
           "z_lib.sv": "// Common definitions\npackage colors; typedef logic color_t; endpackage\n",
           "other.svh": "// header only\n"}
    for name, text in rtl.items():
        (src / name).write_text(text)
    dest = tmp_path / "project"
    meta = project.create(src, dest, "nangate45", top="paint")
    assert [Path(f).name for f in meta["files"]] == ["z_lib.sv", "a_user.sv"]
    assert [(r["recipe"], r["file"]) for r in meta["frontend_fixes"]] == [("sv_package_order", "z_lib.sv")]
    config = (dest / "constraints/config.mk").read_text()
    assert config.index("z_lib.sv") < config.index("a_user.sv")
    # No compiler is invoked. Both generated invocations must agree on source order.
    stub = tmp_path / "yosys"
    stub.write_text("#!/bin/sh\nexit 99\n")
    stub.chmod(0o755)
    monkeypatch.setenv("R2G_SLANG_YOSYS", str(stub))
    script = Path(frontend.prepare_slang(dest, meta)["script"]).read_text()
    assert script.index("z_lib.sv") < script.index("a_user.sv")
    for name in rtl:
        assert (dest / "rtl" / name).read_bytes() == (src / name).read_bytes()


def test_transitive_dependencies_stable_with_shared_provider(tmp_path):
    files = {"first.sv": "module first; endmodule",
             "top.sv": "module top(input one :: one_t a, one::one_t b); endmodule",
             "mid.sv": "module mid; endmodule",
             "helper.sv": "package automatic one; import two::*; typedef two_t one_t; endpackage : one",
             "lib.sv": "package two; typedef logic two_t; endpackage",
             "unused.sv": "package unused; endpackage"}
    order, fixes = _create(tmp_path, files)
    assert order == ["first.sv", "lib.sv", "helper.sv", "top.sv", "mid.sv", "unused.sv"]
    assert [r["file"] for r in fixes] == ["lib.sv", "helper.sv"]


@pytest.mark.parametrize("include", ["", '`include "z_lib.sv"\n`include "a_top.sv"\n'])
def test_auto_driver_does_not_disable_package_order_or_override_headers(tmp_path, include):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a_top.sv").write_text("module paint(input colors::color_t a); endmodule")
    (src / "z_lib.sv").write_text("package colors; typedef logic color_t; endpackage")
    bench = include + "module tb; initial #8 $finish; endmodule"
    (src / "tb.sv").write_text(bench)
    dest = tmp_path / "project"
    meta = project.create(src, dest, "nangate45", top="paint")
    assert [Path(f).name for f in meta["files"]] == ["z_lib.sv", "a_top.sv"]
    assert [r["recipe"] for r in meta["frontend_fixes"]] == ["sv_package_order"]
    assert (dest / "rtl/tb.sv").read_text() == bench
    assert str(src / "tb.sv") in meta["filter_files"]


@pytest.mark.parametrize("files", [["z_lib.sv", "a_top.sv"], ["a_top.sv", "z_lib.sv"]])
def test_manifest_order_beats_discovery_and_package_order(tmp_path, files):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a_top.sv").write_text("module paint(input colors::color_t a); endmodule")
    (src / "z_lib.sv").write_text("package colors; typedef logic color_t; endpackage")
    (src / "design.json").write_text(json.dumps(dict(files=files, top="paint")))
    meta = project.create(src, tmp_path / "project", "nangate45")
    assert [Path(f).name for f in meta["files"]] == files
    assert not meta["frontend_fixes"]


@pytest.mark.parametrize("directive", [
    "`ifdef UNUSED\nimport lib::*;\n`endif",
    "`ifndef X\n`ifdef A\n`else\nimport lib::*;\n`endif\n`endif",
    "`ifdef X\n`elsif Y\nimport lib::*;\n`endif",
    "`define IMPORT_LIB \\\n  import lib::*;",
])
def test_uncertain_reference_cannot_move_a_package(tmp_path, directive):
    files = {"a.sv": directive + "\nmodule top; endmodule",
             "z_lib.sv": "package lib; endpackage"}
    assert _create(tmp_path, files) == (list(files), [])


@pytest.mark.parametrize("unit", [
    "package dep; typedef logic x; endpackage\nmodule also_here; endmodule",
    "`ifdef ENABLE\npackage dep; typedef logic x; endpackage\n`endif",
    "module external_source; endmodule",
])
def test_unresolved_package_dependency_blocks_transitive_motion(tmp_path, unit):
    files = {"a.sv": "import lib::*; module top; endmodule", "b.sv": unit,
             "helper.sv": "package helper; import dep::*; typedef x y; endpackage",
             "lib.sv": "package lib; import helper::*; typedef y z; endpackage"}
    assert _create(tmp_path, files) == (list(files), [])


def test_unconditional_reference_after_conditional_is_still_used(tmp_path):
    files = {"a.sv": "`ifdef UNUSED\nimport maybe::*;\n`endif\nimport lib::*; module top; endmodule",
             "maybe.sv": "package maybe; endpackage", "lib.sv": "package lib; endpackage"}
    assert _create(tmp_path, files)[0] == ["lib.sv", "a.sv", "maybe.sv"]


@pytest.mark.parametrize("body", [
    "// import lib::*;\nmodule app; endmodule",
    "/* lib::x */ module app; endmodule",
    'module app; initial $display("http://x lib::y"); endmodule',
    "module app; other::x a; endmodule",
])
def test_ignore_spurious_references(tmp_path, body):
    files = {"first.sv": body, "last.sv": "package lib; endpackage"}
    assert _create(tmp_path, files) == (list(files), [])


@pytest.mark.parametrize("provider", [
    "`ifdef USE_LIB\npackage lib; endpackage\n`endif",
    "package lib; localparam W = `WIDTH; endpackage",
    "package lib; endpackage\nmodule also_here; endmodule",
    "package lib; endpackage\npackage extra; endpackage",
    "package lib; endpackage : typo",
])
def test_do_not_move_preprocessed_or_mixed_units(tmp_path, provider):
    files = {"user.sv": "import lib::*; module user; endmodule", "pkg.sv": provider}
    assert _create(tmp_path, files) == (list(files), [])


@pytest.mark.parametrize("other", ["package lib; endpackage",
                                    "package dep; import lib::*; endpackage"])
def test_ambiguous_or_cyclic_dependencies_leave_original_order(tmp_path, other):
    files = {"user.sv": "import lib::*; module user; endmodule",
             "lib.sv": "package lib; import dep::*; endpackage", "other.sv": other}
    assert _create(tmp_path, files) == (list(files), [])


def test_explicit_source_filter_is_preserved(tmp_path):
    files = {"user.sv": "import lib::*; module user; endmodule", "pkg.sv": "package lib; endpackage"}
    assert _create(tmp_path, files, only=list(files)) == (list(files), [])


def test_existing_token_signature_still_reaches_slang_once():
    error = "/p/rtl/ltpi_csr.sv:37: ERROR: syntax error, unexpected TOK_PACKAGESEP, expecting ')'"
    assert [f["id"] for f in frontend.match_synth_failure(error, None, [])] == ["sv_frontend"]
    assert not frontend.match_synth_failure(error, None, ["sv_frontend"])
