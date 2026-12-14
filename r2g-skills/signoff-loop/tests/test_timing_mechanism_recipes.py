"""Mechanism-gated setup recipes (2026-12-08 ASAP7 timing study): drop_adder_map and
asap7_vt_swap_lvt, the worst-path evidence that gates them, the asap7 ps tiering in
check_timing, and the multi-VT LVS source in calibre_signoff.

Every positive case is paired with the corruption that must flip it."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import diagnose_signoff_fix as dsf

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts" / "flow"))

RPT = """==========================================================================
finish report_checks -path_delay max
--------------------------------------------------------------------------
Startpoint: idx[1]$_SDFFE_PP0P_
            (rising edge-triggered flip-flop clocked by core_clk)
Endpoint: addr[15] (output port clocked by core_clk)
Path Group: core_clk
Path Type: max

Fanout     Cap    Slew   Delay    Time   Description
-----------------------------------------------------------------------------
                  2.14    0.68    0.68 ^ clkbuf_0_clk/A (BUFx8_ASAP7_75t_R)
     2    3.24    7.97   15.14   15.82 ^ clkbuf_0_clk/Y (BUFx8_ASAP7_75t_R)
                 12.64    1.62   66.30 ^ idx[1]$_SDFFE_PP0P_/CLK (DFFHQNx1_ASAP7_75t_R)
     2    1.87   19.94   39.71  106.02 v idx[1]$_SDFFE_PP0P_/QN (DFFHQNx1_ASAP7_75t_R)
                 19.95    0.11  106.13 v _4374_/A (HAxp5_ASAP7_75t_R)
     2    3.57   41.67   25.95  132.08 ^ _4374_/CON (HAxp5_ASAP7_75t_R)
     1    1.09   22.27   14.46  146.54 v _4374_/SN (HAxp5_ASAP7_75t_R)
                 12.67    0.27  174.73 v _4342_/A (FAx1_ASAP7_75t_R)
     2    1.60   42.14   20.63  195.36 ^ _4342_/CON (FAx1_ASAP7_75t_R)
                 16.62    0.09  208.78 v _2596_/A2 (AO21x1_ASAP7_75t_R)
     1    1.09    9.25   17.69  226.47 v _2596_/Y (AO21x1_ASAP7_75t_R)
                                226.47   data arrival time
                                -31.52   slack (VIOLATED)

==========================================================================
finish report_checks -path_delay max reg to reg
--------------------------------------------------------------------------
Startpoint: other_reg
     2    1.60   42.14   20.63  195.36 ^ _9999_/CON (MAJx2_ASAP7_75t_R)
