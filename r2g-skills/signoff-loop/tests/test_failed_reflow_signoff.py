"""FIR regression: a failed floorplan resume inherited the preceding GDS.

Exercise the archive, the shared restager and the real repair driver using only
temporary files and stub tools. No EDA executables or private inputs required.
"""
import json
import os
from pathlib import Path
import subprocess

import pytest

FLOW = Path(__file__).resolve().parents[1] / "scripts" / "flow"


def _write(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data)
    return file


@pytest.mark.parametrize("make_status,finished", [(2, False), (124, False), (0, False), (0, True)])
def test_archive_only_publishes_completed_layout(tmp_path, make_status, finished):
    run = tmp_path / "backend/RUN_NEW"
    run.mkdir(parents=True)
    flow = tmp_path / "flow"
    for folder, name in [("results", "6_final.gds"), ("results", "6_final.def"),
                         ("results", "6_final.odb"), ("logs", "6_report.json"),
                         ("reports", "6_finish.rpt"), ("results", "4_cts.odb"),
                         ("logs", "3_5_place_dp.log")]:
        _write(flow / folder / "asap7/fir/work" / name, name)
    # Isolate the real archival block. No ORFS toolchain is invoked.
    src = (FLOW / "run_orfs.sh").read_text()
    archive = src[src.index("# Collect results (ORFS uses FLOW_VARIANT as subdirectory)"):]
    env = dict(os.environ, FLOW_DIR=str(flow), PLATFORM="asap7", DESIGN_NAME="fir",
               FLOW_VARIANT="work", CONFIG_MK="cfg", SDC_FILE="sdc", BACKEND_DIR=str(run),
               MAKE_STATUS=str(make_status), RUN_TAG=run.name, FINISH_COMPLETED=str(finished).lower())
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + archive], env=env, capture_output=True)
    assert r.returncode == make_status, r.stderr
    assert (run / "logs/3_5_place_dp.log").exists()
    assert (run / "results/4_cts.odb").exists()
    for file in ("final/6_final.gds", "results/6_final.gds", "results/6_final.def",
                 "final/6_final.odb", "logs/6_report.json", "reports_orfs/6_finish.rpt"):
        assert (run / file).exists() is finished, file
    assert json.loads((run / "run-meta.json").read_text())["make_status"] == make_status


