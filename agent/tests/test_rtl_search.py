from pathlib import Path

import pytest

from r2g_agent import rtl_search


def _w(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_strip_verification_nested_and_else():
    t = ("a\n`ifdef FORMAL\nf1\n`ifdef X\nf2\n`endif\nf3\n`else\nkeep\n`endif\n"
         "`ifndef FORMAL\nsynth\n`else\nformal\n`endif\n`ifdef USE_X\nx\n`endif\n")
    lines = [l for l in rtl_search.strip_verification(t).splitlines() if l.strip()]
    assert lines == ["a", "keep", "synth", "x"]


def test_designs_in_marks_missing_modules(tmp_path):
    _w(tmp_path / "rtl" / "top.v", "module top(input a, output y);\n sub u(.a(a), .y(y));\n"
       "`ifdef FORMAL\n checker c(.a(a));\n always @(*) assert property (y == a);\n`endif\nendmodule\n")
    _w(tmp_path / "rtl" / "sub.v", "module sub(input a, output y);\n"
       "always @(*) case (a) 1'b0: ; endcase\n assign y = a;\nendmodule\n")
    _w(tmp_path / "fpga" / "board.v", "module board(input clk);\n IBUFG b(.I(clk));\n top t();\nendmodule\n")
    ds = {d["rel"]: d for d in rtl_search.designs_in(tmp_path)}
    assert ds["rtl"]["self_contained"] and ds["rtl"]["top_candidates"] == ["top"]
    assert ds["fpga"]["missing_modules"] == ["IBUFG", "top"] and not ds["fpga"]["self_contained"]
    assert list(ds)[0] == "rtl"                               # self-contained first


@pytest.mark.parametrize("stmt", [
    "always_comb\n    case (a) 1'b1: y = 1; default: y = 0; endcase",
    "always_comb if (a) y = 1; else y = 0;",
    "always_latch if (a) y <= 1;",
])
def test_sv_processes_are_not_missing_modules(tmp_path, stmt):
    path = tmp_path / "datapath.sv"
    text = "module datapath(input logic a, output logic y);\n" + stmt + "\n"
    def scan():
        row, = rtl_search.designs_in(tmp_path, limit=None, filters={"macros": "none"}, platform="asap7")
        return row
    _w(path, text + "endmodule\n")
    row = scan()
    assert row["selectable"] and row["self_contained"] and not row["missing_modules"]
    _w(path, text + "always_comb_helper u(.a(a));\nmissing_alu u2();\nendmodule\n")
    row = scan()
    assert not row["selectable"] and not row["self_contained"]
    assert row["missing_modules"] == ["always_comb_helper", "missing_alu"]


@pytest.mark.parametrize("text,name", [("MIT License\n\nCopyright", "MIT"),
                                       ("Apache License\nVersion 2.0", "Apache-2.0"),
                                       ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL"),
                                       ("Some custom terms", "见 LICENSE（未识别）")])
def test_license(tmp_path, text, name):
    (tmp_path / "LICENSE").write_text(text)
    assert rtl_search._license(tmp_path) == name


def test_license_missing(tmp_path):
    assert rtl_search._license(tmp_path) == "未找到许可证文件"


def test_fetch_rejects_other_hosts():
    with pytest.raises(ValueError):
        rtl_search.fetch("https://example.com/a/b")
    with pytest.raises(ValueError):
        rtl_search.fetch("file:///etc")


def _fetch(monkeypatch, tmp_path, filters=None):
    dest = tmp_path / "rtl_sources" / "o__r"
    (tmp_path / "rtl_sources").mkdir(exist_ok=True)
    if (tmp_path / "src").is_dir():
        (tmp_path / "src").rename(dest)
    monkeypatch.setattr(rtl_search, "r2g_home", lambda: tmp_path)
    monkeypatch.setattr(rtl_search, "_clone", lambda url, d: None)
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda platform: {"fakeram45_64x32": {"lef": "x", "lib": "y"}})
    return rtl_search.fetch("https://github.com/o/r", filters=filters)


