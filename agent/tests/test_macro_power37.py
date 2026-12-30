"""GF180 logic-port staging on private text fixtures, no EDA tools."""
from hashlib import sha256

import pytest

from r2g_agent import macro_power37 as power


NAME = "gf180mcu_fd_ip_sram__sram128x8m8wm1"
SIGNALS = ".CLK(clk), .CEN(~(ena & rst_n)), .GWEN(!we), .WEN(8'h00), .A({a,b}), .D(fn(a,b)), .Q(q)"


@pytest.fixture
def case(tmp_path):
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    lib = tmp_path / "ram.lib"
    lef = tmp_path / "ram.lef"
    lib.write_text(f"cell({NAME}) {{\n" + "".join("pin(" + k + ") {}\n" for k in ("CLK", "CEN", "GWEN"))
                   + "".join("bus(" + k + ") {}\n" for k in ("Q", "D", "WEN", "A"))
                   + "pg_pin(VDD) { pg_type : primary_power; }\npg_pin(VSS) { pg_type : primary_ground; }\n}\n")
    lef.write_text(f"MACRO {NAME}\n  CLASS BLOCK ;\n"
                   " PIN VDD\n USE POWER ;\n END VDD\n PIN VSS\n USE GROUND ;\n END VSS\n"
                   f"END {NAME}\n")
    return rtl, rtl / "project.v", {NAME: dict(lef=str(lef), lib=str(lib))}


def module(power_ports, declarations="", signals=SIGNALS):
    return f"module cpu;\n{declarations}\n {NAME} mem ({signals}, {power_ports});\nendmodule\n"


def test_switched_branches_and_static_aliases(case):
    rtl, src, macros = case
    source = f"""module top;
\x60ifdef SYNTH
  reg [7:0] memory [0:127];
\x60elsif __pnr__
  wire VPWR;
  wire VGND;
  {NAME} inst (.VDD (VPWR), .VSS(VGND), {SIGNALS});
\x60else
  wire model_vdd = 1'b1;
  wire model_vss = 1'b0;
  {NAME} inst ({SIGNALS}, .VDD(model_vdd), .VSS(model_vss));
\x60endif
endmodule
"""
    src.write_bytes(source.replace("\n", "\r\n").encode())
    before = src.read_bytes()
    fix, = power.normalize(rtl, [src], macros, top='top')
    after = src.read_bytes()
    assert len(before) == len(after)
    assert after.count(SIGNALS.encode()) == 2
    assert b".VDD" not in after and b".VSS" not in after
    assert after.count(b"\r\n") == before.count(b"\r\n")
    assert fix["before"] == sha256(before).hexdigest() and fix["after"] == sha256(after).hexdigest()
    assert len(fix["edits"]) == 2 and fix["edits"][1]["rails"]["VSS"] == "wire model_vss = 1'b0;"
    assert power.normalize(rtl, [src], macros, top='top') == []


def test_optional_power_tail_no_changes_to_header_or_other_cells(case):
    rtl, src, macros = case
    source = f"""module cpu(input clk
  \x60ifdef USE_POWER_PINS
  ,input wire VDD // rails
  ,input wire VSS
  \x60endif
);
  // {NAME} ignored(.VDD(en), .VSS(0));
  unrelated u(.VDD(another), .VSS(other));
  (* keep *) {NAME} inst ({SIGNALS}
  \x60ifdef USE_POWER_PINS
  ,.VDD(VDD)
  ,.VSS(VSS)
  \x60endif
  );
endmodule
"""
    src.write_text(source)
    power.normalize(rtl, [src], macros, top='cpu')
    assert src.read_text() == source.replace(",.VDD(VDD)", " " * 10).replace(",.VSS(VSS)", " " * 10)


