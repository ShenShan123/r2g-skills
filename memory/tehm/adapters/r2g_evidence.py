"""R2G real-evidence capture adapter (design doc 21.2, 20.4).

Reads a real R2G project dir the way the legacy loop leaves it and emits one
canonical ``ExecutionRecord`` per fix-log iteration:

    project/
      constraints/config.mk            -> before/after config (cumulative snapshots)
      constraints/constraint.sdc
      reports/{drc,lvs,rcx,timing_check,route,ppa}.json  -> state reports
      reports/fix_log.jsonl            -> one row per repair iteration (transition)
      backend/RUN_*/stage_log.jsonl    -> run/stage metadata

Each ``fix_log.jsonl`` row (the exact schema ``fix_signoff.sh _log_iter``
writes) becomes one Verified State Transition: before = pre-fix snapshot,
action = strategy + config_delta, after = post-fix snapshot, observation delta
and verification derived from the row's own verdict/counts — never fabricated.

Honesty notes:
  * No per-iteration report files are kept on disk, so non-target reports reuse
    the final on-disk snapshot; the target check's before/after counts come from
    the fix_log row itself (the authoritative per-iteration evidence).
  * ``original_failure`` / outcome are derived only from observed verdicts and
    counts; anything unknown stays UNKNOWN (H3).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from tehm.canonical.capture import CaptureReceipt, ExecutionRecord, capture
from tehm.graph.feature_extractor import check_is_clean

SIGNOFF_CHECKS = ("drc", "lvs", "rcx", "timing_check", "route")
CLEAN_VERDICTS = frozenset({"cleared", "win"})
_IMPROVEMENT_VERDICTS = CLEAN_VERDICTS | {"applied", "improved", "pass"}

# check name -> oracle type (design doc 12 tiers; signoff checks = regression scope)
_ORACLE_TYPE = {
    "drc": "REGRESSION",
    "lvs": "REGRESSION",
    "rcx": "REGRESSION",
    "timing": "TARGET_TEST",
    "timing_check": "TARGET_TEST",
    "route": "TARGET_TEST",
    "orfs_stage": "TARGET_TEST",
}


def capture_rows(conn, store, rows: list[dict]) -> int:
    """Capture fix_log-style rows that carry their own ``design`` / ``platform`` (e.g. the
    Phase G component trials) through the same record builder as a live project; one
    synthetic evidence bundle per design. Returns the number of captured transitions."""
    by_design: dict[tuple, list] = {}
    for r in rows:
        by_design.setdefault((r["design"], r["platform"]), []).append(r)
    records = []
    for (design, platform), rs in sorted(by_design.items(), key=lambda kv: str(kv[0])):
        evidence = {"project": Path("/rows") / str(design), "config": {
            "DESIGN_NAME": design, "PLATFORM": platform}, "reports": {}, "stage_log": [],
            "fix_log": rs}
        records.extend(build_execution_records(evidence))
    return len(_capture_batch(conn, store, records))


def capture_r2g_project(conn, store, project: Path,
                        *, materialized_at: str | None = None) -> list[CaptureReceipt]:
    """Capture every repair transition from a real R2G project dir.

    Returns one ``CaptureReceipt`` per captured transition (empty when the
    project has no ``reports/fix_log.jsonl`` — a clean run produces no
    transition, and nothing is fabricated).
    """
    evidence = collect_execution_evidence(project)
    return _capture_batch(conn, store, build_execution_records(evidence), materialized_at=materialized_at)


class CaptureConflict(ValueError):
    """Different content under the same capture identity (P1c exit condition, user review 2026-10-09): the
    import is aborted (all or nothing), never silently skipped. ``conflicts``: [(record_id, [fields])]."""

    def __init__(self, conflicts):
        self.conflicts = list(conflicts)
        super().__init__("capture conflict: different content under the same identity: " + "; ".join(
            "%s differs in %s" % (rid, ",".join(fields) or "?") for rid, fields in self.conflicts))


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def record_identity(*, design, platform, session, check, iteration, ts) -> tuple[str, dict]:
    """(record_id, scope) of one physical attempt: (design, platform, fix session, check, iteration, log time).
    Equal session / iteration names in different designs or runs never merge; the strategy label is not part
    of it, so a relabelled copy is the same attempt (and a content conflict if anything differs)."""
    scope = {"design": design, "platform": platform, "session": session, "check": check,
             "iter": iteration, "ts": ts}
    h = hashlib.sha256(_canonical(scope).encode()).hexdigest()[:16]
    return f"r2g:{design}:{session}:{check}:iter{iteration}:{h}", scope


def _stored_records(conn, record_id: str) -> list[dict]:
    """Provenance of the attempts (or, in older stores, transitions) already captured for ``record_id``."""
    from tehm import db as tehm_db
    if tehm_db.has_attempts(conn):
        rows = [json.loads(p or "{}") for (p,) in conn.execute(
            "SELECT provenance_json FROM tehm_attempts WHERE record_id=?", (record_id,))]
        if rows:
            return rows
    return [json.loads(p or "{}") for (p,) in conn.execute(
        "SELECT provenance_json FROM tehm_transitions WHERE json_extract(provenance_json, '$.record_id')=?",
        (record_id,))]


def _differing_fields(a: dict | None, b: dict | None) -> list[str]:
    if not isinstance(a, dict) or not isinstance(b, dict):
        return ["record"]
    return sorted(k for k in set(a) | set(b) if _canonical(a.get(k)) != _canonical(b.get(k)))


def _capture_batch(conn, store, records, *, materialized_at=None) -> list[CaptureReceipt]:
    """Capture a batch of records in ONE transaction: all or nothing (an interrupted ingest leaves no
    partial evidence), and the store watermark bumped with the batch. A record whose identity is already
    captured with the SAME content digest is skipped (re-import adds nothing); the same identity with
    DIFFERENT content -- stored, or earlier in this batch -- raises CaptureConflict and rolls back."""
    from tehm import db as tehm_db
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        receipts, conflicts, seen = [], [], {}
        for r in records:
            prov = r.provenance or {}
            digest = prov.get("record_digest")
            prior = seen.get(r.record_id)
            stored = _stored_records(conn, r.record_id) if prior is None else [prior]
            if stored:
                same = [p for p in stored if p.get("record_digest") == digest and digest]
                if len(same) != len(stored):
                    other = next(p for p in stored if p.get("record_digest") != digest or not digest)
                    conflicts.append((r.record_id, _differing_fields(other.get("record_row"), prov.get("record_row"))))
                continue                                  # same identity, same content: already captured
            seen[r.record_id] = prov
            receipts.append(capture(conn, store, r, materialized_at=materialized_at))
        if conflicts:
            raise CaptureConflict(conflicts)
        if receipts:
            tehm_db.bump_watermark(conn)
        if own:
            conn.commit()
        return receipts
    except BaseException:
        if own:
            conn.rollback()
        raise


# ---------------------------------------------------------------------------
# Evidence collection
# ---------------------------------------------------------------------------

def collect_execution_evidence(project: Path) -> dict:
    """Normalize the on-disk evidence of one project dir."""
    project = Path(project)
    return {
        "project": project,
        "design_name": None,
        "platform": None,
        "config": parse_config_mk(_maybe_read(project / "constraints" / "config.mk")),
        "reports": read_reports(project),
        "stage_log": read_stage_log(project),
        "fix_log": read_fix_log(project),
    }


def parse_config_mk(text: str) -> dict:
    """Parse ``export KEY = value`` / ``export KEY=value`` lines (skip comments)."""
    cfg: dict = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not stripped.startswith("export "):
            continue
        kv = stripped[len("export "):]
        if "=" not in kv:
            continue
        key, _, value = kv.partition("=")
        cfg[key.strip()] = value.strip()
    return cfg


def read_reports(project: Path) -> dict:
    reports: dict = {}
    reports_dir = project / "reports"
    if not reports_dir.is_dir():
        return reports
    for name in SIGNOFF_CHECKS + ("ppa", "diagnosis"):
        path = reports_dir / f"{name}.json"
        if path.exists():
            data = _load_json(path)
            if isinstance(data, dict):
                reports[name] = data
    return reports


def read_stage_log(project: Path) -> list[dict]:
    lines = _read_jsonl(project / "backend" / "stage_log.jsonl")
    # stage_log.jsonl may live under backend/RUN_*/; try the newest run dir.
    if not lines:
        backend = project / "backend"
        if backend.is_dir():
            runs = sorted(backend.glob("RUN_*"))
            for run in reversed(runs):
                lines = _read_jsonl(run / "stage_log.jsonl")
                if lines:
                    break
    return lines


def read_fix_log(project: Path) -> list[dict]:
    return _read_jsonl(project / "reports" / "fix_log.jsonl")


# ---------------------------------------------------------------------------
# ExecutionRecord construction
# ---------------------------------------------------------------------------

def build_execution_records(evidence: dict) -> list[ExecutionRecord]:
    """One ExecutionRecord per fix-log iteration, grouped by fix session."""
    config = evidence["config"]
    reports = evidence["reports"]
    fix_log = evidence["fix_log"]
    project = evidence["project"]
    design_name = config.get("DESIGN_NAME")
    platform = config.get("PLATFORM")

    records: list[ExecutionRecord] = []
    if not fix_log:
        return records

    sessions: dict[str, list[dict]] = {}
    for row in fix_log:
        sid = str(row.get("fix_session_id") or "unknown_session")
        sessions.setdefault(sid, []).append(row)

    for sid, rows in sessions.items():
        rows.sort(key=lambda r: int(r.get("iter", 0) or 0))
        prev_cumulative: dict | None = None
        for i, row in enumerate(rows):
            record = _iter_record(
                project=project, config=config, reports=reports, row=row,
                prev_cumulative=prev_cumulative, design_name=design_name,
                platform=platform, session_id=sid, step_index=i,
                is_terminal=(i == len(rows) - 1), all_verdicts=[r.get("verdict") for r in rows])
            records.append(record)
            cumulative = _parse_json_field(row.get("cumulative_config")) or \
                {**config, **{k: v["after"] for k, v in
                              normalize_knob_edits(row.get("config_delta")).items()}}
            prev_cumulative = cumulative
    return records


def _iter_record(*, project, config, reports, row, prev_cumulative, design_name,
                 platform, session_id, step_index, is_terminal, all_verdicts) -> ExecutionRecord:
    check = str(row.get("check") or "unknown")
    # A memory-applied fix is attributed to its RULE's family (Phase D amendment
    # D-A1), so evidence accumulates on the rule instead of one family per candidate
    # id ("tehm_<id>"); the rule id and trial flag ride the payload for audit.
    strategy = str((row.get("strategy_family") or "").lower() or row.get("strategy")
                   or "unknown")
    before_count = row.get("before")
    after_count = row.get("after")
    verdict = str(row.get("verdict") or "unknown").strip().lower()
    after_status = str(row.get("after_status") or "") or _status_from_count(after_count)
    config_delta = _parse_json_field(row.get("config_delta")) or {}
    cumulative = _parse_json_field(row.get("cumulative_config")) or {}
    global_regressions = _parse_json_field(row.get("global_regressions")) or []

    flat_delta = {k: v["after"] for k, v in normalize_knob_edits(config_delta).items()}
    after_config = {**config, **cumulative} if cumulative else {**config, **flat_delta}
    before_config = dict(prev_cumulative) if prev_cumulative else dict(config)

    before_categories = _rule_categories(row.get("before_categories"))
    if row.get("before_status") is not None and _check_result(check, row["before_status"]) is None:
        before_reports = _state_reports(reports, check, "unknown", None, {})
    else:
        before_reports = _state_reports(
            reports, check, _status_from_count(before_count), before_count, before_categories)
    measured = measured_outcome(row)
    # A rejected edit can leave the active (restored) report clean. The raw
    # values remain in provenance and first_divergence for audit. Do not turn
    # them into verified target state when the trial was not graded.
    if not measured or measured.get("flow_failed"):
        after_status, after_count_for_report = "unknown", None
    elif rerun_failure_attribution(row):
        after_status, after_count_for_report = "fail", measured["after"]
    else:
        after_count_for_report = after_count
    after_reports = _state_reports(reports, check, after_status, after_count_for_report, {})
    original_failure = measured["original_failure"] if measured else "UNKNOWN"
    if measured and measured["target_regression"]:
        global_regressions = list(global_regressions) + [
            f"{check}_target_regression:{measured['before']:g}->{measured['after']:g}"]
    if measured and measured.get("flow_failed"):
        global_regressions = list(global_regressions) + ["flow_rerun_failed:" + measured["flow_failed"]]
    rolled_back, rollback_reason = row_rollback(row)
    delta = {
        "original_failure": original_failure,
        "first_divergence": {"before": before_count, "after": after_count},
        "failing_tests": {
            # numeric, not truthiness (fix_signoff logs counts as strings, "0");
            # the measured outcome supplies the stage-completion counts.
            "before": int(measured["before"] > 0),
            "after": int(measured["after"] > 0),
        } if measured else None,
        "created_regressions": list(global_regressions),
        "newly_observed_failures": [],
        # A measured regression remains negative evidence even when its local
        # target reached zero and its effective post-rollback status is unknown.
        "experiment_kind": "REPAIR" if measured else "OBSERVATION",
        "utility_verdict": "UNKNOWN",
        "rolled_back": rolled_back,
        "rollback_reason": rollback_reason,
    }

    oracle_type = _ORACLE_TYPE.get(check, "UNKNOWN")
    verification = {
        "verdict": (measured["verdict"] if measured else
                    "FAIL" if verdict == "regression" and not no_evidence_row(row) else "UNKNOWN"),
        # B1 (R2G memory redesign 2026-10-01): only a MEASURED recheck — numeric
        # before/after counts of an applied fix — is a complete oracle. Unmeasured
        # rows (stop/apply/rerun failures, missing counts) stay non-crystallisable.
        "oracle_complete": bool(measured),
        "target_regression": bool(measured and measured["target_regression"]),
        "oracle_type": oracle_type,
        "scope": f"signoff:{check}",
        "confidence_tier": {"REGRESSION": "R", "TARGET_TEST": "T"}.get(oracle_type, "H"),
        "obligation_coverage": _obligation_coverage(after_reports),
        "evidence_refs": [c for c in SIGNOFF_CHECKS if c in after_reports],
    }
    rerun_failure = rerun_failure_attribution(row)
    if rerun_failure is not None:
        verification["rerun_failure"] = rerun_failure    # the failure event + its attribution, kept

    rerun_from = row.get("from_stage") or None
    situation = row.get("situation") if isinstance(row.get("situation"), dict) else None
    knob_edits = normalize_knob_edits(config_delta, row.get("config_before"))
    action = {
        "domain": _action_domain(config_delta, rerun_from),
        "transformation_family": _normalize_family(strategy),
        "payload": {
            "strategy": strategy,
            "config_edits": {k: v["after"] for k, v in knob_edits.items()},
            # {knob: {before, after}}: the parametric form (B2) — role_normalize
            # derives a per-knob delta when both sides are numeric.
            "knob_edits": knob_edits,
            # The pre-fix situation (knowledge/situation.py sit-v1) the action was
            # taken in; role_normalize turns it into match slots and crystallisation
            # into hard preconditions (B3). Not part of the executable action.
            "situation": situation,
            "memory_rule": row.get("memory_rule"),
            "memory_trial": bool(row.get("memory_trial")),
            **({"evidence_tier": row["evidence_tier"], "provenance": row.get("provenance")}
               if row.get("evidence_tier") else {}),   # Phase E backfill tag; live rows unchanged
            # Phase G0 graded severity (r2g knowledge/severity.py; lower is better, <= 0 clear).
            # In the payload: canonical capture keeps only known observation-delta fields.
            **({"graded_severity": {"before": _num(row.get("severity_before")),
                                    "after": _num(row.get("severity_after"))}}
               if row.get("severity_before") is not None or row.get("severity_after") is not None
               else {}),
            "rerun_from": rerun_from,
            "recheck": check,
            "dependency_cone_changed": bool(rerun_from),
            "register_boundary_changed": False,
        },
    }

    terminal_status = _terminal_status(is_terminal, all_verdicts,
                                       repaired=original_failure == "REMOVED" and rolled_back == "false")
    before_content = {
        "repository_ref": None,
        "config": before_config,
        "reports": before_reports,
        "artifacts": {},
        "failure_signature": {
            "check": check,
            "class": row.get("violation_class"),
            "predicates": _parse_json_field(row.get("predicates")) or {},
        },
        "situation": situation,
    }
    after_content = {
        "repository_ref": None,
        "config": after_config,
        "reports": after_reports,
        "artifacts": {},
    }

    iteration = int(row["iter"]) if str(row.get("iter", "")).strip().lstrip("-").isdigit() else step_index
    record_id, scope = record_identity(design=design_name, platform=platform, session=session_id,
                                       check=row.get("check"), iteration=iteration, ts=row.get("ts"))
    return ExecutionRecord(
        record_id=record_id,
        provenance={"record_scope": scope, "record_digest": "sha256:" + hashlib.sha256(
            _canonical(row).encode()).hexdigest(), "record_row": row},
        domain="flow.signoff",
        project_id=design_name,
        design_id=design_name,
        lineage_id=design_name,
        repository_ref=None,
        before=before_content,
        action=action,
        after=after_content,
        observation_delta=delta,
        verification=verification,
        episode={
            # P1c: the session key is scoped like the record identity, so equal session names in different
            # designs or platforms never accumulate into one episode
            "episode_id": f"{design_name}:{platform}:{session_id}",
            "mechanism_family": _normalize_family(strategy),
            "lineage_id": design_name,
            "step_index": step_index,
            "terminal_status": terminal_status,
        },
    )


# ---------------------------------------------------------------------------
# Measured outcome (B1) and knob normalization (B2)
# ---------------------------------------------------------------------------

# Backend-stage fix rows: measured by stage completion (abort -> 1, clean -> 0).
_STAGE_CHECKS = ("orfs_stage", "route")
# fix_log verdicts of an iteration whose fix never produced a measured recheck.
_UNMEASURED_PREFIXES = ("stop_", "apply_failed", "rerun_failed")
# P1b / D2 (protocol v1 section 8.2): verdicts that are NOT a measured property of the action --
# a budget refusal or accounting error (the step was refused or could not be graded) or an
# inconclusive record. They are UNKNOWN evidence: never positive, never negative.
_NO_EVIDENCE_PREFIXES = ("budget_exhausted", "accounting_error", "inconclusive", "unknown",
                         "skipped", "unverified", "technical_stop", "timeout", "recheck_unparsed", "no_target")
_RERUN_RC = re.compile(r"rerun_failed_rc(\d+)$")
# P1b (user review 2026-10-09): a failed rerun counts against the ACTION only with diagnostic evidence
# that the edited configuration is infeasible -- a deterministic ORFS infeasibility error of the run the
# rerun created (failure-patterns.md). Everything else is UNKNOWN evidence, the failure event and its
# cost kept: a timeout (rc 124: it depends on the time limit and host load), a SIGKILL (rc 137: the
# cause is not established), a missing tool (rc 127), an unrecognised or absent error code, a rerun that
# created no run, and legacy rows that recorded no diagnosis. GRT-0246 (no antenna diode model) is a
# platform-install fault, not an action failure, so it is deliberately absent.
ACTION_INFEASIBILITY_CODES = {
    "FLW-0024": "place density exceeds 1.0",
    "GPL-0053": "target density exceeds the maximum",
    "DPL-0036": "detailed placement failed",
    "DPL-0038": "utilization exceeds 100%, impossible to legalize",
    "PPL-0024": "IO pins exceed the available die-perimeter positions",
    "PDN-0185": "insufficient width for the PDN straps",
    "PDN-0179": "unable to repair all PDN channels",
    "GRT-0116": "global routing finished with congestion",
    "GRT-0232": "incremental global routing finished with congestion",
}

ROUTE_CONGESTION_CODES = frozenset({"GRT-0116", "GRT-0232"})
_NATIVE_STAGES = {
    "DPL-0036": ("place", "cts", "route"),
    "DPL-0038": ("place", "cts", "route"),
    "GRT-0116": ("route",),
    "GRT-0232": ("route",),
}
_ORFS_STAGES = ("synth", "floorplan", "place", "cts", "route", "finish")


def _stage_matches(stage, code):
    return isinstance(code, str) and code in ACTION_INFEASIBILITY_CODES and (
        stage in _NATIVE_STAGES.get(code, _ORFS_STAGES))


def native_congestion(log: str, code: str) -> dict | None:
    """Read the last GRT-0096 report for this failed invocation.

    OpenROAD GlobalRouter::reportCongestion sums five integer columns across
    layers. GRT-0232 can follow an earlier clean route in the very same log.
    Never take totals from a previous global_route command.
    """
    if code not in ROUTE_CONGESTION_CODES:
        return None
    before, error, _ = log.rpartition("[ERROR " + code + "]")
    prefix, marker, table = before.rpartition("[INFO GRT-0096] Final congestion report:")
    if not error or not marker or re.search(r"^global_route(?: |$)", table, re.M):
        return None
    commands = re.findall(r"^global_route(?: .*)?$", prefix, re.M)
    if commands and (("-end_incremental" in commands[-1].split()) != (code == "GRT-0232")):
        return None
    rows = {}
    for line in table.splitlines():
        line = line.strip()
        if not line or not line.strip("-") or (not rows and line.startswith("Layer ")):
            continue
        m = re.fullmatch(r"(\S+)\s+(\d+)\s+(\d+)\s+\d+(?:\.\d+)?%\s+"
                         r"(\d+)\s*/\s*(\d+)\s*/\s*(\d+)", line)
        if not m or m[1] in rows:
            return None
        rows[m[1]] = tuple(map(int, m.groups()[1:]))
        if m[1] == "Total":
            break
    total = rows.pop("Total", None)
    if (not total or not rows or total[0] <= 0 or total[4] <= 0
            or any(sum(row[k] for row in rows.values()) != total[k] for k in range(5))):
        return None
    hottest = sorted(rows, key=lambda k: (-rows[k][4], k))[:3]
    return dict(capacity=total[0], demand=total[1], total_overflow=total[4],
                largest_layer_overflow={k:rows[k][4] for k in hottest if rows[k][4]})


def native_placement_overflow(log: str) -> dict | None:
    """Bind GPL-0301 to the *last* placement, using its rounded area report.

    Pin-density inflation is already part of the last movable-area value.
    Earlier regions or skipped-IO iterations must not supply missing evidence.
    """
    before, marker, rest = log.rpartition('[ERROR GPL-0301]')
    if not marker:
        return None
    commands = list(re.finditer(r'^global_placement(?: |$)', before, re.M))
    if not commands:
        return None
    active = before[commands[-1].start():]
    error = re.match(r' Utilization ([0-9]+(?:\.[0-9]+)?) % exceeds 100%\.?[ \t]*$',rest,re.M)
    m = re.search(
        r'^\[INFO GPL-0016\] Core area:[ \t]+([0-9.]+) um\^2\n'
        r'(?:^\[INFO GPL-0014\] Region name: top-level\.\n'
        r'^\[INFO GPL-0015\] Region area:[ \t]+\1 um\^2\n)?'
        r'^\[INFO GPL-0017\] Fixed instances area:[ \t]+([0-9.]+) um\^2\n'
        r'^\[INFO GPL-0018\] Movable instances area:[ \t]+([0-9.]+) um\^2\n'
        r'^\[INFO GPL-0019\] Utilization:[ \t]+([0-9.]+) %[ \t]*\n'
        r'(?:^\[INFO GPL-0020\] Standard cells area:[ \t]+[0-9]+(?:\.[0-9]+)? um\^2\n'
        r'^\[INFO GPL-0021\] Large instances area:[ \t]+[0-9]+(?:\.[0-9]+)? um\^2\n)?\Z', active, re.M)
    if not m or not error:
        return None
    try:
        core, fixed, movable, pct = map(float,m.groups())
    except ValueError:
        return None
    if not (all(math.isfinite(x) for x in (core,fixed,movable,pct)) and 0 <= fixed < core
            and movable > core-fixed and pct == float(error[1]) and pct > 100):
        return None
    # Three-decimal rounding applies to each area and to the percentage.
    if abs(movable - (core-fixed)*pct/100) > .0005 + .001*pct/100 + .000005*(core-fixed):
        return None
    return dict(utilization_pct=pct, core_um2=core, fixed_um2=fixed, movable_adjusted_um2=movable)


def native_failure_matches(stage: str, code: str, log: str) -> bool:
    """A stage-bound physical stop may permit continuation only with consistent evidence."""
    if code == 'GPL-0301':
        if stage != 'place' or not native_placement_overflow(log):
            return False
    elif not _stage_matches(stage, code):
        return False
    if re.findall(r"\[ERROR ([A-Z]+-\d+)\]", log) != [code]:
        return False
    if not re.search(r"^\s*\[ERROR " + re.escape(code) + r"\]", log, re.M):
        return False
    exits = re.findall(r"^ERROR: Stage '([^']+)' failed \(exit code (-?\d+)\)", log, re.M)
    if exits and exits != [(stage, "2")]:
        return False
    if re.search(r"(?im)^(?:.*\bsegmentation fault\b|(?:\S+: )?(?:killed|terminated)\b"
                 r"|ERROR: Stage .*\b(?:timed out|timeout)\b)", log):
        return False
    return code not in ROUTE_CONGESTION_CODES or native_congestion(log, code) is not None


def rerun_failure_attribution(row: dict) -> dict | None:
    """None unless the row records a failed rerun; else {"attribution": "action" | "unknown", "reason",
    "rc", "run", "stage", "error_code"} from the row's recorded diagnosis (``rerun_failure``)."""
    verdict = str(row.get("verdict") or "")
    m = _RERUN_RC.search(verdict)
    if not m and verdict != "rerun_failed_still_congested":
        return None
    diag = row.get("rerun_failure") if isinstance(row.get("rerun_failure"), dict) else None
    rc = m.group(1) if m else (str(diag.get("rc")) if diag and diag.get("rc") is not None else None)
    code = (diag or {}).get("error_code")
    out = {"attribution": "unknown", "rc": rc, "run": (diag or {}).get("run"),
           "stage": (diag or {}).get("stage"), "error_code": code}
    if rc == "124":
        out["reason"] = "timeout_rc124"
    elif rc == "137":
        out["reason"] = "killed_rc137"
    elif diag is None:
        out["reason"] = "no_diagnosis_recorded"
    elif not diag.get("run"):
        out["reason"] = "no_run_created"
    elif not code:
        out["reason"] = "no_error_code"
    elif not isinstance(code, str) or code not in ACTION_INFEASIBILITY_CODES:
        out["reason"] = "unrecognised_error_code"
    elif (rc != "2" or str(diag.get("rc")) != rc or diag.get("timeout")
          or diag.get("budget_stop") or diag.get("diag_error") or diag.get("stale_run")):
        out["reason"] = "inconsistent_rerun_diagnosis"
    elif not _stage_matches(diag.get("stage"), code):
        out["reason"] = "inconsistent_rerun_stage"
    elif code == "GRT-0232":
        # Legacy _rerun_diag records the first code in the last 500 lines.
        # It cannot attest to the incremental pass or its final overflow.
        out["reason"] = "no_bound_incremental_report"
    else:
        out.update(attribution="action", reason="infeasible:" + code)
    return out


