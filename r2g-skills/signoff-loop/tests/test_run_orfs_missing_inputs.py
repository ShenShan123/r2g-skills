"""run_orfs.sh must refuse to launch ORFS when config.mk's inputs are not on disk.

failure-patterns #57 RENAME-P0-03 (2026-07-25): the repo was renamed agent-r2g ->
r2g-skills, and all 848 config.mk files kept ABSOLUTE VERILOG_FILES/SDC_FILE paths
under the dead root. run_orfs.sh's only input check was `grep -q VERILOG_FILES` —
presence of the KEY, not of the FILES — so it passed, ORFS launched, and make died
with "No rule to make target '<dead>/rtl/foo.v'". The loop ingested that as 24
`fail`/synth runs carrying orfs-fail-synth events: infrastructure absence entering the
learner as a design symptom, indistinguishable in the DB from a real synth abort.

The guard exits 66 (R2G_INPUTS_MISSING — the same infra code engineer_loop maps to
'project_inputs_missing') BEFORE any ORFS work, so no run row can ever be created.
"""
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
RUN_ORFS = REPO / "r2g-skills" / "signoff-loop" / "scripts" / "flow" / "run_orfs.sh"
INPUTS_MISSING_RC = 66


def _project(tmp_path: Path, verilog: str, *, make_rtl: bool = True) -> Path:
    proj = tmp_path / "proj"
    (proj / "constraints").mkdir(parents=True)
    (proj / "rtl").mkdir()
    if make_rtl:
        (proj / "rtl" / "widget.v").write_text("module widget(); endmodule\n")
    (proj / "constraints" / "constraint.sdc").write_text("create_clock -period 10\n")
    (proj / "constraints" / "config.mk").write_text(
        "export DESIGN_NAME = widget\n"
        "export PLATFORM    = nangate45\n"
        f"export VERILOG_FILES = {verilog}\n"
        f"export SDC_FILE      = {proj / 'constraints' / 'constraint.sdc'}\n"
    )
    return proj


