#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from common.io_utils import load_json, now_iso
from common.manifest_utils import changed_global_targets, snapshot_global_targets, write_run_manifest
from common.state_utils import compact_status_log, pid_is_alive, refresh_design_stage_index
from common import acquire_filters
from skill_env import (
    default_data_root,
    default_downloads_root,
    default_merged_manifest,
    default_out_root,
    default_python_bin,
    default_seed_root,
    default_workspace_root,
    graph_python,
    graph_python_start_error,
    resolve_path_env,
)

DATA_ROOT = default_data_root()
WORKSPACE_ROOT = default_workspace_root()
PYTHON_BIN = default_python_bin()
DOWNLOADS_ROOT = default_downloads_root()
DISCOVER_SCRIPT = SCRIPT_DIR / "acquire" / "discover_download_candidates.py"
IMPORT_EXPANDER_SCRIPT = SCRIPT_DIR / "acquire" / "import_expander_snapshot.py"
SELECT_EXPANDER_SCRIPT = SCRIPT_DIR / "acquire" / "select_expander_qualified_candidates.py"
CLASSIFY_SCRIPT = SCRIPT_DIR / "repair" / "classify_failed_candidates.py"
FAILURE_KB_CANDIDATES_SCRIPT = SCRIPT_DIR / "repair" / "extract_failure_kb_candidates.py"
REFRESH_FAILURE_KB_SCRIPT = SCRIPT_DIR / "repair" / "refresh_failure_knowledge_base.py"
AUTO_FIX_SCRIPT = SCRIPT_DIR / "repair" / "auto_fix_failures.py"
AUTO_FIX_PLAN = WORKSPACE_ROOT / "failures" / "auto_fix_plan.json"
CLONE_REPO_SCRIPT = SCRIPT_DIR / "acquire" / "clone_repo_manifest.py"
RETRY_CANDIDATES = WORKSPACE_ROOT / "failures" / "failed_candidates_retry_candidates.csv"
REBUILD_INDEX_SCRIPT = SCRIPT_DIR / "publish" / "rebuild_external_index_from_dirs.py"
REFRESH_SCRIPT = SCRIPT_DIR / "publish" / "refresh_expanded_raw_manifest.py"
BUILD_PUBLISH_CANDIDATES_SCRIPT = SCRIPT_DIR / "publish" / "build_publish_candidates.py"
DEDUP_SCRIPT = SCRIPT_DIR / "validate" / "check_mapped_netlist_duplicates.py"
SUMMARIZE_SCRIPT = SCRIPT_DIR / "report" / "summarize_external_index.py"
SCALE_SCRIPT = SCRIPT_DIR / "report" / "summarize_dataset_scale.py"
SCORE_SCRIPT = SCRIPT_DIR / "report" / "score_download_repos.py"
CLEANUP_SCRIPT = SCRIPT_DIR / "hygiene" / "cleanup_rejected_download_repos.py"
DESIGN_SCORE_SCRIPT = SCRIPT_DIR / "report" / "score_design_quality.py"
UPDATE_STRATEGY_SCRIPT = SCRIPT_DIR / "repair" / "update_failure_strategy_scores.py"
AUTO_SIGNATURE_ACTIONS = SCRIPT_DIR / "repair" / "auto_generate_signature_actions.py"
VALIDATE_PUBLISH_SCRIPT = SCRIPT_DIR / "validate" / "validate_publish_readiness.py"
FAILURE_CASEBOOK_SCRIPT = SCRIPT_DIR / "repair" / "build_failure_casebook.py"
FAILURE_DIAGNOSIS_SCRIPT = SCRIPT_DIR / "repair" / "build_failure_diagnosis.py"
LLM_REPAIR_CASES_SCRIPT = SCRIPT_DIR / "repair" / "build_llm_repair_cases.py"
DATASET_SNAPSHOT_SCRIPT = SCRIPT_DIR / "publish" / "record_dataset_snapshot.py"
PROJECT_DIAGNOSIS_SCRIPT = SCRIPT_DIR / "knowledge" / "project_frontend_diagnosis.py"
EXPAND_SCRIPT = SCRIPT_DIR / "execute" / "expand_candidates.py"
OUT_ROOT = default_out_root()
ORFS_SEED_ROOT = default_seed_root()
DEFAULT_STATUS_JSON = resolve_path_env("R2G_ACQUIRE_STATUS_JSON", DATA_ROOT / "rtl_acquire_status.json")
DEFAULT_STATUS_LOG = resolve_path_env("R2G_ACQUIRE_STATUS_LOG", DATA_ROOT / "rtl_acquire_status.log")
SCOPED_RETRY_CANDIDATES = WORKSPACE_ROOT / "failures" / "failed_candidates_retry_candidates_scoped.csv"
POLICY_DIR = SCRIPT_DIR.parent / "references"
RUN_MANIFEST_LATEST = WORKSPACE_ROOT / "runs" / "run_manifest_latest.json"
COMMAND_HISTORY: list[dict] = []

def write_status(status_path: Path, payload: dict) -> None:
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def read_policy(path: Path) -> dict:
    payload = load_json(path)
    return payload if isinstance(payload, dict) else {}


