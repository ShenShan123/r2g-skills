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
