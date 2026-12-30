"""CTS-abort recoveries (engineer_loop): honest outcome, one run selector, config conflicts, platform scope, HB state.

2026-12-20 cross-review: a retry that aborted BEFORE CTS (synth/place) or left an unreadable stage_log was recorded as a
CTS `cleared`; the error signature came from a different run than the failed stage; Make spellings other than
`export X = ...` and the buffer cap were overwritten; the recoveries applied on any platform; hb_hold.tcl lost the HB
cells' dont-use state. These are fixed recovery rules (never A/B arms): see test_asap7_ab_registration.py.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
for rel in ("knowledge", "scripts/loop", "scripts/flow", "scripts/reports"):
    sys.path.insert(0, str(ROOT / rel))
import engineer_loop as E          # noqa: E402
import ingest_run                  # noqa: E402
import knowledge_db                # noqa: E402

PASS = 0


def make_project(path: Path, cfg: str = "", platform: str = "asap7") -> tuple[dict, Path]:
    (path / "constraints").mkdir(parents=True)
    mk = path / "constraints" / "config.mk"
    mk.write_text(f"export PLATFORM = {platform}\n{cfg}\n")
    return dict(project_path=str(path), platform=platform, design=path.name), mk


def make_run(path: Path, name: str, stages, stamp: float, signature: str = "") -> Path:
    """stages: list of (stage, status) rows; None = no stage_log; "corrupt" = unparseable; [] = empty file."""
    run = path / "backend" / name
    run.mkdir(parents=True)
    (run / "run-meta.json").write_text(json.dumps({"run_tag": name, "platform": "asap7", "flow_variant": path.name}))
    (run / "flow.log").write_text(f"[ERROR {signature}] failure\n" if signature else "ok\n")
    log = run / "stage_log.jsonl"
    if stages == "corrupt":
        log.write_text("{not json\n")
    elif stages is not None:
        log.write_text("".join(json.dumps({"stage": s, "status": st}) + "\n" for s, st in stages))
    os.utime(run, (stamp, stamp))
    return run


FAILED_AT_CTS = [("synth", PASS), ("floorplan", PASS), ("place", PASS), ("cts", 2)]


@pytest.mark.parametrize("log", ["flow.log", "logs/4_1_cts.log"])
def test_critical_nondefault_rule_recovers_only_this_cts(tmp_path, log):
    entry, config = make_project(tmp_path)
    run = make_run(tmp_path, "RUN_001", FAILED_AT_CTS, 1.)
    file = run / log
    file.parent.mkdir(exist_ok=True)
    file.write_text("[CRITICAL ODB-0445] No undo_updateField support for type dbTechNonDefaultRule\n")
    sig = E._cts_abort_signature(entry, run)
    assert sig == "ODB-0445"
    assert E._apply_cts_recovery(entry, sig, run) == "cts_no_ndr"
    assert config.read_text().endswith(" -apply_ndr none\n")
    assert E._apply_cts_recovery(entry, sig, run) is None
    assert config.read_text().count("-apply_ndr none") == 1


@pytest.mark.parametrize("line", [
    "[CRITICAL ODB-0445] No undo_updateField support for type dbInst",
    "[CRITICAL ODB-0445] unrelated database error",
    "example: [CRITICAL ODB-0445] No undo_updateField support for type dbTechNonDefaultRule",
    "[WARNING ODB-0445] No undo_updateField support for type dbTechNonDefaultRule",
    "[CRITICAL ODB-0445] No undo_updateField support for type dbTechNonDefaultRuleExtra",
])
def test_critical_other_diagnostics_do_not_trigger_no_ndr(tmp_path, line):
    entry, _ = make_project(tmp_path)
    run = make_run(tmp_path, "RUN_001", FAILED_AT_CTS, 1.)
    (run / "flow.log").write_text(line+"\n")
    assert E._cts_abort_signature(entry, run) is None


def retry_case(tmp_path, retry_stages, *, extra_runs=()):
    """Run the REAL process_one: RUN_001 aborts at CTS with RSZ-0060, the recovery is applied, the retry writes
    RUN_002 with `retry_stages` (plus optional later runs, e.g. a signoff reflow). Returns (fix_log row, verdict)."""
    path = tmp_path / "proj"
    entry, _ = make_project(path)
    led = E.Ledger(path / "ledger.jsonl")
    led.add(entry)
    flows = iter([("RUN_001", FAILED_AT_CTS, 100, "RSZ-0060"), ("RUN_002", retry_stages, 200, "")])
    pending = []

    def fake_flow(_entry):
        name, stages, stamp, sig = next(flows)
        if stages == "no_run":
            return 1
        make_run(path, name, stages, stamp, sig)
        if name == "RUN_002":                       # runs written AFTER the retry invocation (e.g. a signoff reflow)
            pending.extend(extra_runs)
        return 1

    def fake_ingest(*_):
        while pending:
            n, st = pending.pop(0)
            make_run(path, n, st, 300 + len(pending))

    with patch.object(E, "_run_flow", fake_flow), patch.object(E, "_ingest", fake_ingest):
        E.process_one(led, entry, None)
    row = json.loads((path / "reports" / "fix_log.jsonl").read_text().splitlines()[-1])
    db = knowledge_db.connect(path / "scratch.sqlite")
    knowledge_db.ensure_schema(db)
    with patch.object(ingest_run.tool_versions, "collect_json", return_value="{}"):
        ingest_run._ingest_fix_events(db, path, "proj", "proj", "asap7")
    verdict = db.execute("SELECT verdict FROM fix_events WHERE strategy='cts_hold_buffer_cap'").fetchone()
    db.close()
    return row, verdict[0] if verdict else None


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("R2G_JOURNAL_DB", str(tmp_path / "journal.sqlite"))
    for k in ("R2G_FIX_EXCLUDE", "R2G_REPAIR_ACTION_POLICY_FILE", "MAKEFLAGS", "MAKEFILES"):
        monkeypatch.delenv(k, raising=False)


# ---- outcome attribution ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("retry,outcome,verdict,why", [
    (FAILED_AT_CTS, "no_change", "no_change", "cts_failed_again"),
    ([("synth", 1)], "inconclusive", "inconclusive", "stopped_before_cts:synth"),               # failed before CTS
    ([("synth", PASS), ("floorplan", PASS), ("place", 2)], "inconclusive", "inconclusive", "stopped_before_cts:place"),
    ("corrupt", "inconclusive", "inconclusive", "stage_log_missing_or_corrupt"),                # corrupted stage log
    ([], "inconclusive", "inconclusive", "stage_log_missing_or_corrupt"),                       # empty stage log
    (None, "inconclusive", "inconclusive", "stage_log_missing_or_corrupt"),                     # missing stage log
    (FAILED_AT_CTS[:3] + [("cts", PASS), ("route", 2)], "cleared", "cleared", "cts_passed"),    # later abort: CTS ok
    # legacy writers, normalized exactly as ingest_run._norm_stage_status
    ([("cts", True)], "cleared", "cleared", "cts_passed"),
    ([("cts", False)], "no_change", "no_change", "cts_failed_again"),
    ([("cts", "pass"), ("route", "fail")], "cleared", "cleared", "cts_passed"),
    ([("cts", None)], "inconclusive", "inconclusive", "cts_status_ambiguous"),
    ([("cts", "weird")], "inconclusive", "inconclusive", "cts_status_ambiguous"),
    ([("cts", PASS), ("cts", 2)], "inconclusive", "inconclusive", "cts_status_ambiguous"),     # contradictory
    ([("cts", 2), ("route", PASS)], "inconclusive", "inconclusive", "cts_status_ambiguous"),   # failed, then went on
    ([("cts", PASS), ("finish", 2)], "cleared", "cleared", "cts_passed"),
])
def test_retry_outcome_is_judged_on_the_retry_run(tmp_path, retry, outcome, verdict, why):
    row, ingested = retry_case(tmp_path, retry)
    assert (row["outcome_evidence"], row["before_run"], row["retry_run"]) == (why, "RUN_001", "RUN_002")
    assert row["after"] == {"cleared": 0, "no_change": 1}.get(outcome)
    assert ingested == verdict
    assert row["recovery_kind"] == "fixed_rule"


def test_retry_that_produced_no_run_is_inconclusive(tmp_path):
    row, ingested = retry_case(tmp_path, "no_run")
    assert (row["outcome_evidence"], row["retry_run"], ingested) == ("no_retry_run", None, "inconclusive")


def test_successful_retry_followed_by_a_signoff_reflow_is_attributed_to_the_retry(tmp_path):
    full = FAILED_AT_CTS[:3] + [("cts", PASS), ("route", PASS), ("finish", PASS)]
    # a later fix reflow (RUN_003, newest) resumes from route and fails there: it says nothing about the CTS retry
    row, ingested = retry_case(tmp_path, full, extra_runs=[("RUN_003", [("route", 2)])])
    assert (row["retry_run"], row["outcome_evidence"], ingested) == ("RUN_002", "cts_passed", "cleared")


@pytest.mark.parametrize("retry", [None, "corrupt", [("place", 2)]])
def test_a_later_passing_run_never_stands_in_for_the_retry(tmp_path, retry):
    """Final review: retry RUN_002 had no stage_log and a later RUN_003 passed CTS -> recorded RUN_003/cleared."""
    late = FAILED_AT_CTS[:3] + [("cts", PASS)]
    row, ingested = retry_case(tmp_path, retry, extra_runs=[("RUN_003", late)])
    assert row["retry_run"] == "RUN_002" and ingested == "inconclusive"


@pytest.mark.parametrize("legacy", [True, None, "weird"])
def test_a_failed_run_with_an_unrecognized_cts_status_is_not_recovered(tmp_path, legacy):
    path = tmp_path / "proj"
    entry, mk = make_project(path)
    led = E.Ledger(path / "ledger.jsonl")
    led.add(entry)
    calls = []

    def fake_flow(_entry):
        calls.append(1)
        make_run(path, f"RUN_00{len(calls)}", FAILED_AT_CTS[:3] + [("cts", legacy)], 100 + len(calls), "RSZ-0060")
        return 1

    before = mk.read_text()
    with patch.object(E, "_run_flow", fake_flow), patch.object(E, "_ingest", lambda *_: None):
        E.process_one(led, entry, None)
    assert calls == [1] and mk.read_text() == before


# ---- run identity -------------------------------------------------------------------------------------------------

def test_stale_failed_run_is_never_acted_on_when_this_flow_left_no_stage_log(tmp_path):
    """Final review: RUN_001 failed CTS earlier; this invocation's RUN_002 has no stage_log -> stale edit + extra flow."""
    path = tmp_path / "proj"
    entry, mk = make_project(path)
    led = E.Ledger(path / "ledger.jsonl")
    led.add(entry)
    make_run(path, "RUN_001", FAILED_AT_CTS, 100, "RSZ-0060")
    calls = []

    def fake_flow(_entry):
        calls.append(f"RUN_00{len(calls) + 2}")
        make_run(path, calls[-1], None, 200 + len(calls))
        return 1

    before = mk.read_text()
    with patch.object(E, "_run_flow", fake_flow), patch.object(E, "_ingest", lambda *_: None), \
            patch.object(E, "_run_fix", lambda *_: 1):
        E.process_one(led, entry, None)
    assert calls == ["RUN_002"] and mk.read_text() == before
    assert not (path / "reports" / "fix_log.jsonl").exists()


