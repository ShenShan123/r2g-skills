"""Synthetic STA fixtures only. No EDA executable is invoked."""
import re
import pytest

from test_diagnosis33 import path
from test_pipeline33 import project, snapshot
from r2g_agent import (harness_closure37 as closure, harness_diagnosis33 as diag,
                       harness_timing36 as timing, harness_variants38 as variants)


def prepare(project, *, gate="NAND2x1", levels=9, **kwargs):
    text = path(cell=gate + "_ASAP7_75t_R", levels=levels, slack=-10, **kwargs)
    text = re.sub(r"\bu(\d+)/", r"_\1_/", text)
    text = text.replace("clock_driver/", "clkbuf_2_2__f_clk/").replace("capture/", "clkbuf_2_1__f_clk/")
    text += path("min")
    report = project / "backend/RUN_0/reports_orfs/6_finish.rpt"
    report.parent.mkdir(exist_ok=True)
    report.write_text(text)
    return dict(snapshot(), diagnosis=diag.diagnose(text), path_report=timing.digest(text))


def test_legalized_same_vt_nonadjacent_pair(project):
    parent = prepare(project)
    arms = variants.targeted(project, parent)
    assert set(arms) == {"path_v38_arc", "path_v38_pair"}
    assert arms == variants.targeted(project, parent)
    assert re.findall(r"findInst (\w+)", arms["path_v38_pair"]) == ["_0_", "_2_"]
    for arm, script in arms.items():
        assert script.count("NAND2x2_ASAP7_75t_R") == 2 * (1 if arm.endswith("_arc") else 2)
        assert script.count("R2G_ECO_BEGIN") == script.count("R2G_ECO_END") == 1
        assert script.count("detailed_placement\ncheck_placement -verbose") == 2
        assert "isDoNotTouch" in script and "isFixed" in script
        assert "create_clock" not in script and "set_clock" not in script


def test_no_duplicate_probe_of_r37_gate(project):
    parent = prepare(project, gate="AND4x1")
    old = closure.targeted(project, parent)
    new = variants.targeted(project, parent)
    assert len(old) == len(new) == 2
    assert set(old.values()).isdisjoint(new.values())
    assert "findInst _2_]" in new["path_v38_arc"]


def test_pair_and_skew_mutually_exclusive(project):
    parent = prepare(project, launch=12)
    assert parent["diagnosis"]["mechanism"] == "clock_skew"
    arms = variants.targeted(project, parent)
    assert set(arms) == {"path_v38_arc", "path_v38_skew"}
    text = arms["path_v38_skew"]
    assert text.count("swapMaster") == 2 and "BUFx4_ASAP7_75t_R" in text
    assert "findInst clkbuf_2_2__f_clk]" in text and "findInst clkbuf_2_1__f_clk]" not in text
    assert "repair_timing -hold" not in text


@pytest.mark.parametrize("args,mechanism", [
    (dict(width=16), "high_fanout"), (dict(wire=7), "interconnect"),
])
def test_load_probe_only_for_observed_loading(project, args, mechanism):
    parent = prepare(project, **args)
    assert parent["diagnosis"]["mechanism"] == mechanism
    arms = variants.targeted(project, parent)
    assert set(arms) == {"path_v38_load", "path_v38_arc"}
    assert "repair_design -slew_margin 8\ndetailed_placement\ncheck_placement" in arms["path_v38_load"]


@pytest.mark.parametrize("gate", ["DFFHQNx1", "HAxp5", "CKINVDCx10", "NAND2x1_ASAP7_75t_SL", "XOR2x2"])
def test_only_approved_rvt_substitutions(project, gate):
    parent = prepare(project, gate=gate)
    assert not variants.targeted(project, parent)


@pytest.mark.parametrize("leaf", ["_1_;exit", "[exit]", "_1_/x", "🌈", "_2_\n", "_" + "9"*17 + "_"])
def test_tcl_input_must_be_numeric_flat_leaf(leaf):
    pin = diag._Pin(1, 2., 3., 4., leaf + "/Y", "NAND2x1_ASAP7_75t_R")
    with pytest.raises(ValueError):
        variants._swap(pin)


@pytest.mark.parametrize("reason", ["hold", "deep", "drc", "endpoints", "no_report"])
def test_no_request_for_ineligible_parent(project, reason):
    p = prepare(project)
    if reason == "hold":
        p["metrics"].update(hold_wns=0)
    elif reason == "deep":
        p["metrics"].update(setup_wns=-81, setup_tns=-120)
    elif reason == "drc":
        p["metrics"].update(drc_violations=1, drc_rules={"x": 1})
    elif reason == "endpoints":
        p["metrics"].update(setup_violating_endpoints=65)
    else:
        del p["path_report"]
    assert variants.targeted(project, p) == {}


@pytest.mark.parametrize("field", ["setup_wns", "hold_wns", "diagnosis", "path_report", "run"])
def test_protected_report_identity(project, field):
    parent = prepare(project)
    if field == "diagnosis":
        parent[field]["mechanism"] = "clock_skew"
    elif field == "path_report":
        parent[field] = "f" * 64
    elif field == "run":
        parent[field] = "../RUN_0"
    else:
        parent["metrics"][field] += .1
    with pytest.raises(ValueError):
        variants.targeted(project, parent)


def test_refuse_linked_report_even_with_matching_digest(project):
    parent = prepare(project)
    rpt = project / "backend/RUN_0/reports_orfs/6_finish.rpt"
    saved = rpt.rename(rpt.with_name("original.rpt"))
    rpt.symlink_to(saved)
    with pytest.raises(ValueError, match="linked"):
        variants.targeted(project, parent)


def test_unresolved_path_does_not_generate_a_probe(project):
    parent = prepare(project)
    rpt = project / "backend/RUN_0/reports_orfs/6_finish.rpt"
    text = rpt.read_text().replace("Fanout", "Load")
    rpt.write_text(text)
    parent.update(diagnosis=diag.diagnose(text), path_report=timing.digest(text))
    assert not variants.targeted(project, parent)


def test_catalogue_pinout():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    cdl = root / "r2g-skills/signoff-loop/assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl"
    cells = dict(re.findall(r"^\.SUBCKT (\S+) (.+)$", cdl.read_text(), re.M))
    for source, target in variants._UP.items():
        assert cells[source].split() == cells[target].split()
        assert source.partition("x")[0] == target.partition("x")[0]
        assert source.endswith("_ASAP7_75t_R") and target.endswith("_ASAP7_75t_R")