def tracked_global_targets() -> dict[str, Path]:
    return {
        "failure_kb": POLICY_DIR / "failure_knowledge_base.md",
        "failure_strategy": POLICY_DIR / "failure_strategy.json",
        "scan_state": WORKSPACE_ROOT / "scan_state" / "downloads_scan_state.json",
        "failed_candidates_exclude": WORKSPACE_ROOT / "failures" / "failed_candidates_exclude.csv",
        "failed_candidates_retry": WORKSPACE_ROOT / "failures" / "failed_candidates_retry_candidates.csv",
        "auto_fix_plan": WORKSPACE_ROOT / "failures" / "auto_fix_plan.json",
        "repair_action_log": WORKSPACE_ROOT / "failures" / "repair_action_log.json",
        "failure_signatures": WORKSPACE_ROOT / "failures" / "failure_signatures.json",
        "failure_signature_actions": WORKSPACE_ROOT / "failures" / "failure_signature_actions.json",
        "failure_families": WORKSPACE_ROOT / "failures" / "failure_families.json",
        "failure_casebook": WORKSPACE_ROOT / "failures" / "failure_casebook.json",
        "failure_diagnosis": WORKSPACE_ROOT / "failures" / "failure_diagnosis.json",
        "design_quality_scores": WORKSPACE_ROOT / "quality" / "design_quality_scores.csv",
        "repo_quality_scores": WORKSPACE_ROOT / "quality" / "download_repo_quality.csv",
        "publish_validation": WORKSPACE_ROOT / "quality" / "publish_validation.json",
        "publish_eligible_designs": WORKSPACE_ROOT / "manifests" / "publish_eligible_designs.csv",
        "merged_manifest": default_merged_manifest(),
    }


# Variables that bind the CALLER's interpreter must not reach the graph venv
# (same set as expand_candidates.GRAPH_PYTHON_DROP_ENV, 9ba9bc4).
GRAPH_PYTHON_DROP_ENV = ("PYTHONHOME", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE")


def run(
    cmd: list[str],
    *,
    status_path: Path,
    log_path: Path,
    payload: dict,
    extra_env: dict[str, str] | None = None,
    drop_env: tuple[str, ...] = (),
) -> None:
    printable = " ".join(cmd)
    print("+", printable, flush=True)
    COMMAND_HISTORY.append({"phase": payload.get("phase", ""), "cmd": cmd[:]})
    payload["active_command"] = printable
    payload["updated_at"] = now_iso()
    write_status(status_path, payload)

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as logf:
        logf.write(f"\n[{now_iso()}] CMD {printable}\n")
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env={**{k: v for k, v in os.environ.items() if k not in drop_env},
                 **(extra_env or {})},
        )
        last_line = ""
        assert proc.stdout is not None
        for line in proc.stdout:
            logf.write(line)
            logf.flush()
            last_line = line.rstrip()
            payload["last_output_line"] = last_line
            payload["updated_at"] = now_iso()
            write_status(status_path, payload)
        ret = proc.wait()
        payload["last_return_code"] = ret
        payload["last_output_line"] = last_line
        payload["updated_at"] = now_iso()
        write_status(status_path, payload)
        if payload.get("phase") in {"batch_expand", "retry_expand"}:
            compact_status_log(log_path)
            refresh_design_stage_index(OUT_ROOT)
        if ret != 0:
            raise subprocess.CalledProcessError(ret, cmd)


def has_rows(path: Path) -> bool:
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    return len(lines) > 1


def candidate_count(path: Path) -> int:
    if not path.exists():
        return 0
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    return max(0, len(lines) - 1)