def test_invocation_run_identity(tmp_path):
    entry, _ = make_project(tmp_path / "p")
    before = set()
    make_run(tmp_path / "p", "RUN_A", FAILED_AT_CTS, 100)
    assert E._invocation_run(entry, before).name == "RUN_A"                 # the single new dir
    before = E._all_run_names(entry["project_path"])
    assert E._invocation_run(entry, before) is None                         # nothing new
    make_run(tmp_path / "p", "RUN_B", None, 200)
    make_run(tmp_path / "p", "RUN_C", None, 300)
    assert E._invocation_run(entry, before) is None                         # two new dirs: ambiguous
    E._FLOW_RUN_TAG[entry["project_path"]] = "RUN_C"
    assert E._invocation_run(entry, before).name == "RUN_C"                 # the reported tag decides
    E._FLOW_RUN_TAG[entry["project_path"]] = "RUN_A"
    assert E._invocation_run(entry, before) is None                         # reported tag is not new: ambiguous
    assert entry["project_path"] not in E._FLOW_RUN_TAG                     # consumed once


def test_run_flow_captures_the_run_tag_reported_by_the_flow_script(tmp_path, monkeypatch):
    entry, _ = make_project(tmp_path / "p")
    stub = tmp_path / "run_orfs_stub.sh"
    stub.write_text('#!/bin/bash\nmkdir -p "$1/backend/RUN_X"\n'
                    '[[ -n "$R2G_RUN_TAG_FILE" ]] && printf "RUN_X\\n" > "$R2G_RUN_TAG_FILE"\nexit 3\n')
    monkeypatch.setenv("R2G_LOOP_RUN_FLOW", str(stub))
    assert E._run_flow(entry) == 3
    assert E._FLOW_RUN_TAG.get(entry["project_path"]) == "RUN_X"
    assert E._invocation_run(entry, set()).name == "RUN_X"


