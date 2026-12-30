"""Use the same timing constraints on both sides of a signoff trial."""
from pathlib import Path
import sys

import pytest

import engineer_loop as el

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ab_treatment_isolation import TARGET, finish_and_judge, plan_gate_trials, row  # noqa: E402
from test_asap7_ab_registration import round_  # noqa: E402,F401


def _arm(root, sdc):
    constraints = root / "constraints"
    constraints.mkdir(parents=True)
    (constraints / "config.mk").write_text("export DESIGN_NAME = t\n")
    (constraints / "constraint.sdc").write_text(sdc)
    return str(root)


@pytest.mark.parametrize("clock", ["_per", "clk_period"])
@pytest.mark.parametrize("check", ["drc", "lvs", "route", "both"])
def test_signoff_pair_cannot_relax_tcl_clock(tmp_path, clock, check):
    sdc = (f"set {clock} 386.02\n"
           f"  create_clock -name core_clk -period ${clock} [lindex $cand 0]\n")
    a = _arm(tmp_path / "a", sdc)
    b = _arm(tmp_path / "b", sdc.replace("386.02", "700"))
    assert "SDC_PERIOD" in (el._arm_spec_mismatch(a, b, check) or "")
    assert el._arm_spec_mismatch(a, b, "timing") is None


def test_signoff_pair_cannot_loosen_another_clock(tmp_path):
    sdc = ("create_clock -period 100 main\n"
           "set aux 90\ncreate_clock -period [expr {$aux * 2}] aux\n")
    a = _arm(tmp_path / "a", sdc)
    b = _arm(tmp_path / "b", sdc.replace("aux 90", "aux 180"))
    same = _arm(tmp_path / "same", sdc)
    assert el._arm_spec_mismatch(a, same, "drc") is None
    assert el._arm_spec_mismatch(a, b, "drc")


@pytest.mark.parametrize(("side", "legacy"), [("A", False), ("B", True)])
def test_judge_rejects_relaxation_on_later_repeat(round_, side, legacy):
    conn, ledger, subjects = round_
    arms = plan_gate_trials(conn, ledger, subjects, repeats=2)
    changed = next(e for e in arms if e["arm"] == side and e["repeat"] == 1)
    for entry in arms:
        if legacy:
            entry.pop("check", None)
        period = 500 if entry == changed else 250
        path = Path(entry["project_path"])
        (path / "constraints/constraint.sdc").write_text(
            f"set _per {period}\ncreate_clock -name core_clk -period $_per [get_ports clk]\n")
        el._localize_arm_sdc(path)
    verdicts = finish_and_judge(conn, ledger, arms, lambda e: [row(e, TARGET)])
    assert sorted(v for v, _ in verdicts) == ["inconclusive", "win"]
    assert any("SDC_PERIOD" in reason for _, reason in verdicts)
