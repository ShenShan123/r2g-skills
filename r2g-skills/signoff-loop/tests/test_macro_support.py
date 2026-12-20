"""scripts/flow/macro_support.py: what a hard-macro design needs at signoff.

Both defects were found on real fakeram45 designs (failure-patterns.md "Hard-macro
designs: placement blockages in the GDS + macro masters missing from the LVS CDL"):
the platform CDL has no entry for a macro master, and the platform KLayout tech
draws the macro halos into the GDS on whatever layer number is free.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "scripts" / "flow"
sys.path.insert(0, str(FLOW))

import macro_support as M  # noqa: E402

LEF = """VERSION 5.7 ;
MACRO fakeram45_64x32
  FOREIGN fakeram45_64x32 0 0 ;
  CLASS BLOCK ;
  SIZE 60 BY 50 ;
  PIN w_mask_in[0]
    DIRECTION INPUT ;
    USE SIGNAL ;
  END w_mask_in[0]
  PIN rd_out[0]
    DIRECTION OUTPUT ;
  END rd_out[0]
  PIN clk
    DIRECTION INPUT ;
  END clk
  PIN VSS
    USE GROUND ;
  END VSS
  PIN VDD
    USE POWER ;
  END VDD
  OBS
    LAYER metal1 ;
    RECT 0 0 60 50 ;
  END
END fakeram45_64x32
"""
CDL = ".SUBCKT INV_X1 A ZN VDD VSS\nM1 ZN A VSS VSS NMOS\n.ENDS\n"
LYT = """<technology>
 <lefdef>
  <read-all-layers>true</read-all-layers>
  <layer-map>layer_map('OUTLINE : 235/0';'metal1 : 11/0';'via7 : 24/0')</layer-map>
  <produce-placement-blockages>true</produce-placement-blockages>
  <placement-blockage-layer>PLACEMENT_BLK</placement-blockage-layer>
 </lefdef>