def test_run_orfs_reports_its_tag_before_any_stage_row():
    src = (ROOT / "scripts/flow/run_orfs.sh").read_text()
    tag_write = src.index('> "$R2G_RUN_TAG_FILE"')
    assert src.index('RUN_TAG="${_bd_pair#*') < tag_write < src.index('>> "$BACKEND_DIR/stage_log.jsonl"')


def test_process_one_attributes_the_fix_to_the_failed_run(tmp_path):
    row, _ = retry_case(tmp_path, FAILED_AT_CTS)
    assert row["before_run"] == "RUN_001" and row["fix_session_id"].startswith("ctsfix_")


# ---- configuration conflicts and platform scope -------------------------------------------------------------------

SIGS = ["RSZ-0060", "ODB-0445"]
NEEDS_MAKE = pytest.mark.skipif(not shutil.which("make"), reason="GNU make not available")


def gnu_make(mk: Path, *names: str) -> list[str]:
    probe = "show:\n\t@echo " + " ".join(f"'$({n})'" for n in names) + "\n"
    out = subprocess.run(["make", "--no-print-directory", "-s", "-R", "-r", "-f", str(mk), "-f", "-", "show"],
                         input=probe, capture_output=True, text=True, env={"PATH": os.environ.get("PATH", "")})
    return out.stdout.strip().split(" ")