"""

ADDERS = {"HAxp5_ASAP7_75t_R", "FAx1_ASAP7_75t_R"}
MISS = {"tier": "severe", "wns_ns": -31.5, "clock_period_ns": 446.1}


def _project(tmp_path, rpt=RPT):
    run = tmp_path / "backend" / "RUN_1" / "reports_orfs"
    run.mkdir(parents=True)
    (run / "6_finish.rpt").write_text(rpt)
    return tmp_path


def _plan(cfg, tcheck, route="clean"):
    return dsf.build_plan({}, {}, cfg, check="timing", tcheck=tcheck,
                          route={"status": route})


def _ids(plan):
    return [s["id"] for s in plan["strategies"]]


# ------------------------------------------------------------------ path evidence

def test_critical_path_evidence_reads_only_the_worst_path(tmp_path):
    ev = dsf._critical_path_evidence(_project(tmp_path))
    assert ev["startpoint"] == "idx[1]$_SDFFE_PP0P_"
    assert ev["endpoint"] == "addr[15]"
    # one entry per instance, in path order; the reg-to-reg section's MAJx2 is not read
    assert ev["masters"] == ["BUFx8_ASAP7_75t_R", "DFFHQNx1_ASAP7_75t_R", "HAxp5_ASAP7_75t_R",
                             "FAx1_ASAP7_75t_R", "AO21x1_ASAP7_75t_R"]


def test_netlist_master_counts_reads_the_latest_final_netlist(tmp_path):
    res = tmp_path / "backend" / "RUN_1" / "results"
    res.mkdir(parents=True)
    (res / "6_final.v").write_text(
        "module top (a, y);\n input a;\n output y;\n wire n1;\n"
        " HAxp5_ASAP7_75t_R _1_ (.A(a), .B(n1), .CON(y));\n"
        " HAxp5_ASAP7_75t_R _2_ (.A(a), .B(n1), .CON(y));\n"
        " INVx1_ASAP7_75t_R _3_ (.A(a), .Y(n1));\nendmodule\n")
    assert dsf._netlist_master_counts(tmp_path) == {"HAxp5_ASAP7_75t_R": 2, "INVx1_ASAP7_75t_R": 1}
    assert dsf._netlist_master_counts(tmp_path / "nothing") is None


def test_critical_path_evidence_absent_without_report(tmp_path):
    assert dsf._critical_path_evidence(tmp_path) is None
    assert dsf._critical_path_evidence(_project(tmp_path, rpt="no paths here\n")) is None


# ------------------------------------------------------------------ drop_adder_map

def _adder_tcheck(masters=("DFFHQNx1_ASAP7_75t_R", "HAxp5_ASAP7_75t_R"),
                  netlist=(("HAxp5_ASAP7_75t_R", 12), ("NAND2x1_ASAP7_75t_R", 300))):
    return dict(MISS, critical_path={"masters": list(masters), "report": "r"},
                netlist_masters=dict(netlist))


def test_drop_adder_map_offered_when_an_adder_cell_is_on_the_worst_path(monkeypatch):
    monkeypatch.setattr(dsf, "_platform_adder_masters", lambda p: ADDERS)
    plan = _plan({"PLATFORM": "asap7"}, _adder_tcheck())
    s = next(s for s in plan["strategies"] if s["id"] == "drop_adder_map")
    assert s["config_edits"] == {"ADDER_MAP_FILE": ""}
    assert s["rerun_from"] == "synth" and s["requires_ab_promotion"] is True
    assert s["timing_path_evidence"]["adder_cells_on_path"] == ["HAxp5_ASAP7_75t_R"]
    assert s["timing_path_evidence"]["adder_cells_in_netlist"] == {"HAxp5_ASAP7_75t_R": 12}


def test_drop_adder_map_offered_when_adders_are_near_critical_not_on_the_worst_path(monkeypatch):
    """fp_add_sub_top_2 / jt49: the worst path is a reset path, the adder chains are not on it,
    and dropping the map still recovered 72-79 % of the deficit."""
    monkeypatch.setattr(dsf, "_platform_adder_masters", lambda p: ADDERS)
    t = _adder_tcheck(masters=("DFFASRHQNx1_ASAP7_75t_R", "BUFx8_ASAP7_75t_R"))
    s = next(s for s in _plan({"PLATFORM": "asap7"}, t)["strategies"] if s["id"] == "drop_adder_map")
    assert s["timing_path_evidence"]["adder_cells_on_path"] == []
    assert not s["sdc_edits"]                       # never touches the clock


@pytest.mark.parametrize("cfg,tcheck,route", [
    # no adder-map cell anywhere in the netlist: the rerun would be identical
    ({"PLATFORM": "asap7"}, _adder_tcheck(netlist=(("NAND2x1_ASAP7_75t_R", 300),)), "clean"),
    ({"PLATFORM": "asap7", "ADDER_MAP_FILE": ""}, _adder_tcheck(), "clean"),     # already applied
    ({"PLATFORM": "asap7"}, dict(_adder_tcheck(), wns_ns=0.4, tier="clean"), "clean"),
    ({"PLATFORM": "asap7"}, _adder_tcheck(), "fail"),                           # routing dirty
    ({"PLATFORM": "asap7"}, MISS, "clean"),                                     # no netlist evidence
])
def test_drop_adder_map_withheld_without_its_mechanism(monkeypatch, cfg, tcheck, route):
    monkeypatch.setattr(dsf, "_platform_adder_masters", lambda p: ADDERS)
    assert "drop_adder_map" not in _ids(_plan(cfg, tcheck, route))


def test_drop_adder_map_withheld_on_a_platform_without_an_adder_map(monkeypatch):
    monkeypatch.setattr(dsf, "_platform_adder_masters", lambda p: set())
    assert "drop_adder_map" not in _ids(_plan({"PLATFORM": "ihp-sg13g2"}, _adder_tcheck()))


def test_drop_adder_map_is_not_live_before_promotion(monkeypatch):
    monkeypatch.setattr(dsf, "_platform_adder_masters", lambda p: ADDERS)
    plan = _plan({"PLATFORM": "asap7"}, _adder_tcheck())
    s = next(s for s in plan["strategies"] if s["id"] == "drop_adder_map")
    assert not dsf._lifecycle_allows_auto_apply(dict(plan, lifecycle={}), s)


def test_platform_adder_masters_reads_the_real_platform_maps():
    if not dsf._find_flow_dir():
        pytest.skip("no ORFS checkout")
    assert {"HAxp5_ASAP7_75t_R", "FAx1_ASAP7_75t_R"} <= dsf._platform_adder_masters("asap7")
    assert {"FA_X1", "HA_X1"} <= dsf._platform_adder_masters("nangate45")
    assert any("addf" in m for m in dsf._platform_adder_masters("gf180"))
    assert dsf._platform_adder_masters("no_such_platform") == set()


def test_empty_adder_map_edit_lands_and_is_seen_as_applied():
    text = dsf.apply_edits("export PLATFORM = asap7\n", {"ADDER_MAP_FILE": ""})
    cfg = dsf.parse_config(text)
    assert cfg["ADDER_MAP_FILE"] == ""
    assert dsf._applied(cfg, {"ADDER_MAP_FILE": ""})


# ------------------------------------------------------------------ asap7_vt_swap_lvt

def _asap7_cfg(**kw):
    return dict({"PLATFORM": "asap7", "SC_LEF": dsf.ASAP7_SIDE_SAFE_SC_LEF}, **kw)


def test_vt_swap_offered_on_asap7_side_safe_rvt():
    plan = _plan(_asap7_cfg(), MISS)
    s = next(s for s in plan["strategies"] if s["id"] == "asap7_vt_swap_lvt")
    e = s["config_edits"]
    # synthesis stays RVT: the value is expanded lazily, per make goal
    assert e["ASAP7_USE_VT"] == "$(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)"
    assert e["ADDITIONAL_LEFS"].split() == [dsf.ASAP7_LVT_SIDE_SAFE_SC_LEF]
    assert s["override_appended_keys"] == ["ADDITIONAL_LEFS"]
    assert s["requires_ab_promotion"] is True and s["rerun_from"] == "synth"
    assert Path(dsf.ASAP7_LVT_SIDE_SAFE_SC_LEF).is_file() and Path(dsf.ASAP7_LVT_LVS_CDL).is_file()


def test_vt_swap_keeps_existing_additional_lefs():
    s = next(s for s in _plan(_asap7_cfg(ADDITIONAL_LEFS="/x/macro.lef"), MISS)["strategies"]
             if s["id"] == "asap7_vt_swap_lvt")
    assert s["config_edits"]["ADDITIONAL_LEFS"].split() == ["/x/macro.lef", dsf.ASAP7_LVT_SIDE_SAFE_SC_LEF]


@pytest.mark.parametrize("cfg,route", [
    (_asap7_cfg(ASAP7_USE_VT="RVT LVT"), "clean"),                    # VT already chosen
    (_asap7_cfg(SC_LEF="/p/asap7sc7p5t_R_edge_pin_window.lef"), "clean"),  # no LVT twin for it
    ({"PLATFORM": "nangate45", "SC_LEF": dsf.ASAP7_SIDE_SAFE_SC_LEF}, "clean"),
    (_asap7_cfg(), "fail"),
])
def test_vt_swap_withheld_outside_its_preconditions(cfg, route):
    assert "asap7_vt_swap_lvt" not in _ids(_plan(cfg, MISS, route))


def test_vt_swap_make_expression_reads_rvt_only_in_the_yosys_submake(tmp_path):
    """The lazily expanded value must give RVT to `do-yosys*` goals and RVT LVT elsewhere,
    also when the parent make exports its own expansion into the sub-make's environment."""
    v = "$(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)"
    mk = tmp_path / "Makefile"
    mk.write_text(f"export ASAP7_USE_VT = {v}\n"
                  "VT_LIST = $(if $(strip $(ASAP7_USE_VT)), $(ASAP7_USE_VT), RVT)\n"
                  "synth:\n\t@echo parent=$(VT_LIST); $(MAKE) -s --no-print-directory do-yosys\n"
                  "do-yosys do-yosys-canonicalize:\n\t@echo sub=$(VT_LIST)\n")
    out = subprocess.run(["make", "-s", "-C", str(tmp_path), "synth"], capture_output=True,
                         text=True, check=True).stdout.split()
    assert out == ["parent=", "RVT", "LVT", "sub=", "RVT"]
    out = subprocess.run(["make", "-s", "-C", str(tmp_path), "do-yosys-canonicalize"],
                         capture_output=True, text=True, check=True).stdout.split()
    assert out == ["sub=", "RVT"]