</technology>
"""


def _project(tmp: Path, body: str | None = None) -> tuple[Path, Path]:
    plat = tmp / "platforms" / "nangate45"
    (plat / "lef").mkdir(parents=True)
    (plat / "lef" / "fakeram45_64x32.lef").write_text(LEF)
    cfg = tmp / "config.mk"
    cfg.write_text(body if body is not None else
                   "export DESIGN_NAME = top\nexport ADDITIONAL_LEFS = $(PLATFORM_DIR)/lef/fakeram45_64x32.lef \\\n"
                   "   $(PLATFORM_DIR)/lef/absent.lef\n")
    return cfg, plat


def test_macro_lefs_come_from_the_config_with_platform_dir_expanded(tmp_path):
    cfg, plat = _project(tmp_path)
    assert M.macro_lefs(cfg, str(plat), "nangate45") == [plat / "lef" / "fakeram45_64x32.lef"]   # absent one dropped
    plain, _ = _project(tmp_path / "b", "export DESIGN_NAME = top\n# export ADDITIONAL_LEFS = /x.lef\n")
    assert M.macro_lefs(plain, str(plat), "nangate45") == []


def test_lef_pins_are_read_in_file_order_power_included(tmp_path):
    lef = tmp_path / "m.lef"
    lef.write_text(LEF)
    assert M.lef_macros(lef) == [("fakeram45_64x32", ["w_mask_in[0]", "rd_out[0]", "clk", "VSS", "VDD"])]


def test_cdl_gains_one_black_box_card_per_missing_master(tmp_path):
    cfg, plat = _project(tmp_path)
    base = tmp_path / "std.cdl"
    base.write_text(CDL)
    out = tmp_path / "lvs" / "with_macros.cdl"
    res = M.build_cdl(base, M.macro_lefs(cfg, str(plat), "nangate45"), out)
    assert res["stubs"] == ["fakeram45_64x32"] and res["out"] == str(out)
    text = out.read_text()
    assert text.startswith(CDL)                                 # the standard cells are untouched
    card = [l for l in text.splitlines() if l.startswith(".SUBCKT fakeram45_64x32")]
    assert card == [".SUBCKT fakeram45_64x32 w_mask_in[0] rd_out[0] clk VSS VDD"]      # one line, LEF order
    assert ".ENDS fakeram45_64x32" in text
    stamp = out.stat().st_mtime_ns
    M.build_cdl(base, M.macro_lefs(cfg, str(plat), "nangate45"), out)
    assert out.stat().st_mtime_ns == stamp                      # identical content: not rewritten


def test_a_master_the_cdl_already_defines_is_left_alone(tmp_path):
    cfg, plat = _project(tmp_path)
    base = tmp_path / "std.cdl"
    base.write_text(CDL + ".subckt FAKERAM45_64X32 a b\n.ends\n")       # CDL names are case-insensitive
    out = tmp_path / "out.cdl"
    res = M.build_cdl(base, M.macro_lefs(cfg, str(plat), "nangate45"), out)
    assert res == {"stubs": [], "already_defined": ["fakeram45_64x32"], "out": ""} and not out.exists()


def test_placement_blockages_are_kept_out_of_the_gds_only_when_unmapped(tmp_path):
    tpl = tmp_path / "plat.lyt"
    tpl.write_text(LYT)
    out = tmp_path / "c" / "r2g.lyt"
    res = M.patch_lyt(tpl, out)
    assert res["changed"] and res["layer"] == "PLACEMENT_BLK"
    assert "<produce-placement-blockages>false</produce-placement-blockages>" in out.read_text()
    assert out.read_text().replace("false</produce-placement", "true</produce-placement") == LYT  # nothing else moved
    stamp = out.stat().st_mtime_ns
    M.patch_lyt(tpl, out)
    assert out.stat().st_mtime_ns == stamp                      # a make prerequisite: keep its mtime

    tpl.write_text(LYT.replace("'via7 : 24/0'", "'via7 : 24/0';'PLACEMENT_BLK : 236/0'"))
    assert M.patch_lyt(tpl, tmp_path / "m.lyt")["changed"] is False      # mapped on purpose: leave it
    tpl.write_text(LYT.replace("blockages>true<", "blockages>false<"))
    assert M.patch_lyt(tpl, tmp_path / "f.lyt")["changed"] is False


def _cli(*args: str) -> dict:
    r = subprocess.run([sys.executable, str(FLOW / "macro_support.py"), *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_cli_does_nothing_for_a_design_without_macros(tmp_path):
    cfg, plat = _project(tmp_path, "export DESIGN_NAME = top\n")
    (tmp_path / "std.cdl").write_text(CDL)
    (tmp_path / "p.lyt").write_text(LYT)
    res = _cli("cdl", "--config", str(cfg), "--platform-dir", str(plat), "--base", str(tmp_path / "std.cdl"),
               "--out", str(tmp_path / "o.cdl"))
    assert res["out"] == "" and not (tmp_path / "o.cdl").exists()
    res = _cli("lyt", "--config", str(cfg), "--platform-dir", str(plat), "--template", str(tmp_path / "p.lyt"),
               "--out", str(tmp_path / "o.lyt"))
    assert res["changed"] is False and not (tmp_path / "o.lyt").exists()


def test_cli_writes_both_files_for_a_macro_design(tmp_path):
    cfg, plat = _project(tmp_path)
    (tmp_path / "std.cdl").write_text(CDL)
    (tmp_path / "p.lyt").write_text(LYT)
    res = _cli("cdl", "--config", str(cfg), "--platform-dir", str(plat), "--base", str(tmp_path / "std.cdl"),
               "--out", str(tmp_path / "o.cdl"))
    assert res["stubs"] == ["fakeram45_64x32"] and Path(res["out"]).is_file()
    res = _cli("lyt", "--config", str(cfg), "--platform-dir", str(plat), "--template", str(tmp_path / "p.lyt"),
               "--out", str(tmp_path / "o.lyt"))
    assert res["changed"] is True and Path(res["out"]).is_file()
    assert _cli("has-macros", "--config", str(cfg), "--platform-dir", str(plat))["macro_lefs"] == [
        str(plat / "lef" / "fakeram45_64x32.lef")]


def test_the_flow_scripts_call_the_helper_and_respect_an_explicit_choice():
    """The wiring this depends on: both scripts stand down when the project
    config.mk makes its own choice, and the Netgen fallback does not grade a
    schematic write_cdl never finished."""
    lvs = (FLOW / "run_lvs.sh").read_text()
    orfs = (FLOW / "run_orfs.sh").read_text()
    assert "macro_support.py\" cdl" in lvs and "macro_support.py\" lyt" in orfs
    assert "CDL_FILE' \"$CONFIG_MK\"" in lvs and "KLAYOUT_TECH_FILE' \"$CONFIG_MK\"" in orfs
    assert "R2G_GDS_PLACEMENT_BLK" in orfs
    assert 'grep -qa "ODB-0287" "$LVS_DIR/lvs_run.log"' in lvs
    for script in ("run_lvs.sh", "run_orfs.sh"):
        assert subprocess.run(["bash", "-n", str(FLOW / script)]).returncode == 0


# ---------------------------------------------------------------- pdn
# Shapes of the real files: platforms/sky130hd/pdn.tcl and an OpenRAM sky130 SRAM
# LEF (supply pins vdd/gnd as met3 squares), which the platform script leaves
# unpowered -> "[ERROR PDN-0217] No grid found with name: CORE_macro_grid_1".

PDN_SKY = """add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^VDD$} -power
add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {VPWR}
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^VSS$} -ground
add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {VGND}
global_connect
set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}
define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {met5}
add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} -pitch {5.44} -offset {0} -followpins
add_pdn_stripe -grid {grid} -layer {met4} -width {1.600} -pitch {27.140} -offset {13.570}
add_pdn_stripe -grid {grid} -layer {met5} -width {1.600} -pitch {27.200} -offset {13.600}
add_pdn_connect -grid {grid} -layers {met1 met4}
add_pdn_connect -grid {grid} -layers {met4 met5}
define_pdn_grid -name {CORE_macro_grid_1} -voltage_domains {CORE} -macro \\
  -orient {R0 R180 MX MY} -halo {2.0 2.0 2.0 2.0} -default -grid_over_boundary