@NEEDS_MAKE
@pytest.mark.parametrize("line,sig", [
    ("export PRE_CTS_TCL = /custom.tcl", "RSZ-0060"), ("PRE_CTS_TCL := /custom.tcl", "RSZ-0060"),
    ("export PRE_CTS_TCL:=/custom.tcl", "RSZ-0060"), ("override PRE_GLOBAL_ROUTE_TCL = /custom.tcl", "RSZ-0060"),
    ("PRE_CTS_TCL ?= /custom.tcl", "RSZ-0060"), ("PRE_CTS_TCL ::= /custom.tcl", "RSZ-0060"),
    ("export R2G_MAX_BUFFER_PERCENT = 12", "RSZ-0060"), ("R2G_MAX_BUFFER_PERCENT=12", "RSZ-0060"),
    ("CTS_ARGS := -buf_list CUSTOM", "ODB-0445"), ("CTS_ARGS += -foo", "ODB-0445"),
    ("export CTS_BUF_DISTANCE=60", "ODB-0445"), ("define CTS_ARGS\n-buf_list X\nendef", "ODB-0445"),
    # escaped backslash: the next line is an ACTIVE assignment (final review, finding 3)
    ("OTHER = end\\\\\nPRE_CTS_TCL := /original.tcl", "RSZ-0060"),
    ("OTHER = end\\\\\nCTS_ARGS := -original", "ODB-0445"),
])
def test_recovery_never_displaces_a_key_the_design_sets(tmp_path, line, sig):
    entry, mk = make_project(tmp_path / "p", line)
    before = mk.read_bytes()
    assert E._apply_cts_recovery(entry, sig) is None
    assert mk.read_bytes() == before