def no_evidence_verdict(verdict: str) -> bool:
    """Verdict-only part of ``no_evidence_row`` (refusals, accounting errors, inconclusive records)."""
    return verdict.strip().lower().startswith(_NO_EVIDENCE_PREFIXES)


def no_evidence_row(row: dict) -> bool:
    """The row is UNKNOWN evidence: a refused / ungraded step, or a failed rerun not attributed to the action."""
    if no_evidence_verdict(str(row.get("verdict") or "")):
        return True
    a = rerun_failure_attribution(row)
    return bool(a and a["attribution"] == "unknown")


def row_rollback(row: dict) -> tuple[str, str | None]:
    """("true", reason) / ("false", None) from the fix-log row; ("UNKNOWN", None) when the row has no
    marker (legacy records are never assumed not rolled back)."""
    rb = row.get("rolled_back")
    if rb is True:
        return "true", str(row.get("rollback_reason") or "unspecified")
    if rb is False:
        return "false", None
    return "UNKNOWN", None


def _check_result(check, status):
    if (check in ("timing", "timing_check")
            and str(status).strip().lower() in ("minor", "moderate", "severe")):
        return False
    return check_is_clean(status)


def _ungraded_recheck(row: dict, after: float) -> bool:
    """Counts cannot override an explicit skipped, unavailable or mismatched check."""
    step = row.get("step_check")
    if step is None:
        step = {}
    if (not isinstance(step, dict) or ("graded_post_run" in step and step["graded_post_run"] is not True)
            or step.get("binding_error") or row.get("post_run_ambiguous")
            or ("count" in step and _num(step["count"]) != after)):
        return True
    for status in (row.get("before_status"), row.get("after_status"), step.get("status")):
        # Older writers stored counts without a separate status field.
        if status is not None and _check_result(row.get("check"), status) is None:
            return True
    return False


