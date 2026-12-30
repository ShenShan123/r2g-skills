"""Clock handoff tests using GNU make and the normal shell wrapper, with no EDA."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from r2g_agent import project


FLOW = Path(__file__).resolve().parents[2] / "r2g-skills/signoff-loop/scripts/flow"
ABC = "ABC_CLOCK_PERIOD_IN_PS"


def _project(tmp_path, platform="asap7"):
    src = tmp_path / "src"
    src.mkdir()
    (src / "t.v").write_text("module t(input clk, output q); assign q = clk; endmodule\n")
    root = tmp_path / "proj"
    project.create(src, root, platform)
    return root


def _staged(root, platform="asap7", env_ps=None, flags=()):
    cfg, clock = (root / "constraints" / f for f in ("config.mk", "constraint.sdc"))
    saved = cfg.read_bytes(), clock.read_bytes()
    tmp = root / "copy.mk"
    shutil.copy(cfg, tmp)
    env = {"PATH": os.environ["PATH"], "R2G_SOURCE_ONLY": "1"}
    if env_ps is not None:
        env[ABC] = env_ps
    subprocess.run(["bash", "-c", 'source "$1"; _r2g_stage_abc_clock "$2" "$3" "$4"',
                    "bash", str(FLOW / "run_orfs.sh"), str(tmp), str(clock), platform],
                   env=env, check=True, timeout=10)
    assert saved == (cfg.read_bytes(), clock.read_bytes())
    # Test Make's assignment and command-line precedence, not just the generated text.
    command = ["make", "-s", "-f", str(tmp), "-f", "-", *flags, "clock"]
    return subprocess.run(command, env=env, input="clock:\n\t@echo '$(ABC_CLOCK_PERIOD_IN_PS)'\n",
                          capture_output=True, text=True, check=True, timeout=10).stdout.strip()


@pytest.mark.parametrize(("platform", "target"), [
    ("asap7", "1000"), ("nangate45", "2000"), ("sky130hd", "5000"), ("gf180", "10000"),
])
def test_platform_defaults_match_liberty_units(tmp_path, platform, target):
    assert _staged(_project(tmp_path, platform), platform) == target


def test_follows_resizing_and_branch_clock_edits(tmp_path):
    root = _project(tmp_path)
    stats, net = tmp_path / "synth_stat.txt", tmp_path / "net.v"
    stats.write_text("=== t ===\n   500  40.0   500  40.0 cells\n   Chip area for module '\\\\t': 40.000000\n")
    net.write_text("module t(clk, q);\n input clk;\n output q;\nendmodule\n")
    project.apply_sizing(root, stats, net)
    assert _staged(root) == "500"
    sdc = root / "constraints/constraint.sdc"
    sdc.write_text(sdc.read_text().replace("set _per 500", "set _per 262.45"))
    assert _staged(root) == "262.45"


@pytest.mark.parametrize(("top", "token", "expected"), [
    ("source", ".925", "925"), ("create_clock", "2.75e-1", "275"),
])
def test_project_names_do_not_look_like_sdc_commands(tmp_path, top, token, expected):
    root = _project(tmp_path, "nangate45")
    sdc = root / "constraints/constraint.sdc"
    sdc.write_text(sdc.read_text().replace("current_design t", f"current_design {top}")
                   .replace("set _per 2.0", "set\t_per " + token))
    assert _staged(root, "nangate45") == expected


@pytest.mark.parametrize(("cfg", "env_ps", "flags", "expected"), [
    ("", "600", (), "600"),
    ("", "", (), ""),
    ("export ABC_CLOCK_PERIOD_IN_PS = 8000", None, (), "8000"),
    ("export ABC_CLOCK_PERIOD_IN_PS ?= 123", None, (), "123"),
    ("override export ABC_CLOCK_PERIOD_IN_PS := 97.8", "200", (), "97.8"),
    ("", None, ("ABC_CLOCK_PERIOD_IN_PS=251",), "251"),
])
def test_preserves_explicit_controls(tmp_path, cfg, env_ps, flags, expected):
    root = _project(tmp_path)
    with (root / "constraints/config.mk").open("a") as out:
        out.write(cfg + "\n")
    assert _staged(root, env_ps=env_ps, flags=flags) == expected


@pytest.mark.parametrize("change", [
    "literal", "multiple", "duplicate", "expression", "units", "other_file", "other_platform",
    "nonpositive", "import", "generated",
])
def test_leaves_nonstandard_sdc_and_external_constraints_to_owner(tmp_path, change):
    root = _project(tmp_path)
    sdc = root / "constraints/constraint.sdc"
    text = sdc.read_text()
    if change == "literal":
        text = text.replace("-period $_per", "-period 33")
    if change == "multiple":
        text += "create_clock -period 66 clk2\n"
    if change == "duplicate":
        text += "set _per 33\n"
    if change == "expression":
        text = text.replace("set _per 1000", "set _per [expr {65 * 3}]")
    if change == "units":
        text = "set_units -time ns\n" + text
    if change == "nonpositive":
        text = text.replace("set _per 1000", "set _per 0")
    if change == "import":
        text += "source extra.sdc\n"
    if change == "generated":
        text += "create_generated_clock -name clk2 -divide_by 2 clk\n"
    if change == "other_file":
        with (root / "constraints/config.mk").open("a") as out:
            out.write("override export SDC_FILE = /external.sdc\n")
    sdc.write_text(text)
    assert _staged(root, "gf180" if change == "other_platform" else "asap7") == ""


def test_wrapper_stages_effective_ps_without_changing_input(tmp_path):
    root = _project(tmp_path, "nangate45")
    sdc, cfg = (root / "constraints" / f for f in ("constraint.sdc", "config.mk"))
    sdc.write_text(sdc.read_text().replace("set _per 2.0", "set _per 0.39501"))
    initial = cfg.read_bytes(), sdc.read_bytes()
    checkout = tmp_path / "fake_orfs"
    flow = checkout / "flow"
    (flow / "platforms/nangate45").mkdir(parents=True)
    (flow / "Makefile").write_text(
        'include $(DESIGN_CONFIG)\n'
        'clean_all:\n\t@true\n'
        'synth:\n\t@echo $(ABC_CLOCK_PERIOD_IN_PS) > result.txt\n')
    skill = tmp_path / "signoff-loop"
    shutil.copytree(FLOW, skill / "scripts/flow")
    (skill / "knowledge").mkdir()
    env = dict(PATH=os.environ["PATH"], HOME=str(tmp_path), ORFS_ROOT=str(checkout),
               R2G_IGNORE_ENV_LOCAL="1", R2G_LOCK_DIR=str(tmp_path), ORFS_STAGES="synth",
               R2G_JOURNAL_DB=str(tmp_path / "journal.sqlite"))
    rc = subprocess.run(["bash", str(skill / "scripts/flow/run_orfs.sh"), str(root), "nangate45"],
                        env=env, capture_output=True, text=True, timeout=30)
    assert rc.returncode == 0, rc.stdout + rc.stderr
    assert (flow / "result.txt").read_text().strip() == "395.01"
    assert initial == (cfg.read_bytes(), sdc.read_bytes())