@NEEDS_MAKE
def test_escaped_backslash_case_keeps_the_original_hook_in_gnu_make(tmp_path):
    entry, mk = make_project(tmp_path / "p", "OTHER = end\\\\\nPRE_CTS_TCL := /original.tcl")
    assert gnu_make(mk, "PRE_CTS_TCL") == ["/original.tcl"]
    E._apply_cts_recovery(entry, "RSZ-0060")
    assert gnu_make(mk, "PRE_CTS_TCL") == ["/original.tcl"]


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
@pytest.mark.parametrize("line", ["override export PLATFORM = nangate45", "PLATFORM ::= nangate45",
                                  "PLATFORM := sky130hd", "override PLATFORM = gf180"])
def test_a_later_platform_override_is_respected(tmp_path, line, sig):
    """Final review: `override export PLATFORM = nangate45` / `PLATFORM ::= nangate45` after `export PLATFORM = asap7`
    build nangate45, yet the static guard saw asap7 and appended hb_hold.tcl."""
    entry, mk = make_project(tmp_path / "p", line)
    assert gnu_make(mk, "PLATFORM") != ["asap7"]
    before = mk.read_bytes()
    assert E._apply_cts_recovery(entry, sig) is None and mk.read_bytes() == before


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
@pytest.mark.parametrize("line", ["PLATFORM ?= nangate45", "# PLATFORM = nangate45",
                                  "PLATFORM = asap7 # generated", "export PLATFORM = asap7   "])
def test_valid_asap7_configs_still_recover(tmp_path, line, sig):
    """Final review: a no-op conditional assignment or an inline comment suppressed a valid recovery."""
    entry, mk = make_project(tmp_path / "p", line)
    assert gnu_make(mk, "PLATFORM") == ["asap7"]
    assert E._apply_cts_recovery(entry, sig) == E._CTS_RECOVERY_STRATEGY[sig]
    if sig == "RSZ-0060":
        assert gnu_make(mk, "PRE_CTS_TCL", "R2G_MAX_BUFFER_PERCENT") == [str(E.HB_HOLD_HOOK), "50"]


@NEEDS_MAKE
@pytest.mark.parametrize("line,sig", [
    ("# PRE_CTS_TCL = /commented.tcl", "RSZ-0060"),
    ("export FOO = a \\\n  PRE_CTS_TCL=/inside_a_value", "RSZ-0060"),
    ("export CTS_ARGS_NOTES = x", "ODB-0445"),
    ("FOO = a # PRE_CTS_TCL = /in_a_comment", "RSZ-0060"),
])
def test_comments_continuations_and_lookalike_names_do_not_block(tmp_path, line, sig):
    entry, _ = make_project(tmp_path / "p", line)
    assert E._apply_cts_recovery(entry, sig) is not None


@pytest.mark.parametrize("sig", SIGS)
def test_config_is_left_unchanged_when_make_cannot_evaluate_it(tmp_path, monkeypatch, sig):
    entry, mk = make_project(tmp_path / "p")
    before = mk.read_bytes()
    monkeypatch.setattr(E.shutil, "which", lambda _name: None)            # no GNU make on PATH
    assert E._apply_cts_recovery(entry, sig) is None and mk.read_bytes() == before
    monkeypatch.undo()
    mk.write_text(mk.read_text() + "include /nonexistent/r2g_missing.mk\n")
    before = mk.read_bytes()
    assert E._apply_cts_recovery(entry, sig) is None and mk.read_bytes() == before   # parse error


