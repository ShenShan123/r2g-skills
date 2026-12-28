#!/usr/bin/env python3
"""Ingest one design_cases/<project> directory into knowledge/knowledge.sqlite.

Usage:
  ingest_run.py <project-dir>
  ingest_run.py <project-dir> --db <path>

Reads the structured JSON artifacts the flow already produces:
  constraints/config.mk
  reports/ppa.json
  reports/timing_check.json
  reports/drc.json
  reports/lvs.json
  reports/rcx.json
  reports/diagnosis.json
  backend/stage_log.jsonl

Nothing here parses raw ORFS logs — if an artifact is missing, the
corresponding column is left NULL. Idempotent: re-ingesting the same
completed run produces the same run_id.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

import knowledge_db
import situation
import symptom
import tool_versions

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "extract"))
import timing_units


def _default_cli_db_path() -> Path:
    """Resolve the no-flag CLI target exactly like knowledge_db.connect()."""
    return Path(os.environ.get("R2G_KNOWLEDGE_DB")
                or knowledge_db.DEFAULT_DB_PATH)


_CONFIG_LINE_RE = re.compile(r"(?:export\s+)?(\w+)\s*=\s*(.*)")

_SENTINEL = 1e30
# Raw per-stage slack files, in priority order (3_5 before its 3_4 fallback).
_STAGE_SLACK_FILES = [
    ("floorplan_setup_ws", "2_1_floorplan.json", "floorplan__timing__setup__ws"),
    ("place_setup_ws", "3_5_place_dp.json", "detailedplace__timing__setup__ws"),
    ("place_setup_ws", "3_4_place_resized.json", "placeopt__timing__setup__ws"),
]


def _parse_config_mk(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="ignore").replace("\\\n", " ")
    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _CONFIG_LINE_RE.match(line)
        if m:
            fields[m.group(1)] = m.group(2).strip()
    return fields


# clock period lives in constraints/constraint.sdc as `set clk_period X`, NOT in
# config.mk. Mirrors check_timing.read_clock_period (kept local to avoid a
# scripts/reports import from the knowledge package).
def _read_sdc_clk_period(project: Path) -> float | None:
    sdc = project / "constraints" / "constraint.sdc"
    if not sdc.exists():
        return None
    m = re.search(r"set\s+clk_period\s+([\d.]+)",
                  sdc.read_text(encoding="utf-8", errors="ignore"))
    return float(m.group(1)) if m else None


def _latest_run_dir(project: Path) -> Path | None:
    backend = project / "backend"
    if not backend.is_dir():
        return None
    runs = sorted((d for d in backend.iterdir()
                   if d.is_dir() and d.name.startswith("RUN_")),
                  key=lambda d: d.stat().st_mtime, reverse=True)
    return runs[0] if runs else None


def _read_staged_slacks(logs_dir: Path) -> dict:
    """Read {floorplan_setup_ws, place_setup_ws} directly from the per-stage
    metric JSONs (for --backfill of historical runs whose ppa.json predates
    timing_staged). Filters the 1e+39 unconstrained sentinel."""
    out: dict[str, float] = {}
    for col, fname, key in _STAGE_SLACK_FILES:
        if col in out:
            continue
        p = logs_dir / fname
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, json.JSONDecodeError):
            continue
        v = _to_float(d.get(key))
        if v is not None and v < _SENTINEL:
            out[col] = v
    return out


def _asap7_staged_ns(run: Path) -> dict:
    # Read raw JSON for the bound run exactly once. Do not scale the already
    # normalized PPA or use another run's stage data to fill a resume gap.
    from extract_ppa import collect_timing_staged
    metrics = timing_units.metrics_ns(collect_timing_staged(run))
    return {k: v for k, v in metrics.items() if v < _SENTINEL}


def backfill(cases_root: Path, conn: sqlite3.Connection) -> int:
    """Populate staged-slack + clock_period_ns columns for already-ingested runs
    by re-scanning each project's latest backend/RUN_*/logs/. Matches rows by
    project_path. Returns the number of rows updated."""
    cases_root = Path(cases_root)
    updated = 0
    for proj in sorted(p for p in cases_root.iterdir() if p.is_dir()):
        rd = _latest_run_dir(proj)
        if rd is None:
            continue
        ppa_path = proj / "reports/ppa.json"
        ppa = _read_json(ppa_path) or {}
        timing, units = timing_units.verified_timing(proj, ppa)
        if units is not None:
            # A project can have multiple rows. Only the PPA-bound row is
            # entitled to the current SDC and the corresponding stage metrics.
            if units["status"] != "verified":
                continue
            slacks = _asap7_staged_ns(Path(ppa["run_dir"]))
            clk = timing_units.clock_ns(proj, units)
            finish = timing.get("setup_wns")
            cur = conn.execute(
                "UPDATE runs SET floorplan_setup_ws=?, place_setup_ws=?, finish_setup_ws=?, "
                "clock_period_ns=? WHERE project_path=? AND run_id=? AND platform='asap7'",
                (slacks.get("floorplan_setup_ws"), slacks.get("place_setup_ws"),
                 finish if finish is not None and finish < _SENTINEL else None,
                 clk, str(proj.resolve()), _compute_run_id(proj, ppa_path)))
            updated += cur.rowcount
            continue
        slacks = _read_staged_slacks(rd / "logs")
        clk = _read_sdc_clk_period(proj)
        sets, vals = [], []
        for col in ("floorplan_setup_ws", "place_setup_ws"):
            if col in slacks:
                sets.append(f"{col} = ?")
                vals.append(slacks[col])
        if clk is not None:
            sets.append("clock_period_ns = ?")
            vals.append(clk)
        # finish slack = the already-stored finish wns_ns where we don't have a fresh one
        sets.append("finish_setup_ws = COALESCE(finish_setup_ws, wns_ns)")
        if len(sets) == 1 and clk is None:
            continue  # nothing but the COALESCE — skip projects with no usable data
        vals.append(str(proj.resolve()))
        cur = conn.execute(
            f"UPDATE runs SET {', '.join(sets)} WHERE project_path = ?", vals)
        updated += cur.rowcount
    conn.commit()
    return updated


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _read_stage_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


# Maps every accepted verdict string to the canonical fix verdict vocabulary
# (cleared|win|no_change|regression|inconclusive). Two origins feed the ingester:
#   1. fix_signoff.sh legacy strings: applied / no_improvement (cleared is already canonical).
#   2. check_timing.py --journal canonical strings: win / no_change / regression / cleared.
# Canonical strings must pass through idempotently — before this they fell through to
# 'inconclusive', silently dropping the learning signal from timing-journal episodes.
_VERDICT_MAP = {
    "cleared": "cleared",
    "applied": "win",
    "no_improvement": "no_change",
    # Terminal antenna verdict (fix_signoff.sh, failure-patterns.md #36): the
    # strategy ran and did not improve — negative evidence, same bucket as
    # no_improvement, NOT inconclusive fall-through.
    "antenna_nonconverged": "no_change",
    # Pilot P1-1 (2026-07-21): the reflow produced a byte-identical layout, so
    # the strategy provably had NO physical effect and the signoff re-run was
    # skipped. Negative evidence, same bucket as no_improvement.
    "recipe_no_effect": "no_change",
    "win": "win",
    "no_change": "no_change",
    "regression": "regression",
    "inconclusive": "inconclusive",
}


def _normalize_verdict(raw: str | None, before: Any, after: Any,
                       global_regressions: list | None = None) -> str:
    if raw in _VERDICT_MAP:
        v = _VERDICT_MAP[raw]
        # 'applied' with a worse count is a regression, not a win.
        if v == "win" and before is not None and after is not None and after > before:
            return "regression"
        if v == "win" and before is not None and after is not None and after == before:
            return "no_change"
        # A non-improving verdict whose measured count went UP is harm, not a no-op
        # (56 committed fix_events were 'no_change' with after > before, e.g. sky130hs
        # li.3 density_relief 7.5 -> 10.9 avg). Guards fix_log writers other than
        # fix_signoff.sh, which now emits 'regression' itself.
        if v == "no_change" and before is not None and after is not None and after > before:
            return "regression"
        # RMD3-P0-01 (failure-patterns.md #58): a row carrying MEASURED global
        # regressions (result_vector.compare fired on a fresh good->bad flip)
        # can never be positive evidence, whatever its raw verdict claims —
        # sky130hs SHA-256 recorded 'applied' for DRC 10->8 while route went
        # 0->32 and LVS broke. Belt-and-braces: the live loop already emits
        # 'regression' for these; this guards any other fix_log writer.
        if v in ("win", "cleared") and global_regressions:
            return "regression"
        return v
    return "inconclusive"   # stop_* / apply_failed / rerun_failed_* / unknown


_EFFECT_KEYS = ("config_delta", "cumulative_config", "env_flags",
                "effect_fingerprint")


def _has_effect_evidence(row: dict[str, Any]) -> bool:
    """True when this iteration recorded a REPLAYABLE effect."""
    for key in _EFFECT_KEYS:
        raw = row.get(key)
        if isinstance(raw, dict) and raw:
            return True
        if isinstance(raw, str) and raw.strip():
            try:
                if json.loads(raw):
                    return True
            except (TypeError, ValueError):
                # A non-JSON but non-empty scalar (e.g. an effect_fingerprint
                # hex digest) is still a recorded effect.
                return True
    return False


def _writer_records_effects(row: dict[str, Any]) -> bool:
    """True when this row came from a writer that KNOWS how to record effects.

    Legacy engineer_loop writers (`_record_pdn_fix`/`_record_resize_fix`/
    `_record_synth_mem_fix` before the effect-fields change) emitted no effect
    key at all. Their absence means "this writer never had the chance to record
    one", NOT "the strategy had no effect" — so the downgrade below must not fire
    on them. An effect-aware writer that emitted the keys and left them empty IS
    the case worth catching. Without this, re-ingesting an old project silently
    rewrites its history: the same row that taught the learner a win last week
    becomes inconclusive today, with no flow having changed.
    """
    return any(key in row for key in _EFFECT_KEYS)


# Regression strings are "<signal>_regression:...", "new_drc_class:...",
# "check_missing:<signal>", or "constraint_relaxed:...". Fold each to its signal.
_REG_SIGNALS = ("orfs", "route", "drc", "lvs", "timing", "rcx", "constraint")


def _reg_signal(reg: str) -> str:
    if reg.startswith("new_drc_class"):
        return "drc"
    if reg.startswith("check_missing:"):
        return reg.split(":", 1)[1]
    for p in _REG_SIGNALS:
        if reg.startswith(p):
            return p
    return reg.split("_", 1)[0]


def _session_compare(project: Path) -> tuple[str | None, list]:
    """(fix_session_id, hard regressions) from reports/fix_session_compare.json —
    the session-end reconciliation fix_signoff.sh persists (RMD3-P0-01). The file
    describes exactly one session; a stale one is keyed to a different session id
    and therefore never matches. Empty on any problem."""
    data = _read_json(project / "reports" / "fix_session_compare.json") or {}
    sid = data.get("fix_session_id")
    regs = (data.get("comparison") or {}).get("regressions") or []
    return (sid, regs) if sid else (None, [])


def _explicit_family(name: str, families: dict[str, Any]) -> str | None:
    """Family from an EXPLICIT families.json mapping or pattern, or None if only
    the generic split-on-underscore fallback would apply."""
    if not name:
        return None
    if name in families.get("mappings", {}):
        return families["mappings"][name]
    for entry in families.get("patterns", []):
        if re.search(entry["regex"], name, re.IGNORECASE):
            return entry["family"]
    return None


def _project_family(project: Path, design_name: str, families: dict[str, Any]) -> str:
    """Infer the design family consistently with backfill_fix_events.

    A curated DESIGN_NAME mapping/pattern wins (e.g. ChipTop->boom_chiptop,
    ^aes->aes_xcrypt). Otherwise infer from the PROJECT-DIR basename, which carries
    the source-repo prefix that config.mk's DESIGN_NAME drops — so harvested designs
    group the same way backfill grouped them (e.g. dir wb2axip_axi2axilite ->
    'wb2axip' not DESIGN_NAME 'axi2axilite'->'axi2axilite'; iccad2015_unit18_in1 ->
    'iccad2015' not DESIGN_NAME 'test'). Keeps live ingest and backfill in one
    family namespace so fix_recipes aggregate correctly."""
    return _explicit_family(design_name, families) or knowledge_db.infer_family(
        project.name, families)


def _read_fix_log(project: Path) -> list[dict[str, Any]]:
    return _read_stage_log(project / "reports" / "fix_log.jsonl")


def _bench_set_path() -> Path:
    import os
    return Path(os.environ.get(
        "R2G_BENCH_SET", knowledge_db.DEFAULT_KNOWLEDGE_DIR / "eval" / "bench_set.json"))


def _load_bench_designs(path: Path | None = None) -> set[str]:
    """Design names in the held-out r2g-bench set (Win 3). Missing file -> empty
    set (bench is optional). Never raises."""
    p = path or _bench_set_path()
    data = _read_json(p) or {}
    return {d.get("design_name") for d in (data.get("designs") or [])
            if d.get("design_name")}


def prior_cell_count(conn: sqlite3.Connection, project: Path) -> int | None:
    """This project's most-recent PRIOR non-null runs.cell_count (pins the size band
    across an abort re-ingest — see the design_class note in ingest())."""
    row = conn.execute(
        "SELECT cell_count FROM runs WHERE project_path=? AND cell_count IS NOT NULL "
        "ORDER BY julianday(ingested_at) DESC, run_id DESC LIMIT 1",
        (str(project.resolve()),)).fetchone()
    return row[0] if row and row[0] else None


def project_design_class(project: Path, cfg: dict[str, str], *,
                         cell_count: int | None = None,
                         conn: sqlite3.Connection | None = None) -> str:
    """THE design_class derivation, shared by ingest and diagnose_signoff_fix
    (R2G memory redesign A3): suggest_config.detect_design_class (PPA geometry,
    else synthesis stats). When the project carries no size evidence, the given
    cell_count, else this project's prior stored cell_count, keeps the band stable
    instead of spawning a '<type>/unknown' lifecycle key."""
    import suggest_config
    dtype, _, size = suggest_config.detect_design_class(project, cfg).partition("/")
    if size == "unknown":
        if cell_count is None and conn is not None:
            cell_count = prior_cell_count(conn, project)
        size = suggest_config.size_class(cell_count)
    return f"{dtype}/{size}"


def _heuristics_generation() -> int | None:
    import os
    hp = Path(os.environ.get("R2G_HEURISTICS_PATH",
              knowledge_db.DEFAULT_KNOWLEDGE_DIR / "heuristics.json"))
    data = _read_json(hp) or {}
    return data.get("generation")


def _journal_report_digests(project: Path) -> None:
    """One log_summaries digest row per report generated by ORFS / EDA tools:
    the skill's extracted reports/*.json plus any JSON reports in the newest
    backend RUN_* dir (spec rev 3, decision 10). Never breaks ingest."""
    try:
        import os
        import journal_db
        jpath = os.environ.get("R2G_JOURNAL_DB", journal_db.DEFAULT_JOURNAL_PATH)
        conn = journal_db.connect(jpath)
        journal_db.ensure_schema(conn)
        proj_str = str(project.resolve())
        conn.execute("DELETE FROM log_summaries WHERE project_path=? AND "
                     "tool='report'", (proj_str,))
        candidates = sorted((project / "reports").glob("*.json"))
        backend = project / "backend"
        if backend.is_dir():
            run_dirs = sorted(
                (d for d in backend.iterdir()
                 if d.is_dir() and d.name.startswith("RUN_")),
                key=lambda d: d.stat().st_mtime, reverse=True)
            if run_dirs:
                candidates += sorted(run_dirs[0].glob("*.json"))
        for f in candidates:
            rep = _read_json(f)
            if rep is None:
                continue
            s = journal_db.summarize_report(rep, kind=f.stem)
            journal_db.append_log_summary(
                conn, project_path=proj_str, stage=f.stem, tool="report",
                source_path=str(f), status=s["status"], metrics=s["metrics"],
                digest=s["digest"])
        conn.close()
    except Exception as exc:
        print(f"WARNING: report digest sweep skipped: {exc}", file=sys.stderr)


def _upsert_symptom(conn: sqlite3.Connection, sig: dict, sid: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO symptoms "
        "(symptom_id, check_type, class, predicates_json, symptom_schema_version, first_seen) "
        "VALUES (?,?,?,?,?,?)",
        (sid, sig.get("check"), sig.get("class"),
         json.dumps(sig.get("predicates") or {}, sort_keys=True),
         symptom.SYMPTOM_SCHEMA_VERSION,
         knowledge_db.now_local()))


def _ingest_fix_events(conn: sqlite3.Connection, project: Path,
                       design_name: str, design_family: str, platform: str) -> int:
    """Read reports/fix_log.jsonl into fix_events (idempotent via UNIQUE).

    On re-ingest, the ON CONFLICT clause backfills the enrichment columns
    (config_delta_json, env_flags_json, symptom_id, signature_json) WITHOUT
    clobbering provenance or other stable fields.
    """
    rows = _read_fix_log(project)
    n = 0
    # Provenance fingerprint of the toolchain that produced these fixes — stamped
    # once per ingest (cached, fail-safe). Prefer a per-row fingerprint the flow
    # wrote; else the ambient toolchain. Populates the long-empty tool_versions_json
    # column so a promotion is traceable to its tools (failure-patterns #45).
    ambient_versions = tool_versions.collect_json() if rows else None
    # RMD3-P0-01 session-end reconciliation: hard regressions the session-compare
    # measured that NO per-iteration row already accounted for. Signals a row
    # already flagged live (verdict=regression + reverted config) are excluded —
    # a later reflow rebuilt from the restored config, so earlier genuine wins
    # must not be erased (the #44 lost-wins lesson).
    sess_sid, sess_regs = _session_compare(project)
    covered = {_reg_signal(reg) for r in rows
               for reg in (r.get("global_regressions") or [])}
    sess_residual = ({_reg_signal(x) for x in sess_regs} - covered
                     if sess_sid and sess_regs else set())
    for r in rows:
        sid = r.get("fix_session_id")
        if not sid:
            continue
        before = _to_float(r.get("before"))
        after = _to_float(r.get("after"))
        verdict = _normalize_verdict(r.get("verdict"), before, after,
                                     r.get("global_regressions"))
        # A named strategy with no replayable effect is not positive learning
        # evidence. The held-out Ethernet recovery recorded core_util_relief as
        # cleared while all effect fields were empty, so the learner could reward
        # a label without knowing what changed.
        #
        # Scoped to rows an effect-aware writer produced (`_writer_records_effects`)
        # so re-ingesting a project that predates effect recording cannot rewrite
        # its own history — the writers were only just taught to record effects,
        # and punishing their earlier output would erase 195 live win/cleared rows
        # from the shipped store, including the trajectories beneath 8 promoted
        # recipes. Forward-looking gate, never a retroactive one.
        if (verdict in ("win", "cleared")
                and _writer_records_effects(r) and not _has_effect_evidence(r)):
            verdict = "inconclusive"
        # A win/cleared REFLOW event in a session that ended globally regressed
        # on a signal no live comparator row explains: downgrade to inconclusive
        # (attribution to one iteration is ambiguous, but positive evidence must
        # not enter the learner from a session that left the design worse). An
        # event whose own check IS the regressed signal fought the regression —
        # a win there means that check improved — so it is exempt.
        if (verdict in ("win", "cleared") and r.get("from_stage")
                and sid == sess_sid and sess_residual):
            own = ({"route", "orfs"} if r.get("check") in ("route", "orfs_stage")
                   else {r.get("check")})
            if sess_residual - own:
                verdict = "inconclusive"
        sig, symptom_id_ = symptom.from_fix_log_row(r)
        _upsert_symptom(conn, sig, symptom_id_)
        sit, sit_source = situation.from_fix_log_row(r, project, platform)
        sit_id = situation.situation_id(sit) if sit else None
        if sit:
            conn.execute(
                "INSERT OR IGNORE INTO situations "
                "(situation_id, situation_json, version, first_seen) VALUES (?,?,?,?)",
                (sit_id, json.dumps(sit, sort_keys=True), sit.get("v"),
                 knowledge_db.now_local()))
        row_versions = r.get("tool_versions")
        tv_json = (json.dumps(row_versions, sort_keys=True)
                   if isinstance(row_versions, dict) else ambient_versions)
        conn.execute(
            "INSERT INTO fix_events "
            "(fix_session_id, project_path, design_name, design_family, platform, "
            " check_type, violation_class, iter, strategy, from_stage, "
            " before_count, after_count, before_categories_json, after_categories_json, "
            " before_status, after_status, verdict, cumulative_config_json, "
            " config_delta_json, env_flags_json, tool_versions_json, "
            " symptom_id, signature_json, ts, provenance, "
            " situation_id, situation_json, situation_source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(fix_session_id, iter, strategy) DO UPDATE SET "
            "  config_delta_json=excluded.config_delta_json, "
            "  env_flags_json=excluded.env_flags_json, "
            "  tool_versions_json=COALESCE(fix_events.tool_versions_json, "
            "                              excluded.tool_versions_json), "
            "  symptom_id=excluded.symptom_id, "
            "  signature_json=excluded.signature_json, "
            # A pre-fix snapshot is authoritative: re-ingest never downgrades it to
            # an ingest-time derivation (the project config may since be post-fix).
            "  situation_id=CASE WHEN fix_events.situation_source='snapshot' "
            "    THEN fix_events.situation_id ELSE excluded.situation_id END, "
            "  situation_json=CASE WHEN fix_events.situation_source='snapshot' "
            "    THEN fix_events.situation_json ELSE excluded.situation_json END, "
            "  situation_source=CASE WHEN fix_events.situation_source='snapshot' "
            "    THEN 'snapshot' ELSE excluded.situation_source END",
            (sid, str(project.resolve()), design_name, design_family, platform,
             r.get("check"), r.get("violation_class"), _to_int(r.get("iter")),
             r.get("strategy"), r.get("from_stage"), before, after,
             r.get("before_categories"), r.get("after_categories"),
             r.get("before_status"), r.get("after_status"),
             verdict,
             r.get("cumulative_config"), r.get("config_delta"), r.get("env_flags"),
             tv_json, symptom_id_, json.dumps(sig, sort_keys=True),
             r.get("ts"), "live",
             sit_id, json.dumps(sit, sort_keys=True) if sit else None, sit_source))
        n += 1
    return n


def _write_run_violations(conn: sqlite3.Connection, run_id: str,
                          design_family: str, platform: str,
                          drc: dict[str, Any], lvs: dict[str, Any],
                          tcheck: dict[str, Any], wns: Any,
                          orfs_status: str | None = None,
                          fail_stage: str | None = None) -> None:
    # Per-run symptom: prefer the failing check (LVS fail -> mismatch_class symptom,
    # else DRC -> dominant category). A BACKEND ABORT (orfs_status='fail' at a
    # backend stage, before signoff ever runs) is keyed under check='orfs_stage'
    # with the STAGE as the class — this is what makes a route-congestion symptom
    # visible to ab_runner.plan_trial Tier 1 (without it a route abort fell through
    # to a bogus 'timing' symptom). Family is NOT part of the symptom. Falls back
    # to timing tier for a signoff-reached run. (2026-06-17 route-relief wiring.)
    if lvs.get("status") == "fail":
        check, vclass, report = "lvs", lvs.get("mismatch_class"), lvs
    elif drc.get("status") == "fail":
        cats = drc.get("categories") or {}
        vclass = max(cats, key=lambda k: cats[k].get("count") or 0) if cats else None
        check, report = "drc", drc
    elif orfs_status == "fail" and fail_stage:
        check, vclass, report = "orfs_stage", fail_stage, {}
    else:
        check, vclass, report = "timing", tcheck.get("tier"), {}
    sig = symptom.canonical_signature(check, vclass, symptom.predicates_for(check, report))
    sid = symptom.symptom_id(sig)
    _upsert_symptom(conn, sig, sid)
    conn.execute(
        "INSERT OR REPLACE INTO run_violations "
        "(run_id, design_family, platform, drc_status, drc_categories_json, "
        " lvs_status, lvs_mismatch_class, timing_tier, wns_ns, symptom_id, "
        " signature_json, snapshot_ts) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, design_family, platform, drc.get("status"),
         json.dumps(drc.get("categories") or {}, sort_keys=True),
         lvs.get("status"), lvs.get("mismatch_class"), tcheck.get("tier"), wns,
         sid, json.dumps(sig, sort_keys=True),
         knowledge_db.now_local()))


# orfs_status is intentionally a FAITHFUL record of backend/stage_log.jsonl:
# it returns 'pass' only when all six stages appear there, and does NOT infer
# completion from signoff (a clean GDS implies finish ran, but we don't
# back-fill the stage log). Signoff-based "did this run reach a signed-off
# layout" learning is handled separately by knowledge_db.is_success in the
# learner — keep this function a pure stage-log mirror; do not change it to
# read drc/lvs/rcx.
def _norm_stage_status(v: Any) -> str | None:
    """Normalize a stage_log.jsonl `status` field to 'pass'/'fail'/None.

    The production writer (`scripts/flow/run_orfs.sh`) records the **shell exit
    code** as an int (`"status": 0` on success); the test fixtures and a few
    legacy writers use the string `"pass"`/`"fail"`. Both must map the same way
    — before this normalization the consumer compared the int against the
    strings, so `0 == "pass"` was always False, every stage was skipped, and
    EVERY run (clean or aborted) was classified 'partial' with no fail_stage,
    which in turn suppressed the `orfs-fail-<stage>` failure_event (gated on
    orfs_status=='fail'). bool is handled before int (it is an int subclass).
    """
    if isinstance(v, bool):
        return "pass" if v else "fail"
    if isinstance(v, (int, float)):
        return "pass" if int(v) == 0 else "fail"
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("pass", "ok", "done", "success", "passed", "0"):
            return "pass"
        if s in ("fail", "failed", "error"):
            return "fail"
    return None


_EFFECTIVE_STAGES_MOD: Any = "unloaded"


def _effective_stage_upgrade(run_dir: Path, flow_scope: str):
    """Shared effective-stage resolver hook (RMD3-P1-01): the resolver blob when
    digest-verified parent lineage completes a no-failure partial, else None.
    Lazily loaded from scripts/flow/effective_stages.py (the ONE resolver also
    used by extract_ppa and the def-graph signoff gate); any load/resolve error
    keeps the local verdict — ingest must never break on it."""
    global _EFFECTIVE_STAGES_MOD
    if _EFFECTIVE_STAGES_MOD == "unloaded":
        _EFFECTIVE_STAGES_MOD = None
        try:
            import importlib.util
            p = (Path(__file__).resolve().parent.parent
                 / "scripts" / "flow" / "effective_stages.py")
            spec = importlib.util.spec_from_file_location("r2g_effective_stages", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _EFFECTIVE_STAGES_MOD = mod
        except Exception:
            _EFFECTIVE_STAGES_MOD = None
    if _EFFECTIVE_STAGES_MOD is None:
        return None
    try:
        return _EFFECTIVE_STAGES_MOD.effective_upgrade(
            str(run_dir), "partial", flow_scope)
    except Exception:
        return None


_ORFS_ERRCODE_RE = situation.ORFS_ERRCODE_RE   # one tool-error regex for both keys


def _orfs_fail_detail(run_dir: Path | None) -> tuple[str | None, str | None]:
    """Best-effort (error_code, error_line) for an aborted ORFS stage.

    Scans the run's flow.log tail for the tool's own `[ERROR XXX-0000]` marker
    (e.g. PPL-0024 pin overflow, PDN-0185 strap width) so the failure_event can
    carry WHY a stage died instead of a bare orfs-fail-<stage>. The error code
    becomes a precise, learnable signature key; the full line is the detail.
    Returns (None, None) when there is no flow.log or no ERROR line.
    """
    if run_dir is None:
        return (None, None)
    log = run_dir / "flow.log"
    if not log.is_file():
        return (None, None)
    try:
        tail = log.read_text(errors="ignore").splitlines()[-500:]
    except Exception:
        return (None, None)
    fallback = None
    for ln in tail:
        m = _ORFS_ERRCODE_RE.search(ln)
        if m:
            return (m.group(1), ln.strip()[:300])
        if fallback is None and "ERROR" in ln:
            fallback = ln.strip()[:300]
    return (None, fallback)


# A stage that died by a crash SIGNAL is the tool failing, not the design
# (CORRECTIONS #15/#25). Two reproducible crashes in openroad v2.0-17598 — an OpenSTA
# thread-race SIGSEGV at CTS and an ODB `dbTable<_dbITerm>` assertion (SIGABRT) in
# TritonRoute — were recorded as orfs-fail-cts / orfs-fail-route, i.e. as the design
# failing those stages; the STA one is load-dependent. The stage's exit code cannot
# tell: run_orfs.sh records make's status (2), so the signal survives only as text in
# flow.log. SIGKILL/SIGTERM are deliberately absent: they are delivered from outside
# (our own stage timeout, an operator, the OOM killer) and keep their timeout meaning.
_CRASH_SIGNALS = {4: "SIGILL", 6: "SIGABRT", 7: "SIGBUS", 8: "SIGFPE", 11: "SIGSEGV"}
_CRASH_SIGNAL_RE = re.compile(
    r"^Signal (\d+) received|Command terminated by signal (\d+)")
_CRASH_TEXT_RE = {
    "SIGSEGV": re.compile(r"Segmentation fault"),
    "SIGABRT": re.compile(r"Assertion `.*' failed"),
}
_ORFS_STEP_RE = re.compile(r"^Running \S+, stage ")     # ORFS: one per step script


def _stage_crash(run_dir: Path | None, stage: str | None) -> tuple[str, str] | None:
    """(signal name, evidence line) when `stage` of this run died by a crash signal.

    Reads only the failing step of flow.log: from the last ORFS "Running <script>,
    stage <step>" line before run_orfs.sh's "ERROR: Stage '<stage>' failed" marker
    to that marker (the last 500 lines when the marker is absent). A signal line
    elsewhere in the log is never charged to this stage. A tool `[ERROR XXX-nnnn]`
    before the crash means the step had already failed on its own (the crash is
    teardown), so that stays the design's failure. None when not a crash.
    """
    if run_dir is None or not stage:
        return None
    try:
        lines = (run_dir / "flow.log").read_text(errors="ignore").splitlines()
    except OSError:
        return None
    marker = f"ERROR: Stage '{stage}' failed"
    end = next((i for i in range(len(lines) - 1, -1, -1)
                if lines[i].startswith(marker)), None)
    if end is None:
        segment = lines[-500:]
    else:
        start = next((i for i in range(end - 1, -1, -1)
                      if _ORFS_STEP_RE.match(lines[i])), 0)
        segment = lines[start:end]
    first_error = next((i for i, ln in enumerate(segment) if _ORFS_ERRCODE_RE.search(ln)),
                       len(segment))
    for i, ln in enumerate(segment):
        m = _CRASH_SIGNAL_RE.search(ln)
        if m and int(m.group(1) or m.group(2)) in _CRASH_SIGNALS:
            if first_error < i:
                return None
            return _CRASH_SIGNALS[int(m.group(1) or m.group(2))], ln.strip()[:300]
    for name, rx in _CRASH_TEXT_RE.items():
        for i, ln in enumerate(segment):
            if rx.search(ln):
                return None if first_error < i else (name, ln.strip()[:300])
    return None


def _project_tool_crash(conn: sqlite3.Connection, run_id: str, stage: str | None,
                        run_dir: Path | None) -> None:
    """The store projection of a 'tool_crash' run, shared by live ingest and
    repair_run_status: one tool-crash-<stage>-<SIG> event, never an orfs-fail-*
    design signature (honesty H3 keeps those on 'fail' runs only), and no
    run_violations symptom. Idempotent."""
    signal_name, evidence = _stage_crash(run_dir, stage) or ("", None)
    conn.execute("DELETE FROM failure_events WHERE run_id = ? AND "
                 "(signature LIKE 'orfs-fail-%' OR signature LIKE 'tool-crash-%')",
                 (run_id,))
    conn.execute(
        "INSERT INTO failure_events (run_id, stage, signature, detail) "
        "VALUES (?, ?, ?, ?)",
        (run_id, stage, f"tool-crash-{stage}-{signal_name}", evidence),
    )
    conn.execute("DELETE FROM run_violations WHERE run_id = ?", (run_id,))


def _derive_orfs_status(stages: list[dict[str, Any]],
                        flow_scope: str = "full",
                        run_dir: Path | None = None) -> tuple[str, str | None]:
    """Status against the run's DECLARED scope (rtl-acquire 2026-07-09).

    flow_scope='synth_only' (config.mk `export R2G_FLOW_SCOPE = synth_only`,
    written by rtl-acquire's corpus expansion) requires only the synth stage —
    a synth-only pass is a pass within its scope, never a misleading 'partial'
    that would enqueue signoff A/B work for a run that was never a signoff
    subject. Any other/absent value keeps the full six-stage requirement.

    With `run_dir`, a failed stage that died by a crash signal (_stage_crash)
    is 'tool_crash' rather than 'fail': a tool/environment failure, not a
    verdict about the design.
    """
    if not stages:
        return ("unknown", None)
    saw_fail = False
    fail_stage = None
    fail_status: Any = None
    last_stage_name = None
    stage_names_done = {s.get("stage") for s in stages
                        if _norm_stage_status(s.get("status")) == "pass"}
    for s in stages:
        st = _norm_stage_status(s.get("status"))
        if st not in ("pass", "fail"):
            continue
        last_stage_name = s.get("stage")
        if st == "fail" and not saw_fail:
            saw_fail = True
            fail_stage = s.get("stage")
            fail_status = s.get("status")
    if saw_fail:
        # 124/137 is our own stage timeout (timeout, then kill-after): a signal the
        # tool received while being stopped is not a crash.
        timed_out = not isinstance(fail_status, bool) and fail_status in (124, 137)
        if not timed_out and _stage_crash(run_dir, fail_stage) is not None:
            return ("tool_crash", fail_stage)
        return ("fail", fail_stage)
    if flow_scope == "synth_only":
        required = ["synth"]
    else:
        required = ["synth", "floorplan", "place", "cts", "route", "finish"]
    if all(name in stage_names_done for name in required):
        return ("pass", None)
    return ("partial", last_stage_name)


# ── Win 1: dense signoff reward (outcome_score) ──────────────────────────────
# A continuous [0,1] reward that captures HOW FAR the flow reached and HOW MUCH a
# fix reduced violations — so the loop learns from a route-abort (gradient AES/DES
# DO have) and from violation reduction, not only clean/not-clean. It is ADDITIVE
# and ADVISORY: knowledge_db.is_success stays the sole authority for clean/fail
# and for recipe promotion. PPA-product term is DEFERRED (degenerate under 245
# singleton family baselines). Every input is the run's OWN artifact — never a
# SELECT against sibling rows (that shape was the 2026-06-13 multi-run-clobber bug).

# The plan's 6-rung signoff-flow ladder.
_LADDER_RANK = {"synth": 1, "place": 2, "route": 3, "drc": 4, "lvs": 5, "rcx": 6}
_RCX_RANK = _LADDER_RANK["rcx"]   # = 6 (denominator)
# ORFS backend stage name -> ladder rung. floorplan collapses into synth-level
# (pre-place), cts into place-level (pre-route), finish into route-level (GDS done).
_ORFS_STAGE_TO_LADDER = {
    "synth": 1, "floorplan": 1, "place": 2, "cts": 2, "route": 3, "finish": 3,
}


def _furthest_stage_rank(stage_log: list[dict[str, Any]], orfs_status: str | None,
                         fail_stage: str | None, drc_status: str | None,
                         lvs_status: str | None, rcx_status: str | None) -> int | None:
    """Rank (1..6) of the furthest stage the flow REACHED on the plan ladder, or
    None when unknown (not measured != scored 0). "Reached" includes an abort AT a
    stage: a route abort reached 'route' (rank 3 -> 0.50)."""
    rank = 0
    backend_stage = None
    if orfs_status == "fail" and fail_stage:
        backend_stage = fail_stage                 # the stage it died at == furthest reached
    elif stage_log:
        backend_stage = stage_log[-1].get("stage")  # last attempted (pass -> finish)
    if backend_stage:
        rank = max(rank, _ORFS_STAGE_TO_LADDER.get(backend_stage, 0))
    # A signoff stage counts as reached only with a REAL result ('skipped'/'unknown'/
    # absent did not reach it). clean_beol is a real DRC result; 'complete' a real RCX.
    if drc_status not in (None, "unknown", "skipped"):
        rank = max(rank, _LADDER_RANK["drc"])
    if lvs_status not in (None, "unknown", "skipped", "error"):   # error = not executed
        rank = max(rank, _LADDER_RANK["lvs"])
    if rcx_status == "complete":
        rank = max(rank, _LADDER_RANK["rcx"])
    return rank or None


def _vrr_from_fix_log(fix_rows: list[dict[str, Any]]) -> float | None:
    """Violation Reduction Ratio from the run's OWN fix_log.jsonl: before = the
    earliest iteration's before-count, after = the latest iteration's after-count.
    Zero-floored (a regression -> 0). NULL when the run attempted no fix, or when
    there were no violations to reduce (before == 0)."""
    pairs = []
    for r in fix_rows:
        b, a = _to_float(r.get("before")), _to_float(r.get("after"))
        if b is None or a is None:
            continue
        it = _to_int(r.get("iter"))
        pairs.append((it if it is not None else 0, b, a))
    if not pairs:
        return None
    pairs.sort(key=lambda t: t[0])
    before, after = pairs[0][1], pairs[-1][2]
    if before <= 0:
        return None
    return max(0.0, 1.0 - after / before)


def _outcome_score(stage_rank: int | None, vrr: float | None,
                   w_stage: float = 0.7, w_vrr: float = 0.3) -> float | None:
    """clamp01(w_stage·stage_progress + w_vrr·VRR). NULL when stage_rank is unknown.
    When VRR is NULL (no fix), renormalize to w_stage = 1.0 (score == stage_progress)."""
    if stage_rank is None:
        return None
    stage_progress = stage_rank / _RCX_RANK
    if vrr is None:
        return min(1.0, max(0.0, stage_progress))
    return min(1.0, max(0.0, w_stage * stage_progress + w_vrr * vrr))


def _attempt_marker(run_dir: Path | None, stage_log_path: Path | None) -> str:
    """Per-ATTEMPT identity for a project with no reports/ppa.json (P1-R1).

    The marker used to be `ppa.json`'s mtime, which degenerates to the empty
    string when that file is absent — so every no-PPA ingest of a project hashed
    to the SAME run_id and the later one silently REPLACEd the earlier
    (`INSERT OR REPLACE` on a primary key), taking its failure_events and
    run_violations with it. The audit lost a clean wbuart32 attempt this way when
    a subsequent failed attempt was ingested over it.

    No-PPA is the common case, not an exotic one: `run_orfs.sh` never writes
    ppa.json (extract_ppa.py must be invoked explicitly), so every backend
    attempt that aborts before extraction lands here.

    Two immutable per-attempt signals replace it:
      * the RUN dir's tag — minted by run_orfs.sh as
        `RUN_<timestamp>_<pid>_<4 hex random>` with create-must-succeed
        semantics, i.e. already designed to be collision-resistant per attempt;
      * a digest of that attempt's stage ledger — the record of what the attempt
        actually DID, so re-ingesting an unchanged attempt stays idempotent while
        an attempt whose outcome differs gets its own row.
    """
    parts: list[str] = []
    if run_dir is not None:
        parts.append(run_dir.name)
    if stage_log_path is not None:
        try:
            parts.append(hashlib.sha1(stage_log_path.read_bytes()).hexdigest())
        except OSError:
            pass
    return ":".join(parts)


def _compute_run_id(project: Path, ppa_path: Path, run_dir: Path | None = None,
                    stage_log_path: Path | None = None) -> str:
    # ppa.json's mtime stays the marker whenever that file exists — changing it
    # would re-key every existing row in the committed store and orphan its
    # projections. Only the previously-empty no-PPA marker gains content.
    if ppa_path.exists():
        marker = str(ppa_path.stat().st_mtime_ns)
    else:
        marker = _attempt_marker(run_dir, stage_log_path)
    h = hashlib.sha1()
    h.update(str(project.resolve()).encode("utf-8"))
    h.update(b":")
    h.update(marker.encode("utf-8"))
    return h.hexdigest()


def _to_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _to_int(v: Any) -> int | None:
    f = _to_float(v)
    return int(f) if f is not None else None


def _coerce_bool_int(s: str | None) -> int | None:
    if s is None:
        return None
    s = s.strip()
    if s in ("1", "true", "TRUE", "True", "yes"):
        return 1
    if s in ("0", "false", "FALSE", "False", "no", ""):
        return 0
    return None


def _record_lineage(conn: sqlite3.Connection, run_id: str,
                    design_name: str, platform: str,
                    cfg: dict[str, str], orfs_status: str,
                    outcome_fields: dict) -> None:
    """If a previous run exists for this design/platform, record the config diff."""
    prev = conn.execute(
        "SELECT run_id, extra_config_json, core_utilization, "
        "place_density_lb_addon, synth_hierarchical, abc_area, die_area, "
        "clock_period_ns "
        "FROM runs "
        "WHERE design_name = ? AND platform = ? AND run_id != ? "
        "ORDER BY julianday(ingested_at) DESC LIMIT 1",
        (design_name, platform, run_id),
    ).fetchone()
    if prev is None:
        return

    # Keys that are design identity, not tuning parameters — exclude from diff
    _IDENTITY_KEYS = {"DESIGN_NAME", "PLATFORM", "VERILOG_FILES", "SDC_FILE"}

    prev_run_id = prev[0]
    # Reconstruct previous config dict from stored columns
    prev_cfg: dict[str, str] = {}
    if prev[1]:  # extra_config_json
        try:
            extra = json.loads(prev[1])
            prev_cfg.update({k: v for k, v in extra.items()
                             if k not in _IDENTITY_KEYS})
        except (json.JSONDecodeError, TypeError):
            pass
    col_map = {
        "CORE_UTILIZATION": prev[2], "PLACE_DENSITY_LB_ADDON": prev[3],
        "SYNTH_HIERARCHICAL": prev[4], "ABC_AREA": prev[5],
        "DIE_AREA": prev[6], "CLOCK_PERIOD": prev[7],
    }
    for k, v in col_map.items():
        if v is not None:
            # Normalize float DB values so "30.0" matches raw config string "30"
            s = str(v)
            if s.endswith(".0") and s[:-2].lstrip("-").isdigit():
                s = s[:-2]
            prev_cfg[k] = s

    # Normalize current config values to strings for comparison.
    # Exclude identity keys — not tuning parameters, not stored in prev_cfg.
    cur_cfg = {k: str(v).strip() for k, v in cfg.items()
               if v and k not in _IDENTITY_KEYS}

    # Canonicalize numeric strings so "0.20" == "0.2" and "30" == "30.0".
    # This prevents spurious diffs caused by float DB round-trips.
    def _canon(s: str) -> str:
        try:
            f = float(s)
            # If it's a whole number, use integer string representation
            if f == int(f):
                return str(int(f))
            # Otherwise use repr to avoid trailing zeros (0.20 → 0.2)
            return str(f)
        except (ValueError, OverflowError):
            return s

    prev_cfg = {k: _canon(v) for k, v in prev_cfg.items()}
    cur_cfg = {k: _canon(v) for k, v in cur_cfg.items()}

    diff = knowledge_db.diff_config_rows(prev_cfg, cur_cfg)
    if not diff["changed"] and not diff["added"] and not diff["removed"]:
        return

    current_outcome = json.dumps({
        "is_success": knowledge_db.is_success({
            "orfs_status": orfs_status,
            "drc_status": outcome_fields.get("drc_status"),
            "lvs_status": outcome_fields.get("lvs_status"),
            "rcx_status": outcome_fields.get("rcx_status"),
            "lvs_mismatch_class": outcome_fields.get("lvs_mismatch_class"),
        }),
        "orfs_status": orfs_status,
        "wns_ns": outcome_fields.get("wns_ns"),
        "drc_violations": outcome_fields.get("drc_violations"),
        "total_elapsed_s": outcome_fields.get("total_elapsed_s"),
    }, sort_keys=True)

    conn.execute(
        "INSERT INTO config_lineage "
        "(design_name, platform, current_run_id, previous_run_id, "
        " diff_json, current_outcome, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (design_name, platform, run_id, prev_run_id,
         json.dumps(diff, sort_keys=True), current_outcome,
         knowledge_db.now_local()),
    )


def ingest(project: Path,
           conn: sqlite3.Connection,
           families_path: Path | None = None) -> str:
    project = Path(project)
    if not project.is_dir():
        raise FileNotFoundError(f"Project directory not found: {project}")

    families_path = Path(families_path) if families_path else knowledge_db.DEFAULT_FAMILIES_PATH
    families = knowledge_db.load_families(families_path)

    cfg = _parse_config_mk(project / "constraints" / "config.mk")
    design_name = cfg.get("DESIGN_NAME", "unknown")
    design_family = _project_family(project, design_name, families)
    platform = cfg.get("PLATFORM", "asap7")

    ppa = _read_json(project / "reports" / "ppa.json") or {}
    summary = ppa.get("summary", {}) if isinstance(ppa, dict) else {}
    timing, units = timing_units.verified_timing(project, ppa if isinstance(ppa, dict) else {})
    timing_staged = summary.get("timing_staged", {}) if isinstance(summary, dict) else {}
    power = summary.get("power", {}) if isinstance(summary, dict) else {}
    area = summary.get("area", {}) if isinstance(summary, dict) else {}
    geometry = ppa.get("geometry", {}) if isinstance(ppa, dict) else {}

    drc = _read_json(project / "reports" / "drc.json") or {}
    lvs = _read_json(project / "reports" / "lvs.json") or {}
    rcx = _read_json(project / "reports" / "rcx.json") or {}
    tcheck = _read_json(project / "reports" / "timing_check.json") or {}
    if units is not None:
        clk = timing_units.clock_ns(project, units)
        timing_staged = (_asap7_staged_ns(Path(ppa["run_dir"]))
                         if units["status"] == "verified" else {})
        if (clk is None or tcheck.get("timing_units") != units or tcheck.get("clock_period_ns") != clk
                or tcheck.get("run_tag") != ppa.get("run_tag")
                or tcheck.get("wns_ns") != timing.get("setup_wns")
                or tcheck.get("tns") != timing.get("setup_tns")
                or "setup_wns" not in timing or "setup_tns" not in timing):
            tcheck = {"tier": "unknown"}
        if timing.get("setup_wns", 0) >= _SENTINEL:
            timing = {}
    else:
        clk = _read_sdc_clk_period(project)
        if clk is None:
            clk = _to_float(cfg.get("CLOCK_PERIOD"))
    diag = _read_json(project / "reports" / "diagnosis.json") or {}
    # stage_log.jsonl lives inside backend/RUN_<timestamp>/.  Find the
    # most-recently-modified one, falling back to the legacy flat path.
    stage_log_path = project / "backend" / "stage_log.jsonl"
    run_dirs = sorted(
        (d for d in (project / "backend").iterdir()
         if d.is_dir() and d.name.startswith("RUN_")),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    ) if (project / "backend").is_dir() else []
    for rd in run_dirs:
        candidate = rd / "stage_log.jsonl"
        if candidate.exists():
            stage_log_path = candidate
            break
    stage_log = _read_stage_log(stage_log_path)

    flow_scope = (cfg.get("R2G_FLOW_SCOPE") or "").strip().lower()
    if flow_scope != "synth_only":
        flow_scope = "full"
    orfs_status, fail_stage = _derive_orfs_status(
        stage_log, flow_scope,
        stage_log_path.parent if stage_log_path.parent.name.startswith("RUN_") else None)
    # RMD3-P1-01 (failure-patterns.md #58): a FROM_STAGE resume's local ledger
    # holds only the rerun stages, so the local classification reads 'partial'
    # while the def-graph FLOW gate resolves the SAME execution complete via
    # digest-verified parent lineage — and the LEARNING gate then contradicts
    # FLOW (sky130hs SHA-256 fixed pilot; sky130hs AES held-out). Apply the ONE
    # shared resolver so runs.orfs_status agrees. Fail-closed: violations or
    # unresolved stages keep the honest 'partial'; a 'fail' is NEVER upgraded.
    if orfs_status == "partial":
        _rd = stage_log_path.parent
        if _rd.name.startswith("RUN_") and _effective_stage_upgrade(
                _rd, flow_scope) is not None:
            orfs_status, fail_stage = "pass", None
    total_elapsed = sum(_to_float(s.get("elapsed_s")) or 0.0 for s in stage_log) or None

    # Cell count: prefer geometry.instance_count (authoritative, from 6_report.json),
    # fall back to geometry.stdcell_count when instance_count is absent in partial runs.
    cell_count = _to_int(geometry.get("instance_count"))
    if cell_count is None:
        cell_count = _to_int(geometry.get("stdcell_count"))

    # Area: geometry.die_area_um2 is authoritative; area.design_area_um2 is a
    # placer-stage estimate used as fallback.
    area_um2 = _to_float(geometry.get("die_area_um2"))
    if area_um2 is None:
        area_um2 = _to_float(area.get("design_area_um2"))

    # Power: extract_ppa.py stores total_power_w in Watts; convert to mW.
    total_power_w = _to_float(power.get("total_power_w"))
    power_mw = total_power_w * 1000.0 if total_power_w is not None else None

    ppa_path = project / "reports" / "ppa.json"
    # run_dirs[0] / stage_log_path were already resolved above; feeding them in
    # gives a no-PPA attempt a distinct identity instead of a constant one (P1-R1).
    run_id = _compute_run_id(project, ppa_path,
                             run_dirs[0] if run_dirs else None, stage_log_path)

    # design_class's SIZE band must be STABLE across re-ingests of the SAME project.
    # An FLW-0024 place-abort re-ingest has cell_count=NULL (no cells were placed),
    # which would flip the size band to 'unknown'. Because design_class is part of the
    # A/B recipe-lifecycle key, that flip RESPAWNS a fresh unvalidated candidate while
    # the prior A/B verdict strands on the old class, so Gate B never compounds and no
    # recipe for that symptom ever promotes (2026-06-23 audit, bug #9 — proximate
    # trigger). Pin the band from this project's most-recent PRIOR non-null cell_count;
    # the stored runs.cell_count for THIS run stays honest (NULL on an abort).
    # Preserve the failed-run stabilization rule: an attempt with no current size
    # evidence keeps the project's most recent known size (no new lifecycle key).
    design_class = project_design_class(project, cfg, cell_count=cell_count, conn=conn)
    # Win 3 r2g-bench: flag held-out designs (by DESIGN_NAME or project basename).
    # Filtered ONLY at the learning read — failure_events/run_violations below are
    # still written for bench runs (honesty invariant H3).
    bench = _load_bench_designs()
    is_bench = 1 if (design_name in bench or project.name in bench) else 0
    # Win 5: store the pre-route feature vector if presynth.py emitted one, so
    # suggest_config can KNN-retrieve on topology. Absent -> NULL (retrieval falls
    # back to family medians).
    presynth = _read_json(project / "reports" / "presynth_features.json")
    presynth_features_json = json.dumps(presynth, sort_keys=True) if presynth else None
    prior = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE design_name=? AND platform=? AND run_id!=?",
        (design_name, platform, run_id)).fetchone()[0]
    is_clean = (drc.get("status") in ("clean", "clean_beol")
                and lvs.get("status") in ("clean", "skipped", None))
    fix_rows = _read_fix_log(project)
    cleared = [r for r in fix_rows if r.get("verdict") == "cleared"]
    fix_iters_to_clean = max((_to_int(r.get("iter")) or 0 for r in cleared),
                             default=None) if cleared else None

    # Win 1 dense reward — computed PURELY from this run's own artifacts.
    stage_rank = _furthest_stage_rank(
        stage_log, orfs_status, fail_stage,
        drc.get("status"), lvs.get("status"), rcx.get("status"))
    outcome_score = _outcome_score(stage_rank, _vrr_from_fix_log(fix_rows))

    row = {
        "run_id":            run_id,
        "project_path":      str(project.resolve()),
        "design_name":       design_name,
        "design_family":     design_family,
        "platform":          platform,
        "ingested_at":       knowledge_db.now_local(),

        "core_utilization":       _to_float(cfg.get("CORE_UTILIZATION")),
        "place_density_lb_addon": _to_float(cfg.get("PLACE_DENSITY_LB_ADDON")),
        "synth_hierarchical":     _coerce_bool_int(cfg.get("SYNTH_HIERARCHICAL")),
        "abc_area":               _coerce_bool_int(cfg.get("ABC_AREA")),
        "die_area":               cfg.get("DIE_AREA"),
        "clock_period_ns":        clk,
        "extra_config_json":      json.dumps({
            k: v for k, v in cfg.items()
            if k not in {
                "DESIGN_NAME", "PLATFORM", "CORE_UTILIZATION",
                "PLACE_DENSITY_LB_ADDON", "SYNTH_HIERARCHICAL", "ABC_AREA",
                "DIE_AREA", "CLOCK_PERIOD", "EVAL_ARM",
            }
        }, sort_keys=True),

        "orfs_status":     orfs_status,
        "orfs_fail_stage": fail_stage,
        "flow_scope":      flow_scope,   # 'full' | 'synth_only' (rtl-acquire corpus runs)
        "wns_ns":          _to_float(timing.get("setup_wns")),
        "tns_ns":          _to_float(timing.get("setup_tns")),
        "floorplan_setup_ws": _to_float(timing_staged.get("floorplan_setup_ws")),
        "place_setup_ws":     _to_float(timing_staged.get("place_setup_ws")),
        "finish_setup_ws":    (_to_float(timing_staged.get("finish_setup_ws"))
                               if timing_staged.get("finish_setup_ws") is not None
                               else _to_float(timing.get("setup_wns"))),
        "timing_tier":     tcheck.get("tier"),
        "cell_count":      cell_count,
        "area_um2":        area_um2,
        "power_mw":        power_mw,
        "drc_status":      drc.get("status"),          # clean | fail | unknown
        "drc_violations":  _to_int(drc.get("total_violations")),
        "lvs_status":      lvs.get("status"),          # clean | fail | skipped | crash | incomplete | unknown
        "lvs_mismatch_class": lvs.get("mismatch_class"),  # symmetric_matcher | real_connectivity | generic (fail only)
        "rcx_status":      rcx.get("status"),          # complete | empty | no_spef | skipped
        "eval_arm":        cfg.get("EVAL_ARM"),         # naive | learned | None (payoff A/B harness)
        "design_class":          design_class,
        "heuristics_generation": _heuristics_generation(),
        "first_attempt_clean":   (1 if is_clean else 0) if prior == 0 else 0,
        "fix_iters_to_clean":    fix_iters_to_clean,
        "wall_s_to_clean":       total_elapsed if is_clean else None,
        "outcome_score":         outcome_score,    # Win 1: additive, advisory
        "is_bench":              is_bench,          # Win 3: held-out, learning-read filter only
        "presynth_features_json": presynth_features_json,   # Win 5: pre-route KNN key

        "total_elapsed_s":  total_elapsed,
        "stage_times_json": json.dumps(stage_log, sort_keys=True),
    }

    columns = list(row.keys())
    placeholders = ", ".join(f":{c}" for c in columns)
    conn.execute(
        f"INSERT OR REPLACE INTO runs ({', '.join(columns)}) VALUES ({placeholders})",
        row,
    )

    # Rebuild failure events for this run (idempotent).
    conn.execute("DELETE FROM failure_events WHERE run_id = ?", (run_id,))
    for issue in (diag.get("issues") or []):
        sig = (issue.get("kind") or "").strip()
        if not sig:
            continue
        conn.execute(
            "INSERT INTO failure_events (run_id, stage, signature, detail) "
            "VALUES (?, ?, ?, ?)",
            (run_id, issue.get("stage"), sig, issue.get("summary")),
        )
    if orfs_status == "fail" and fail_stage:
        err_code, err_line = _orfs_fail_detail(run_dirs[0] if run_dirs else None)
        sig = f"orfs-fail-{fail_stage}" + (f"-{err_code}" if err_code else "")
        conn.execute(
            "INSERT INTO failure_events (run_id, stage, signature, detail) "
            "VALUES (?, ?, ?, ?)",
            (run_id, fail_stage, sig, err_line),
        )
    _ingest_fix_events(conn, project, design_name, design_family, platform)
    if lvs.get("status") == "error":
        # Signature keeps only a slug reason (older netgen errors carry prose).
        reason = str(lvs.get("reason") or "error")
        # LVS did not run to a verdict (e.g. powered_netlist_unavailable). A tool /
        # environment event, like tool_crash: never an LVS design symptom (only
        # status 'fail' becomes one below), and not a signed-off layout either.
        conn.execute(
            "INSERT INTO failure_events (run_id, stage, signature, detail) "
            "VALUES (?, ?, ?, ?)",
            (run_id, "lvs", "tool-error-lvs-" + (reason if re.fullmatch(r"[a-z0-9_]+", reason)
                                                 else "error"),
             " | ".join(str(x) for x in (lvs.get("reason"), lvs.get("detail")) if x) or None),
        )
    if orfs_status == "tool_crash":
        _project_tool_crash(conn, run_id, fail_stage, stage_log_path.parent)
    else:
        _write_run_violations(conn, run_id, design_family, platform, drc, lvs, tcheck,
                              _to_float(timing.get("setup_wns")),
                              orfs_status=orfs_status, fail_stage=fail_stage)
    _record_lineage(conn, run_id, design_name, platform, cfg, orfs_status,
                    outcome_fields={
                        "drc_status": drc.get("status"),
                        "lvs_status": lvs.get("status"),
                        "rcx_status": rcx.get("status"),
                        "lvs_mismatch_class": lvs.get("mismatch_class"),
                        "wns_ns": _to_float(timing.get("setup_wns")),
                        "drc_violations": _to_int(drc.get("total_violations")),
                        "total_elapsed_s": total_elapsed,
                    })
    _journal_report_digests(project)
    try:
        import os
        import journal_db
        jpath = os.environ.get("R2G_JOURNAL_DB", journal_db.DEFAULT_JOURNAL_PATH)
        if Path(jpath).exists():
            jc = journal_db.connect(jpath)
            journal_db.backfill_run_id(jc, project_path=str(project.resolve()),
                                       run_id=run_id)
            jc.close()
    except Exception as exc:
        print(f"WARNING: journal run_id backfill skipped: {exc}", file=sys.stderr)
    conn.commit()
    return run_id


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("project", type=Path, nargs="?", default=None,
                   help="Path to design_cases/<project> directory (omit when using --backfill)")
    p.add_argument("--db", type=Path, default=_default_cli_db_path(),
                   help="SQLite database path (default: R2G_KNOWLEDGE_DB, then "
                        "knowledge/knowledge.sqlite)")
    p.add_argument("--schema", type=Path, default=knowledge_db.DEFAULT_SCHEMA_PATH,
                   help="Schema SQL path")
    p.add_argument("--families", type=Path, default=knowledge_db.DEFAULT_FAMILIES_PATH,
                   help="families.json path")
    p.add_argument("--backfill", type=Path, default=None, metavar="DESIGN_CASES_DIR",
                   help="Backfill staged-slack + clock_period_ns columns for all "
                        "already-ingested projects under this dir, then exit.")
    args = p.parse_args()

    import os
    backend_name = os.environ.get("R2G_MEMORY_BACKEND", "legacy").strip().lower()
    if backend_name not in {"none", "legacy", "tehm"}:
        print(f"ERROR: invalid R2G_MEMORY_BACKEND={backend_name!r}; "
              "refusing silent fallback", file=sys.stderr)
        return 2
    if os.environ.get("R2G_MEMORY_READ_ONLY_EVAL", "0") == "1":
        if args.project is None:
            p.error("project is required for read-only evaluation evidence")
        # Evaluation metrics live outside the frozen memory authority.  This
        # ingest touchpoint must not mutate either legacy or TEHM stores.
        print(f"Ingested run_id=frozen:{args.project.name} from {args.project} "
              f"(memory_backend={backend_name}, read_only_eval=true, receipts=0)")
        return 0
    if backend_name != "legacy":
        if args.backfill is not None:
            print(f"ERROR: --backfill is legacy-only, not valid for backend "
                  f"{backend_name}", file=sys.stderr)
            return 2
        if args.project is None:
            p.error("project is required unless --backfill is given")
        memory_root = Path(os.environ.get("R2G_TEHM_ROOT") or
                           Path(__file__).resolve().parents[3] / "memory")
        if str(memory_root) not in sys.path:
            sys.path.insert(0, str(memory_root))
        try:
            from runtime_router import ingest_project
            receipt = ingest_project(args.project)
        except Exception as exc:
            print(f"ERROR: {backend_name} ingest unavailable (fail-closed; no "
                  f"legacy fallback): {exc}", file=sys.stderr)
            return 1
        print(f"Ingested run_id={receipt['record_id']} from {args.project} "
              f"(memory_backend={backend_name}, receipts={receipt['receipts']})")
        return 0

    conn = knowledge_db.connect(args.db)
    knowledge_db.ensure_schema(conn, schema_path=args.schema)
    if args.backfill is not None:
        n = backfill(args.backfill, conn)
        conn.close()
        print(f"Backfilled staged slacks for {n} run(s) under {args.backfill}")
        return 0
    if args.project is None:
        p.error("project is required unless --backfill is given")
    run_id = ingest(args.project, conn, families_path=args.families)
    # Warn loudly if the run is about to be classified 'unknown' because
    # stage_log.jsonl is missing — this silently excludes runs from learning.
    status_row = conn.execute(
        "SELECT orfs_status FROM runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if status_row and status_row[0] == "unknown":
        print(
            f"WARNING: no backend/stage_log.jsonl under {args.project}; "
            "orfs_status='unknown'. This run will NOT contribute to "
            "learn_heuristics.py. Re-run via run_orfs.sh to emit stage_log.jsonl.",
            file=sys.stderr,
        )
    conn.close()
    print(f"Ingested run_id={run_id} from {args.project}")
    # Autonomous post-ingest: re-derive Tier-2/Tier-3 and enforce the size policy
    # (env-gated; a failure here must never break the flow ingest above).
    if os.environ.get("R2G_FIX_AUTOLEARN", "1") == "1":
        try:
            import fix_log_manager
            fix_log_manager.manage(args.db)
        except Exception as exc:
            print(f"WARNING: fix_log_manager.manage skipped: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