add_pdn_connect -grid {CORE_macro_grid_1} -layers {met4 met5}
define_pdn_grid -name {CORE_macro_grid_2} -voltage_domains {CORE} -macro \\
  -orient {R90 R270 MXR90 MYR90} -halo {2.0 2.0 2.0 2.0} -default -grid_over_boundary
add_pdn_connect -grid {CORE_macro_grid_2} -layers {met4 met5}
"""


def _sram_lef(power: str, ground: str, layer: str) -> str:
    return f"""MACRO sram_a
  CLASS BLOCK ;
  PIN din0[0]
    DIRECTION INPUT ;
    PORT
      LAYER met2 ;
      RECT 1 0 1.2 0.5 ;
    END
  END din0[0]
  PIN {power}
    DIRECTION INOUT ;
    USE POWER ;
    PORT
      LAYER {layer} ;
      RECT 5 5 5.49 5.49 ;
    END
  END {power}
  PIN {ground}
    DIRECTION INOUT ;
    USE GROUND ;
    PORT
      LAYER {layer} ;
      RECT 9 9 9.49 9.49 ;
    END
  END {ground}
END sram_a
"""


def _pdn(tmp: Path, lef_text: str, pdn_text: str = PDN_SKY) -> tuple[dict, Path, Path]:
    lef, tpl, out = tmp / "sram_a.lef", tmp / "pdn.tcl", tmp / "constraints" / "r2g_macro_pdn.tcl"
    lef.write_text(lef_text)
    tpl.write_text(pdn_text)
    return M.build_pdn(tpl, [lef], out), tpl, out


def test_pdn_wrapper_powers_a_macro_the_platform_script_misses(tmp_path):
    res, tpl, out = _pdn(tmp_path, _sram_lef("vdd", "gnd", "met3"))
    assert res["out"] == str(out) and res["masters"] == ["sram_a"] and res["pin_layers"] == ["met3"]
    lines = out.read_text().splitlines()
    src = lines.index(f"source {{{tpl}}}")
    # the pin names are connected BEFORE the platform script runs its global_connect
    assert "add_global_connection -net {VDD} -inst_pattern {.*} -pin_pattern {^vdd$} -power" in lines[:src]
    assert "add_global_connection -net {VSS} -inst_pattern {.*} -pin_pattern {^gnd$} -ground" in lines[:src]
    # each macro grid gets the core's own met4 strap and the via down to the pins
    after = lines[src + 1:]
    for grid in ("CORE_macro_grid_1", "CORE_macro_grid_2"):
        assert (f"add_pdn_stripe -grid {{{grid}}} -layer {{met4}} -width {{1.600}} -pitch {{27.140}} "
                f"-offset {{13.570}}") in after
        assert f"add_pdn_connect -grid {{{grid}}} -layers {{met3 met4}}" in after
    # pdngen does not cut a macro grid's straps around the macro's own metal, so the
    # wrapper lays keep-outs on the strap layer and the post hook takes them away
    assert "r2g_macro_pdn_keepout {met4}" in after and "odb::dbObstruction_create" in out.read_text()
    post = Path(res["post"])
    assert post.name == "r2g_macro_pdn_post.tcl" and "odb::dbObstruction_destroy" in post.read_text()


def test_pdn_post_hook_chains_the_projects_own(tmp_path):
    lef, tpl = tmp_path / "sram_a.lef", tmp_path / "pdn.tcl"
    lef.write_text(_sram_lef("vdd", "gnd", "met3"))
    tpl.write_text(PDN_SKY)
    res = M.build_pdn(tpl, [lef], tmp_path / "c" / "r2g_macro_pdn.tcl", "/proj/my_post.tcl")
    text = Path(res["post"]).read_text()
    assert text.index("dbObstruction_destroy") < text.index("source {/proj/my_post.tcl}")


def test_pdn_wrapper_is_not_written_when_the_platform_script_already_serves_the_macro(tmp_path):
    res, _, out = _pdn(tmp_path, _sram_lef("VPWR", "VGND", "met4"))
    assert res["out"] == "" and not out.exists()


def test_pdn_wrapper_only_connects_names_when_the_pins_sit_on_a_served_layer(tmp_path):
    res, tpl, out = _pdn(tmp_path, _sram_lef("vccd1", "vssd1", "met4"))
    text = out.read_text()
    assert res["global_connections"] == 2 and res["pin_layers"] == []
    assert "{^vccd1$} -power" in text and "{^vssd1$} -ground" in text
    assert "add_pdn_stripe" not in text and text.rstrip().endswith(f"source {{{tpl}}}")
    assert res["post"] == "" and "keepout" not in text        # no straps added: nothing to keep out


def test_pdn_wrapper_declines_when_there_is_no_macro_grid_to_extend(tmp_path):
    flat = "\n".join(line for line in PDN_SKY.replace("\\\n", " ").splitlines() if "macro_grid" not in line)
    res, _, out = _pdn(tmp_path, _sram_lef("vdd", "gnd", "met3"), flat)
    assert res["out"] == "" and res["unserved_pin_layers"] == ["met3"] and not out.exists()


def test_pdn_wrapper_is_rewritten_only_on_a_content_change(tmp_path):
    _, _, out = _pdn(tmp_path, _sram_lef("vdd", "gnd", "met3"))
    os.utime(out, (1_000_000, 1_000_000))
    _pdn(tmp_path, _sram_lef("vdd", "gnd", "met3"))
    assert out.stat().st_mtime == 1_000_000          # a make prerequisite: no spurious re-run


def test_pdn_cli_and_run_orfs_hook(tmp_path):
    lef = tmp_path / "sram_a.lef"
    lef.write_text(_sram_lef("vdd", "gnd", "met3"))
    tpl = tmp_path / "pdn.tcl"
    tpl.write_text(PDN_SKY)
    cfg = tmp_path / "config.mk"
    cfg.write_text(f"export ADDITIONAL_LEFS = {lef}\n")
    out = tmp_path / "o.tcl"
    r = subprocess.run([sys.executable, str(FLOW / "macro_support.py"), "pdn", "--config", str(cfg),
                        "--platform-dir", str(tmp_path), "--platform", "sky130hd",
                        "--template", str(tpl), "--out", str(out)], capture_output=True, text=True, check=True)
    assert json.loads(r.stdout)["out"] == str(out) and out.is_file()
    hook = (FLOW / "run_orfs.sh").read_text()
    assert "macro_support.py\" pdn" in hook and 'PDN_TCL=\\"$_R2G_PDN\\"' in hook
    assert 'POST_PDN_TCL=\\"$_R2G_PDN_POST\\"' in hook
    assert "R2G_MACRO_PDN" in hook and "export[[:space:]]+PDN_TCL" in hook      # opt-out + project override


# ---------------------------------------------------------------- macro table + layer map

def _platform(tmp: Path) -> Path:
    plat = tmp / "platforms" / "sky130hd"
    (plat / "lef").mkdir(parents=True)
    (plat / "lef" / "tech.tlef").write_text(
        "LAYER li1\n  TYPE ROUTING ;\nEND li1\nLAYER mcon\n  TYPE CUT ;\nEND mcon\n"
        "LAYER met1\n  TYPE ROUTING ;\nEND met1\nLAYER met4\n  TYPE ROUTING ;\nEND met4\n")
    (plat / "sky130hd.lyt").write_text(
        "<technology><lefdef>\n"
        " <layer-map>layer_map('li1.drawing : 67/20';'met1.drawing : 68/20';'met1.pin : 68/16';"
        "'mcon.drawing : 67/44';'met4.drawing : 71/20')</layer-map>\n"
        " <routing-suffix-string>.drawing</routing-suffix-string>\n</lefdef></technology>\n")
    (plat / "config.mk").write_text(
        "export TECH_LEF = $(PLATFORM_DIR)/lef/tech.tlef\n"
        "export KLAYOUT_TECH_FILE = $(PLATFORM_DIR)/$(PLATFORM).lyt\n")
    return plat


def test_routing_layers_take_their_gds_numbers_from_the_platform_tech(tmp_path):
    plat = _platform(tmp_path)
    # routing layers only (mcon is a cut), each through the tech's own routing suffix
    assert M.routing_layer_map(str(plat), "sky130hd") == {"li1": "67/20", "met1": "68/20", "met4": "71/20"}
    # ... and only the layers the router may use: li1 is below MIN_ROUTING_LAYER on sky130
    cfg = plat / "config.mk"
    base = cfg.read_text()
    cfg.write_text(base + "export MIN_ROUTING_LAYER = met1\nexport MAX_ROUTING_LAYER = met4\n")
    assert M.routing_layer_map(str(plat), "sky130hd") == {"met1": "68/20", "met4": "71/20"}
    cfg.write_text(base + "export MIN_ROUTING_LAYER = M2\n")           # a name the tech does not have: no cut
    assert set(M.routing_layer_map(str(plat), "sky130hd")) == {"li1", "met1", "met4"}
    cfg.write_text(base)
    (plat / "sky130hd.lyt").write_text("<technology><lefdef><layer-map>layer_map('met1 : 11/0')</layer-map>"
                                       "<routing-suffix/></lefdef></technology>")
    assert M.routing_layer_map(str(plat), "sky130hd") == {"met1": "11/0"}
    assert M.routing_layer_map(str(tmp_path / "nowhere"), "x") == {}


def test_macro_table_pairs_a_master_with_its_own_gds_only(tmp_path):
    (tmp_path / "sram_a.lef").write_text(_sram_lef("vdd", "gnd", "met3"))
    (tmp_path / "fakeram.lef").write_text(LEF)
    (tmp_path / "sram_a.gds").write_bytes(b"\0")
    cfg = tmp_path / "config.mk"
    cfg.write_text(f"export ADDITIONAL_LEFS = {tmp_path}/sram_a.lef {tmp_path}/fakeram.lef\n"
                   f"export ADDITIONAL_GDS = {tmp_path}/sram_a.gds\n")
    rows = {r["master"]: r for r in M.macro_table(cfg, str(tmp_path), "p")}
    assert rows["sram_a"]["gds"] == str(tmp_path / "sram_a.gds")
    assert rows["fakeram45_64x32"]["gds"] == ""               # abstract: nothing to compare or subtract


# ---------------------------------------------------------------- LEF completion (KLayout faked)

FAKE_KLAYOUT = """#!/usr/bin/env python3
import json, os, sys
args = dict(a.split("=", 1) for a in sys.argv if "=" in a and not a.startswith("-"))
open(os.environ["FAKE_LOG"], "a").write(args["cell"] + "\\n")
if os.environ.get("FAKE_MODE") == "covered":
    print(json.dumps({"cell": args["cell"], "out": "", "reason": "the LEF already covers the macro's metal"}))