@NEEDS_MAKE
@pytest.mark.parametrize("sig,key,value", [
    ("RSZ-0060", "PRE_CTS_TCL", "/custom.tcl"),
    ("ODB-0445", "CTS_ARGS", "-repair_clock_nets"),
    ("RSZ-0060", "PLATFORM", "nangate45"),
    ("ODB-0445", "PLATFORM", "nangate45"),
])
@pytest.mark.parametrize("condition", [
    "ifeq ($(FLOW_VARIANT),pos_slack)", "ifdef DESIGN_CONFIG", "ifeq ($(MAKECMDGOALS),cts)",
])
def test_context_dependent_assignments_are_not_overwritten(tmp_path, sig, key, value, condition):
    # run_orfs.sh stages the design config and calls make from the flow root.
    proj = tmp_path / "pos_slack"
    entry, cfg = make_project(proj, f"{condition}\nexport {key} = {value}\nendif")
    run = make_run(proj, "RUN_001", FAILED_AT_CTS, 100, sig)
    flow = tmp_path / "flow"
    staged = flow / "designs" / "asap7" / "top" / proj.name / "config.mk"
    staged.parent.mkdir(parents=True)
    shutil.copyfile(cfg, staged)
    (flow / "Makefile").write_text(f"include $(DESIGN_CONFIG)\n$(info $({key}))\n.PHONY: cts\ncts:\n")
    result = subprocess.check_output(["make", "-s", f"DESIGN_CONFIG={staged}", f"FLOW_VARIANT={proj.name}", "cts"],
                                     cwd=flow, text=True, env={"PATH": os.environ["PATH"]})
    assert result.strip() == value
    assert E._apply_cts_recovery(entry, sig, run) is None
    assert cfg.read_bytes() == staged.read_bytes()


@pytest.mark.parametrize("sig", SIGS)
@pytest.mark.parametrize("line", [
    "include optional.mk", "-include optional.mk", "export PRE_$(STAGE)_TCL = /user.tcl",
    "OTHER := $(file >marker,executed)", "OTHER != echo test", "cts: CTS_ARGS = user",
])
def test_unknown_make_context_never_executes_the_project(tmp_path, monkeypatch, sig, line):
    entry, cfg = make_project(tmp_path / "p", line)
    before = cfg.read_bytes()

    def no_make(*args, **kwargs):
        pytest.fail("a context-dependent makefile reached the evaluator")

    monkeypatch.setattr(E.subprocess, "run", no_make)
    assert E._apply_cts_recovery(entry, sig) is None
    assert cfg.read_bytes() == before


@NEEDS_MAKE
@pytest.mark.parametrize("sig,key,value", [
    ("RSZ-0060", "PRE_CTS_TCL", "/custom.tcl"),
    ("ODB-0445", "CTS_ARGS", "-repair_clock_nets"),
    ("RSZ-0060", "MAKEFLAGS", "PRE_CTS_TCL=/custom.tcl"),
    ("ODB-0445", "MAKEFILES", "/extra-settings.mk"),
])
def test_inherited_make_settings_do_not_get_overwritten(tmp_path, monkeypatch, sig, key, value):
    entry, cfg = make_project(tmp_path / "p")
    monkeypatch.setenv(key, value)
    before = cfg.read_bytes()
    assert E._apply_cts_recovery(entry, sig) is None
    assert cfg.read_bytes() == before


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
@pytest.mark.parametrize("inherited,line,eligible", [
    ("asap7", "export PLATFORM = asap7", True),
    ("sky130hd", "PLATFORM := asap7", True),          # literal file assignment wins
    ("asap7", "export PLATFORM = sky130hd", False),   # conflicts with ledger and failed run
    ("asap7", "", False),                              # environment alone is insufficient
    ("asap7", "PLATFORM ?= asap7", False),
    ("sky130hd", "PLATFORM ?= asap7", False),
    ("", "PLATFORM ?= asap7", False),                  # even an empty inherited name is defined
    ("asap7", "PLATFORM +=", False),                   # append leaves the inherited value in use
    (None, "PLATFORM ?= asap7", True),
])
def test_campaign_platform_needs_a_file_value(tmp_path, monkeypatch, sig, inherited, line, eligible):
    # PLATFORM=asap7 bash tools/campaign_resume_waves.sh exports PLATFORM to engineer_loop.
    entry, cfg = make_project(tmp_path / "p")
    cfg.write_text(line + "\n")
    run = make_run(tmp_path / "p", "RUN_001", FAILED_AT_CTS, 100, sig)
    if inherited is None:
        monkeypatch.delenv("PLATFORM", raising=False)
    else:
        monkeypatch.setenv("PLATFORM", inherited)
    before = cfg.read_bytes()
    result = E._apply_cts_recovery(entry, sig, run)
    if eligible:
        assert result == E._CTS_RECOVERY_STRATEGY[sig]
        assert cfg.read_bytes().startswith(before)
    else:
        assert result is None
        assert cfg.read_bytes() == before