def test_vt_swap_apply_overrides_the_appended_lef_key(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    (proj / "reports").mkdir(parents=True)
    (proj / "constraints").mkdir(parents=True)
    (proj / "reports" / "timing_check.json").write_text(json.dumps(MISS))
    (proj / "reports" / "route.json").write_text('{"status": "clean"}')
    (proj / "constraints" / "config.mk").write_text(
        f"export DESIGN_NAME = t\nexport PLATFORM = asap7\nexport SC_LEF = {dsf.ASAP7_SIDE_SAFE_SC_LEF}\n")
    monkeypatch.setattr(dsf, "platform_assigned_keys", lambda plat: set())
    def promoted(plan, *a, **k):     # as after winning its A/B trials
        for st in plan["strategies"]:
            st["lifecycle_status"] = "promoted"
        plan["lifecycle_gate_ok"] = True
        return plan
    monkeypatch.setattr(dsf, "_annotate_live_gates", promoted)
    rc = dsf.main([str(proj), "--check", "timing", "--apply", "asap7_vt_swap_lvt"])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["status"] == "applied" and rc == 0, out
    text = (proj / "constraints" / "config.mk").read_text()
    assert f"override export ADDITIONAL_LEFS = {dsf.ASAP7_LVT_SIDE_SAFE_SC_LEF}" in text
    assert "\nexport ASAP7_USE_VT = $(if $(filter do-yosys%" in text


# ------------------------------------------------------------------ check_timing units

def _tier(tmp_path, platform, wns, tns):
    proj = tmp_path / platform
    (proj / "reports").mkdir(parents=True)
    (proj / "constraints").mkdir(parents=True)
    (proj / "constraints" / "config.mk").write_text(f"export PLATFORM = {platform}\n")
    (proj / "reports" / "ppa.json").write_text(json.dumps(
        {"summary": {"timing": {"setup_wns": wns, "setup_tns": tns}}}))
    subprocess.run([sys.executable, str(SKILL / "scripts" / "reports" / "check_timing.py"), str(proj)],
                   capture_output=True, text=True)
    return json.loads((proj / "reports" / "timing_check.json").read_text())


def test_asap7_ps_slack_is_tiered_in_ns(tmp_path):
    r = _tier(tmp_path, "asap7", -31.5, -1790.0)       # -31.5 ps, -1.79 ns
    assert r["tier"] == "minor" and r["time_unit_ns"] == 0.001
    assert r["thresholds"]["wns_moderate"] == pytest.approx(-2000.0)
    r = _tier(tmp_path / "b", "asap7", -6000.0, -50.0)  # -6 ns
    assert r["wns_tier"] == "severe"


def test_ns_platforms_tier_unchanged(tmp_path):
    r = _tier(tmp_path, "nangate45", -31.5, -1790.0)
    assert r["tier"] == "severe" and r["time_unit_ns"] == 1.0
    assert r["thresholds"] == {"wns_moderate": -2.0, "wns_severe": -5.0,
                               "tns_moderate": -10.0, "tns_severe": -100.0}


# ------------------------------------------------------------------ multi-VT LVS source

def _fake_write_cdl(masters_seen, body):
    def run(cmd, cwd, log, timeout, env):
        tcl = Path(cmd[-1]).read_text()
        masters_seen.append(tcl.split("-masters {")[1].split("}")[0])
        Path(tcl.rsplit("{", 1)[1].split("}")[0]).write_text(body)
        return 0
    return run


@pytest.mark.parametrize("body,used", [
    (".SUBCKT top a\nX1 a n INVx1_ASAP7_75t_R\n.ENDS\n", []),
    (".SUBCKT top a\nX1 a n INVx1_ASAP7_75t_R\nX2 n b BUFx2_ASAP7_75t_L\n.ENDS\n", ["L"]),
    (".SUBCKT top a\nX2 n b BUFx2_ASAP7_75t_SL\n.ENDS\n", ["SL"]),
])
def test_lvs_source_adds_only_the_vt_libraries_the_layout_uses(tmp_path, monkeypatch, body, used):
    import calibre_signoff as cs
    import platform_capability as pc
    seen = []
    monkeypatch.setattr(cs, "run", _fake_write_cdl(seen, body))
    cells = pc.ASAP7_ASSETS / "asap7sc7p5t_R_lvs_cells.cdl"
    info = cs.write_source("openroad", tmp_path / "x.odb", cells, tmp_path)
    src = (tmp_path / "source.cdl").read_text()
    # write_cdl always sees every VT's port order
    assert Path(seen[0]).name == "masters_all_vt.cdl"
    assert src.startswith(cells.read_text())
    assert sorted(info.get("vt_cell_libraries_sha256", {})) == used
    for vt in ("L", "SL"):
        assert (f".SUBCKT INVx1_ASAP7_75t_{vt} " in src) == (vt in used)
    if not used:   # RVT-only: exactly the pre-2026-12-08 source
        assert src == cells.read_text() + "\n" + body


def test_operator_cell_library_is_used_as_is(tmp_path, monkeypatch):
    import calibre_signoff as cs
    seen = []
    monkeypatch.setattr(cs, "run", _fake_write_cdl(seen, "X2 n b BUFx2_ASAP7_75t_L\n"))
    own = tmp_path / "mine.cdl"
    own.write_text(".SUBCKT BUFx2_ASAP7_75t_L A Y VDD VSS\n.ENDS\n")
    info = cs.write_source("openroad", tmp_path / "x.odb", own, tmp_path)
    assert seen == [str(own)] and "vt_cell_libraries_sha256" not in info
