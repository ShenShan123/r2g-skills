"""Exercise the actual runner's collection block without starting ORFS."""
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


FLOW = Path(__file__).resolve().parents[1] / "scripts" / "flow"
SPEC = importlib.util.spec_from_file_location("snapshot_orfs_results", FLOW / "snapshot_orfs_results.py")
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def collect(work, run, status=0):
    run.mkdir(parents=True)
    script = (FLOW / "run_orfs.sh").read_text()
    block = script[script.index("# Collect results (ORFS"):script.index("# Write run metadata")]
    env = dict(os.environ, FLOW_SCRIPTS_DIR=str(FLOW), WORK_HOME=str(work),
               BACKEND_DIR=str(run), MAKE_STATUS=str(status), PLATFORM="p",
               DESIGN_NICKNAME="demo", FLOW_VARIANT="test")
    return subprocess.run(["bash", "-c", 'set -euo pipefail\n' + block + 'exit "$MAKE_STATUS"'],
                          env=env, capture_output=True, text=True)


def test_lifecycle_and_restaging(tmp_path):
    work = tmp_path / "work"
    source = work / "results/p/demo/test"
    source.mkdir(parents=True)
    files = ("1_synth.odb", "5_route.odb", "6_final.odb", "6_final.gds", "6_final.def")
    for name in files:
        (source / name).write_bytes(name.encode())
    (source / "6_final.spef").write_text("spef")
    (source / ".r2g_restaged").write_text("RUN_STALE")
    project = tmp_path / "proj"
    a, b = [project / "backend" / name for name in ("RUN_A", "RUN_B")]
    assert collect(work, a).returncode == 0
    assert collect(work, b).returncode == 0
    assert not (b / "results/.r2g_restaged").exists()
    assert {p.name for p in (b / "final").iterdir()} == set(files)
    for name in files:
        saved = b / "results" / name
        assert saved.samefile(b / "final" / name) and not saved.is_symlink()
        assert saved.stat().st_nlink == 2 and not saved.stat().st_mode & 0o222
        assert not saved.samefile(source / name)
        assert not saved.samefile(a / "results" / name)
        (source / name).write_text("modified")
        assert saved.read_bytes() == name.encode()
    shutil.rmtree(work)
    shutil.rmtree(a / "final")
    assert (a / "results/1_synth.odb").read_text() == "1_synth.odb"
    (project / "constraints").mkdir()
    config = project / "constraints/config.mk"
    config.touch()
    os.utime(a, (1, 1))
    env = dict(os.environ, PROJECT_DIR=str(project), PLATFORM="p", DESIGN_NAME="demo",
               DESIGN_NICKNAME="demo", FLOW_VARIANT="test", FLOW_DIR=str(work),
               CONFIG_MK=str(config), R2G_ORFS_WORK_HOME=str(work), R2G_LOCK_DIR=str(tmp_path))
    for sub in ("results", "final"):
        if sub == "final":
            shutil.rmtree(b / "results")
            shutil.rmtree(a / "results")
            shutil.rmtree(work)
        result = subprocess.run(["bash", "-ec", 'source "$1"', "_", str(FLOW / "_restage_for_signoff.sh")],
                                env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        record = json.loads((project / "backend/.r2g_signoff_run").read_text())
        assert record["run_tag"] == "RUN_B"
        assert record["gds_sha256"] == hashlib.sha256(b"6_final.gds").hexdigest()
        staged = source / "6_final.gds"
        assert not staged.samefile(b / sub / staged.name)
        staged.write_text("new layout")
        assert (b / "final" / staged.name).read_text() == staged.name


def test_collection_guards(tmp_path):
    source = tmp_path / "results/p/demo/test"
    (source / "nested").mkdir(parents=True)
    (source / "nested/6_final.gds").write_text("another variant")
    (source / "5_route.odb").write_text("partial")
    assert collect(tmp_path, tmp_path / "RUN_A").returncode == 1
    assert collect(tmp_path, tmp_path / "RUN_B", 124).returncode == 124
    assert (tmp_path / "RUN_B/final/5_route.odb").is_file()
    (source / "6_final.gds").symlink_to(tmp_path / "RUN_B/final/5_route.odb")
    assert collect(tmp_path, tmp_path / "RUN_C").returncode == 1
    assert not (tmp_path / "RUN_C/results").exists()


def test_link_failure_and_existing_snapshot(tmp_path, monkeypatch):
    source = tmp_path / "work"
    source.mkdir()
    (source / "6_final.gds").write_text("layout")
    run = tmp_path / "RUN"
    run.mkdir()

    def fail_link(*args):
        raise OSError(error, "fake failure")

    monkeypatch.setattr(os, "link", fail_link)
    error = errno.ENOSPC
    with pytest.raises(OSError):
        MOD.snapshot_results(source, run)
    assert not list(run.iterdir())
    error = errno.EOPNOTSUPP
    MOD.snapshot_results(source, run)
    assert not (run / "results/6_final.gds").samefile(run / "final/6_final.gds")
    (source / "6_final.gds").write_text("overwrite attempt")
    with pytest.raises(FileExistsError):
        MOD.snapshot_results(source, run)
    assert (run / "final/6_final.gds").read_text() == "layout"