def _run(proj: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    # Never touch the shared ORFS workspace from a test.
    env["R2G_SKIP_WORKSPACE_LOCK"] = "1"
    return subprocess.run(
        ["bash", str(RUN_ORFS), str(proj), "nangate45"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120,
    )


def test_dead_verilog_path_refuses_with_the_infra_code(tmp_path):
    """The exact 2026-07-25 shape: a config.mk pointing at the pre-rename root."""
    proj = _project(tmp_path, "/proj/workarea/user5/agent-r2g/design_cases/d/rtl/d.v")
    r = _run(proj)
    assert r.returncode == INPUTS_MISSING_RC, (
        f"expected {INPUTS_MISSING_RC} (infra), got {r.returncode}: {r.stderr[-800:]}")
    assert "do not exist" in r.stderr
    # the message must name the repair, not just complain
    assert "reroot_project_paths.py" in r.stderr
    # and must say plainly that this is NOT a design failure
    assert "NOT a design failure" in r.stderr


def test_message_names_the_offending_file(tmp_path):
    dead = "/nonexistent/root/design_cases/d/rtl/d.v"
    r = _run(_project(tmp_path, dead))
    assert r.returncode == INPUTS_MISSING_RC
    assert dead in r.stderr, "the operator must be told WHICH input is missing"


def test_live_inputs_are_not_blocked(tmp_path):
    """A project whose inputs all exist must get PAST the guard.

    It will fail later for want of a real ORFS platform build — that is fine. The
    assertion is only that it does not fail with the infra code, i.e. the guard is a
    gate on missing inputs and not a blanket refusal.
    """
    proj = _project(tmp_path, str(tmp_path / "proj" / "rtl" / "widget.v"))
    r = _run(proj)
    assert r.returncode != INPUTS_MISSING_RC, (
        f"guard false-positived on a project whose inputs all exist: {r.stderr[-800:]}")


def test_multi_file_verilog_list_checks_every_entry(tmp_path):
    """VERILOG_FILES is a make list — one dead entry among live ones must still fail."""
    proj = _project(tmp_path, "PLACEHOLDER")
    cfg = proj / "constraints" / "config.mk"
    live = proj / "rtl" / "widget.v"
    dead = "/nonexistent/root/rtl/second.v"
    cfg.write_text(cfg.read_text().replace(
        "export VERILOG_FILES = PLACEHOLDER",
        f"export VERILOG_FILES = {live} {dead}"))
    r = _run(proj)
    assert r.returncode == INPUTS_MISSING_RC
    assert dead in r.stderr


# --------------------------------------------------------------------------- #
# conditional platform without its apparatus: refuse BEFORE any ORFS work     #
# --------------------------------------------------------------------------- #
UNSUPPORTED_RC = 65


_ASAP7_VARS = ("CALIBRE_EXE", "MGC_HOME", "CALIBRE_HOME", "MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER",
               "LM_LICENSE_FILE", "ASAP7_CALIBRE_DRC_DECK", "ASAP7_CALIBRE_LVS_DECK", "ASAP7_PDK_DIR",
               "R2G_ASAP7_OPENROAD_EXE", "CALIBRE_DRC_RULES")


def test_unsupported_platform_is_refused_before_orfs_runs(tmp_path):
    """asap7 without the Calibre apparatus — the flow must not start at all, and the
    refusal must name what is missing."""
    proj = _project(tmp_path, str(tmp_path / "proj" / "rtl" / "widget.v"))
    env = dict(os.environ)
    env["R2G_SKIP_WORKSPACE_LOCK"] = "1"
    env["R2G_IGNORE_ENV_LOCAL"] = "1"
    env.pop("R2G_ALLOW_UNSUPPORTED_PLATFORM", None)
    env.pop("R2G_ENV_FILE", None)
    for k in _ASAP7_VARS:
        env.pop(k, None)
    r = subprocess.run(["bash", str(RUN_ORFS), str(proj), "asap7"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == UNSUPPORTED_RC, (
        f"expected {UNSUPPORTED_RC}, got {r.returncode}: {r.stderr[-800:]}")
    assert "NOT AVAILABLE" in r.stderr
    for item in ("Calibre executable", "Calibre licence", "official ASAP7 Calibre DRC deck",
                 "official ASAP7 Calibre LVS deck"):
        assert item in r.stderr, item
    # the operator must be told what to do instead, not just what is refused
    assert "check_env.sh --platform asap7" in r.stderr
    assert "setup_rtl_designs.py" in r.stderr
    assert "R2G_ALLOW_UNSUPPORTED_PLATFORM=1" in r.stderr
    # nothing was appended to the project's config: the gate fires before any edit
    assert "r2g-asap7-apparatus" not in (proj / "constraints" / "config.mk").read_text()


def test_supported_platform_passes_the_scope_gate(tmp_path):
    proj = _project(tmp_path, str(tmp_path / "proj" / "rtl" / "widget.v"))
    env = dict(os.environ)
    env["R2G_SKIP_WORKSPACE_LOCK"] = "1"
    r = subprocess.run(["bash", str(RUN_ORFS), str(proj), "sky130hd"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode != UNSUPPORTED_RC, r.stderr[-800:]


def test_explicit_override_clears_the_scope_gate(tmp_path):
    """A deliberate experiment must remain possible — it just has to be explicit."""
    proj = _project(tmp_path, str(tmp_path / "proj" / "rtl" / "widget.v"))
    env = dict(os.environ)
    env["R2G_SKIP_WORKSPACE_LOCK"] = "1"
    env["R2G_ALLOW_UNSUPPORTED_PLATFORM"] = "1"
    r = subprocess.run(["bash", str(RUN_ORFS), str(proj), "asap7"],
                       cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode != UNSUPPORTED_RC, r.stderr[-800:]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only directory")
def test_inputs_are_checked_before_anything_is_written_into_orfs(tmp_path):
    """A read-only ORFS checkout must still yield the infra code, and nothing in it.

    The guard used to read the COPY of config.mk it had just written into
    $FLOW_DIR/designs/, so on a root-owned checkout (/opt on the E6 host) `mkdir`
    failed first and a missing-input project exited 1, a generic failure, instead
    of 66. Hermetic: a copy of scripts/flow/ against a read-only fake ORFS.
    """
    import shutil

    skill = tmp_path / "skill"
    (skill / "scripts").mkdir(parents=True)
    shutil.copytree(RUN_ORFS.parent, skill / "scripts" / "flow")
    (skill / "knowledge").mkdir()
    flow = tmp_path / "orfs" / "flow"
    (flow / "platforms" / "nangate45").mkdir(parents=True)
    (flow / "Makefile").write_text("# fake\n")
    flow.chmod(0o555)
    proj = _project(tmp_path, "/nonexistent/root/rtl/d.v")
    env = {k: v for k, v in os.environ.items() if k != "R2G_ENV_FILE"}
    env.update(ORFS_ROOT=str(tmp_path / "orfs"), R2G_SKIP_WORKSPACE_LOCK="1")
    try:
        r = subprocess.run(["bash", str(skill / "scripts" / "flow" / "run_orfs.sh"),
                            str(proj), "nangate45"],
                           env=env, capture_output=True, text=True, timeout=120)
    finally:
        flow.chmod(0o755)
    assert r.returncode == INPUTS_MISSING_RC, r.stderr[-800:]
    assert not (flow / "designs").exists()