else:
    open(args["out_lef"], "w").write("COMPLETED " + args["layers"])
    print(json.dumps({"cell": args["cell"], "out": args["out_lef"], "added": {"met4": {"rects": 3, "area_um2": 1.0}}}))
"""


def _lef_case(tmp: Path, monkeypatch) -> tuple[Path, Path, Path, Path]:
    plat = _platform(tmp)
    (tmp / "sram_a.lef").write_text(_sram_lef("vdd", "gnd", "met3"))
    (tmp / "fakeram.lef").write_text(LEF)
    (tmp / "sram_a.gds").write_bytes(b"\0")
    cfg = tmp / "config.mk"
    cfg.write_text(f"export ADDITIONAL_LEFS = {tmp}/sram_a.lef {tmp}/fakeram.lef\n"
                   f"export ADDITIONAL_GDS = {tmp}/sram_a.gds\n")
    fake = tmp / "klayout"
    fake.write_text(FAKE_KLAYOUT)
    fake.chmod(0o755)
    log = tmp / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    return plat, cfg, fake, log


def test_a_real_layout_macro_gets_a_completed_lef_and_the_rest_keep_theirs(tmp_path, monkeypatch):
    plat, cfg, fake, log = _lef_case(tmp_path, monkeypatch)
    out_dir = tmp_path / "constraints" / "macros"
    res = M.complete_lefs(cfg, str(plat), "sky130hd", str(fake), out_dir)
    done = out_dir / "sram_a.lef"
    # the value make gets: same order, the completed copy in place of the SRAM's, fakeram untouched
    assert res["lefs"] == f"{done} {tmp_path}/fakeram.lef"
    assert done.read_text() == "COMPLETED li1=67/20,met1=68/20,met4=71/20"
    assert [c["master"] for c in res["completed"]] == ["sram_a"]
    # unchanged inputs: the cached result is reused, KLayout is not started again
    again = M.complete_lefs(cfg, str(plat), "sky130hd", str(fake), out_dir)
    assert again["lefs"] == res["lefs"] and log.read_text().splitlines() == ["sram_a"]
    # a changed GDS is a different macro: recomputed
    (tmp_path / "sram_a.gds").write_bytes(b"\0\0")
    M.complete_lefs(cfg, str(plat), "sky130hd", str(fake), out_dir)
    assert log.read_text().splitlines() == ["sram_a", "sram_a"]


def test_a_lef_that_already_covers_its_macro_is_passed_through(tmp_path, monkeypatch):
    plat, cfg, fake, _ = _lef_case(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_MODE", "covered")
    res = M.complete_lefs(cfg, str(plat), "sky130hd", str(fake), tmp_path / "o")
    assert res["lefs"] == "" and "already covers" in res["notes"]["sram_a"]


def test_lef_completion_says_so_when_it_cannot_check(tmp_path, monkeypatch):
    plat, cfg, _, _ = _lef_case(tmp_path, monkeypatch)
    res = M.complete_lefs(cfg, str(plat), "sky130hd", "", tmp_path / "o")
    assert res["lefs"] == "" and res["unchecked"] == ["sram_a"]          # run_orfs.sh prints a HINT on this
    cfg.write_text(f"export ADDITIONAL_LEFS = {tmp_path}/fakeram.lef\n")
    assert "no macro with a layout" in M.complete_lefs(cfg, str(plat), "sky130hd", "x", tmp_path / "o")["reason"]


# ---------------------------------------------------------------- unique macro cell names (KLayout faked)

FAKE_KLAYOUT_GDS = """#!/usr/bin/env python3
import json, os, sys
args = dict(a.split("=", 1) for a in sys.argv if "=" in a and not a.startswith("-"))
open(os.environ["FAKE_LOG"], "a").write(args["cell"] + "\\n")
open(args["out_gds"], "w").write("UNIQUE " + args["cell"])
print(json.dumps({"cell": args["cell"], "out": args["out_gds"], "renamed": 159}))
"""


def test_every_macro_gds_gets_its_own_cell_names_and_the_list_keeps_its_order(tmp_path, monkeypatch):
    # two SRAM sizes share sub-cell names (bank, bitcell_array_0, ...) with different
    # contents; ORFS merges same-named cells, drawing one macro over the other
    plat = _platform(tmp_path)
    for n in ("sram_a", "sram_b"):
        (tmp_path / f"{n}.lef").write_text(_sram_lef("vdd", "gnd", "met3").replace("sram_a", n))
        (tmp_path / f"{n}.gds").write_bytes(b"\0")
    (tmp_path / "fakeram.lef").write_text(LEF)
    (tmp_path / "other.gds").write_bytes(b"\0")              # a GDS that is no macro's: passed through
    cfg = tmp_path / "config.mk"
    cfg.write_text(f"export ADDITIONAL_LEFS = {tmp_path}/sram_a.lef {tmp_path}/fakeram.lef {tmp_path}/sram_b.lef\n"
                   f"export ADDITIONAL_GDS = {tmp_path}/other.gds {tmp_path}/sram_b.gds {tmp_path}/sram_a.gds\n")
    fake = tmp_path / "klayout"
    fake.write_text(FAKE_KLAYOUT_GDS)
    fake.chmod(0o755)
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    out = tmp_path / "constraints" / "macros"
    res = M.unique_gds(cfg, str(plat), "sky130hd", str(fake), out)
    assert res["gds"] == f"{tmp_path}/other.gds {out}/sram_b.gds {out}/sram_a.gds"
    assert res["renamed"] == {"sram_a": 159, "sram_b": 159} and (out / "sram_a.gds").read_text() == "UNIQUE sram_a"
    M.unique_gds(cfg, str(plat), "sky130hd", str(fake), out)                     # cached
    assert sorted(log.read_text().split()) == ["sram_a", "sram_b"]
    assert M.unique_gds(cfg, str(plat), "sky130hd", "", out)["unchecked"] == ["sram_a", "sram_b"]
    hook = (FLOW / "run_orfs.sh").read_text()
    assert 'macro_support.py" gds' in hook and 'ADDITIONAL_GDS=\\"$_R2G_GDS\\"' in hook and "R2G_MACRO_GDS" in hook


# ---------------------------------------------------------------- DRC: the design's markers only

def _rdb(path: Path, cells: dict, items: list) -> Path:
    """cells: {name: transform-to-top or None for the top}; items: [(cell, rule, value)]."""
    c = "".join(
        f"<cell><name>{n}</name><variant/><references>"
        + (f"<ref><parent>top</parent><trans>{t}</trans></ref>" if t else "")
        + "</references></cell>" for n, t in cells.items())
    i = "".join(f"<item><tags/><category>'{rule}'</category><cell>{cell}</cell><visited>false</visited>"
                f"<multiplicity>1</multiplicity><values><value>{val}</value></values></item>"
                for cell, rule, val in items)
    path.write_text("<?xml version='1.0' encoding='utf-8'?><report-database><description/>"
                    "<categories><category><name>m1.2</name><description>d</description></category></categories>"
                    f"<cells>{c}</cells><top-cell>top</top-cell><items>{i}</items></report-database>")
    return path


def test_a_marker_the_macro_shows_alone_is_not_the_designs(tmp_path):
    # The same marker is filed under the TOP cell in the design run and under a
    # subcell in the macro-only run (seen on the real SRAM: 1,752 m1.4 markers).
    # r180 at (100,50): local (10,5) -> top (90,45); local (11,6) -> (89,44).
    cells = {"top": None, "bank": "r180 *1 100,50"}
    design = _rdb(tmp_path / "d.lyrdb", cells, [
        ("top", "m1.4", "edge-pair: (90,45;89,45)/(90,44;89,44)"),          # the macro's, in top coordinates
        ("bank", "li.3", "polygon: (1,1;2,1;2,2;1,2)"),                     # the macro's, same cell both runs
        ("top", "m4.2", "edge-pair: (300,300;300,310)/(301,300;301,310)"),  # only with the design present
    ])
    base = _rdb(tmp_path / "b.lyrdb", cells, [
        ("bank", "m1.4", "edge-pair: (10,5;11,5)/(10,6;11,6)"),
        ("bank", "li.3", "polygon: (1,1;2,1;2,2;1,2)"),
    ])
    res = M.drc_diff(design, base, tmp_path / "o.lyrdb")
    assert (res["raw_markers"], res["macro_markers"], res["design_markers"]) == (3, 2, 1)
    assert res["macro_markers_by_rule"] == {"m1.4": 1, "li.3": 1}
    left = (tmp_path / "o.lyrdb").read_text()
    assert left.count("<item>") == 1 and "m4.2" in left and "li.3" not in left.split("<items>")[1]


def test_only_a_marker_the_macro_already_covers_is_set_aside(tmp_path):
    cells = {"top": None}
    same = "edge-pair: (1,1;1,2)/(2,1;2,2)"
    design = _rdb(tmp_path / "d.lyrdb", cells, [
        ("top", "m1.2", same), ("top", "m1.2", same),                  # listed twice: one spot, one violation
        ("top", "m1.2", "edge-pair: (1.2,1;1.2,2)/(1.8,1;1.8,2)"),      # inside what the macro shows
        ("top", "m1.2", "edge-pair: (1,1;1,2.5)/(2,1;2,2.5)"),          # reaches beyond it
        ("top", "m2.2", same),                                          # same place, another rule
        ("top", "m1.2", "edge-pair: (50,50;50,51)/(51,50;51,51)"),      # somewhere new
    ])
    base = _rdb(tmp_path / "b.lyrdb", cells, [("top", "m1.2", same)])
    res = M.drc_diff(design, base, tmp_path / "o.lyrdb")
    # a deep-mode report lists one violation once per hierarchy level it is seen
    # from, so markers are not paired one to one: covered is covered
    assert (res["macro_markers"], res["design_markers"]) == (3, 3)
    left = (tmp_path / "o.lyrdb").read_text().split("<items>")[1]
    assert "2.5" in left and "m2.2" in left and "(50,50" in left and "1.2,1" not in left


def test_an_unplaceable_cell_never_matches(tmp_path):
    design = _rdb(tmp_path / "d.lyrdb", {"top": None, "odd": "weird 1,2"}, [("odd", "m1.2", "box: (0,0;1,1)")])
    base = _rdb(tmp_path / "b.lyrdb", {"top": None, "odd": "r0 *1 0,0"}, [("odd", "m1.2", "box: (0,0;1,1)")])
    assert M.drc_diff(design, base, tmp_path / "o.lyrdb")["design_markers"] == 1


def test_design_metal_on_macro_metal_is_counted_as_a_violation(tmp_path):
    cells = {"top": None}
    design = _rdb(tmp_path / "d.lyrdb", cells, [])
    base = _rdb(tmp_path / "b.lyrdb", cells, [])
    ovl = tmp_path / "ovl.json"
    ovl.write_text(json.dumps({"overlaps": [{"layer": "met4", "macro": "sram_a", "box": [1.0, 2.0, 1.5, 9.0]}]}))
    res = M.drc_diff(design, base, tmp_path / "o.lyrdb", ovl)
    assert res["design_markers"] == 0 and res["macro_overlaps"] == 1 and res["violations"] == 1
    out = (tmp_path / "o.lyrdb").read_text()
    assert "'r2g.macro_overlap'" in out and "box: (1.0,2.0;1.5,9.0)" in out and "met4 on sram_a" in out
    # a clean pair with no overlaps is clean
    ovl.write_text(json.dumps({"overlaps": []}))
    assert M.drc_diff(design, base, tmp_path / "o.lyrdb", ovl)["violations"] == 0


def test_a_second_flat_pass_sets_aside_what_the_deep_baseline_missed(tmp_path):
    """Deep mode missed an m3.2 of the SRAM alone that it reported once a power via
    sat on the macro's pin dot; a flat check of the macro shapes shows it. The
    second pass rechecks only windows around what the first pass left."""
    cells = {"top": None}
    design = _rdb(tmp_path / "d.lyrdb", cells, [
        ("top", "m3.2", "edge-pair: (368.45,152.535;368.94,152.535)|(369.164,152.735;368.226,152.735)"),
        ("top", "m3.2", "edge-pair: (368.45,153.535;368.94,153.535)|(369.164,153.735;368.226,153.735)"),  # merges
        ("top", "m4.2", "edge-pair: (900,900;900,910)/(901,900;901,910)"),
    ])
    ovl = tmp_path / "ovl.json"
    ovl.write_text(json.dumps({"overlaps": [{"layer": "met4", "macro": "s", "box": [10.0, 10.0, 11.0, 11.0]}]}))
    first = M.drc_diff(design, _rdb(tmp_path / "b.lyrdb", cells, []), tmp_path / "o.lyrdb", ovl)
    assert (first["design_markers"], first["macro_overlaps"]) == (3, 1)

    wins = M.drc_windows(tmp_path / "o.lyrdb", margin_um=5.0)
    # one window per place, the overlap is not rechecked (no deck rule speaks for it)
    assert wins == [[363.226, 147.535, 374.164, 158.735], [895.0, 895.0, 906.0, 915.0]]
    assert M.drc_windows(tmp_path / "o.lyrdb", cap=1) == []          # too many: the first verdict stands

    flat = _rdb(tmp_path / "w.lyrdb", cells, [
        ("top", "m3.2", "edge-pair: (368.45,152.535;368.94,152.535)|(369.164,152.735;368.226,152.735)"),
        ("top", "m3.2", "edge-pair: (363.226,150;363.226,151)|(363.3,150;363.3,151)"),   # a window-edge artefact
    ])
    second = M.drc_diff(tmp_path / "o.lyrdb", flat, tmp_path / "o.lyrdb")
    assert (second["raw_markers"], second["macro_markers"], second["design_markers"]) == (3, 1, 2)
    assert second["macro_overlaps"] == 1 and second["violations"] == 3      # the overlap is kept, counted once
    left = (tmp_path / "o.lyrdb").read_text()
    assert left.count("r2g.macro_overlap'") == 1 and "153.535" in left and "m4.2" in left
    drc = (FLOW / "run_drc.sh").read_text()
    assert "drc-windows" in drc and "macro_window_gds.py" in drc and '"flat_recheck"' in drc


def test_the_flow_scripts_call_the_macro_steps(tmp_path):
    orfs = (FLOW / "run_orfs.sh").read_text()
    assert 'macro_support.py" lef' in orfs and 'ADDITIONAL_LEFS=\\"$_R2G_LEFS\\"' in orfs and "R2G_MACRO_LEF" in orfs
    drc = (FLOW / "run_drc.sh").read_text()
    for needle in ("macro_only_gds.py", "macro_overlap.py", "drc-diff", "6_drc_raw.lyrdb", "R2G_MACRO_DRC",
                   '"macro_interior"', "baseline_failed"):
        assert needle in drc, needle
    # the raw verdict stands unless the subtraction really produced a report
    assert drc.index('mv -f "$LYRDB" "$OUT_DIR/6_drc_raw.lyrdb"') > drc.index('"design_markers"')
    lvs = (FLOW / "run_netgen_lvs.sh").read_text()
    assert "lef read" in lvs and "gds noduplicates true" in lvs and '"blackboxed_macros"' in lvs
    assert lvs.index("$_MACRO_LEF_TCL") < lvs.index('gds read "$GDS_FILE"')     # abstract defined first
    for script in ("macro_only_gds.py", "macro_overlap.py", "macro_lef_obs.py"):
        compile((FLOW / script).read_text(), script, "exec")


def test_macro_placement_has_a_fallback_the_project_can_override():
    hook = (FLOW / "orfs_hooks" / "macro_place_fallback.tcl").read_text()
    # the stock placer runs first and exactly as ORFS calls it; rows only on its error,
    # and if the rows do not fit either, the placer's own error is what the flow reports
    assert "rename rtl_macro_placer r2g_rtl_macro_placer_stock" in hook
    assert "catch { r2g_rtl_macro_placer_stock {*}$args } err" in hook and "error $err" in hook
    assert "setPlacementStatus FIRM" in hook and "setSoft" in hook and "MACRO_PLACE_HALO" in hook
    run = (FLOW / "run_orfs.sh").read_text()
    block = run[run.index("a second placement when rtl_macro_placer gives up"):]
    block = block[:block.index("unset _R2G_MPL_HOOK")]
    assert 'MACRO_PLACEMENT_TCL=' in block and "R2G_MACRO_PLACE" in block
    assert "export[[:space:]]+MACRO_PLACEMENT_TCL" in block and "ADDITIONAL_LEFS" in block


def test_magic_keeps_only_the_obstructions_on_the_supply_pin_layer(tmp_path):
    # Magic's LEF reader spent over an hour on the OBS of the 103 MB 128x256 SRAM LEF,
    # but dropping all of it joined the SRAM's VDD and VSS in extraction: the OBS on
    # the supply-pin layer (met3 on the sky130 SRAMs) must stay
    lef = tmp_path / "sram.lef"
    lef.write_text("VERSION 5.7 ;\nMACRO sram\n  CLASS BLOCK ;\n  SIZE 10 BY 10 ;\n"
                   "  PIN clk\n    DIRECTION INPUT ;\n    PORT\n      LAYER met2 ;\n        RECT 0 0 1 1 ;\n    END\n  END clk\n"
                   "  PIN vdd\n    USE POWER ;\n    PORT\n      LAYER met3 ;\n        RECT 2 2 3 3 ;\n    END\n  END vdd\n"
                   "  PIN gnd\n    USE GROUND ;\n    PORT\n      LAYER met3 ;\n        RECT 4 4 5 5 ;\n    END\n  END gnd\n"
                   "  OBS\n    LAYER met1 ;\n      RECT 0 0 9 9 ;\n    LAYER met3 ;\n      RECT 6 6 7 7 ;\n"
                   "    LAYER met2 ;\n      RECT 1 1 2 2 ;\n  END\n"
                   "END sram\nEND LIBRARY\n")
    plain = tmp_path / "plain.lef"
    plain.write_text("MACRO p\n  PIN a\n  END a\nEND p\n")
    unknown = tmp_path / "unknown.lef"          # no USE POWER/GROUND: OBS cannot be judged, kept whole
    unknown.write_text("MACRO u\n  PIN a\n  END a\n  OBS\n    LAYER met1 ;\n      RECT 0 0 1 1 ;\n  END\nEND u\n")
    out = M.lvs_lefs([lef, plain, unknown], tmp_path / "lvs")
    assert out == [str(tmp_path / "lvs" / "sram.lvs.lef"), str(plain), str(unknown)]
    text = Path(out[0]).read_text()
    assert "RECT 0 0 9 9" not in text and "RECT 1 1 2 2" not in text     # met1/met2 OBS dropped
    assert "OBS" in text and "RECT 6 6 7 7" in text                      # met3 OBS kept
    assert "PIN clk" in text and "RECT 0 0 1 1" in text and "SIZE 10 BY 10" in text and text.rstrip().endswith("END LIBRARY")
    assert M.lef_macros(Path(out[0])) == M.lef_macros(lef)
    lvs = (FLOW / "run_netgen_lvs.sh").read_text()
    assert '--lvs-lef-dir "$LVS_DIR/macro_lefs"' in lvs and 'd.get("lvs_lefs")' in lvs
