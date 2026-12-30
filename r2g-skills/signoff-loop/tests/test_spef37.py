"""Offline regression for failed finish diagnostics and the backend retry."""
import json
import os
from pathlib import Path
import subprocess

import pytest


FLOW = Path(__file__).resolve().parents[1] / "scripts/flow"
ERROR = "[ERROR STA-1670] ./results/6_final.spef line 12, syntax error"
BAD = r"*1 bus[\-1]"


@pytest.fixture
def backend(monkeypatch):
    agent = Path(__file__).resolve().parents[3] / "agent"
    if not (agent / "r2g_agent/backend.py").is_file():
        pytest.skip("Agent integration test requires the full checkout")
    monkeypatch.syspath_prepend(str(agent))
    from r2g_agent import backend
    return backend


def _failure(project, *, stage="finish", error=ERROR, generated=BAD, prior_log="", flat=False):
    """Run the real stage and archive functions with an isolated shell stub."""
    (project / "constraints").mkdir()
    (project / "constraints/config.mk").write_text("export PLATFORM = sky130hd\n")
    run = project / "backend/RUN_NEW"
    run.mkdir(parents=True)
    (run / "flow.log").write_text(prior_log)
    flow = project / "flow"
    workspace = flow / "results/sky130hd/dut"
    if not flat:
        workspace /= "work"
    workspace.mkdir(parents=True)
    (workspace / "6_final.gds").write_text("stale")
    spef = workspace / "6_final.spef"
    spef.write_text(BAD)
    os.utime(spef, (1, 1))
    (project / "stub.sh").write_text(r"""
set -eu
if [[ -n "$GENERATED" ]]; then
  printf '*NAME_MAP\n%s\n*END\n' "$GENERATED" > "$WORK/6_final.spef"
fi
echo "$DIAGNOSTIC"
exit 2
""")
    script = (FLOW / "run_orfs.sh").read_text()
    stages = script[script.index("_spef_stamp() {"):script.index("# Detect routing failure")]
    archive = script[script.index("# Collect results (ORFS uses FLOW_VARIANT as subdirectory)"):]
    env = dict(PATH=os.environ["PATH"], FLOW_DIR=str(flow), PLATFORM="sky130hd", DESIGN_NAME="dut",
               FLOW_VARIANT="work", CONFIG_MK="cfg", SDC_FILE="sdc", BACKEND_DIR=str(run),
               RUN_TAG=run.name, WORK=str(workspace), MAKE_CMD="bash stub.sh", FROM_STAGE="",
               ORFS_TIMEOUT="5", ORFS_STAGES_LIST=stage, DIAGNOSTIC=error, GENERATED=generated)
    body = "set -euo pipefail\n_journal_stage() { :; }\n" + stages + archive
    result = subprocess.run(["bash", "-c", body], cwd=project, env=env,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert json.loads((run / "run-meta.json").read_text())["finish_completed"] is False
    assert not list(run.rglob("*.gds"))
    assert not list(run.rglob("*.spef"))
    return run


@pytest.mark.parametrize("bad,flat", [(BAD, False), ("*2 foo[-123]", True)])
def test_failed_finish_records_only_the_needed_index(tmp_path, backend, bad, flat):
    run = _failure(tmp_path, generated=bad, flat=flat)
    assert (run / "diagnostics/spef-index.txt").read_text() == bad + "\n"
    log = (run / "flow.log").read_text()
    repair = backend.candidate(tmp_path, "sky130hd", log, run=run)
    assert repair["recipe"] == "spef_name_encoding" and repair["from_stage"] == "finish"
    backend.apply(tmp_path, repair)
    assert backend.candidate(tmp_path, "sky130hd", log, run=run) is None


@pytest.mark.parametrize("change", [
    dict(stage="place"), dict(generated=""), dict(generated="*1 foo[1]"),
    dict(generated=r"*1 safe\[-1]"), dict(error="other", prior_log=ERROR + "\n"),
])
def test_stale_or_unrelated_failure_cannot_retry(tmp_path, backend, change):
    run = _failure(tmp_path, **change)
    assert not (run / "diagnostics/spef-index.txt").exists()
    old = tmp_path / "backend/RUN_OLD/results"
    old.mkdir(parents=True)
    (old / "6_final.spef").write_text(BAD)
    assert backend.candidate(tmp_path, "sky130hd", ERROR, run=run) is None
    assert backend.candidate(tmp_path, "sky130hd", ERROR) is None


@pytest.mark.parametrize("bad", ["wrong_run", "wrong_stage", "finished", "truncated", "link"])
def test_inconsistent_evidence_cannot_retry(tmp_path, backend, bad):
    run = _failure(tmp_path)
    meta = run / "run-meta.json"
    state = json.loads(meta.read_text())
    if bad == "wrong_run":
        state["run_tag"] = "RUN_OTHER"
    if bad == "finished":
        state["finish_completed"] = True
    if bad == "wrong_stage":
        (run / "stage_log.jsonl").write_text('{"stage":"route","status":2}\n')
    if bad == "link":
        evidence = run / "diagnostics/spef-index.txt"
        evidence.rename(tmp_path / "other")
        evidence.symlink_to(tmp_path / "other")
    meta.write_text("{" if bad == "truncated" else json.dumps(state))
    assert backend.candidate(tmp_path, "sky130hd", ERROR, run=run) is None