def measured_outcome(row: dict) -> dict | None:
    """The verified outcome of an APPLIED fix with a measured recheck, else None.

    PASS = target cleared (after 0) or strictly reduced; FAIL = unchanged or
    increased (``target_regression`` when increased), and any measured global
    regression or a ``regression`` verdict is FAIL with ``target_regression``
    only when the target itself rose. A stage abort counts 1/0, so a route or
    place recovery is measured by stage completion.
    """
    verdict = str(row.get("verdict") or "").strip().lower()
    if (not verdict or str(row.get("strategy") or "none").strip().lower() in ("", "none")
            or no_evidence_row(row)):
        return None
    before, after = _num(row.get("before")), _num(row.get("after"))
    stage = row.get("check") in _STAGE_CHECKS
    if stage and row.get("before") is None:
        # The legacy stage oracle logged null before an observed abort.
        before = 1.0
    if before is None or before < 0:
        return None
    diagnosis = rerun_failure_attribution(row)
    if diagnosis:
        # A diagnosed physical abort did not perform a new check. Ignore
        # stale zero counts and any restored clean report on the raw row.
        if stage:
            return {"verdict": "FAIL", "original_failure": "PRESENT", "before": 1.0, "after": 1.0,
                    "target_regression": False}
        return {"verdict": "FAIL", "original_failure": "PRESENT", "before": before, "after": before,
                "target_regression": False,
                "flow_failed": "rc%s:%s" % (diagnosis["rc"], diagnosis["error_code"])}
    if (after is None or after < 0 or verdict.startswith(_UNMEASURED_PREFIXES)
            or _ungraded_recheck(row, after)):
        return None
    globals_ = _parse_json_field(row.get("global_regressions")) or []
    if before == after == 0 and not globals_ and verdict != "regression":
        return None
    if globals_ or verdict == "regression" or after >= before:
        out = ("FAIL", "PRESENT" if after > 0 else "UNKNOWN")
    else:
        # A decrease is usable only when this attempt's result is consistent.
        # Explicit rollbacks are recorded without inferring harm. Missing
        # markers retain the separate rollback_unknown class for legacy units.
        marker = row.get("rolled_back")
        if (verdict not in _IMPROVEMENT_VERDICTS or (marker is not None and marker is not False)
                or row.get("rollback_reason") or row.get("flow_rc") not in (None, 0, "0")
                or _check_result(row.get("check"), row.get("before_status")) is True
                or any(_check_result(row.get("check"), st) != (after == 0) for st in
                       (row.get("after_status"), (row.get("step_check") or {}).get("status"))
                       if st is not None)):
            return None
        out = ("PASS", "REMOVED" if after == 0 else "PRESENT")
    return {"verdict": out[0], "original_failure": out[1], "before": before,
            "after": after, "target_regression": after > before}


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def normalize_knob_edits(config_delta, config_before=None) -> dict:
    """{knob: {"before": b, "after": a}} from either fix_log shape: the flat
    ``{KNOB: value}`` fix_signoff writes (pre-fix values ride ``config_before``)
    or the ``{KNOB: {"before", "after"}}`` engineer_loop recoveries write."""
    before_map = _parse_json_field(config_before) or {}
    out: dict = {}
    for knob, value in sorted((_parse_json_field(config_delta) or {}).items()):
        if isinstance(value, dict) and ("after" in value or "before" in value):
            out[knob] = {"before": value.get("before"), "after": value.get("after")}
        else:
            out[knob] = {"before": before_map.get(knob), "after": value}
    return out


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _rule_categories(raw) -> dict:
    """Per-rule category vector {rule: {"count": n, ...}} from a fix_log row.

    Only dict-valued entries are rule categories. fix_signoff.sh snapshots a route
    abort as ``{"total_violations": null}`` and an LVS check as
    ``{"mismatch_count": n}`` — scalar summaries, not categories; passing them on
    crashed the run-context graph on the first route fix (Phase D1, 2026-10-01).
    """
    cats = _parse_json_field(raw)
    if not isinstance(cats, dict):
        return {}
    return {k: v for k, v in cats.items() if isinstance(v, dict)}