def defer_high_resource_candidates(candidate_csv: Path, active_csv: Path,
                                   deferred_csv: Path) -> tuple[Path, int]:
    """Keep predicted high-cost designs out of the bounded formal main track.

    This is a cost prediction, not a claim that the design is truly >= the
    mapped-cell ceiling. Deferred rows remain digest-bound to the same Expander
    bridge and are retained for a separate large-design qualification track.
    """
    with candidate_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"candidate CSV has no header: {candidate_csv}")
        fields = list(reader.fieldnames)
        rows = list(reader)
    deferred = [row for row in rows
                if (row.get("resource_tier") or "").strip().lower() == "high"]
    active = [row for row in rows
              if (row.get("resource_tier") or "").strip().lower() != "high"]

    def write_rows(path: Path, values: list[dict[str, str]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(values)
        os.replace(temporary, path)

    write_rows(active_csv, active)
    write_rows(deferred_csv, deferred)
    return active_csv, len(deferred)


def load_candidate_designs(path: Path) -> list[str]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return [row.get("design", "") for row in csv.DictReader(handle) if row.get("design", "")]


def load_index_statuses(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {row.get("design", ""): row.get("status", "") for row in csv.DictReader(handle) if row.get("design", "")}


def load_csv_designs(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as handle:
        return {row.get("design", "") for row in csv.DictReader(handle) if row.get("design", "")}


def reconcile_stale_status(previous: dict, candidate_hint: Path) -> tuple[str, str, str]:
    if candidate_count(candidate_hint) == 0:
        return (
            "completed",
            "recovered_completed",
            "previous expansion round was no longer alive and candidate list was empty; status auto-recovered to completed",
        )

    candidate_designs = load_candidate_designs(candidate_hint)
    if not candidate_designs:
        return (
            "completed",
            "recovered_completed",
            "previous expansion round was no longer alive and candidate csv had no rows; status auto-recovered to completed",
        )

    index_statuses = load_index_statuses(OUT_ROOT / "index.csv")
    if not all(design in index_statuses for design in candidate_designs):
        return (
            "stale_interrupted",
            "stale_detected",
            "previous expansion round was no longer alive and not all candidate designs were indexed; status marked stale",
        )

    quality_designs = load_csv_designs(WORKSPACE_ROOT / "quality" / "design_quality_scores.csv")
    publish_designs = load_csv_designs(WORKSPACE_ROOT / "manifests" / "publish_eligible_designs.csv")
    validation_ready = (WORKSPACE_ROOT / "quality" / "publish_validation.json").exists()

    if all(design in quality_designs for design in candidate_designs) and all(design in publish_designs for design in candidate_designs) and validation_ready:
        return (
            "completed",
            "recovered_completed",
            "previous expansion round was no longer alive, candidate designs were indexed, and downstream quality/publish artifacts were present; status auto-recovered to completed",
        )

    return (
        "stale_after_batch",
        "recovered_batch_complete",
        "previous expansion round was no longer alive but candidate designs were indexed; batch expansion completed and downstream post-processing was incomplete",
    )


def build_scoped_retry_candidates(original_candidate_csv: Path, retry_candidates_csv: Path, out_csv: Path) -> Path | None:
    if not original_candidate_csv.exists() or not retry_candidates_csv.exists():
        return None

    with original_candidate_csv.open(newline="", encoding="utf-8") as f:
        original_rows = list(csv.DictReader(f))
    if not original_rows:
        return None

    original_by_design = {row.get("design", ""): row for row in original_rows if row.get("design", "")}
    original_by_source = {row.get("source_path", ""): row for row in original_rows if row.get("source_path", "")}

    with retry_candidates_csv.open(newline="", encoding="utf-8") as f:
        retry_rows = list(csv.DictReader(f))

    # EXECUTION-AFFECTING fields the retry row may carry (held-out V3 frontend
    # cohort, "retry parameter loss"). The scoped rebuild used to emit a fixed
    # 8-column row, silently DROPPING every field auto_fix_failures had just
    # computed — so a retry generated as `synth_memory_max_bits=131072` was
    # re-run at the stock 4096 cap and reproduced the identical failure, forever.
    # These are taken from the RETRY row first (it is the repaired one), falling
    # back to the original candidate; `rtl_files`/`include_dirs` likewise, since
    # auto-fix can rewrite the bundle (sanitized sources, recovered closures).
    RETRY_FIRST_FIELDS = (
        "rtl_files", "include_dirs", "synth_variant", "synth_memory_max_bits",
        "synth_frontend", "resource_tier", "top_parameters", "defines",
        "base_design", "equiv_class", "variant_strategy",
        "expander_bridge_manifest", "expander_design_id",
    )
    fieldnames = [
        "source_group",
        "design",
        "priority",
        "expected_top",
        "source_path",
        "notes",
        *RETRY_FIRST_FIELDS,
    ]
    scoped_rows: list[dict[str, str]] = []
    seen_designs: set[str] = set()

    for retry_row in retry_rows:
        design = retry_row.get("design", "")
        source_path = retry_row.get("source_path", "")
        original = original_by_design.get(design) or original_by_source.get(source_path)
        if not original:
            continue
        scoped_design = original.get("design", design)
        if not scoped_design or scoped_design in seen_designs:
            continue
        seen_designs.add(scoped_design)
        row = {
            "source_group": original.get("source_group") or original.get("source") or "",
            "design": scoped_design,
            "priority": original.get("priority") or retry_row.get("priority") or "high",
            "expected_top": original.get("expected_top") or retry_row.get("expected_top") or "top",
            # The repaired source_path wins: auto-fix may have written a
            # sanitized/materialized bundle that the original row cannot name.
            "source_path": retry_row.get("source_path") or original.get("source_path") or source_path,
            "notes": retry_row.get("notes") or original.get("notes", ""),
        }
        for field in RETRY_FIRST_FIELDS:
            row[field] = (retry_row.get(field) or "").strip() or original.get(field, "")
        scoped_rows.append(row)

    if not scoped_rows:
        return None

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(scoped_rows)
    return out_csv


def select_retry_candidates(
    *,
    candidate_csv: Path | None,
    retry_candidates_csv: Path,
    auto_fix_retry_csv: Path | None,
    scoped_out_csv: Path,
    retry_scope: str,
) -> Path | None:
    source = (
        auto_fix_retry_csv
        if auto_fix_retry_csv is not None and has_rows(auto_fix_retry_csv)
        else retry_candidates_csv
    )
    if retry_scope == "scoped" and candidate_csv is not None:
        return build_scoped_retry_candidates(candidate_csv, source, scoped_out_csv)
    return source if has_rows(source) else None


def runnable_high_mem_designs(rows: list[dict], priorities) -> list[str]:
    """The resource_tier=high designs that WOULD actually run this round, i.e.
    those that pass the same --priorities filter the batch expander applies.
    Only these can legitimately trigger the high-mem round guard: a high-mem row
    filtered out by priority (e.g. priority=low while running --priorities high)
    was never going to run, so it must NOT hard-block the round
    (failure-patterns.md #38). Mirrors expand_candidates.main()'s filter."""
    allowed = set(priorities or [])
    runnable = [r for r in rows if r.get("priority") in allowed] if allowed else rows
    return [r.get("design") for r in runnable
            if (r.get("resource_tier") or "").strip().lower() == "high"]


def main() -> None:
    parser = argparse.ArgumentParser(description="One-shot orchestration for nangate45 raw graph expansion.")
    parser.add_argument("--candidate-csv", type=Path, default=None)
    parser.add_argument("--repo-manifest-csv", type=Path, default=None)
    parser.add_argument("--clone-missing", action="store_true", help="Clone missing repos from a repo manifest into _downloads before discover/expand.")
    parser.add_argument("--discover", action="store_true", help="Discover new candidates from _downloads before running.")
    parser.add_argument("--expander-corpus-root", type=Path,
                        help="Import candidates from a certified rtl-expander snapshot.")
    parser.add_argument("--expander-snapshot",
                        help="Snapshot ID/path; default is the latest certified release.")
    parser.add_argument("--expander-view", choices=["public_export_allowed"],
                        default="public_export_allowed")
    parser.add_argument("--expander-out", type=Path,
                        default=WORKSPACE_ROOT / "candidates" / "rtl_expander_candidates.csv")
    parser.add_argument("--expander-formal-target", type=int, default=0,
                        help="After R2G qualification, select this many balanced candidates; 0 disables formal selection.")
    parser.add_argument("--expander-formal-platform", default="sky130hd",
                        help="Frozen ORFS platform used by formal Expander qualification.")
    parser.add_argument("--expander-qualified-out", type=Path,
                        default=WORKSPACE_ROOT / "candidates" / "rtl_expander_qualified_selected.csv")
    parser.add_argument("--expander-selection-manifest", type=Path,
                        default=WORKSPACE_ROOT / "manifests" / "rtl_expander_qualified_selection.json")
    parser.add_argument("--expander-large-design-out", type=Path,
                        default=WORKSPACE_ROOT / "candidates" / "rtl_expander_large_design_track.csv")
    parser.add_argument("--expander-cost-deferred-out", type=Path,
                        default=WORKSPACE_ROOT / "candidates" / "rtl_expander_cost_deferred.csv")
    parser.add_argument("--expander-min-mapped-cells", type=int, default=100)
    parser.add_argument("--expander-max-mapped-cells-exclusive", type=int, default=100000)
    parser.add_argument("--expander-max-per-repository", type=int, default=4)
    parser.add_argument("--expander-defer-high-resource", action="store_true",
                        help="Cost guard: defer Expander resource_tier=high rows to a supplementary track before ORFS.")
    parser.add_argument("--downloads-root", type=Path, default=DOWNLOADS_ROOT)
    parser.add_argument("--discovered-out", type=Path, default=WORKSPACE_ROOT / "candidates" / "downloads_discovered_candidates.csv")
    parser.add_argument("--priorities", nargs="+", default=["high", "medium", "low"])
    parser.add_argument("--round-index", type=int, default=0)
    parser.add_argument("--status-json", type=Path, default=DEFAULT_STATUS_JSON)
    parser.add_argument("--status-log", type=Path, default=DEFAULT_STATUS_LOG)
    parser.add_argument("--skip-batch", action="store_true")
    parser.add_argument("--skip-classify", action="store_true")
    parser.add_argument("--run-retry", action="store_true", help="If retry candidates are emitted, rerun them once.")
    parser.add_argument("--skip-refresh", action="store_true")
    parser.add_argument("--skip-rebuild-index", action="store_true")
    parser.add_argument("--skip-duplicates", action="store_true")
    parser.add_argument("--skip-summary", action="store_true")
    parser.add_argument("--skip-scale-report", action="store_true")
    parser.add_argument("--skip-quality-report", action="store_true")
    parser.add_argument("--skip-design-score", action="store_true")
    parser.add_argument("--cleanup-rejected", action="store_true")
    parser.add_argument("--delete-rejected", action="store_true")
    parser.add_argument("--allow-high-mem", action="store_true", help="Allow candidates tagged resource_tier=high to run on this node.")
    parser.add_argument("--candidate-policy-json", type=Path, default=POLICY_DIR / "candidate_policy.json")
    parser.add_argument("--repair-policy-json", type=Path, default=POLICY_DIR / "repair_policy.json")
    parser.add_argument("--quality-policy-json", type=Path, default=POLICY_DIR / "quality_policy.json")
    parser.add_argument("--mutation-policy-json", type=Path, default=POLICY_DIR / "mutation_policy.json")
    parser.add_argument("--publish-policy-json", type=Path, default=POLICY_DIR / "publish_policy.json")
    parser.add_argument("--llm-repair-policy-json", type=Path, default=POLICY_DIR / "llm_repair_policy.json")
    parser.add_argument("--versioning-policy-json", type=Path, default=POLICY_DIR / "versioning_policy.json")
    parser.add_argument("--skip-validation-gate", action="store_true")
    parser.add_argument("--target-accepted", type=int, default=0,
                        help="stop synthesizing once this many designs passed the filters "
                             "(best-fit candidates run first)")
    acquire_filters.add_cli_args(parser)
    args = parser.parse_args()
    candidate_policy = read_policy(args.candidate_policy_json)
    # Filters: the policy file's "filters" block gives the standing defaults, a
    # flag on the command line overrides the matching field. They are resolved
    # ONCE here and handed to every stage as flags, so discovery and synthesis
    # can never disagree about what is being looked for.
    try:
        cli_spec = acquire_filters.FilterSpec.from_args(args)
        filter_spec = acquire_filters.FilterSpec.from_dict({
            **{k: v for k, v in (candidate_policy.get("filters") or {}).items()
               if not k.startswith("_")},
            **cli_spec.to_dict(drop_defaults=True)})
    except ValueError as exc:
        raise SystemExit(f"bad filter: {exc}")
    filter_cli = filter_spec.to_cli() + (
        ["--filter-verify-predicted"] if args.filter_verify_predicted else [])
    expand_filter_cli = filter_cli + (
        ["--target-accepted", str(args.target_accepted)] if args.target_accepted else [])
    repair_policy = read_policy(args.repair_policy_json)
    quality_policy = read_policy(args.quality_policy_json)
    mutation_policy = read_policy(args.mutation_policy_json)
    publish_policy = read_policy(args.publish_policy_json)
    llm_repair_policy = read_policy(args.llm_repair_policy_json)
    versioning_policy = read_policy(args.versioning_policy_json)
    if args.status_json.exists():
        try:
            previous = json.loads(args.status_json.read_text(encoding="utf-8"))
        except Exception:
            previous = {}
        if previous.get("state") == "running" and not pid_is_alive(previous.get("pid")):
            candidate_hint = previous.get("candidate_csv") or str(args.discovered_out)
            state, phase, message = reconcile_stale_status(previous, Path(candidate_hint))
            previous["state"] = state
            previous["phase"] = phase
            previous["last_output_line"] = message
            previous["updated_at"] = now_iso()
            write_status(args.status_json, previous)

    payload = {
        "workflow": "rtl-acquire",
        "state": "running",
        "pid": os.getpid(),
        "round_index": args.round_index,
        "phase": "init",
        "repo_manifest_csv": str(args.repo_manifest_csv) if args.repo_manifest_csv else "",
        "candidate_csv": str(args.candidate_csv) if args.candidate_csv else "",
        "expander_corpus_root": str(args.expander_corpus_root) if args.expander_corpus_root else "",
        "expander_snapshot": args.expander_snapshot or "",
        "expander_formal_target": args.expander_formal_target,
        "expander_formal_platform": args.expander_formal_platform,
        "priorities": args.priorities,
        "active_command": "",
        "last_output_line": "",
        "last_return_code": 0,
        "updated_at": now_iso(),
    }
    global_before = snapshot_global_targets(tracked_global_targets())
    run_manifest = {
        "workflow": "rtl-acquire",
        "started_at": now_iso(),
        "status_json": str(args.status_json),
        "status_log": str(args.status_log),
        "workspace_root": str(WORKSPACE_ROOT),
        "orfs_seed_root": str(ORFS_SEED_ROOT),
        "out_root": str(OUT_ROOT),
        "round_index": args.round_index,
        "policies": {
            "candidate_policy_json": str(args.candidate_policy_json),
            "repair_policy_json": str(args.repair_policy_json),
            "quality_policy_json": str(args.quality_policy_json),
            "mutation_policy_json": str(args.mutation_policy_json),
            "publish_policy_json": str(args.publish_policy_json),
            "llm_repair_policy_json": str(args.llm_repair_policy_json),
            "versioning_policy_json": str(args.versioning_policy_json),
            "candidate_policy": candidate_policy,
            "acquisition_filters": filter_spec.to_dict(drop_defaults=True),
            "repair_policy": repair_policy,
            "quality_policy": quality_policy,
            "mutation_policy": mutation_policy,
            "publish_policy": publish_policy,
            "llm_repair_policy": llm_repair_policy,
            "versioning_policy": versioning_policy,
        },
        "commands": [],
        "global_side_effects": {},
        "publish_gate": {"eligible_for_publish": False, "validation_pass": None},
        "dataset_snapshot": {},
    }
    write_status(args.status_json, payload)

    candidate_csv = args.candidate_csv
    publish_blocked = False
    try:
        if args.delete_rejected and not mutation_policy.get("allow_delete_rejected", False):
            raise SystemExit("delete_rejected is blocked by mutation_policy.json")

        intake_modes = int(args.candidate_csv is not None) + int(args.discover) + int(args.expander_corpus_root is not None)
        if intake_modes > 1:
            raise SystemExit("choose exactly one intake mode: --candidate-csv, --discover, or --expander-corpus-root")
        if args.expander_formal_target and args.expander_corpus_root is None:
            raise SystemExit("--expander-formal-target requires --expander-corpus-root")
        if args.expander_formal_target < 0:
            raise SystemExit("--expander-formal-target cannot be negative")

        if args.clone_missing and args.repo_manifest_csv is None:
            payload["state"] = "failed"
            payload["phase"] = "error"
            payload["last_output_line"] = "--clone-missing requires --repo-manifest-csv"
            payload["updated_at"] = now_iso()
            write_status(args.status_json, payload)
            raise SystemExit("--clone-missing requires --repo-manifest-csv")

        if args.clone_missing and args.repo_manifest_csv is not None:
            payload["phase"] = "clone_repos"
            run(
                [
                    PYTHON_BIN,
                    str(CLONE_REPO_SCRIPT),
                    "--repo-manifest-csv",
                    str(args.repo_manifest_csv),
                    "--downloads-root",
                    str(args.downloads_root),
                ],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )
        if args.expander_corpus_root is not None:
            payload["phase"] = "import_expander_snapshot"
            import_cmd = [
                PYTHON_BIN,
                str(IMPORT_EXPANDER_SCRIPT),
                "--corpus-root",
                str(args.expander_corpus_root),
                "--view",
                args.expander_view,
                "--output-csv",
                str(args.expander_out),
            ]
            if args.expander_snapshot:
                import_cmd.extend(["--snapshot", args.expander_snapshot])
            run(import_cmd, status_path=args.status_json, log_path=args.status_log, payload=payload)
            candidate_csv = args.expander_out
            if args.expander_formal_target and args.expander_defer_high_resource:
                payload["phase"] = "expander_cost_guard"
                active_csv = args.expander_out.with_name(
                    f"{args.expander_out.stem}.bounded{args.expander_out.suffix}")
                candidate_csv, deferred_count = defer_high_resource_candidates(
                    args.expander_out, active_csv, args.expander_cost_deferred_out)
                payload["expander_cost_deferred_count"] = deferred_count
                payload["expander_cost_deferred_csv"] = str(args.expander_cost_deferred_out)
            payload["candidate_csv"] = str(candidate_csv)
            payload["updated_at"] = now_iso()
            write_status(args.status_json, payload)
        if args.discover:
            payload["phase"] = "discover"
            run(
                [
                    PYTHON_BIN,
                    str(DISCOVER_SCRIPT),
                    "--downloads-root",
                    str(args.downloads_root),
                    "--out-csv",
                    str(args.discovered_out),
                    *(["--repo-manifest-csv", str(args.repo_manifest_csv)] if args.repo_manifest_csv else []),
                    *filter_cli,
                ],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )
            candidate_csv = args.discovered_out
            payload["candidate_csv"] = str(candidate_csv)
            payload["updated_at"] = now_iso()
            write_status(args.status_json, payload)

        if candidate_csv is None and not args.skip_batch:
            payload["state"] = "failed"
            payload["phase"] = "error"
            payload["last_output_line"] = "need --candidate-csv or --discover unless --skip-batch is set"
            payload["updated_at"] = now_iso()
            write_status(args.status_json, payload)
            raise SystemExit("need --candidate-csv or --discover unless --skip-batch is set")

        if not args.skip_batch:
            if candidate_csv and candidate_csv.exists() and not args.allow_high_mem:
                try:
                    rows = list(csv.DictReader(candidate_csv.open(newline="", encoding="utf-8")))
                except Exception:
                    rows = []
                if runnable_high_mem_designs(rows, args.priorities):
                    payload["state"] = "blocked_high_mem"
                    payload["phase"] = "resource_guard"
                    payload["last_output_line"] = "resource_tier=high candidates detected; rerun with --allow-high-mem on a high-memory node"
                    payload["updated_at"] = now_iso()
                    write_status(args.status_json, payload)
                    raise SystemExit(payload["last_output_line"])
            payload["phase"] = "batch_expand"
            batch_cmd = [
                PYTHON_BIN,
                str(EXPAND_SCRIPT),
                "--candidate-csv",
                str(candidate_csv),
                "--out-root",
                str(OUT_ROOT),
                "--priorities",
                *args.priorities,
                *expand_filter_cli,
            ]
            run(
                batch_cmd,
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
                extra_env=({"R2G_ACQUIRE_PLATFORM": args.expander_formal_platform}
                           if args.expander_formal_target else None),
            )
            run_manifest["commands"].append({"phase": payload["phase"], "cmd": batch_cmd})

        if not args.skip_classify and repair_policy.get("enable_failure_classification", True):
            payload["phase"] = "classify_failures"
            run([PYTHON_BIN, str(CLASSIFY_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
            if repair_policy.get("enable_auto_fix", True):
                payload["phase"] = "auto_fix_failures"
                run([PYTHON_BIN, str(AUTO_FIX_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
            if repair_policy.get("enable_failure_kb_candidate_refresh", True):
                payload["phase"] = "failure_kb_candidates"
                run([PYTHON_BIN, str(FAILURE_KB_CANDIDATES_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
            if mutation_policy.get("allow_failure_kb_refresh", True) and repair_policy.get("enable_failure_kb_refresh", True):
                payload["phase"] = "refresh_failure_knowledge_base"
                run([PYTHON_BIN, str(REFRESH_FAILURE_KB_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        auto_fix_retry_csv: Path | None = None
        if AUTO_FIX_PLAN.exists():
            try:
                plan = json.loads(AUTO_FIX_PLAN.read_text(encoding="utf-8"))
            except Exception:
                plan = {}
            plan_retry = (plan.get("retry_candidates_csv") or "").strip()
            if plan_retry:
                auto_fix_retry_csv = Path(plan_retry)
        retry_csv: Path | None = None
        if args.run_retry:
            retry_csv = select_retry_candidates(
                candidate_csv=candidate_csv,
                retry_candidates_csv=RETRY_CANDIDATES,
                auto_fix_retry_csv=auto_fix_retry_csv,
                scoped_out_csv=SCOPED_RETRY_CANDIDATES,
                retry_scope=str(repair_policy.get("retry_scope_for_curated_wave", "scoped")),
            )

        if args.run_retry and repair_policy.get("enable_retry_wave", True) and retry_csv is not None and has_rows(retry_csv):
            payload["phase"] = "retry_expand"
            run(
                [
                    PYTHON_BIN,
                    str(EXPAND_SCRIPT),
                    "--candidate-csv",
                    str(retry_csv),
                    "--out-root",
                    str(OUT_ROOT),
                    "--priorities",
                    "high",
                    "medium",
                    "low",
                    *filter_cli,
                ],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
                extra_env=({"R2G_ACQUIRE_PLATFORM": args.expander_formal_platform}
                           if args.expander_formal_target else None),
            )
            if not args.skip_classify:
                payload["phase"] = "reclassify_failures"
                run([PYTHON_BIN, str(CLASSIFY_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
                if repair_policy.get("enable_failure_kb_candidate_refresh", True):
                    payload["phase"] = "refresh_failure_kb_candidates"
                    run([PYTHON_BIN, str(FAILURE_KB_CANDIDATES_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
                if mutation_policy.get("allow_failure_kb_refresh", True) and repair_policy.get("enable_failure_kb_refresh", True):
                    payload["phase"] = "refresh_failure_knowledge_base"
                    run([PYTHON_BIN, str(REFRESH_FAILURE_KB_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if args.expander_formal_target:
            payload["phase"] = "select_expander_qualified_candidates"
            selection_cmd = [
                PYTHON_BIN,
                str(SELECT_EXPANDER_SCRIPT),
                "--candidate-csv", str(candidate_csv),
                "--qualification-index", str(OUT_ROOT / "index.csv"),
                "--out-root", str(OUT_ROOT),
                "--output-csv", str(args.expander_qualified_out),
                "--selection-manifest", str(args.expander_selection_manifest),
                "--large-design-csv", str(args.expander_large_design_out),
                "--target", str(args.expander_formal_target),
                "--minimum-mapped-cells", str(args.expander_min_mapped_cells),
                "--maximum-mapped-cells-exclusive", str(args.expander_max_mapped_cells_exclusive),
                "--max-candidates-per-repository", str(args.expander_max_per_repository),
                "--platform", args.expander_formal_platform,
                "--require-target",
            ]
            run(selection_cmd, status_path=args.status_json, log_path=args.status_log,
                payload=payload)
            payload["expander_qualified_csv"] = str(args.expander_qualified_out)
            payload["expander_selection_manifest"] = str(args.expander_selection_manifest)
            run_manifest["commands"].append({"phase": payload["phase"], "cmd": selection_cmd})

        # Project frontend failure classes into each failed candidate's
        # reports/diagnosis.json and re-ingest, so knowledge.sqlite
        # failure_events carry the synth-frontend class (not just
        # orfs-fail-synth). Journal->knowledge promoter contract: the JSON
        # casebook stays the hypothesis side; distilled classes land in tables.
        if not args.skip_classify:
            payload["phase"] = "project_frontend_diagnosis"
            run([PYTHON_BIN, str(PROJECT_DIAGNOSIS_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if not args.skip_rebuild_index:
            payload["phase"] = "rebuild_external_index"
            run([PYTHON_BIN, str(REBUILD_INDEX_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if not args.skip_duplicates and quality_policy.get("enable_duplicate_audit", True):
            payload["phase"] = "deduplicate_netlists"
            run([PYTHON_BIN, str(DEDUP_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if not args.skip_summary and quality_policy.get("enable_external_summary", True):
            payload["phase"] = "summarize"
            run([PYTHON_BIN, str(SUMMARIZE_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if not args.skip_scale_report and quality_policy.get("enable_dataset_scale_report", True):
            # The scale report loads .pt graphs -> needs the torch venv, same
            # SKIP-with-HINT semantics as def-graph's graph stage.
            gpython = graph_python()
            if gpython:
                payload["phase"] = "dataset_scale_report"
                start_error = graph_python_start_error(gpython, GRAPH_PYTHON_DROP_ENV)
                if start_error:
                    raise RuntimeError(start_error)
                run([gpython, str(SCALE_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload,
                    drop_env=GRAPH_PYTHON_DROP_ENV)
            else:
                print("HINT: R2G_GRAPH_PYTHON unset — skipping dataset_scale_report (needs torch).", flush=True)

        if not args.skip_design_score and quality_policy.get("enable_design_quality_scoring", True):
            payload["phase"] = "design_quality_report"
            run([PYTHON_BIN, str(DESIGN_SCORE_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        payload["phase"] = "build_publish_candidates"
        run(
            [PYTHON_BIN, str(BUILD_PUBLISH_CANDIDATES_SCRIPT), "--publish-policy-json", str(args.publish_policy_json)],
            status_path=args.status_json,
            log_path=args.status_log,
            payload=payload,
        )

        if not args.skip_quality_report and quality_policy.get("enable_repo_quality_scoring", True):
            payload["phase"] = "quality_report"
            score_cmd = [PYTHON_BIN, str(SCORE_SCRIPT)]
            if candidate_policy.get("discover_defaults", {}).get("reject_if_all_small", False):
                score_cmd.append("--reject-if-all-small")
            run(score_cmd, status_path=args.status_json, log_path=args.status_log, payload=payload)
            if args.cleanup_rejected and mutation_policy.get("allow_cleanup_rejected", True):
                payload["phase"] = "cleanup_rejected_repos"
                cleanup_cmd = [PYTHON_BIN, str(CLEANUP_SCRIPT)]
                if args.delete_rejected:
                    cleanup_cmd.append("--delete")
                run(cleanup_cmd, status_path=args.status_json, log_path=args.status_log, payload=payload)

        if not args.skip_validation_gate and publish_policy.get("enable_validation_gate", True):
            payload["phase"] = "validation_gate"
            run(
                [PYTHON_BIN, str(VALIDATE_PUBLISH_SCRIPT), "--publish-policy-json", str(args.publish_policy_json)],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )
            validation = load_json(WORKSPACE_ROOT / "quality" / "publish_validation.json")
            validation_pass = bool(validation.get("pass", False))
            run_manifest["publish_gate"]["validation_pass"] = validation_pass
            if publish_policy.get("require_validation_pass_for_manifest_refresh", True) and not validation_pass:
                publish_blocked = True
                payload["state"] = "blocked_validation"
                payload["phase"] = "validation_gate"
                payload["last_output_line"] = "publish validation failed; merged manifest refresh skipped"
                payload["updated_at"] = now_iso()
                write_status(args.status_json, payload)
                run_manifest["publish_gate"]["eligible_for_publish"] = False
            elif not publish_blocked:
                run_manifest["publish_gate"]["eligible_for_publish"] = True
        else:
            run_manifest["publish_gate"]["validation_pass"] = None
            run_manifest["publish_gate"]["eligible_for_publish"] = not publish_blocked

        if not args.skip_refresh and run_manifest["publish_gate"]["eligible_for_publish"]:
            payload["phase"] = "refresh_manifest"
            run(
                [PYTHON_BIN, str(REFRESH_SCRIPT), "--use-publish-eligible", "--publish-eligible-csv", str(WORKSPACE_ROOT / "manifests" / "publish_eligible_designs.csv")],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )

        payload["phase"] = "failure_casebook"
        run([PYTHON_BIN, str(FAILURE_CASEBOOK_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        payload["phase"] = "failure_diagnosis"
        run([PYTHON_BIN, str(FAILURE_DIAGNOSIS_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)

        if repair_policy.get("enable_llm_long_tail_queue", True):
            payload["phase"] = "build_llm_repair_cases"
            run(
                [PYTHON_BIN, str(LLM_REPAIR_CASES_SCRIPT), "--policy-json", str(args.llm_repair_policy_json)],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )

        if mutation_policy.get("allow_failure_strategy_score_update", True):
            payload["phase"] = "update_failure_strategy"
            run([PYTHON_BIN, str(UPDATE_STRATEGY_SCRIPT)], status_path=args.status_json, log_path=args.status_log, payload=payload)
        if mutation_policy.get("allow_signature_action_apply", True):
            payload["phase"] = "auto_signature_actions"
            run([PYTHON_BIN, str(AUTO_SIGNATURE_ACTIONS), "--apply"], status_path=args.status_json, log_path=args.status_log, payload=payload)
        if mutation_policy.get("record_dataset_snapshot", True) and versioning_policy.get("record_dataset_snapshot", True):
            payload["phase"] = "record_dataset_snapshot"
            run(
                [PYTHON_BIN, str(DATASET_SNAPSHOT_SCRIPT), "--policy-json", str(args.versioning_policy_json)],
                status_path=args.status_json,
                log_path=args.status_log,
                payload=payload,
            )
            run_manifest["dataset_snapshot"] = {
                "json": str(WORKSPACE_ROOT / "runs" / "dataset_snapshot_latest.json"),
                "md": str(WORKSPACE_ROOT / "runs" / "dataset_snapshot_latest.md"),
            }
        payload["phase"] = "refresh_design_stage_index"
        refresh_design_stage_index(OUT_ROOT)

        payload["state"] = "blocked_validation" if publish_blocked else "completed"
        payload["phase"] = "done"
        payload["active_command"] = ""
        payload["updated_at"] = now_iso()
        write_status(args.status_json, payload)
    except Exception as exc:
        payload["state"] = "failed"
        payload["phase"] = "error"
        payload["active_command"] = ""
        payload["last_output_line"] = f"{type(exc).__name__}: {exc}"
        payload["updated_at"] = now_iso()
        write_status(args.status_json, payload)
        run_manifest["state"] = "failed"
        run_manifest["error"] = f"{type(exc).__name__}: {exc}"
        run_manifest["ended_at"] = now_iso()
        run_manifest["commands"] = COMMAND_HISTORY[:]
        run_manifest["global_side_effects"] = changed_global_targets(global_before, snapshot_global_targets(tracked_global_targets()))
        write_run_manifest(WORKSPACE_ROOT / "runs", RUN_MANIFEST_LATEST, run_manifest)
        raise
    run_manifest["state"] = payload["state"]
    run_manifest["ended_at"] = now_iso()
    run_manifest["commands"] = COMMAND_HISTORY[:]
    run_manifest["global_side_effects"] = changed_global_targets(global_before, snapshot_global_targets(tracked_global_targets()))
    write_run_manifest(WORKSPACE_ROOT / "runs", RUN_MANIFEST_LATEST, run_manifest)


if __name__ == "__main__":
    main()
