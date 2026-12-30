"""Structural clock guard. No EDA tools or live projects are required."""
from hashlib import sha256
import os
from pathlib import Path

import pytest

from r2g_agent import harness_clock62 as clock


SDC = """# Created by write_sdc
current_design unit
create_clock -name core_clk -period 125.0000 [get_ports {clk_sys}]
set_clock_uncertainty -setup 6.2500 core_clk
set_clock_uncertainty -hold 20.0000 core_clk
set_propagated_clock [get_clocks {core_clk}]
set_input_delay 18.7500 -clock [get_clocks {core_clk}] -add_delay [get_ports {i[0]}]
set_output_delay 18.7500 -clock [get_clocks {core_clk}] -add_delay [get_ports {o}]
"""
MAX = """Path Group: core_clk
Path Type: max
  0.00   0.00 clock core_clk (rise edge)
  0.00   0.00 clock source latency
 125.00 125.00 clock core_clk (rise edge)
"""
MIN = MAX.replace("max", "min").replace("125.00", "0.00")
FALL = """Path Group: core_clk
Path Type: max
  62.50  62.50 clock core_clk (fall edge)
 187.50 187.50 clock core_clk (fall edge)
"""


def case(tmp_path, sdc=SDC, report=MAX+MIN):
    run = tmp_path / "RUN_case"
    (run / "results").mkdir(parents=True)
    (run / "reports_orfs").mkdir()
    (run / "results/6_final.sdc").write_bytes(sdc.encode())
    (run / "reports_orfs/6_finish.rpt").write_bytes(report.encode())
    snap = dict(run=run.name, applied=sha256(sdc.encode()).hexdigest(),
                path_report=sha256(report.encode()).hexdigest())
    proof = dict(run=run.name, edges_ps=[0., 125.])
    return run, snap, proof


def test_rise(tmp_path):
    assert clock.validate(*case(tmp_path), 125., "unit") == dict(
        run="RUN_case", period_ps=125., paths=2, clock_port="clk_sys")


def test_fall(tmp_path):
    run, snap, proof = case(tmp_path, report=FALL)
    proof.update(fall_edges_ps=[62.5,187.5], clock_port="clk_sys", applied=snap["applied"])
    assert clock.validate(run, snap, proof, 125., "unit")["paths"] == 1
    for key, bad in (("clock_port", "wrong"), ("applied", "0"*64), ("fall_edges_ps", [62.5])):
        with pytest.raises(ValueError):
            clock.validate(run, snap, {**proof, key:bad}, 125., "unit")


@pytest.mark.parametrize("sdc", [
    SDC.replace("125.0000", "125.0001"), SDC.replace("unit", "unit2"),
    SDC.replace("clk_sys", "clk_sys clk2"), SDC.replace("[get_ports {clk_sys}]", ""),
    SDC.replace("core_clk", "virtual_clk"), SDC.replace("create_clock", "create_generated_clock"),
    SDC.replace("-period", "-waveform {0 60} -period"), SDC + SDC.splitlines()[2] + "\n",
    SDC + "  create_clock -name extra -period 125.0000 [get_ports {aux}]\n",
    SDC + "create_generated_clock -divide_by 2 -source [get_ports clk_sys] [get_pins q]\n",
    SDC + "set_false_path -through foo\n", SDC + "source extra.tcl\n",
    SDC.replace("current_design", "# swallowed\\\ncurrent_design"),
    SDC.replace("set_propagated_clock", "# set_propagated_clock"),
    SDC.replace("clk_sys}]", "clk_sys}]; source extra.tcl"),
])
def test_rise_cannot_bypass_applied_clock(tmp_path, sdc):
    with pytest.raises(ValueError):
        clock.validate(*case(tmp_path, sdc=sdc), 125., "unit")


@pytest.mark.parametrize("rpt", [
    MIN, "125.00 125.00 clock core_clk (rise edge)\n",
    MAX + "250.00 250.00 clock core_clk (rise edge)\n",
    MAX + "0.00 0.00 clock aux (riseX edge)\n",
    MAX + MIN.replace("clock core_clk", "clock aux"),
    MAX + MIN.replace("Path Group: core_clk", "Path Group: aux"),
    MAX.replace("125.00", "125.01", 1), MAX.replace("125.00", "250.00"),
    MAX.replace("0.00", "1.00"), MAX.replace("Path Type: max", ""), MAX + FALL,
    MAX.split(" 125.00")[0] + MIN, MAX + FALL.replace("187.50", "187.51"),
])
def test_partial_or_foreign_paths(tmp_path, rpt):
    with pytest.raises(ValueError):
        clock.validate(*case(tmp_path, report=rpt), 125., "unit")


@pytest.mark.parametrize("bad", [
    {"edges_ps":[125.]}, {"edges_ps":[0.,125.,250.]}, {"edges_ps":[False,125.]},
    {"edges_ps":[0.,250.]}, {"fall_edges_ps":[62.5,187.5]}, {"run":"RUN_previous"},
])
def test_receipt_mismatch(tmp_path, bad):
    run, snap, proof = case(tmp_path)
    with pytest.raises(ValueError):
        clock.validate(run, snap, {**proof, **bad}, 125., "unit")