@NEEDS_MAKE
def test_campaign_platform_expression_never_reaches_make(tmp_path, monkeypatch):
    entry, cfg = make_project(tmp_path / "p")
    cfg.write_text("PLATFORM ?= asap7\n")
    before = cfg.read_bytes()
    marker = tmp_path / "executed"
    monkeypatch.setenv("PLATFORM", f"$(file >{marker},executed)asap7")
    assert E._apply_cts_recovery(entry, "RSZ-0060") is None
    assert cfg.read_bytes() == before
    assert not marker.exists()


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
def test_simple_generated_config_with_macro_paths_still_recovers(tmp_path, sig):
    entry, cfg = make_project(tmp_path / "p", (
        "export VERILOG_FILES = /tmp/top.v \\\n  /tmp/cell.v\n"
        "export ADDITIONAL_LEFS += $(PLATFORM_DIR)/lef/macro.lef\n"
        "export ADDITIONAL_LIBS += $(sort $(wildcard $(PLATFORM_DIR)/lib/*.lib))\n"
        "export ADDITIONAL_GDS += ${PLATFORM_DIR}/gds/macro.gds\n"
        "export ASAP7_USE_VT = $(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)\n"
        "override export TECH_LEF = /tmp/asap7.lef\n"))
    run = make_run(tmp_path / "p", "RUN_001", FAILED_AT_CTS, 100, sig)
    before = cfg.read_bytes()
    assert E._apply_cts_recovery(entry, sig, run) == E._CTS_RECOVERY_STRATEGY[sig]
    assert cfg.read_bytes().startswith(before)


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
def test_a_supplied_failed_run_needs_readable_platform_metadata(tmp_path, sig):
    entry, cfg = make_project(tmp_path / "p")
    run = make_run(tmp_path / "p", "RUN_001", FAILED_AT_CTS, 100, sig)
    before = cfg.read_bytes()
    meta = run / "run-meta.json"
    meta.unlink()
    assert E._apply_cts_recovery(entry, sig, run) is None
    meta.write_text("{bad")
    assert E._apply_cts_recovery(entry, sig, run) is None
    assert cfg.read_bytes() == before


@NEEDS_MAKE
def test_an_edit_that_does_not_take_effect_is_undone(tmp_path, monkeypatch):
    entry, mk = make_project(tmp_path / "p")
    before = mk.read_bytes()
    real = E._make_eval
    calls = []

    def lying(cfg, names):
        calls.append(names)
        ev = real(cfg, names)
        if ev and "PRE_CTS_TCL" in names and len(calls) > 2:               # post-write check sees a different value
            ev = {**ev, "PRE_CTS_TCL": ("file", "/something_else.tcl")}
        return ev

    monkeypatch.setattr(E, "_make_eval", lying)
    assert E._apply_cts_recovery(entry, "RSZ-0060") is None and mk.read_bytes() == before


@NEEDS_MAKE
@pytest.mark.parametrize("platform", ["nangate45", "sky130hd", "gf180"])
@pytest.mark.parametrize("sig", SIGS)
def test_recovery_is_scoped_to_asap7(tmp_path, platform, sig):
    entry, mk = make_project(tmp_path / "p", platform=platform)
    before = mk.read_text()
    assert E._apply_cts_recovery(entry, sig) is None and mk.read_text() == before