def _state_reports(base_reports: dict, check: str, status: str, count,
                   categories: dict) -> dict:
    reports = {k: dict(v) for k, v in (base_reports or {}).items()}
    report = {"status": status or "unknown"}
    if count is not None:
        report["total_violations"] = count
    if categories:
        report["categories"] = categories
    reports[check] = report
    return reports


def _status_from_count(count) -> str:
    if count is None:
        return "unknown"
    n = _num(count)
    if n is None:
        return "unknown"
    return "clean" if n == 0 else "violations"


def _action_domain(config_delta: dict, rerun_from) -> str:
    if config_delta and rerun_from:
        return "signoff.REPAIR_ACTION"
    if config_delta:
        return "flow.CONFIG_DELTA"
    if rerun_from:
        return "flow.STAGE_RERUN"
    return "unknown"


def _normalize_family(strategy: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", strategy).strip("_")
    return s.upper()


def _obligation_coverage(after_reports: dict) -> float | None:
    present = [c for c in SIGNOFF_CHECKS if c in after_reports]
    if not present:
        return None
    return len(present) / len(SIGNOFF_CHECKS)


def _terminal_status(is_terminal: bool, all_verdicts: list, *, repaired: bool) -> str:
    if not is_terminal:
        return "OPEN"
    if repaired:
        return "VERIFIED_REPAIR"
    if any(v == "no_improvement" for v in all_verdicts):
        return "ABANDONED"
    return "PARTIAL"


def _parse_json_field(text) -> dict | list:
    if text is None:
        return {}
    if isinstance(text, (dict, list)):
        return text
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return {}


def _maybe_read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows
