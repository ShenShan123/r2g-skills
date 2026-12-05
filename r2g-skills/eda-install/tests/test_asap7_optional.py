"""ASAP7 in the installer: nothing by default, an opt-in OpenROAD build, and pins that survive.

  * the default plan has no ASAP7 row (the default install is unchanged);
  * `--with-asap7` adds one, and says what it would build;
  * install_asap7.sh never guesses: no patch file -> it stops and says ASAP7 does not need it;
  * regenerating env.local.sh keeps the operator's ASAP7 pins (a regeneration that dropped them
    would silently switch the platform off), copies licence lines verbatim from the previous pin
    file only, and never captures a licence from the ambient environment.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bootstrap import _PROVISIONED_NOSUDO, _plan  # noqa: E402

EDA_ROOT = Path(__file__).resolve().parents[1]
WRITE_ENV = EDA_ROOT / "scripts" / "setup" / "write_env_local.sh"
INSTALL = EDA_ROOT / "scripts" / "setup" / "install_asap7.sh"
A7_VARS = ("CALIBRE_EXE", "MGC_HOME", "MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER", "LM_LICENSE_FILE",
           "ASAP7_CALIBRE_DRC_DECK", "ASAP7_CALIBRE_LVS_DECK", "ASAP7_PDK_DIR", "ASAP7_LVS_CELL_CDL",
           "R2G_ASAP7_OPENROAD_EXE", "R2G_ASAP7_OPENROAD_PATCH")


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in A7_VARS}
    env["R2G_ASAP7_DETECT"] = "0"              # these tests are about pins, not host detection (test_asap7_detect.py)
    env.update(extra)
    return env


def test_default_plan_has_no_asap7_tier(tmp_path):
    out, rows = _plan(tmp_path, _PROVISIONED_NOSUDO)
    assert "asap7" not in rows and "asap7" not in out.lower()


def test_with_asap7_adds_an_explicit_tier(tmp_path, monkeypatch):
    for k in A7_VARS:
        monkeypatch.delenv(k, raising=False)
    _, rows = _plan(tmp_path, _PROVISIONED_NOSUDO, "--with-asap7")
    status, need, action = rows["asap7"]
    assert status == "MISS" and need == "req" and "R2G_ASAP7_OPENROAD_EXE" in action
    exe = tmp_path / "openroad"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    monkeypatch.setenv("R2G_ASAP7_OPENROAD_EXE", str(exe))
    _, rows = _plan(tmp_path, _PROVISIONED_NOSUDO, "--with-asap7")
    assert rows["asap7"][0] == "OK"


def test_installer_stops_without_a_patch_and_says_asap7_does_not_need_it(tmp_path):
    r = subprocess.run(["bash", str(INSTALL), "--out", str(tmp_path / "out")], env=_env(),
                       capture_output=True, text=True)
    assert r.returncode != 0 and "no pin-access patch given" in r.stderr
    assert "side-safe cell LEF" in r.stderr and not (tmp_path / "out" / "bin" / "openroad").exists()


def test_installer_refuses_sources_the_patch_does_not_apply_to(tmp_path):
    src = tmp_path / "OpenROAD" / "src" / "drt" / "src" / "pa"
    src.mkdir(parents=True)
    (src / "FlexPA_acc_point.cpp").write_text("int main() { return 0; }\n")
    patch = tmp_path / "p.patch"
    patch.write_text("--- a/x\n+++ b/x\n@@ -1,1 +1,1 @@\n-something else\n+changed\n")
    r = subprocess.run(["bash", str(INSTALL), "--patch", str(patch), "--src", str(tmp_path / "OpenROAD"),
                        "--out", str(tmp_path / "out"), "--no-pin"], env=_env(), capture_output=True, text=True)
    assert r.returncode != 0 and "does not apply" in r.stderr
    assert (src / "FlexPA_acc_point.cpp").read_text() == "int main() { return 0; }\n"       # sources untouched


def test_regenerating_pins_keeps_the_asap7_configuration(tmp_path):
    exe = tmp_path / "bin" / "openroad"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    refs = tmp_path / "references"
    refs.mkdir()
    mine = {"CALIBRE_EXE": "/eda/cal/bin/calibre", "ASAP7_CALIBRE_DRC_DECK": "/eda/a7/drc.rul",
            "ASAP7_CALIBRE_LVS_DECK": "/eda/a7/lvs.rul", "R2G_ASAP7_OPENROAD_EXE": str(exe)}
    (refs / "env.local.sh").write_text("".join('export %s="%s"\n' % kv for kv in mine.items())
                                       + "export MGLS_LICENSE_FILE=1717@lic.example\n")
    subprocess.run(["bash", str(WRITE_ENV), "--target", str(refs)], env=_env(), capture_output=True,
                   text=True, check=True)
    body = (refs / "env.local.sh").read_text()
    for var, val in mine.items():
        assert 'export %s="%s"' % (var, val) in body, body
    assert "export MGLS_LICENSE_FILE=1717@lic.example" in body        # verbatim, from the old pin file


def test_a_licence_in_the_ambient_shell_is_never_written_to_a_file(tmp_path):
    refs = tmp_path / "references"
    refs.mkdir()
    r = subprocess.run(["bash", str(WRITE_ENV), "--target", str(refs)],
                       env=_env(MGLS_LICENSE_FILE="27000@secret.example", SALT_LICENSE_SERVER="27000@secret.example"),
                       capture_output=True, text=True, check=True)
    body = (refs / "env.local.sh").read_text()
    assert "secret.example" not in body + r.stdout + r.stderr
    assert "ASAP7" not in body                    # no ASAP7 block at all on a host without the apparatus