@pytest.mark.parametrize("key", ["path_report", "applied"])
def test_changed_artifact(tmp_path, key):
    run, snap, proof = case(tmp_path)
    snap[key] = "0"*64
    with pytest.raises(ValueError, match="artifact mismatch"):
        clock.validate(run, snap, proof, 125., "unit")


def test_exported_clocks():
    root = os.getenv("R2G_CLOCK62_EVIDENCE")
    if not root:
        pytest.skip("set R2G_CLOCK62_EVIDENCE to the exported round 62 directory")
    rows = clock.verify_ordinary(Path(root))
    assert [(r["tag"], r["label"], r["period_ps"], r["paths"]) for r in rows] == [
        (tag, label, ps, 5) for tag, ps in (("X10004",819.55), ("C03551",386.02))
        for label in ("initial","kept")]
    assert [r["supplemental_digest"] for r in rows] == [True,False,False,False]


def reset_path(kind, path):
    return ("(" + kind + " check against rising-edge clock core_clk)\n" +
            path.replace("Path Group: core_clk", "Path Group: asynchronous"))


def test_reset_checks_on_same_clock_are_separate_path_groups(tmp_path):
    report = reset_path("removal", MIN) + MAX + reset_path("recovery", MAX)
    assert clock.validate(*case(tmp_path, report=report), 125., "unit")["paths"] == 3


@pytest.mark.parametrize("bad", [
    reset_path("recovery", MAX),
    MAX + reset_path("removal", MAX),
    MAX + reset_path("recovery", MIN),
    MAX + reset_path("recovery", MAX).replace("clock core_clk)", "clock aux)"),
    MAX + reset_path("recovery", MAX).replace("125.00", "126.00"),
    MAX + reset_path("recovery", MAX).replace("rise edge", "fall edge"),
    MAX + reset_path("recovery", MAX).replace("rising-edge", "falling-edge"),
    MAX + reset_path("other", MAX),
    MAX + MAX.replace("Path Group: core_clk", "Path Group: asynchronous"),
])
def test_reset_does_not_allow_unsupported_timing_evidence(tmp_path, bad):
    with pytest.raises(ValueError):
        clock.validate(*case(tmp_path, report=bad), 125., "unit")


@pytest.mark.parametrize("kind,path", [("removal", MIN), ("recovery", MAX)])
def test_compact_reset_endpoint(tmp_path, kind, path):
    report = "Endpoint: xm3[0]$_DFFE_PN0P_ " + reset_path(kind, path) + MAX
    assert clock.validate(*case(tmp_path, report=report), 125., "unit")["paths"] == 2


@pytest.mark.parametrize("prefix", ["Startpoint: a ", "Endpoint: ", "Endpoint: a b ",
                                     "Endpoint: a (clock aux) ", "bad Endpoint: a "])
def test_invalid_reset_endpoint(tmp_path, prefix):
    with pytest.raises(ValueError, match="unbound asynchronous"):
        clock.validate(*case(tmp_path, report=prefix+reset_path("removal", MIN)+MAX), 125., "unit")


def test_c03376_physical_clock_report(tmp_path):
    root = os.getenv("R2G_EXPERIMENT63")
    if not root:
        pytest.skip("needs the original C03376 development report")
    import json
    d = Path(root)/"readings/C03376/base"
    b = json.loads((d/"result.json").read_bytes())
    assert b["status"] == "failed" and b["error"] == "unbound asynchronous check"
    run = tmp_path/b["signed"]["run"]
    for rel in ("results/6_final.sdc", "reports_orfs/6_finish.rpt"):
        (run/rel).parent.mkdir(parents=True)
        (run/rel).write_bytes((d/"raw"/rel).read_bytes())
    result = clock.validate(run, b["parent"], b["signed"], b["clock"], b["top"])
    assert result["paths"] == 8 and result["period_ps"] == 692.31


def test_reject_c03149_inverted_clock_annotation(tmp_path):
    root = os.getenv("R2G_EXPERIMENT63")
    if not root or not (Path(root)/"readings/C03149/base/result.json").is_file():
        pytest.skip("needs the original C03149 development report")
    import json
    d = Path(root)/"readings/C03149/base"
    b = json.loads((d/"result.json").read_bytes())
    assert b["status"] == "failed" and b["error"] == "unbound asynchronous check"
    run = tmp_path/b["signed"]["run"]
    for rel in ("results/6_final.sdc", "reports_orfs/6_finish.rpt"):
        (run/rel).parent.mkdir(parents=True)
        (run/rel).write_bytes((d/"raw"/rel).read_bytes())
    with pytest.raises(ValueError, match="unbound asynchronous check"):
        clock.validate(run, b["parent"], b["signed"], b["clock"], b["top"])