def test_summary_counts_every_design_not_only_the_listed_ones(monkeypatch, tmp_path):
    """`0/40 usable` hid 354 complete designs behind 40 incomplete ones (pConst/basic_verilog)."""
    for i in range(45):
        _w(tmp_path / "src" / ("bad%02d" % i) / "b.v", "module b%d(input a);\n lost u(.a(a));\nendmodule\n" % i)
    for i in range(3):
        _w(tmp_path / "src" / ("ok%d" % i) / "k.v", "module k%d(input a, output y);\n assign y = a;\nendmodule\n" % i)
    got = _fetch(monkeypatch, tmp_path, {"macros": "required"})
    s = got["summary"]
    assert len(got["designs"]) == s["shown"] == 40 and got["matching"] == 0
    assert (s["total"], s["selectable"], s["rejected"], s["incomplete"], s["unverified"]) == (48, 0, 3, 45, 0)
    assert s["rejected_by"] == {"macros": 3} and s["relax"] == [{"criterion": "macros", "designs": 3}]
    # dropping the filter really frees that many, and a usable result carries no hint
    s = _fetch(monkeypatch, tmp_path)["summary"]
    assert (s["selectable"], s["rejected"], s["relax"]) == (3, 0, [])


def test_relax_names_only_a_filter_that_is_enough_on_its_own(monkeypatch, tmp_path):
    _w(tmp_path / "src/a/a.v", "module a(input i, output y);\n assign y = i;\nendmodule\n")
    s = _fetch(monkeypatch, tmp_path, {"macros": "required", "testbench": "required"})["summary"]
    assert s["rejected"] == 1 and s["rejected_by"] == {"macros": 1, "testbench": 1}
    assert s["relax"] == [] and s["complete"] == 1


def test_fpga_primitives_are_vendor_cells_the_repository_does_not_define(tmp_path):
    _w(tmp_path / "x/x.v", "module x(input c);\n BUFG b(.I(c));\n helper h(.c(c));\nendmodule\n")
    _w(tmp_path / "y/y.v", "module y(input c);\n LUT6 b(.I0(c));\nendmodule\n")       # LUT6 is this repo's own
    _w(tmp_path / "lib/l.v", "module LUT6(input I0);\nendmodule\n")
    ds = {d["top_candidates"][0]: d for d in rtl_search.designs_in(tmp_path)}
    assert ds["x"]["fpga_primitives"] == ["BUFG"] and ds["x"]["missing_modules"] == ["BUFG", "helper"]
    assert ds["y"]["fpga_primitives"] == [] and ds["y"]["missing_modules"] == ["LUT6"]


@pytest.mark.parametrize("name,vendor", [
    *[(n, True) for n in ("RAMB16_S18", "LUT6_2", "IBUFGDS", "BUFR", "SRL16E", "FD", "FDR", "FDRE", "RAM128X1S", "RAM32M",
                          "DSP48E1", "MMCME2_ADV", "PLLE2_BASE", "stratixii_lcell_comb", "stratixiv_mlab_cell",
                          "altsyncram", "scfifo", "dcfifo", "altera_pll", "sld_virtual_jtag_basic", "SB_IO", "rPLL")],
    *[(n, False) for n in ("kcpsm6", "uart_tx6", "auto_baud_rate_control", "fifo", "FIFO", "RAM", "PLL", "LUT",
                           "BUFFER", "FDIV", "alt_mux", "fakeram45_64x32", "sky130_fd_sc_hd__buf_1")]])
def test_fpga_name_list(name, vendor):
    assert bool(rtl_search._FPGA_RE.fullmatch(name)) is vendor