@NEEDS_MAKE
@pytest.mark.parametrize("sig", SIGS)
def test_platform_sources_must_agree(tmp_path, sig):
    entry, mk = make_project(tmp_path / "p", platform="nangate45")
    entry["platform"] = "asap7"                                             # ledger says asap7, config nangate45
    assert E._apply_cts_recovery(entry, sig) is None
    entry2, mk2 = make_project(tmp_path / "q")
    run = make_run(tmp_path / "q", "RUN_001", FAILED_AT_CTS, 100)
    (run / "run-meta.json").write_text(json.dumps({"platform": "nangate45"}))
    before = mk2.read_bytes()
    assert E._apply_cts_recovery(entry2, sig, run) is None and mk2.read_bytes() == before
    (run / "run-meta.json").write_text(json.dumps({"platform": "asap7"}))
    assert E._apply_cts_recovery(entry2, sig, run) == E._CTS_RECOVERY_STRATEGY[sig]


@NEEDS_MAKE
def test_asap7_without_conflicts_still_recovers(tmp_path):
    entry, mk = make_project(tmp_path / "p")
    assert E._apply_cts_recovery(entry, "RSZ-0060") == "cts_hold_buffer_cap"
    assert E._apply_cts_recovery(make_project(tmp_path / "q")[0], "ODB-0445") == "cts_no_ndr"
    assert f"export PRE_CTS_TCL = {E.HB_HOLD_HOOK}" in mk.read_text()


# ---- hb_hold.tcl state restoration (stubbed OpenROAD commands) ------------------------------------------------------

HB_STUB = r"""
proc get_lib_cells {args} {
  set pat [lindex $args end]
  if {$pat eq "*/HB*xp67_ASAP7_75t_*"} { return {lib/HB1 lib/HB2} }
  return [lsearch -all -inline -glob {lib/HB1 lib/HB2 lib/BUF} $pat]
}
proc get_full_name {c} { return $c }
proc get_property {c p} { return [expr {$c in $::liberty_dont}] }
proc unset_dont_use {cells} { foreach c $cells { set i [lsearch -exact $::blocked $c]; if {$i>=0} { set ::blocked [lreplace $::blocked $i $i] } } }
proc set_dont_use {cells} { foreach c $cells { if {$c ni $::blocked} { lappend ::blocked $c } } }
proc repair_timing_helper {args} {
  if {"-hold" in $args} { lappend ::during $::blocked }
  if {$::fail && "-hold" in $args} { error "simulated hold failure" }
}
source [lindex $argv 0]
foreach {case dont liberty initial fail call} {
  default    {lib/HB*} {}      {lib/HB1 lib/HB2} 0 {-hold}
  error      {lib/HB*} {}      {lib/HB1 lib/HB2} 1 {-hold}
  allowed    {lib/HB1} {}      {lib/HB1}         0 {-hold}
  liberty    {}        {lib/HB2} {lib/HB2}       0 {-hold}
  split      {lib/HB*} {}      {lib/HB1 lib/HB2} 0 {}
  split_err  {lib/HB*} {}      {lib/HB1 lib/HB2} 1 {}
} {
  if {$dont eq ""} { unset -nocomplain ::env(DONT_USE_CELLS) } else { set ::env(DONT_USE_CELLS) $dont }
  set ::liberty_dont $liberty; set ::blocked $initial; set ::fail $fail; set ::during {}
  set rc [catch {repair_timing_helper {*}$call} msg]
  puts "ROW|$case|$rc|[lsort $initial]|[lsort [lindex $::during 0]]|[lsort $::blocked]"
}
"""


def test_hb_hold_restores_the_original_dont_use_state(tmp_path):
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("tclsh not available")
    probe = tmp_path / "probe.tcl"
    probe.write_text(HB_STUB)
    out = subprocess.run([tclsh, str(probe), str(ROOT / "scripts/flow/orfs_hooks/hb_hold.tcl")],
                         capture_output=True, text=True, check=True).stdout
    rows = {f[1]: f[2:] for f in (ln.split("|") for ln in out.splitlines() if ln.startswith("ROW|"))}
    for case, (rc, before, during, after) in rows.items():
        assert during == "", (case, "HB cells must be allowed during the hold pass")
        assert after == before, (case, "dont-use state must be restored exactly")
        assert rc == ("1" if case in ("error", "split_err") else "0"), case
    assert set(rows) == {"default", "error", "allowed", "liberty", "split", "split_err"}