@pytest.mark.parametrize("rails,decl", [
    (".VDD(1'b1), .VSS(1'b0)", ""),
    (".VDD(VDD), .VSS(VSS)", "supply1 VDD;\nsupply0 VSS;"),
    (".VSS(0), .VDD(1)", ""),
])
def test_static_power_accepted(case, rails, decl):
    rtl, src, macros = case
    src.write_text(module(rails, decl))
    assert len(power.normalize(rtl, [src], macros, top='cpu')) == 1
    assert SIGNALS in src.read_text() and ".VDD" not in src.read_text()


@pytest.mark.parametrize("rails,decl", [
    (".VDD(1'b0), .VSS(1'b0)", ""),
    (".VDD(1'b1), .VSS(1'bx)", ""),
    (".VDD(enable), .VSS(0)", "wire enable;"),
    (".VDD(VDD), .VSS(VSS)", "wire VDD;\nwire VSS;\nassign VDD = active;"),
    (".VDD(VDD), .VSS(VSS)", "wire VDD = clk;\nwire VSS;"),
    (".VDD(VDD), .VSS(VSS)", "wire VDD;\nwire VSS;\nassign VSS = 1'b1;"),
    (".VDD(VPWR), .VSS(0)", "wire VPWR;\nother driver(.VDD(VPWR));"),
    (".VDD(VSS), .VSS(0)", "wire VSS = 1'b1;"),
    (".VDD(VDD), .VSS(0)", "\x60ifdef SPECIAL\n wire VDD;\n\x60endif"),
    (".VDD(1'b1)", ""),
    (".VDD(1), .VDD(1), .VSS(0)", ""),
    (".VDD(enable ? 1 : 0), .VSS(0)", ""),
    (".VDD(1),\n\x60ifdef USE_POWER_PINS\n.VSS(0)\n\x60endif\n", ""),
    (".VDD(1),\n\x60ifdef CUSTOM\n.VSS(0)\n\x60else\n.VSS(other)\n\x60endif\n", ""),
])
def test_ambiguous_supply_rejects_entire_edit_set(case, rails, decl):
    rtl, src, macros = case
    candidate = rtl / "ok.v"
    candidate.write_text(module(".VDD(1), .VSS(0)"))
    src.write_text(module(rails, decl))
    files = [candidate, src]
    before = [f.read_bytes() for f in files]
    with pytest.raises(ValueError):
        power.normalize(rtl, files, macros)
    assert [f.read_bytes() for f in files] == before


def test_pg_pin_is_not_a_signal_pin(case):
    rtl, src, macros = case
    src.write_text(module(".VDD(1), .VSS(0)"))
    lib = rtl.parent / "ram.lib"
    lib.write_text(lib.read_text().replace("pg_pin(VDD)", "pin(VDD)"))
    with pytest.raises(ValueError):
        power.normalize(rtl, [src], macros, top='cpu')


@pytest.mark.parametrize("kind", ["outside", "symlink", "hardlink"])
def test_private_rtl_only(case, kind):
    rtl, src, macros = case
    other = rtl.parent / "design.v"
    other.write_text(module(".VDD(1), .VSS(0)"))
    if kind == "hardlink":
        src.hardlink_to(other)
    elif kind == "symlink":
        src.symlink_to(other)
    else:
        src = other
    with pytest.raises(ValueError):
        power.normalize(rtl, [src], macros, top='cpu')
    assert other.read_text() == module(".VDD(1), .VSS(0)")


@pytest.mark.parametrize("driver", ["en", "VSS", "1'b1"])
def test_child_supply_requires_local_proof(case, driver):
    rtl, src, macros = case
    source = (f"module top(input en, VSS); cpu u(.VDD({driver}), .VSS(VSS)); endmodule\n"
              f"module cpu(input wire VDD, input wire VSS);\n"
              f" {NAME} mem ({SIGNALS}, .VDD(VDD), .VSS(VSS));\nendmodule\n")
    src.write_text(source)
    with pytest.raises(ValueError, match="unproved"):
        power.normalize(rtl, [src], macros, top="top")
    assert src.read_text() == source