def test_usable_download_publishes_only_after_a_match(tmp_path, monkeypatch):
    monkeypatch.setattr(rtl_search, "r2g_home", lambda: tmp_path)
    monkeypatch.setattr(rtl_search, "macro_catalog", lambda platform: {})
    base = tmp_path / "rtl_sources"
    dest = base / "a__demo"

    def clone(url, root):
        if root.exists():
            return
        assert root != dest and not dest.exists()
        _w(root / "ok/main.v", "module demo(input a, output b); assign b = a; endmodule\n")
        _w(root / "bad/bad.v", "module bad(input a); BUFG b(.I(a)); endmodule\n")
        _w(root / "LICENSE", "MIT License")

    monkeypatch.setattr(rtl_search, "_clone", clone)
    url = "https://github.com/a/demo"
    none = rtl_search.fetch(url, {"min_rtl_loc": 250}, usable_only=True)
    assert none["local_path"] is None and none["designs"] == []
    assert not list(base.iterdir())
    data = rtl_search.fetch(url, usable_only=True)
    assert data["matching"] == data["summary"]["shown"] == 1
    assert data["summary"]["total"] == 2 and data["summary"]["fpga_only"] == 1
    [design] = data["designs"]
    assert design["selectable"] and design["path"] == str(dest / "ok")
    assert data["local_path"] == str(dest) and (dest / "ok/main.v").exists()
    # A later search with different filters may not delete the earlier checkout.
    none = rtl_search.fetch(url, {"min_rtl_loc": 250}, usable_only=True)
    assert none["local_path"] == str(dest) and none["designs"] == []
    assert list(base.iterdir()) == [dest]
    assert len(rtl_search.fetch(url)["designs"]) == 2  # diagnostics are still available


def test_usable_download_cleans_up_on_inspection_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(rtl_search, "r2g_home", lambda: tmp_path)
    monkeypatch.setattr(rtl_search, "_clone", lambda u, d: _w(d / "something", "partial"))

    def fail(*args, **kwargs):
        raise RuntimeError("scan failed")

    monkeypatch.setattr(rtl_search, "designs_in", fail)
    with pytest.raises(RuntimeError, match="scan failed"):
        rtl_search.fetch("https://github.com/a/demo", usable_only=True)
    assert not list((tmp_path / "rtl_sources").iterdir())


def test_compact_skips_shells_and_broken_inputs_without_guessing_from_names(tmp_path):
    top = "module spi_stub(input a, output b); assign b = a; endmodule\n"
    _w(tmp_path / "a/s.v", top)
    _w(tmp_path / "a/child/s.v", top.replace("spi_stub", "different"))
    _w(tmp_path / "b/s.v", top)
    _w(tmp_path / "c/s.v", "module shell(input a, output b); /* nothing */ endmodule\n")
    _w(tmp_path / "c/top.v", "module top(input a); shell u(.a(a)); endmodule\n")
    _w(tmp_path / "d/s.v", '`include "lost.vh"\n' + top)
    _w(tmp_path / "e/s.v", '`ifdef SIM\n`include "optional.vh"\n`endif\n' + top)
    _w(tmp_path / "f/s.v", top)
    _w(tmp_path / "f/design.json", '{"files":["s.v","missing.v"]}')
    _w(tmp_path / "g/s.v", top.replace("endmodule", ""))
    _w(tmp_path / "h/s.v", '`include "defs.vh"\n' + top)
    _w(tmp_path / "h/inc/defs.vh", "// ok")
    rows = rtl_search.designs_in(tmp_path, compact=True)
    assert sorted((d["rel"], d["top_candidates"][0]) for d in rows if d["selectable"]) == [
        ("a", "spi_stub"), ("a/child", "different"), ("b", "spi_stub"), ("e", "spi_stub"), ("h", "spi_stub")]


def test_unmanaged_or_symlink_source_is_never_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(rtl_search, "r2g_home", lambda: tmp_path)
    dest = tmp_path / "rtl_sources" / "user__demo"
    _w(dest / "keep", "local files")
    with pytest.raises(ValueError):
        rtl_search.fetch("https://github.com/user/demo", usable_only=True)
    real = dest.rename(tmp_path / "private")
    dest.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        rtl_search.fetch("https://github.com/user/demo", usable_only=True)
    assert dest.is_symlink() and (real / "keep").read_text() == "local files"
