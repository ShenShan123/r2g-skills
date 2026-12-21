"""Bundled report helpers must load when Python skips the working directory."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("name", ["drc", "lvs", "ppa", "progress", "rcx", "route"])
def test_isolated_extraction_of_empty_project(name, tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = root / "scripts" / "extract" / f"extract_{name}.py"
    project = tmp_path / "empty"
    project.mkdir()
    (tmp_path / "report_io.py").write_text("raise AssertionError('wrong writer')")
    destination = tmp_path / f"{name}.json"
    subprocess.run([sys.executable, "-I", "-B", str(script), str(project), str(destination)],
                   cwd=tmp_path, check=True)
    result = json.loads(destination.read_text())
    assert result and result.get("status") != "clean"
    if name in ("drc", "lvs"):
        assert result["status"] == "unknown"
        assert result["total_violations" if name == "drc" else "mismatch_count"] is None
