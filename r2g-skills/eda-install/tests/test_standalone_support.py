"""Exercise the copied skill with an isolated ORFS fixture and stub rule installers."""
from pathlib import Path
import json
import os
import shutil
import subprocess

import pytest

from test_platform_rules_failclosed import _mk_nangate45


EDA = Path(__file__).resolve().parents[1]
REPO = EDA.parents[1]
RULES = "scripts/setup/install_platform_rules.sh"
CAP = "r2g-skills/signoff-loop/scripts/flow/platform_capability.py"


def _tools(folder, tag):
    folder.mkdir(parents=True, exist_ok=True)
    for rule in ("lvs", "drc", "antenna"):
        (folder / f"install_nangate45_{rule}.sh").write_text(f"echo {tag}-{rule}\n")
    (folder / "patch_sky130hs_lyt.py").write_text("pass\n")


@pytest.fixture
def standalone(tmp_path):
    skill = tmp_path / "test home" / ".codex/skills/eda-install"
    shutil.copytree(EDA / "scripts", skill / "scripts")
    shutil.copyfile(EDA / "bootstrap.sh", skill / "bootstrap.sh")
    (skill / "references").mkdir()
    support = skill / "_support"
    paths = (EDA / "references/standalone-support.txt").read_text().splitlines()
    assert paths and len(set(paths)) == len(paths)
    for path in paths:
        assert path.startswith(("tools/", "r2g-skills/signoff-loop/"))
        assert ".." not in Path(path).parts and not path.endswith("/SKILL.md")
        target = support / path
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(REPO / path, target)

    _tools(support / "tools", "bundled")
    _tools(skill.parents[1] / "tools", "unrelated")
    orfs = tmp_path / "orfs"
    _mk_nangate45(orfs / "flow")
    (orfs / "flow/Makefile").write_text("# fake ORFS\n")
    detect = tmp_path / "detect"
    detect.write_text(f"ORFS_ROOT={orfs}\n")
    return skill, orfs, detect


def _run(standalone, script, *args, **extra):
    skill, orfs, _ = standalone
    env = dict(PATH=os.environ["PATH"], HOME=str(skill.parents[2]), USER="test",
               ORFS_ROOT=str(orfs), FLOW_DIR=str(orfs / "flow"), NUM_CORES="1",
               R2G_IGNORE_ENV_LOCAL="1", PYTHONDONTWRITEBYTECODE="1",
               R2G_STRICT_PLATFORMS="nangate45", **extra)
    return subprocess.run(["bash", str(skill / script), *args], env=env, cwd=orfs,
                          capture_output=True, text=True, timeout=40)


def test_copied_support_in_plan_check_and_strict_setup(standalone):
    skill, _, detect = standalone
    plan = _run(standalone, "bootstrap.sh", "--plan-from", str(detect), "--tiers", "platform_rules")
    assert plan.returncode == 0 and "strict-signoff capable: nangate45" in plan.stdout
    check = _run(standalone, "scripts/flow/check_env.sh")
    # The fixture supplies a platform, not the entire EDA toolchain.
    assert "STRICT-READY" in check.stdout, check.stdout
    result = _run(standalone, RULES)
    assert result.returncode == 0, result.stderr
    assert "bundled-lvs" in result.stdout and "unrelated" not in result.stdout
    doc = json.loads((skill / "references/install_manifest.json").read_text())
    assert doc["strict_ready"] and doc["capability"]["env_source"] == "_env.sh"


def test_explicit_tools_override_stays_first(standalone):
    skill, _, _ = standalone
    _tools(skill / "override", "explicit")
    result = _run(standalone, RULES, R2G_TOOLS_DIR=str(skill / "override"))
    assert result.returncode == 0, result.stderr
    assert "explicit-lvs" in result.stdout and "bundled-lvs" not in result.stdout


def test_missing_support_cannot_use_ambient_tools(standalone):
    skill, _, _ = standalone
    shutil.rmtree(skill / "_support")
    result = _run(standalone, RULES)
    assert result.returncode != 0 and "unrelated" not in result.stdout
    assert "platform rule installers not found" in result.stderr


def test_missing_probe_cannot_satisfy_strict_verification(standalone):
    skill, _, _ = standalone
    (skill / "_support" / CAP).unlink()
    check = _run(standalone, "scripts/flow/check_env.sh")
    assert check.returncode != 0 and "MISS strict capability" in check.stdout
    result = _run(standalone, RULES)
    assert result.returncode != 0 and "platform_capability.py not found" in result.stderr


def test_standalone_pins_survive_until_a_consumer_has_its_own(standalone, tmp_path):
    skill, orfs, _ = standalone
    writer = skill / "scripts/setup/write_env_local.sh"
    resolver = skill / "scripts/setup/resolve_pins.sh"
    env = dict(HOME=str(tmp_path), USER="test", PATH=os.environ["PATH"], R2G_ASAP7_DETECT="0")

    def run(script, *args, **extra):
        return subprocess.run(["bash", str(script), *args], env=dict(env, **extra), cwd=tmp_path,
                              check=True, capture_output=True, text=True, timeout=30).stdout

    saved = skill / "references/standalone/env.local.sh"
    run(writer, "--dry-run", ORFS_ROOT=str(orfs))
    assert not saved.parent.exists()
    run(writer, ORFS_ROOT=str(orfs))
    assert saved.is_file()
    assert f"SELECTED_ENV_FILE={saved}\n" in run(resolver)
    other = tmp_path / "other"
    (other / "flow").mkdir(parents=True)
    (other / "flow/Makefile").write_text("# second toolchain\n")
    run(writer, "--graph-python", "/usr/bin/python3", ORFS_ROOT=str(other))
    assert f"SELECTED_ORFS_ROOT={other}\n" in run(resolver)
    consumer = skill.parent / "rtl-acquire/references/env.local.sh"
    consumer.parent.mkdir(parents=True)
    run(writer, R2G_ENV_FILE=str(saved))
    assert f'export ORFS_ROOT="{other}"' in consumer.read_text()
    assert 'export R2G_GRAPH_PYTHON="/usr/bin/python3"' in consumer.read_text()
    consumer.write_text(f'export ORFS_ROOT="{orfs}"\n')
    choice = run(resolver)
    assert f"SELECTED_ENV_FILE={consumer}\n" in choice
    assert f"SELECTED_ORFS_ROOT={orfs}\n" in choice


def test_recalled_tool_must_be_executable_or_resolve_on_path(standalone, tmp_path):
    skill, _, _ = standalone
    refs = tmp_path / "pins"
    refs.mkdir()
    pin = refs / "env.local.sh"
    tool = tmp_path / "my-netgen"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    pin.write_text('export NETGEN_EXE="my-netgen"\n')
    env = dict(PATH=f"{tmp_path}:{os.environ['PATH']}", HOME=str(tmp_path), USER="test", R2G_ASAP7_DETECT="0")
    command = ["bash", str(skill / "scripts/setup/write_env_local.sh"), "--target", str(refs)]
    subprocess.run(command, env=env, check=True, timeout=30)
    assert f'export NETGEN_EXE="{tool}"' in pin.read_text()
    tool.chmod(0o644)
    subprocess.run(command, env=env, check=True, timeout=30)
    assert str(tool) not in pin.read_text()