@pytest.mark.parametrize("bad", ["failed", "partial", "truncated", "failed_stage"])
def test_old_failed_archive_cannot_displace_a_good_layout(tmp_path, bad):
    root = tmp_path / "project with spaces"
    good = root / "backend/RUN_GOOD"
    wrong = good.with_name("RUN_BAD")
    for run in (good, wrong):
        _write(run / "results/6_final.gds", run.name)
        _write(run / "final/6_final.gds", run.name)
    _write(good / "stage_log.jsonl", '{"stage":"finish","status":0}\n')
    if bad == "failed":
        _write(wrong / "run-meta.json", '{"make_status":2}')
    elif bad == "partial":
        _write(wrong / "stage_log.jsonl", '{"stage":"place","status":0}\n')
    elif bad == "truncated":
        _write(wrong / "stage_log.jsonl", '{')
    else:
        _write(wrong / "stage_log.jsonl", '{"stage":"place","status":2}\n{"stage":"finish","status":0}')
    os.utime(good, (1, 1))
    pick = 'source "$1"; r2g_pick_backend_run "$2"'
    r = subprocess.run(["bash", "-c", pick, "_", str(FLOW / "_backend_run.sh"), str(root)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == str(good), r.stderr


def test_failed_only_stops_restage_before_scratch_fallback(tmp_path):
    p = tmp_path / "proj"
    flow = tmp_path / "flow"
    config = _write(p / "constraints/config.mk", "export DESIGN_NAME = fir\n")
    _write(p / "backend/RUN_FAILED/run-meta.json", '{"make_status":2}')
    _write(flow / "results/asap7/fir/work/6_final.gds", "stale")
    env = dict(os.environ, PROJECT_DIR=str(p), PLATFORM="asap7", DESIGN_NAME="fir",
               FLOW_VARIANT="work", FLOW_DIR=str(flow), CONFIG_MK=str(config), R2G_LOCK_DIR=str(tmp_path))
    r = subprocess.run(["bash", "-c", 'source "$1"; echo wrong', "_", str(FLOW / "_restage_for_signoff.sh")],
                       env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "refusing scratch signoff" in r.stderr
    assert not (p / "backend/.r2g_signoff_run").exists()


@pytest.mark.parametrize("rc", [2, 124])
@pytest.mark.parametrize("check", ["both", "timing"])
def test_failed_rerun_stops_both_checks_and_restores_previous_evidence(tmp_path, rc, check):
    p = tmp_path / "proj"
    cfg = _write(p / "constraints/config.mk", "export DESIGN_NAME = fir\n")
    pointer = _write(p / "backend/.r2g_signoff_run", '{"run_tag":"RUN_BASE"}')
    drc = _write(p / "reports/drc.json", '{"status":"fail","total_violations":6}')
    lvs = _write(p / "reports/lvs.json", '{"status":"clean","mismatch_count":0}')
    sdc = _write(p / "constraints/constraint.sdc", "set _per 120\n")
    fmax = _write(p / "reports/fmax_search.json", '{"winner":120}')
    timing = _write(p / "reports/timing_check.json", '{"tier":"minor","wns":-1}')
    before = {f: f.read_bytes() for f in (cfg, pointer, drc, lvs, sdc, fmax, timing)}

    def stub(name, text):
        path = _write(tmp_path / name, "#!/bin/bash\n" + text + "\n")
        path.chmod(0o700)
        return str(path)

    diag = stub("diag", r"""if [[ "$*" == *--next* ]]; then
  if [[ "$*" == *"--check timing"* ]]; then
    printf 'period_relax\tsynth\ttiming\n'
  else
    printf 'asap7_gate_pad2\tfloorplan\tdrc\n'
  fi
elif [[ "$*" == *--apply* ]]; then
  echo changed >> "$1/constraints/config.mk"
  if [[ "$*" == *"--check timing"* ]]; then
    echo 'set _per 130' > "$1/constraints/constraint.sdc"
    echo '{"winner":120,"relaxed":130}' > "$1/reports/fmax_search.json"
  fi
  echo '{}'
fi""")
    fail = stub("fail", r"""mkdir -p "$1/backend/RUN_NEW/final"
echo inherited > "$1/backend/RUN_NEW/final/6_final.gds"
echo bad > "$1/backend/.r2g_signoff_run"
echo '{"status":"clean","total_violations":0}' > "$1/reports/drc.json"
echo 'DPL-0036' > "$1/backend/RUN_NEW/flow.log"
exit "$FAILURE_CODE" """)
    sentinel = stub("sentinel", 'touch "$1/UNEXPECTED_CHECK"')
    env = dict(os.environ, R2G_JOURNAL="0", R2G_DIAGNOSE=diag, R2G_RUN_ORFS=fail,
               R2G_RUN_DRC=sentinel, R2G_RUN_LVS=sentinel, R2G_RUN_RCX=sentinel,
               R2G_EXTRACT_ROUTE="/bin/true", R2G_EXTRACT_PPA="/bin/true",
               R2G_CHECK_TIMING="/bin/true", R2G_IGNORE_ENV_LOCAL="1", FAILURE_CODE=str(rc))
    r = subprocess.run(["bash", str(FLOW / "fix_signoff.sh"), str(p), "asap7",
                        "--check", check, "--max-iters", "1"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == rc, (r.stdout, r.stderr)
    assert not (p / "UNEXPECTED_CHECK").exists()
    assert (p / "backend/RUN_NEW/flow.log").read_text().strip() == "DPL-0036"
    assert all(f.read_bytes() == b for f, b in before.items())
    event = json.loads((p / "reports/fix_log.jsonl").read_text())
    assert event["verdict"] == f"rerun_failed_rc{rc}" and event["after"] is None
    assert event["after_status"] is None
    assert not (p / "reports/signoff_manifest.json").exists()


def test_incomplete_backup_never_deletes_live_files_and_recovery_can_retry(tmp_path):
    # Run the real helper block without invoking any EDA tools or report extraction.
    src = (FLOW / "fix_signoff.sh").read_text()
    block = src[src.index('_ROLLBACK_MARK='):src.index('_write_antenna_marker()')]
    reports = tmp_path / "reports"
    env = dict(os.environ, PROJECT_DIR=str(tmp_path), REPORTS=str(reports))

    def invoke(action):
        return subprocess.run(["bash", "-c", "set -euo pipefail\n" + block + action],
                              env=env, capture_output=True, text=True, timeout=10)

    sdc = _write(tmp_path / "constraints/constraint.sdc", "set _per 120\n")
    drc = _write(reports / "drc.json", '{"total_violations":6}')
    marker = reports / ".rv_rollback_pending"
    assert invoke("_accepted_bundle snapshot").returncode == 0
    saved = reports / ".rv_accepted/constraint.sdc"
    saved.unlink()
    sdc.write_text("set _per 130\n")
    drc.write_text('{"total_violations":0}')
    fmax = _write(reports / "fmax_search.json", '{"relaxed":130}')
    assert invoke("_restore_accepted_bundle").returncode != 0
    assert marker.exists()
    assert invoke("_reconcile_pending_rollback").returncode != 0
    assert marker.exists() and fmax.exists()
    assert sdc.read_text() == "set _per 130\n"
    assert drc.read_text() == '{"total_violations":0}'

    saved.write_text("set _per 120\n")
    assert invoke("_reconcile_pending_rollback").returncode == 0
    assert not marker.exists() and not fmax.exists()
    assert sdc.read_text() == "set _per 120\n"
    assert drc.read_text() == '{"total_violations":6}'
