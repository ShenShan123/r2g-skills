"""No KLayout/ORFS. Fixture contains three repeated markers and one SRAM."""
import copy
import pytest
from r2g_agent import gf180_cell37 as co


CELL = "gf180mcu_fd_sc_mcu9t5v0__aoi221_2"
CFG = "export PLATFORM = gf180\nexport DIE_AREA = 0 0 100 100\n"
BASE = "export DONT_USE_CELLS = *_1\n"


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    for key in ("R2G_REPAIR_ACTION_POLICY_FILE", "DONT_USE_CELLS"):
        monkeypatch.delenv(key, raising=False)
    lef, report, design = [tmp_path/key for key in ("c.lef", "merged.lyrdb", "6_final.def")]
    lef.write_text("".join(f"MACRO {name}\n  SIZE 10 BY 5 ;\nEND {name}\n" for name in (CELL, "sram")))
    design.write_text("DESIGN cpu ;\nUNITS DISTANCE MICRONS 2000 ;\nCOMPONENTS 4 ;\n" +
                      "".join(f" - x{i} {CELL} + PLACED ( 0 {i*10000} ) FS ;\n" for i in range(3)) +
                      " - ram sram + FIXED ( 100000 0 ) N ;\nEND COMPONENTS\n")
    report.write_text("<report-database><top-cell>cpu</top-cell><items>" + "".join(
        f"<item><category>'CO.6a'</category><cell>cpu</cell><values><value>edge-pair: "
        f"(1,{i};1,{i+1})/(1.05,{i};1.05,{i+1})</value></values></item>" for i in (1,6,11))
        + "</items></report-database>")
    return co.locate(report, design, [lef], "cpu")


def test_trial_exclusion_preserves_defaults(evidence):
    plan = co.proposal(evidence)
    assert plan['instances'] == 3 and plan['master'] == CELL
    assert co.trial_config(CFG, BASE, evidence) == CFG + "\noverride export DONT_USE_CELLS = *_1 " + CELL + " " + CELL[:-1] + "4\n"


@pytest.mark.parametrize("case", ["pin", "overlap", "wrong", "offset", "repeat", "bad_id", "control", "configured", "default"])
def test_no_inference_on_ambiguous_or_protected_input(evidence, monkeypatch, case):
    m = evidence['markers'][0]
    hit = m['locations'][0]
    config, defaults = CFG, BASE
    if case == "pin":m['points'][0]=0
    if case == "overlap":m['locations'].append(copy.deepcopy(hit))
    if case == "wrong":m['category']="'M1'"
    if case == "offset":m['points'][0]+=0.5
    if case == "repeat":hit['instance']="x2"
    if case == "bad_id":hit['cell']="foo$(bar)"
    if case == "control":monkeypatch.setenv("R2G_REPAIR_ACTION_POLICY_FILE","policy")
    if case == "configured":config+="export DONT_USE_CELLS = a\n"
    if case == "default":defaults+="export DONT_USE_CELLS = b\n"
    with pytest.raises(ValueError):
        co.trial_config(config,defaults,evidence)
