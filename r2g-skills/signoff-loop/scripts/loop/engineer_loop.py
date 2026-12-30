#!/usr/bin/env python3
"""Engineer-loop campaign orchestrator (spec §5.1, §6). Deterministic core:
pull design -> flow -> signoff -> fix -> ingest -> learn -> recipe diff ->
A/B arms (as ordinary ledger entries) -> verdict -> promote/demote. Unknowns
go to the escalations queue; the loop NEVER blocks on them.

Usage:
  engineer_loop.py run --ledger design_cases/_loop/ledger.jsonl [--max N]
  engineer_loop.py add --ledger L --project <dir> [--platform nangate45]
  engineer_loop.py status --ledger L

Hard rules honored: unique FLOW_VARIANT per project dir (run_orfs derives it
from the basename — A/B arms copy to <design>_ab{A,B}_<strategy8> dirs);
single LVS at a time (workers=1 in Phase 1); PLACE_DENSITY clamps live in
diagnose/suggest and are never touched here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE = SKILL_ROOT / "knowledge"
FLOW = SKILL_ROOT / "scripts" / "flow"
REPORTS = SKILL_ROOT / "scripts" / "reports"
sys.path.insert(0, str(KNOWLEDGE))
# scripts/reports/ is needed in PRODUCTION for `import fmax_model` in the Fmax pre-pass.
# conftest.py injects this under pytest, which previously MASKED its absence here — the
# fmax-drain SDC stamp was silently inert off-test (2026-06-24 review L4-01, the same
# fixture!=production class as the 22f3e67 fmax pilot bug). Set it at module load.
sys.path.insert(0, str(REPORTS))
from knowledge_db import now_local as _now  # invariant 32: the ONE stamp
import action_domain                        # RMD-HO-P1-02: stage-scoped eligibility

STATES = ("pending", "flow", "signoff", "fixing", "clean", "escalated",
          "abandoned")
# Non-terminal, worker-owned states. An entry found in one of these at COMMAND
# START is a crash orphan (host reboot / kill -9 mid-wave): the per-ledger
# single-instance guard (flock + pgrep, 2026-07-04) means no live worker can own
# it then. See Ledger.reclaim_orphans (failure-patterns.md #31).
TRANSIENT_STATES = ("flow", "signoff", "fixing")


def _clear_prior_attempt(entry: dict) -> None:
    """Pending work must not inherit an earlier verdict, measured run or fix session."""
    for key in ("judged", "ab_run_id", "ab_fix_session_id", "ab_session_error", "ab_cancelled"):
        entry.pop(key, None)


class Ledger:
    """JSONL event log; last state per design wins. Append-only -> resumable."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._entries: dict[str, dict] = {}
        # Guards _entries + the JSONL append so parallel A/B arm workers
        # (R2G_AB_WORKERS > 1) can update the ledger concurrently without
        # interleaving lines or racing the dict (2026-06-17 parallel ab_drain).
        self._lock = threading.Lock()
        if self.path.exists():
            for ln in self.path.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                try:
                    e = json.loads(ln)
                except ValueError:
                    # A torn/truncated line (kill -9 mid-append) must not brick the
                    # ENTIRE ledger resume — skip it loudly; the design's next event
                    # re-establishes its state (2026-07-04 audit M6).
                    print(f"[ledger] WARNING: skipping corrupt line in "
                          f"{self.path}: {ln[:120]!r}", file=sys.stderr)
                    continue
                cur = self._entries.setdefault(e["design"], {})
                cur.update(e)
                # A 'pending' event is fresh work (e.g. a re-planned A/B arm): drop any
                # stale 'judged' carried from a PRIOR wave so judge_finished_trials (which
                # filters `not judged`) RE-judges the re-run. Without this, an A/B candidate
                # whose arm dirs survive a prior wave re-runs every wave but its new verdict
                # is NEVER recorded -> it can never promote and _ab_coverage_gap is starved
                # of the trials it counts (2026-06-27 audit; the large-pin place class).
                if e.get("state") == "pending":
                    _clear_prior_attempt(cur)

    def _append(self, obj: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, sort_keys=True) + "\n")

    def add(self, entry: dict) -> None:
        e = dict(entry)
        e.setdefault("kind", "normal")
        e.setdefault("state", "pending")
        e["ts"] = _now()
        with self._lock:
            cur = self._entries.setdefault(e["design"], {})
            cur.update(e)
            # Re-planning an arm whose dir survived a prior wave resets it to 'pending' so it
            # RE-RUNS; drop the prior wave's stale 'judged' so its new verdict is re-recorded
            # (mirrors __init__'s reload invariant; 2026-06-27).
            if e.get("state") == "pending":
                _clear_prior_attempt(cur)
            self._append(e)

    def set_state(self, design: str, state: str, **extra) -> None:
        if state not in STATES:
            raise ValueError(f"illegal state: {state}")
        e = {"design": design, "state": state, "ts": _now(), **extra}
        with self._lock:
            self._entries[design].update(e)
            self._append(e)

    def state(self, design: str) -> str:
        return self._entries[design]["state"]

    def get(self, design: str) -> dict | None:
        """The merged entry for `design`, or None if absent (read-only convenience)."""
        return self._entries.get(design)

    def entries(self) -> list[dict]:
        return list(self._entries.values())

    def pending(self) -> list[dict]:
        return [e for e in self._entries.values() if e["state"] == "pending"]

    def reclaim_orphans(self) -> list[str]:
        """Reset designs stranded in a TRANSIENT state (flow/signoff/fixing) back to
        'pending', returning the reclaimed design names. Only called at drain-command
        start, where the single-instance guard proves no live worker owns them — a
        transient entry there is an orphan from a crashed driver, and without this it
        is stranded FOREVER: run()/fmax_drain()/ab_drain() drain only 'pending', and
        the waves driver's ALL_DONE gate would end the round with non-terminal
        designs (failure-patterns.md #31, the 2026-07-09 sky130hs reboot)."""
        reclaimed = []
        with self._lock:
            for design, cur in self._entries.items():
                if cur.get("state") in TRANSIENT_STATES:
                    e = {"design": design, "state": "pending", "ts": _now(),
                         "reason": f"orphan_reclaim:{cur['state']}"}
                    cur.update(e)
                    # mirror the add()/reload pending invariant: a re-queued A/B
                    # arm must be RE-judged, not skipped as already-judged
                    _clear_prior_attempt(cur)
                    self._append(e)
                    reclaimed.append(design)
        if reclaimed:
            print(f"[ledger] reclaimed {len(reclaimed)} crash-orphaned design(s) "
                  f"-> pending: {', '.join(sorted(reclaimed)[:8])}"
                  f"{' ...' if len(reclaimed) > 8 else ''}", file=sys.stderr)
        return reclaimed

    def reroot_project_paths(self) -> list[str]:
        """Re-point entries whose `project_path` lives under a DEAD corpus root.

        `build_pending_ledger.py` bakes an ABSOLUTE project_path into every entry, so
        moving/renaming/cloning the repo strands the whole round: run_orfs.sh `cd`-fails
        on every design and the loop files the infra absence as a DESIGN diagnosis
        ('<check>_arm_incomplete'), burning designs to 'escalated' with zero flows run
        and exit 0 (2026-07-25, failure-patterns #57 — the agent-r2g -> r2g-skills
        rename left all four ledgers, 3266 designs, pointing at a path that no longer
        exists).

        The ledger lives INSIDE the corpus (`<cases>/_batch/<round>.jsonl`), so the live
        root is always `self.path.parent.parent` — no env var, no guessing. Only a path
        that is BOTH outside the live root AND dead on disk is rewritten: a live
        out-of-tree project is somebody's deliberate choice and is left alone, and a
        not-yet-materialized A/B arm dir under the live root is already correct.

        A re-root is a path REPAIR, not a state change — the appended event carries no
        `state`, so the cumulative reload keeps each design's real state.
        """
        live_cases = self.path.parent.parent.resolve()
        rerooted = []
        with self._lock:
            for design, cur in self._entries.items():
                pp = cur.get("project_path")
                if not pp:
                    continue
                p = Path(pp)
                if p.parent == live_cases or p.is_dir():
                    continue
                e = {"design": design, "ts": _now(),
                     "project_path": str(live_cases / p.name),
                     "reason": f"project_path_reroot:{p.parent}"}
                cur.update(e)
                self._append(e)
                rerooted.append(design)
        if rerooted:
            print(f"[ledger] re-rooted {len(rerooted)} design(s) onto the live corpus "
                  f"{live_cases} (the ledger's paths pointed at a corpus root that no "
                  f"longer exists — a moved/renamed repo)", file=sys.stderr)
        return rerooted


# ---- subprocess seams (monkeypatched in tests; env-overridable like
# fix_signoff's R2G_RUN_ORFS) -------------------------------------------------

def _script(env_key: str, default: Path) -> str:
    return os.environ.get(env_key, str(default))


_SYNTH_ARM_TIMEOUT = 1800   # synth A/B arm: bound the synth stage (a memcap arm B's
                            # FF-expanded synth is minutes; a wrong timeout subject won't burn 2h)


# Distinct from every run_orfs.sh exit code: "the project directory is not there",
# which is INFRASTRUCTURE absence, not a design failure. Without a distinct code the
# callers see a plain non-zero rc and diagnose the DESIGN — the 2026-07-25 dead-root
# wave escalated 76 designs as 'place_arm_incomplete' without running one flow
# (failure-patterns #57). Same principle as #32's phantom DRC no_count_report: an
# absent tool/dir must never become a symptom.
PROJECT_INPUTS_MISSING_RC = 66


def _run_flow(entry: dict) -> int:
    proj = Path(entry["project_path"])
    if not proj.is_dir():
        print(f"[loop] HINT: project dir does not exist: {proj} — this is infra "
              f"absence (moved/renamed corpus, or a wiped A/B arm), NOT a design "
              f"failure. If the whole round looks like this, the ledger's paths are "
              f"stale: a drain re-roots them automatically (Ledger.reroot_project_"
              f"paths); an individual dir needs setup_rtl_designs.py / re-planning.",
              file=sys.stderr)
        return PROJECT_INPUTS_MISSING_RC
    # Invalidate STALE project-local signoff verdicts BEFORE re-flowing. reports/{drc,lvs,
    # rcx,route,timing_check}.json are written ONLY by extract_*.py (via fix_signoff); a
    # re-flow -- especially a /r2g-debug platform RE-TARGET (config.mk nangate45 -> asap7) --
    # produces a NEW layout that makes any pre-existing verdict stale, yet nothing else
    # deletes them (run_orfs.sh clean_all wipes only ORFS's internal build tree;
    # setup_rtl_designs.py --force does mkdir(exist_ok=True)). Left in place, the first-pass
    # clean gate (_signoff_status, ~line 918) reads the stale prior-platform clean/clean and
    # _mark_clean's WITHOUT running fresh signoff -- the 2026-06-30 fabricated-clean bug (all
    # 19 asap7 "clean" rows inherited June-19 nangate45 verdicts). Deleting here is the single
    # upstream chokepoint every campaign flow passes through: it forces _signoff_status ->
    # unknown (so the gate falls through to _run_fix -> fix_signoff._ensure_baseline, which
    # runs FRESH platform-correct signoff) AND means every downstream _ingest reads only
    # fresh-or-absent reports. Platform-agnostic by design. (Arm dirs already exclude reports/
    # in the copytree, so this is a no-op for A/B arms.) See references/failure-patterns.md
    # "Stale prior-platform signoff report read as first-pass clean (2026-06-30)".
    _reports = Path(entry["project_path"]) / "reports"
    for _name in ("drc", "lvs", "rcx", "route", "timing_check"):
        try:
            (_reports / f"{_name}.json").unlink(missing_ok=True)
        except OSError:
            pass
    env = os.environ.copy()
    # A SYNTH backend-abort A/B arm is judged ONLY on 'synth cleared' (_arm_metric synth=True),
    # so it does NOT need to flow place/route -- run synth-ONLY. arm B (recipe) clears synth in
    # MINUTES, vs the HOURS the FF-expanded memory takes to place/route -- which it route-fails
    # anyway (the recovered memcap designs escalate route_congestion_residual after a successful
    # synth). This makes the synth A/B trial fast AND bounds a wrong-but-resolved synth-timeout
    # subject's cost via a tight stage timeout (2026-06-28; the symptom-coarseness that resolves
    # a timeout subject for the memcap recipe is the deeper follow-up).
    if entry.get("kind") == "ab_arm" and entry.get("check") == "synth":
        env["ORFS_STAGES"] = "synth"
        env["ORFS_TIMEOUT"] = str(_SYNTH_ARM_TIMEOUT)
    _FLOW_RUN_TAG.pop(str(entry["project_path"]), None)
    with tempfile.TemporaryDirectory(prefix="r2g_runtag_") as _td:
        tag_file = Path(_td) / "run_tag"
        env["R2G_RUN_TAG_FILE"] = str(tag_file)
        rc = subprocess.run(
            ["bash", _script("R2G_LOOP_RUN_FLOW", FLOW / "run_orfs.sh"),
             entry["project_path"], entry["platform"]], env=env).returncode
        try:
            tag = tag_file.read_text().strip() or None
        except OSError:
            tag = None
    if tag:
        _FLOW_RUN_TAG[str(entry["project_path"])] = tag
    return rc


# Recipe strategy classes the inline A/B harness drives through a DEDICATED divergent
# arm runner instead of the DRC/LVS signoff path. Keyed by STRATEGY (not symptom)
# because the timing symptom_ids are not always present in the symptoms table
# (period_relax's 913f3c.../c9aba8... are absent), so a symptom-only lookup mis-routes
# them to 'both' -> identical inert arms that can never promote and burn a full
# multi-hour signoff per repeat (2026-06-24 audit, bugs #1/#3).
_PLACE_STRATEGIES = frozenset({"core_util_relief", "pin_perimeter_floor"})
_TIMING_STRATEGIES = frozenset({"hierarchical_place_timing_repair", "setup_slack_margin", "period_relax", "utilization_reduce",
                                "backend_aware_synth_retune", "abc_area_physical_mapping",
                                # every other strategy id diagnose_signoff_fix._timing_plan /
                                # _mechanism_timing_strategies emits (2026-12-13): without
                                # them _symptom_check routed their A/B arms to the DRC/LVS
                                # fixer, which never applies a timing recipe.
                                "abc_overdrive_8ns", "early_place_timing_repair",
                                "hierarchical_synthesis_mapping", "drop_adder_map",
                                "asap7_vt_swap_lvt"})
# synth_memory_relax is a SYNTH backend-abort recovery (raise SYNTH_MEMORY_MAX_BITS +
# pair a die auto-size): its A/B arm applies the recipe up-front and flows once, like the
# place/route backend-abort arms, and is judged on 'synth cleared' (2026-06-28).
_SYNTH_STRATEGIES = frozenset({"synth_memory_relax"})
# Strategies whose A/B arms CANNOT diverge (no real edit applied) — never plan a trial
# for them (it can only ever be inconclusive). Canonical set lives in
# recipe_lifecycle.NONDIVERGENT_STRATEGIES (the lifecycle refuses them at enqueue
# time too, 2026-07-04); this alias keeps the plan-time coverage guard in sync.
import recipe_lifecycle as _recipe_lifecycle_mod
_NONDIVERGENT_STRATEGIES = _recipe_lifecycle_mod.NONDIVERGENT_STRATEGIES
# A candidate that accrues this many inconclusive trials with ZERO decisive verdicts is
# not learnable from the available subjects/harness — stop re-planning it (bug #1)
# WITHOUT demoting it (bug #2: inconclusive is non-terminal); surface it once instead.
AB_INCONCLUSIVE_MAX = 3
# Prefer other subjects after a treatment veto. Permit one retry in a scarce
# pool, then wait for new subjects or a new generation in this round.
_AB_SUBJECT_VETO_LIMIT = 2
# Bound the entire recipe generation too. Six subject trials leave room for
# a fresh pair after two vetoed pairs, independent of pool size or repeat count.
_AB_TREATMENT_VETO_LIMIT = 6

# Every strategy the apply layers can actually EXECUTE: the diagnose signoff catalog +
# the engineer-loop backend-abort/DRC strategies. A candidate whose strategy is neither
# here NOR present in the fix_events history (never really applied anywhere) can produce
# NO real edit — its A/B arms are byte-identical and every trial a guaranteed-inconclusive
# no-op (P0-6, 2026-07-15). Parked, never planned. The fix_events fallback (see
# _known_apply_strategy) guarantees a genuinely-learned strategy is never mis-parked just
# because this static list is stale — only a fabricated/unapplyable strategy is caught.
_KNOWN_APPLY_STRATEGIES = frozenset({
    "antenna_diode_repair", "antenna_diode_iters", "antenna_density_relief",
    "density_relief", "pin_side_rebalance", "pin_pdn_clearance", "route_relief", "lvs_resolve_unknown", "lvs_macro_cdl",
    "beol_only_drc", "rerun_from_stage", "pdn_die_floor", "lvs_port_feedthrough_buffer",
    # A/B-gated diagnose_signoff_fix candidates (2026-12-16 ASAP7 wave 2). They carry requires_ab_promotion, so they
    # can never run live before a trial and hence never leave fix_events evidence on their own: without registration
    # a cold-start enqueue parked all three (2026-12-20 cross-review). DRC/LVS arms -> the 'both' signoff fixer.
    "asap7_m1_xor_pinwin", "asap7_gate_gap_close", "lvs_keep_port_buffers",
}) | _PLACE_STRATEGIES | _TIMING_STRATEGIES | _SYNTH_STRATEGIES


def _strategy_excluded(strategy: str) -> bool:
    """Honor the same campaign exclusion set in direct recovery paths and fix_signoff."""
    return strategy in {
        item.strip()
        for item in os.environ.get("R2G_FIX_EXCLUDE", "").split(",")
        if item.strip()
    }


def _recipe_generation(conn, key: dict):
    """The heuristics generation the recipe_status row for `key` carries (P1-15). None
    when there is no row or the read fails. Stamped on each planned arm; a change between
    planning and judging means the recipe was re-learned -> the arm is stale."""
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT generation FROM recipe_status WHERE symptom_id=? AND design_class=? "
            "AND platform=? AND strategy=?",
            (key["symptom_id"], key["design_class"], key["platform"],
             key["strategy"])).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _recipe_status_version(conn, key: dict):
    """The recipe_status row's monotonic status_version (2026-07-16 issue 6). None
    when there is no row, the column predates versioning, or the read fails.
    Stamped on each planned arm; ANY lifecycle transition between planning and
    judging (promote/demote/park — none of which move `generation`) bumps it, so
    the judge can cancel a trial planned under a withdrawn lifecycle state."""
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT status_version FROM recipe_status WHERE symptom_id=? AND "
            "design_class=? AND platform=? AND strategy=?",
            (key["symptom_id"], key["design_class"], key["platform"],
             key["strategy"])).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _lifecycle_move_is_same_ab_corpus(conn, key: dict) -> bool:
    """True when the current lifecycle move was produced by A/B aggregation.

    ``ab-drain`` judges completed subjects incrementally. The first subject can
    therefore move candidate -> promoted/shadow while another subject from the
    same planned cohort is still running. That transition changes no Recipe
    content and must not invalidate the remaining independent evidence. External
    moves (operator demotion, live regression, manual revalidation) retain the
    fail-closed cancellation semantics.
    """
    if conn is None:
        return False
    try:
        row = conn.execute(
            "SELECT provenance FROM recipe_status WHERE symptom_id=? AND "
            "design_class=? AND platform=? AND strategy=?",
            (key["symptom_id"], key["design_class"], key["platform"],
             key["strategy"])).fetchone()
    except Exception:
        return False
    return bool(row and str(row[0] or "").startswith("ab_corpus"))


def _known_apply_strategy(conn, strategy: str | None) -> bool:
    """True if `strategy` has a real application path IN THIS DOMAIN — it is a
    catalog/backend signoff strategy, OR it has ever produced a real SIGNOFF
    fix_event (proof it can be applied here). Only a strategy failing BOTH is a
    guaranteed no-op worth parking (P0-6). Fails SAFE (returns True) on any DB
    error so a transient read never mis-parks a real recipe.

    RMD-HO-P1-02 (held-out V3): the fallback used to accept ANY strategy carrying a
    non-empty historical verdict, so rtl-acquire's `acquire_exclude` — written into
    the signoff repair ledger and projected into fix_events — passed this guard and
    had physical A/B arms planned over synth-only acquisition workspaces (4
    inconclusive trials per platform, 12 wasted experiments across three
    platforms). The fallback is NARROWED, not removed: a strategy whose NAME
    belongs to another pipeline stage is refused outright, and the evidence that
    can vouch for an unrecognised name must itself be signoff-domain.
    """
    if not strategy:
        return True
    if not action_domain.is_signoff_domain(strategy):
        return False               # another stage owns it — fail closed
    if strategy in _KNOWN_APPLY_STRATEGIES:
        return True
    if conn is None:
        return True
    return action_domain.has_signoff_evidence(conn, strategy)


def _symptom_check(conn, symptom_id: str | None, strategy: str | None = None) -> str:
    """Map a candidate recipe to the fix-loop --check value that makes its A/B arms do
    DIFFERENT work. Route by STRATEGY first (robust to a missing symptoms row): a place
    recipe -> 'place' (apply-then-flow; FLW-0024 die-resize is a backend abort like
    route), a timing recipe -> 'timing' (fix_signoff --check timing reflow). Then fall
    back to the symptom table: a route/place backend abort (check=orfs_stage) -> that
    stage; everything else (DRC/LVS/antenna/density) -> 'both' (the DRC/LVS signoff
    fixer, where A measures the baseline and B can apply only the candidate)."""
    if strategy in _PLACE_STRATEGIES:
        return "place"
    if strategy in _TIMING_STRATEGIES:
        return "timing"
    if strategy in _SYNTH_STRATEGIES:
        return "synth"
    if not symptom_id:
        return "both"
    row = conn.execute(
        "SELECT check_type, class FROM symptoms WHERE symptom_id=?",
        (symptom_id,)).fetchone() if conn is not None else None
    if row and row[0] == "orfs_stage":
        if row[1] == "route":
            return "route"
        if row[1] == "place":
            return "place"
        if row[1] == "synth":
            return "synth"
    return "both"


def _strategy_check(strategy: str | None) -> str | None:
    """The signoff check a strategy repairs, when its name/catalog proves it."""
    if strategy and strategy.startswith("lvs_"):
        return "lvs"
    if strategy in _TIMING_STRATEGIES:
        return "timing"
    return None


def _enqueue_check_mismatch(conn, symptom_id: str, strategy: str) -> str | None:
    """Why (symptom, strategy) can never match a live diagnosis, or None.

    Live diagnosis looks a recipe up under the symptom of the check it is repairing,
    so an LVS recipe enqueued under a TIMING symptom would be A/B-promoted on a key
    no LVS plan ever reads (2026-10-01: lvs_port_feedthrough_buffer was first judged
    under the run's timing|clean symptom)."""
    want = _strategy_check(strategy)
    row = conn.execute("SELECT check_type, class FROM symptoms WHERE symptom_id=?",
                       (symptom_id,)).fetchone()
    if want and row and row[0] and row[0] != want:
        return (f"symptom {symptom_id} is {row[0]}|{row[1]} but {strategy} repairs "
                f"{want}; enqueue it under the {want} symptom of the failing check")
    return None


_AB_TREATMENT_ENV = ("R2G_AB_TREATMENT", "R2G_AB_ARM_ID", "R2G_AB_FIX_SESSION_ID")


def _run_fix(entry: dict) -> int:
    env = dict(os.environ)
    for k in _AB_TREATMENT_ENV:          # never inherit an arm's treatment binding from the caller
        env.pop(k, None)
    fix_args = [
        "bash", _script("R2G_LOOP_FIX", FLOW / "fix_signoff.sh"),
        entry["project_path"], entry["platform"], "--check",
        entry.get("check", "both")]
    if entry.get("kind") == "ab_arm":
        if entry.get("arm") == "A":
            # The control is a measurement-only baseline. Merely excluding the
            # target strategy lets diagnose select the next catalog action, so a
            # timing A arm can silently relax/reconfigure itself and cease to be
            # a control. Zero iterations runs the fresh check but applies no
            # Recipe; arm B below remains the sole intervention.
            fix_args.extend(["--max-iters", "0"])
        else:
            # Dedicated treatment arm: the candidate is the ONLY recipe it may apply, in every
            # iteration; an ineligible candidate STOPs (no fallback), and each fix_log row is
            # tagged with this repeat so the judge can verify what was really applied
            # (_ab_treatment_unverified; 2026-12-20 final review, finding 1).
            env["R2G_FIX_RANK_FIRST"] = entry["strategy"]
            env["R2G_AB_TREATMENT"] = entry["strategy"]
            env["R2G_AB_ARM_ID"] = entry.get("design") or Path(entry["project_path"]).name
            # Directory and design names survive replanning. Bind the journal to this
            # launch instead, using the same session id that fix_signoff writes.
            entry["ab_fix_session_id"] = env["R2G_AB_FIX_SESSION_ID"] = secrets.token_hex(8)
    rc = subprocess.run(fix_args, env=env).returncode
    if "R2G_AB_FIX_SESSION_ID" in env:
        # The checker-only timing follow-up replaces the comparison file. Capture
        # the treatment's own reconciliation before starting that second session.
        from ingest_run import _session_compare
        try:
            sid, regressions = _session_compare(Path(entry["project_path"]))
        except (AttributeError, TypeError, ValueError):
            sid, regressions = None, []
        entry["ab_session_error"] = (
            "unverified" if sid != entry["ab_fix_session_id"] else
            "regression" if regressions else None)
    if entry.get("check") == "timing":
        # A timing reflow changes placement/routing, so WNS closure alone cannot
        # certify a signoff-safe result. Measure DRC/LVS after every timing path,
        # with zero repair iterations: this is a checker-only pass, never a second
        # intervention. This applies to normal live repair as well as A/B arms;
        # otherwise a timing fix can be accepted without fresh physical signoff.
        measure_env = dict(env)
        measure_env.pop("R2G_FIX_EXCLUDE", None)
        measure_env.pop("R2G_FIX_RANK_FIRST", None)
        for k in _AB_TREATMENT_ENV:
            measure_env.pop(k, None)
        measured = subprocess.run(
            ["bash", _script("R2G_LOOP_FIX", FLOW / "fix_signoff.sh"),
             entry["project_path"], entry["platform"], "--check", "both",
             "--max-iters", "0"], env=measure_env)
        if rc == 0 and measured.returncode != 0:
            rc = measured.returncode
    return rc


def _run_backend_signoff_measurement(entry: dict) -> int:
    """Measure a completed route/place A/B arm without applying another Recipe.

    Backend-abort arms apply their candidate before the one full ORFS run.  A
    successful flow proves that the formerly aborting stage completed, but it
    does not prove that the resulting layout is usable.  Run the existing
    zero-iteration signoff path so DRC/LVS/RCX/timing are measured while the
    tested config remains frozen.
    """
    env = dict(os.environ)
    env.pop("R2G_FIX_EXCLUDE", None)
    env.pop("R2G_FIX_RANK_FIRST", None)
    for k in _AB_TREATMENT_ENV:
        env.pop(k, None)
    return subprocess.run(
        ["bash", _script("R2G_LOOP_FIX", FLOW / "fix_signoff.sh"),
         entry["project_path"], entry["platform"], "--check", "both",
         "--max-iters", "0"], env=env).returncode


def _strict_signoff_manifest_clean(project_path: str) -> bool:
    """True only for an arm-local, strict *physical* signoff bundle.

    The publication manifest's top-level ``strict_clean`` additionally requires
    an Fmax-search winner.  Fixed-frequency Recipe A/B deliberately holds the
    registered clock constant, so introducing Fmax search here would change the
    task and confound the intervention.  Require every physical checker and its
    run binding instead; _arm_spec_mismatch separately protects the clock/area
    objective from relaxation.
    """
    try:
        manifest = json.loads(
            (Path(project_path) / "reports" / "signoff_manifest.json").read_text(
                encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    reports = manifest.get("reports") or {}
    drc = reports.get("drc.json") or {}
    lvs = reports.get("lvs.json") or {}
    route = reports.get("route.json") or {}
    rcx = reports.get("rcx.json") or {}
    timing = reports.get("timing_check.json") or {}
    capability = manifest.get("platform_capability") or {}
    confirming = manifest.get("confirming_run") or {}
    wns = timing.get("wns_ns", timing.get("wns"))
    return bool(
        drc.get("present") is True
        and drc.get("status") == "clean"
        and drc.get("drc_mode") == "full"
        and drc.get("total_violations") == 0
        and lvs.get("present") is True
        and lvs.get("status") == "clean"
        and route.get("present") is True
        and route.get("status") == "clean"
        and route.get("total_violations") == 0
        and rcx.get("present") is True
        and rcx.get("status") == "complete"
        and timing.get("present") is True
        and timing.get("tier") == "clean"
        and isinstance(wns, (int, float)) and wns >= 0
        and capability.get("strict_signoff_ready") is True
        and confirming.get("consensus") is True
        and confirming.get("run_tag")
    )


def _apply_recipe_strategy(entry: dict) -> None:
    """Apply the recipe's backend strategy into the arm's config.mk BEFORE its single
    flow run (arm B of an apply-then-flow backend-abort trial).

    - PLACE (core_util_relief): a FIXED-die subject (DIE_AREA, no
      CORE_UTILIZATION) is converted DIE_AREA -> CORE_UTILIZATION=30 so ORFS auto-sizes a
      die that FITS the cells (the FLW-0024 recovery). A subject that ALREADY auto-sizes
      (CORE_UTILIZATION=N) gets its util LOWERED (more whitespace -> easier place/route).
      Either way arm B's place stage diverges from arm A's (control) untouched config.
      Direct edit — core_util_relief is NOT a diagnose strategy (2026-06-24 audit, bug
      #3-place; the already-auto-sized lowering was the no-op fixed 2026-06-26).
    - PLACE (pin_perimeter_floor): size an explicit square die from the PPL-0024
      perimeter requested by the IO placer. This is a different physical effect from
      core_util_relief and must therefore carry a different Recipe identity.
    - ROUTE (route_relief / route strategies): seed a fail route.json so diagnose can
      resolve the route strategy (no backend exists yet to extract from), then apply it.
    """
    if entry.get("strategy") in _SYNTH_STRATEGIES:
        # SYNTH backend abort: apply the SAME recovery as process_one's in-loop fix -- raise
        # SYNTH_MEMORY_MAX_BITS AND pair an auto-sized low-util die so the FF-expanded design
        # clears synth AND places. Arm A (control, no recipe) memcap-aborts at synth; arm B
        # diverges by getting PAST synth (judged on 'synth cleared', not full signoff).
        _raise_synth_memory_cap(entry)
        _resize_to_core_util(entry, util=_SYNTH_MEM_CORE_UTIL)
        return
    if entry.get("strategy") in _PLACE_STRATEGIES:
        # A PPL-0024 (pin-overflow) subject needs a PERIMETER-targeted die, not the cell-area
        # util lever -- a fixed 0.6x util step undershoots cell-tiny/pin-huge designs so arm B
        # PPL-0024-aborts just like arm A and the trial ties inconclusive forever (2026-06-27).
        # The arm copy excludes the subject's backend, so the required perimeter is passed in
        # from the SUBJECT at plan time (pin_perimeter_target); when present, hit it directly.
        tgt = entry.get("pin_perimeter_target")
        if entry.get("strategy") == "pin_perimeter_floor":
            # Replay the exact provenance-bound after-effect. The subject's newest
            # backend is already clean, so reparsing it for PPL-0024 loses the target
            # and silently turns B into another control arm.
            delta = entry.get("recipe_config_delta")
            if delta and _apply_structured_delta_after(
                    Path(entry["project_path"]), delta):
                return
            if tgt:
                _relieve_pin_overflow(entry, perimeter_target=tgt)
            return
        # FLW-0024 / generic place relief: a fixed-die subject -> CORE_UTILIZATION=30 (the
        # FLW-0024 recovery). A subject that already auto-sizes makes _resize_to_core_util a
        # no-op; there relief = LOWER the existing util so arm B diverges from the arm-A
        # control (the no-op that stalled the place class -- both arms util=20; 2026-06-26).
        if not _resize_to_core_util(entry):
            _lower_core_util(entry)
        return
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    # Preserve the backend-abort severity that made this subject eligible.  The
    # immutable repair-family probe is copied into every arm and therefore remains
    # available even after the live subject's reports were replaced by a successful
    # repair.  A route timeout intentionally jumps to the utilization floor, whereas
    # an ordinary completed route failure takes one gentler step.  Seeding every arm
    # as generic ``fail`` made A/B validate 25->17 even when the positive live event
    # being promoted was the timeout policy's 25->8 effect.
    route_status = "fail"
    probe = proj / "repair_family_probe_result.json"
    try:
        probe_data = json.loads(probe.read_text(encoding="utf-8"))
        signatures = {
            str(item).upper()
            for item in (probe_data.get("normalized_failure_signature") or [])
        }
        if "ROUTE_TIMEOUT" in signatures:
            route_status = "timeout"
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    (reports / "route.json").write_text(
        json.dumps({"status": route_status, "total_violations": None}),
        encoding="utf-8")
    diagnose = _script("R2G_LOOP_DIAGNOSE",
                       SKILL_ROOT / "scripts" / "reports" / "diagnose_signoff_fix.py")
    # --rank-first: arm B FORCES the candidate under test — the apply-time
    # lifecycle gate (2026-07-16 issue 6) must not block the A/B harness itself.
    subprocess.run([sys.executable, diagnose, entry["project_path"],
                    "--check", "route", "--apply", entry["strategy"],
                    "--rank-first", entry["strategy"]], check=False)


def _process_backend_ab_arm(led: "Ledger", entry: dict, conn) -> None:
    """A/B arm for a BACKEND-ABORT symptom (orfs_stage/route OR orfs_stage/place).
    Unlike a signoff arm (flow succeeds -> signoff fails -> fix), a backend-abort arm's
    'fix' IS a config retune that lets a previously-aborting stage complete. So we apply
    the strategy up-front on arm B and run the flow EXACTLY ONCE per arm:
      - ROUTE: arm A control (default util -> route times out -> is_success False);
        arm B route_relief (lower util -> route completes -> True).
      - PLACE: arm A control (FLW-0024 die too small -> place aborts -> False);
        arm B core_util_relief (DIE_AREA->CORE_UTILIZATION -> place completes -> True).
    judge -> win. One flow per arm (no wasted control-config run on arm B)."""
    design = entry["design"]
    check = entry.get("check", "route")
    if entry.get("arm") == "B":
        led.set_state(design, "fixing")
        _apply_recipe_strategy(entry)
    led.set_state(design, "flow")
    rc = _run_flow(entry)
    if rc == PROJECT_INPUTS_MISSING_RC:
        # The arm DIRECTORY is gone (wiped between planning and drain, or a stale-root
        # ledger). That is a ghost arm, not an incomplete backend — filing it as
        # '<check>_arm_incomplete' blames the design for missing infrastructure and
        # buries the real cause (2026-07-25, failure-patterns #57).
        led.set_state(design, "escalated", reason="project_inputs_missing")
        return
    if not _has_backend_run(entry):
        # The arm flow produced no backend at all (clone/setup aborted before any
        # stage ran): do NOT ingest a junk orfs_status='unknown' row; escalate so
        # the dropped arm is visible and judge_finished_trials records no false
        # verdict for the trial (2026-06-23 audit, bug #3).
        led.set_state(design, "escalated", reason=f"{check}_arm_incomplete")
        return
    # A route/place completion is not sufficient promotion evidence: the new
    # layout must also remain strict-clean on DRC/LVS/RCX/timing.  Measure only;
    # max-iters=0 forbids a second Recipe from repairing the candidate's output
    # and therefore preserves causal isolation.  Synth recovery intentionally
    # retains its stage-local contract and is judged on clearing synth.
    signoff_rc = 0
    if rc == 0 and check in ("route", "place"):
        signoff_rc = _run_backend_signoff_measurement(entry)
    _ingest(entry)
    clean = rc == 0 and (
        check not in ("route", "place")
        or _strict_signoff_manifest_clean(entry["project_path"])
    )
    reason = (f"{check}_arm_failed" if rc != 0
              else f"{check}_arm_signoff_failed")
    led.set_state(design, "clean" if clean else "escalated",
                  **({} if clean else {"reason": reason}))


def _journal_ab_launch(entry: dict) -> None:
    """Best-effort Tier-B1 journal of an A/B arm launch. Per-arm — may run in a
    worker thread (R2G_AB_WORKERS) — so it opens its OWN WAL journal conn (the
    journal is WAL + busy_timeout; never a knowledge-side write from a thread).
    ADVISORY only; honors R2G_JOURNAL. The arm's symptom_id comes from its ab_key."""
    if os.environ.get("R2G_JOURNAL", "1") == "0":
        return
    try:
        import journal_db
        key = entry.get("ab_key") or {}
        conn = journal_db.connect(
            os.environ.get("R2G_JOURNAL_DB") or journal_db.DEFAULT_JOURNAL_PATH)
        journal_db.ensure_schema(conn)
        journal_db.append_action(
            conn, project_path=entry.get("project_path", ""), actor="loop",
            action_type="ab_launch", design=entry.get("design"),
            platform=entry.get("platform"), symptom_id=key.get("symptom_id"),
            payload={"arm": entry.get("arm"), "strategy": entry.get("strategy"),
                     "symptom_id": key.get("symptom_id"),
                     "repeat": entry.get("repeat"), "check": entry.get("check"),
                     "match_level": entry.get("match_level")})
        conn.close()
    except Exception:                          # telemetry must never break the arm
        pass


def _has_backend_run(entry: dict) -> bool:
    """True iff the project produced at least one backend stage_log — i.e. a flow
    actually RAN (even if it failed mid-stage). Distinguishes a genuine (possibly
    partial) flow result, which MUST be ingested, from an arm/clone that aborted
    before any stage ran (which would otherwise ingest as a junk orfs_status=
    'unknown' row). (2026-06-23 audit, bug #3.)"""
    proj = Path(entry["project_path"])
    return any(proj.glob("backend/RUN_*/stage_log.jsonl"))


def _ingest(entry: dict) -> str | None:
    # Skip a project that produced NO flow result at all — no backend stage_log AND
    # no ppa.json. Ingesting it writes a junk orfs_status='unknown' run row
    # (DESIGN_NAME defaults to 'unknown', platform to 'nangate45') that (a) pollutes
    # the corpus and (b) via _arm_metric's latest-row-per-project query can clobber a
    # prior real arm outcome and turn an A/B trial into a FALSE loss (2026-06-23
    # audit, bug #3). A genuine PARTIAL run has a stage_log and is still ingested
    # (honesty: ingest after every real flow — clean, failed, or partial).
    proj = Path(entry["project_path"])
    if not _has_backend_run(entry) and not (proj / "reports" / "ppa.json").exists():
        return None
    cmd = [sys.executable,
           _script("R2G_LOOP_INGEST", KNOWLEDGE / "ingest_run.py"),
           entry["project_path"]]
    # Keep A/B and test campaigns isolated. ingest_run's CLI also honors this
    # environment variable, but passing it explicitly makes the subprocess
    # contract auditable and protects against a future CLI-default regression.
    if env_db := os.environ.get("R2G_KNOWLEDGE_DB"):
        cmd.extend(["--db", env_db])
    r = subprocess.run(cmd, capture_output=True, text=True)
    for tok in (r.stdout or "").split():
        if tok.startswith("run_id="):
            return tok.split("=", 1)[1]
    # Every caller tolerates None, so a failed ingest was fully SILENT — a run
    # missing from the store with no trace (the exact "swallowed ingest" the
    # honesty invariants warn about). Surface it loudly; do not change the
    # return contract (2026-07-04 audit M5).
    print(f"[loop] WARNING: ingest produced no run_id for "
          f"{entry.get('design') or entry['project_path']} (rc={r.returncode}): "
          f"{(r.stderr or r.stdout or '').strip()[-300:]}", file=sys.stderr)
    return None


# run_orfs.sh writes its RUN_TAG here the moment the run dir exists (before any stage row), so the loop knows which
# run THIS invocation produced (2026-12-20 final review, finding 2). Keyed by project path; consumed once.
_FLOW_RUN_TAG: dict[str, str | None] = {}


def _all_run_names(project_path: str) -> set[str]:
    """Every backend RUN dir name, with or without a stage_log (identity must not depend on a log existing)."""
    return {d.name for d in Path(project_path).glob("backend/RUN_*") if d.is_dir()}


def _invocation_run(entry: dict, before: set[str]) -> Path | None:
    """The ONE run dir the flow invocation just made, or None when that is not unambiguous: the RUN_TAG run_orfs
    reported (must be a NEW dir), else the single dir that appeared during the call. Zero or several new dirs, or a
    reported tag that is not new, is ambiguous -- callers then skip the config edit / record no verdict."""
    proj = str(entry["project_path"])
    new = _all_run_names(proj) - before
    tag = _FLOW_RUN_TAG.pop(proj, None)
    if tag:
        return Path(proj) / "backend" / tag if tag in new else None
    return Path(proj) / "backend" / next(iter(new)) if len(new) == 1 else None


def _backend_runs(project_path: str) -> list[Path]:
    """Backend RUN dirs that carry a stage_log, oldest -> newest by RUN-dir MTIME."""
    proj = Path(project_path)
    runs = [d for d in proj.glob("backend/RUN_*") if (d / "stage_log.jsonl").is_file()]
    return sorted(runs, key=lambda d: (d.stat().st_mtime, d.name))


def _newest_run_dir(project_path: str) -> Path | None:
    """The newest backend run, selected by RUN-dir MTIME — the SAME selection ingest_run uses.
    Every lookup that must describe ONE run (the failed stage, the error signature, the fix
    attribution) goes through this, never a lexical sort: RUN_ tags don't always sort
    chronologically across restage/resume (a restored RUN_001 newer than RUN_002 once paired
    one run's stage with the other run's RSZ-0060; 2026-12-20 cross-review)."""
    runs = _backend_runs(project_path)
    return runs[-1] if runs else None


def _newest_stage_log(project_path: str) -> Path | None:
    """Newest backend run's stage_log (see _newest_run_dir; failure-patterns #58 follow-up)."""
    run = _newest_run_dir(project_path)
    return run / "stage_log.jsonl" if run else None


def _stage_rows(run: Path | None) -> list[dict] | None:
    """The run's stage_log rows, or None when it is missing, unreadable, corrupt or empty."""
    if run is None:
        return None
    try:
        rows = [json.loads(ln) for ln in (run / "stage_log.jsonl").read_text().splitlines() if ln.strip()]
    except Exception:
        return None
    if not rows or not all(isinstance(r, dict) for r in rows):
        return None
    return rows


def _fail_stage(entry: dict, run: Path | None = None) -> str | None:
    """The backend stage that aborted in the newest run's stage_log (its LAST
    line — run_orfs.sh stops at the first failing stage), or None. Lets the loop
    distinguish a KNOWN, recipe-backed backend-abort (route congestion / DRT
    timeout) from a genuinely unhandled crash, so it can fix the former in-loop
    instead of escalating it. `run` pins the lookup to one RUN dir."""
    rows = _stage_rows(run if run is not None else _newest_run_dir(entry["project_path"]))
    if not rows:
        return None
    last = rows[-1]
    status = last.get("status")
    if status not in (0, "0", "pass"):
        return last.get("stage")
    return None


def _is_flw0024(entry: dict) -> bool:
    """True if the newest backend run aborted with FLW-0024 (place density > 1.0):
    the die is too small to hold the synthesized cells -- a RECOVERABLE over-pack
    (the project's fixed DIE_AREA was sized from an RTL line-count proxy, not gate
    count, so a compact-but-dense design over-packs), NOT the irrecoverable
    NesterovSolve placement divergence. Read from the run's flow.log. (2026-06-23)"""
    proj = Path(entry["project_path"])
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return False
    try:
        return "FLW-0024" in logs[-1].read_text(errors="ignore")
    except OSError:
        return False


def _is_ppl0024(entry: dict) -> bool:
    """True if the newest backend run aborted with PPL-0024 (IO pins exceed the die's
    available perimeter pin positions): the die PERIMETER is too small for the design's
    pin count -- recoverable by ENLARGING the die (a bigger core has a longer perimeter
    with more pin slots), DISTINCT from FLW-0024 (place density / die too small for the
    CELLS). Read from the run's flow.log. (2026-06-26 audit: ~35 PPL-0024 place aborts
    were mislabeled 'unseen_crash' because the loop had no pin-aware die handler.)"""
    proj = Path(entry["project_path"])
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return False
    try:
        return "PPL-0024" in logs[-1].read_text(errors="ignore")
    except OSError:
        return False


def _is_pdn_strap_width(entry: dict) -> bool:
    """True if the newest backend run aborted at floorplan with PDN-0185: the die is too
    NARROW to lay sky130hd's met4/met5 PDN power straps (a strap set needs ~28.8um, but a
    tiny CORE_UTILIZATION-auto-sized die is only ~27um wide), so pdngen aborts REGARDLESS of
    utilization (tools/mk_sky130_project.py:199). RECOVERABLE by flooring the die to an
    explicit PDN-feasible size -- DISTINCT from FLW-0024 (die too small for the CELLS) and
    PPL-0024 (die perimeter too short for the PINS). Read from the run's flow.log. (2026-07-01
    sky130 round: 3 tiny designs -- 8-bit control logic, apb_protocol -- were mislabeled
    'unseen_crash' because the loop had no PDN-strap handler.)"""
    proj = Path(entry["project_path"])
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return False
    try:
        return "PDN-0185" in logs[-1].read_text(errors="ignore")
    except OSError:
        return False


def _pdn0185_insufficient_width(project_path: str) -> float | None:
    """The die width (um) PDN-0185 reported as insufficient, parsed from the newest backend
    run's '[ERROR PDN-0185] Insufficient width (W um) to add straps ...' message. Returns W,
    or None when there is no PDN-0185 / it is unparseable. Lets the PDN recovery floor the die
    ONLY when it is genuinely narrower than the strap-feasible minimum -- a wide die that
    PDN-failed for another reason is left to escalate honestly, never SHRUNK into the floor."""
    proj = Path(project_path)
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return None
    try:
        txt = logs[-1].read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(r"Insufficient width \(([\d.]+)\s*um\)", txt)
    return float(m.group(1)) if m else None


def _config_knob(line: str) -> str:
    """'export DIE_AREA  = 0 0 50 50' -> 'DIE_AREA' (no regex dependency)."""
    parts = line.split()
    if len(parts) >= 2 and parts[0] == "export":
        return parts[1].split("=")[0].strip()
    return ""


def _resize_to_core_util(entry: dict, util: int = 30) -> bool:
    """FLW-0024 recovery: rewrite constraints/config.mk from a fixed DIE_AREA/
    CORE_AREA to CORE_UTILIZATION so ORFS auto-sizes a die that FITS the cells.
    Never touches PLACE_DENSITY_LB_ADDON (the hard-rule floor). Returns True iff it
    changed the file; a no-op (False) when there is no config.mk, no DIE_AREA to
    convert, or CORE_UTILIZATION is already set (already auto-sized -> nothing to
    relax, so a retry would be pointless)."""
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if not cfg.is_file():
        return False
    lines = cfg.read_text().splitlines()
    if any(_config_knob(ln) == "CORE_UTILIZATION" for ln in lines):
        return False
    kept, had_area = [], False
    for ln in lines:
        if _config_knob(ln) in ("DIE_AREA", "CORE_AREA"):
            had_area = True
            continue
        kept.append(ln)
    if not had_area:
        return False
    kept.append(f"export CORE_UTILIZATION = {util}")
    cfg.write_text("\n".join(kept) + "\n")
    return True


# core_util_relief on a subject that ALREADY auto-sizes: how far arm B lowers util.
_CORE_UTIL_RELIEF_FACTOR = 0.6   # lower an existing CORE_UTILIZATION=N to ~60% of N
_CORE_UTIL_FLOOR = 10            # never below 10% (the die is already huge; lower is moot)


def _lower_core_util(entry: dict, *, factor: float = _CORE_UTIL_RELIEF_FACTOR,
                     floor: int = _CORE_UTIL_FLOOR) -> bool:
    """core_util_relief on a subject that ALREADY auto-sizes (config has CORE_UTILIZATION
    =N): LOWER N (more whitespace -> easier place/route) so arm B genuinely diverges from
    the arm-A control. _resize_to_core_util only converts a FIXED DIE_AREA and no-ops when
    CORE_UTILIZATION is already present -- which left every core_util_relief A/B arm
    byte-identical to its control (both util=20) -> inconclusive forever -> the place class
    never promoted and the loop stalled (2026-06-26 audit; the place A/B arm was deferred
    at the 2026-06-24 review, see _record_resize_fix scope note). Returns True iff it
    lowered the value; False when there is no CORE_UTILIZATION line or it is already at/
    below the floor (genuinely no relief left -> an honest non-divergent inconclusive)."""
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if not cfg.is_file():
        return False
    out, changed = [], False
    for ln in cfg.read_text().splitlines():
        if _config_knob(ln) == "CORE_UTILIZATION":
            try:
                cur = float(ln.split("=", 1)[1].strip())
            except (IndexError, ValueError):
                out.append(ln)
                continue
            new = max(floor, int(round(cur * factor)))
            if new < cur:
                out.append(f"export CORE_UTILIZATION = {new}")
                changed = True
                continue
        out.append(ln)
    if changed:
        cfg.write_text("\n".join(out) + "\n")
    return changed


_PIN_RELIEF_UTIL = 15   # PPL-0024 FALLBACK: convert a fixed die to this (low) util -> big die
_PIN_PERIMETER_MARGIN = 1.15   # size the CORE ~15% past the placer's stated requirement
_PIN_CORE_INSET_UM = 10        # core-to-die margin (um) for the IO ring


def _ppl0024_required_perimeter(project_path: str) -> float | None:
    """The die perimeter (um) a PPL-0024 recovery must hit, from the newest backend run's
    message ('... Increase the die perimeter from <A>um to <B>um.'). Returns
    max(<A>, <B>), or None when there is no PPL-0024 / it is unparseable.

    This is the placer's OWN stated target -- the only lever that actually closes a
    pin-overflow abort, because CORE_UTILIZATION sizes the die from CELL AREA, not pin
    perimeter: a fixed fractional util step undershoots a cell-tiny/pin-huge design (a
    0.6x step grew ip_demux's perimeter 490->631um where the placer demanded 851.76um),
    so BOTH A/B arms PPL-0024-abort identically -> the trial ties inconclusive forever and
    no nangate45 recipe ever promotes (2026-06-27 audit).

    Why max() and not simply <B>: the message is not monotone. Across the 39 PPL-0024
    designs in the 2026-10-15 corpus the demanded/current ratio spans 0.9839 to 3.7027,
    and on 2 of them the placer asks for LESS perimeter than the die already has while
    still aborting (C00599 udma_apb_if: 391 pins into 380 slots at 221.9um, demands
    218.96um; C00287 lvda: 144.0um -> 141.68um). Taking <B> alone therefore asks
    _set_explicit_die to SHRINK the die on exactly the designs that are already too
    small, and today only _PIN_PERIMETER_MARGIN being >= the contradiction keeps the
    result above the original -- correctness by the size of an arbitrary margin rather
    than by construction. max() makes the target monotone, so lowering the margin can
    never reintroduce a shrink. Measured effect today: core_side changes on those 2
    designs only (63->64 and 41->42 um)."""
    proj = Path(project_path)
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return None
    try:
        txt = logs[-1].read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(r"die perimeter from ([\d.]+)\s*um to ([\d.]+)\s*um", txt)
    if not m:
        return None
    return max(float(m.group(1)), float(m.group(2)))


def _set_explicit_die(project_path: str, perimeter_um: float | None) -> bool:
    """Rewrite constraints/config.mk to a SQUARE DIE_AREA/CORE_AREA whose CORE perimeter
    MEETS `perimeter_um` (x _PIN_PERIMETER_MARGIN), dropping any CORE_UTILIZATION/DIE_AREA/
    CORE_AREA so the IO placer gets exactly the perimeter it demanded. The perimeter-targeted
    inverse of _resize_to_core_util (which targets cell area). Never touches
    PLACE_DENSITY_LB_ADDON (the hard-rule floor). Returns True iff it changed the file; a
    no-op (False) when there is no config.mk or no positive perimeter to hit."""
    cfg = Path(project_path) / "constraints" / "config.mk"
    if not cfg.is_file() or not (perimeter_um and perimeter_um > 0):
        return False
    inset = _PIN_CORE_INSET_UM
    core_side = int(perimeter_um / 4.0 * _PIN_PERIMETER_MARGIN) + 1   # ceil -> core meets target
    die_side = core_side + 2 * inset
    keep = [ln for ln in cfg.read_text().splitlines()
            if _config_knob(ln) not in ("CORE_UTILIZATION", "DIE_AREA", "CORE_AREA")]
    keep.append(f"export DIE_AREA = 0 0 {die_side} {die_side}")
    keep.append(f"export CORE_AREA = {inset} {inset} {inset + core_side} {inset + core_side}")
    cfg.write_text("\n".join(keep) + "\n")
    return True


def _relieve_pin_overflow(entry: dict, *, perimeter_target: float | None = None) -> bool:
    """PPL-0024 recovery: ENLARGE the die so its perimeter exposes more IO-pin positions.
    PREFERRED lever: size an explicit DIE_AREA/CORE_AREA to MEET the perimeter the placer
    demanded -- parsed from this run's own PPL-0024 message (process_one, where the subject
    aborted in place), or passed as `perimeter_target` from the A/B-arm SUBJECT (whose backend
    carried the message; the arm copy excludes it). The cell-area CORE_UTILIZATION lever is
    only a FALLBACK for a subject with no parseable perimeter (e.g. an FLW-0024 over-pack):
    it undershoots cell-tiny/pin-huge designs, the exact tie that stalled nangate45 promotion
    (2026-06-27 audit). Returns True iff it changed the config."""
    target = perimeter_target or _ppl0024_required_perimeter(entry["project_path"])
    if _set_explicit_die(entry["project_path"], target):
        return True
    if _lower_core_util(entry):
        return True
    return _resize_to_core_util(entry, util=_PIN_RELIEF_UTIL)


# ── PDN-0185 (floorplan strap-width) recovery ────────────────────────────────
# sky130hd lays met4/met5 PDN straps that need a core wider than a strap set (~28.8um); a
# tiny design auto-sizes (CORE_UTILIZATION) a die only ~27um wide, so pdngen aborts REGARDLESS
# of utilization. Unlike FLW-0024, the fix is NOT converting to CORE_UTILIZATION (that IS the
# cause) -- it is pinning an explicit PDN-feasible DIE floor, the loop-side twin of
# tools/mk_sky130_project.py's PDN_DIE_FLOOR (new projects get the floor at setup; the corpus
# re-point via setup_rtl_designs.py does NOT, so a re-pointed tiny design hits PDN-0185 --
# 2026-07-01 sky130 round).
_PDN_DIE_FLOOR_UM = 200   # cordic-validated sky130hd minimum for met4/met5 straps
_PDN_CORE_INSET_UM = 10   # core-to-die margin (um) for the IO ring


def _relieve_pdn_strap_width(entry: dict) -> bool:
    """PDN-0185 recovery: FLOOR the die to an explicit PDN-feasible square (side
    _PDN_DIE_FLOOR_UM) so the met4/met5 straps fit, DROPPING any CORE_UTILIZATION/DIE_AREA/
    CORE_AREA. Never touches PLACE_DENSITY_LB_ADDON (the hard-rule floor). Returns True iff it
    changed config.mk; a no-op (False) when there is no config.mk, or PDN-0185's reported
    width is already >= the floor (a wide die that PDN-failed for another reason -> honest
    residual, never shrunk into the floor)."""
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if not cfg.is_file():
        return False
    width = _pdn0185_insufficient_width(entry["project_path"])
    if width is not None and width >= _PDN_DIE_FLOOR_UM:
        return False
    inset, side = _PDN_CORE_INSET_UM, _PDN_DIE_FLOOR_UM
    keep = [ln for ln in cfg.read_text().splitlines()
            if _config_knob(ln) not in ("CORE_UTILIZATION", "DIE_AREA", "CORE_AREA")]
    keep.append(f"export DIE_AREA = 0 0 {side} {side}")
    keep.append(f"export CORE_AREA = {inset} {inset} {side - inset} {side - inset}")
    cfg.write_text("\n".join(keep) + "\n")
    return True


# CTS-stage aborts with a known, recipe-backed cause (2026-12-16, experiments/asap7_batch_20261214 recipes_dev; flows on
# memlab203, Calibre-signed). Before this every CTS abort was labelled `cts_crash` and escalated.
#   RSZ-0060 "Max buffer count reached" in CTS hold repair: ORFS exposes no -max_buffer_percent knob (default 20 %) and
#     the platform dont-use list can ban the dedicated hold buffers (asap7 `*xp*` bans HB1-4xp67), so hold repair burns
#     its budget on fast buffers. orfs_hooks/hb_hold.tcl splits repair_timing into a setup pass and a hold pass with the
#     HB cells allowed, at -max_buffer_percent R2G_MAX_BUFFER_PERCENT. Dev: 9/10 designs that failed every other hold arm
#     completed (cap 50 alone 5/10, hold margin -50 ps 6/10). Residual hold is reported, never hidden.
#   ODB-0445 in CTS: repair_timing cannot undo a change on a clock net that carries a CTS non-default rule; CTS_ARGS with
#     `-apply_ndr none` (otherwise the stock argument list) -> 3/3 dev crashes completed.
HB_HOLD_HOOK = Path(__file__).resolve().parents[1] / "flow" / "orfs_hooks" / "hb_hold.tcl"
_CTS_STOCK_ARGS = "-sink_clustering_enable -repair_clock_nets"
_CTS_ARG_KNOBS = ("CTS_ARGS", "CTS_BUF_DISTANCE", "CTS_CLUSTER_SIZE", "CTS_CLUSTER_DIAMETER", "CTS_BUF_LIST",
                  "CTS_LIB_NAME")
# What each recovery writes: never applied when the design config already assigns any of these, in ANY GNU Make
# spelling (2026-12-20 cross-review: `PRE_CTS_TCL := ...`, `export PRE_CTS_TCL:=...` and `CTS_ARGS := ...` were missed by
# the `export X = ...`-only parser and silently replaced; a design's own R2G_MAX_BUFFER_PERCENT=12 became 50).
_CTS_RECOVERY_KEYS = {"RSZ-0060": ("PRE_CTS_TCL", "PRE_GLOBAL_ROUTE_TCL", "R2G_MAX_BUFFER_PERCENT"),
                      "ODB-0445": _CTS_ARG_KNOBS}
_CTS_RECOVERY_STRATEGY = {"RSZ-0060": "cts_hold_buffer_cap", "ODB-0445": "cts_no_ndr"}
# Validated on ASAP7 only (dev panels on memlab203). hb_hold.tcl targets the ASAP7 HB*xp67 cells and would only raise
# the buffer cap elsewhere; -apply_ndr none was never measured on another platform.
_CTS_RECOVERY_PLATFORMS = frozenset({"asap7"})
# FIXED RECOVERY RULES, not A/B-learnable recipes (2026-12-20): they run in the direct backend-abort path only (never in
# an A/B arm), both codes share one orfs_stage/cts symptom, and no CTS-specific arm runner exists. Their fix_log rows
# are honest outcome records; a candidate row the learner may still enqueue for them is parked, never planned.
_FIXED_RECOVERY_STRATEGIES = frozenset(_CTS_RECOVERY_STRATEGY.values())
_MAKE_EVAL_TIMEOUT_S = 20
_CTS_MAKE_ASSIGNMENT = re.compile(
    r"(?:(?:override|export|private)\s+)*(?P<name>[A-Za-z_]\w*)\s*(?::{1,3}|[?+])?=(?P<rhs>.*)")
_CTS_SAFE_REF = re.compile(r"\$(?:\(\w+\)|\{\w+\}|\((?:if|filter|wildcard|sort) [^$()]*\))")
_CTS_MAKE_CONTEXT = ("MAKEFLAGS", "GNUMAKEFLAGS", "MAKEFILES", "MAKEOVERRIDES")


def _cts_make_literals(text: str, names: tuple[str, ...]) -> list[str] | None:
    """Project simple, unconditional design assignments onto the CTS keys.

    The ORFS include sees FLOW_VARIANT, DESIGN_CONFIG, stage-specific goals and a different
    working directory. A separate make cannot safely resolve branches in that context.
    Decline directives, dynamic keys and executable expansions. Only literal assignments to
    the requested knobs reach make, which handles their operators and precedence.
    """
    selected = []
    pending = ""
    for raw in text.splitlines():
        pending += raw
        if (len(raw) - len(raw.rstrip("\\"))) % 2:
            pending = pending[:-1] + " "
            continue
        if "\\#" in pending:
            return None
        line, pending = pending.partition("#")[0].strip(), ""
        if not line:
            continue
        match = _CTS_MAKE_ASSIGNMENT.fullmatch(line)
        if not match or match["name"] in _CTS_MAKE_CONTEXT:
            return None
        rhs = match["rhs"]
        if match["name"] in names:
            if "$" in rhs or "\\" in rhs:
                return None
            selected.append(line)
        elif "$" in rhs:
            # Keep generated macro/LEF paths and the ASAP7 per-stage VT selector usable.
            # These values are unrelated to the probe and are never passed to make.
            for _ in range(3):  # e.g. $(if $(filter do-yosys%,$(MAKECMDGOALS)),RVT,RVT LVT)
                rhs = _CTS_SAFE_REF.sub("_", rhs)
            if "$" in rhs:
                return None
    return None if pending else selected


def _make_eval(cfg: Path, names: tuple[str, ...]) -> dict[str, tuple[str, str]] | None:
    """Return (origin, value) per name, with 'unknown' for unsupported design contexts.

    Do not load the project makefile in a probe. Even a no-op target would execute its
    parse-time side effects, and an empty probe environment could hide protected keys.
    """
    make = shutil.which("make")
    if make is None or not cfg.is_file():
        return None
    try:
        selected = _cts_make_literals(cfg.read_text(encoding="utf-8"), names)
        if (selected is None or any(os.environ.get(k) for k in _CTS_MAKE_CONTEXT)
                or any(k != "PLATFORM" and k in os.environ for k in names)):
            return {n: ("unknown", "") for n in names}
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        if "PLATFORM" in names and "PLATFORM" in os.environ:
            # campaign_resume_waves.sh can export PLATFORM. Preserve its presence for ?= and +=,
            # never its potentially executable value. Only a file assignment replacing this
            # marker can establish ASAP7, even when the inherited value itself is "asap7".
            env["PLATFORM"] = "__r2g_inherited_platform__"
        probe = "".join(line + "\n" for line in selected)
        probe += "".join(f"$(info R2G_EVAL|{n}|$(origin {n})|$({n}))\n" for n in names)
        probe += ".PHONY: __r2g_eval__\n__r2g_eval__:\n"
        out = subprocess.run(
            [make, "--no-print-directory", "-s", "-R", "-r", "-f", "-", "__r2g_eval__"],
            input=probe, capture_output=True, text=True, timeout=_MAKE_EVAL_TIMEOUT_S, env=env)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    got: dict[str, tuple[str, str]] = {}
    for ln in out.stdout.splitlines():
        parts = ln.split("|", 3)
        if len(parts) == 4 and parts[0] == "R2G_EVAL" and parts[1] in names:
            got[parts[1]] = (parts[2], parts[3].strip())
    return got if set(got) == set(names) else None


def _run_meta_platform(run: Path | None) -> str | None:
    """The platform run_orfs.sh recorded for this run (run-meta.json), or None."""
    if run is None:
        return None
    try:
        val = json.loads((run / "run-meta.json").read_text()).get("platform")
    except (OSError, ValueError, AttributeError):
        return None
    return str(val).strip().lower() if val else None


def _config_platform(entry: dict, run: Path | None = None) -> str | None:
    """Require an unconditional platform matching the ledger and any supplied run."""
    ev = _make_eval(Path(entry["project_path"]) / "constraints" / "config.mk", ("PLATFORM",))
    if ev is None:
        return None
    origin, value = ev["PLATFORM"]
    value = value.lower()
    if origin not in ("file", "override") or not value:
        return None
    ledger = (entry.get("platform") or "").strip().lower()
    if ledger and ledger != value:
        return None
    if run is not None and (not ledger or _run_meta_platform(run) != value):
        return None
    return value


def _cts_abort_signature(entry: dict, run: Path | None = None) -> str | None:
    """RSZ-0060 / ODB-0445 when the backend run aborted at CTS with that error, else None. Reads the run's flow.log
    and its 4_1_cts.log (either may carry the message). `run` defaults to the SAME newest run _fail_stage judges."""
    run = run if run is not None else _newest_run_dir(entry["project_path"])
    if run is None:
        return None
    text = ""
    for f in [run / "flow.log", *run.glob("**/4_1_cts.log")]:
        try:
            text += f.read_text(errors="ignore")[-200000:] + "\n"
        except OSError:
            pass
    for sig in ("RSZ-0060", "ODB-0445"):
        if re.search(r"\[ERROR %s\]" % sig, text):
            return sig
    # Newer OpenDB builds use CRITICAL for the undo failure. Other object
    # types also use ODB-0445 and cannot be repaired by removing clock NDR.
    if "[CRITICAL ODB-0445] No undo_updateField support for type dbTechNonDefaultRule" in text.splitlines():
        return "ODB-0445"
    return None


def _apply_cts_recovery(entry: dict, sig: str, run: Path | None = None) -> str | None:
    """Append the CTS recovery for `sig` to config.mk. Returns the strategy id, or None -- config.mk left byte-for-byte
    unchanged -- when it cannot apply SAFELY: no config.mk, a platform that is not unambiguously asap7 (as GNU Make
    evaluates it, agreeing with the ledger and the failed run's run-meta), a protected key the design already sets in
    any form, or a post-write evaluation that does not show exactly the recovery values (then the edit is undone)."""
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if sig not in _CTS_RECOVERY_KEYS or not cfg.is_file():
        return None
    if _config_platform(entry, run) not in _CTS_RECOVERY_PLATFORMS:
        return None
    keys = tuple(_CTS_RECOVERY_KEYS[sig])
    ev = _make_eval(cfg, keys)
    if ev is None or any(origin != "undefined" for origin, _ in ev.values()):
        return None                                  # ambiguous, or the design owns one of these keys
    if sig == "RSZ-0060":
        if not HB_HOLD_HOOK.is_file():
            return None
        add = {"PRE_CTS_TCL": str(HB_HOLD_HOOK), "PRE_GLOBAL_ROUTE_TCL": str(HB_HOLD_HOOK),
               "R2G_MAX_BUFFER_PERCENT": "50"}
    else:
        add = {"CTS_ARGS": f"{_CTS_STOCK_ARGS} -apply_ndr none"}
    original = cfg.read_bytes()
    text = original.decode("utf-8", errors="surrogateescape")
    if text and not text.endswith("\n"):
        text += "\n"
    text += "".join(f"export {k} = {v}\n" for k, v in add.items())
    cfg.write_bytes(text.encode("utf-8", errors="surrogateescape"))
    after = _make_eval(cfg, tuple(add) + ("PLATFORM",))
    if (after is None or any(after[k][1] != " ".join(v.split()) for k, v in add.items())
            or after["PLATFORM"][1].lower() not in _CTS_RECOVERY_PLATFORMS):
        cfg.write_bytes(original)                    # the edit did not take effect as written: undo it
        return None
    return _CTS_RECOVERY_STRATEGY[sig]


def _cts_stage_evidence(run: Path | None) -> tuple[str, str | None]:
    """('pass'|'fail'|'ambiguous'|'absent'|'unreadable', last_stage) for the CTS stage of ONE run, with statuses
    normalized exactly as ingest_run does (int exit code, legacy bool/str) -- a null/unknown status or a CTS row
    that both passed and failed is 'ambiguous', never a verdict."""
    rows = _stage_rows(run)
    if rows is None:
        return "unreadable", None
    try:
        from ingest_run import _norm_stage_status
    except Exception:                                # cannot normalize consistently -> no verdict
        return "ambiguous", rows[-1].get("stage")
    cts = [_norm_stage_status(r.get("status")) for r in rows if r.get("stage") == "cts"]
    last = rows[-1].get("stage")
    if not cts:
        return "absent", last
    if None in cts or len(set(cts)) > 1:
        return "ambiguous", last
    if cts[0] == "fail" and last != "cts":
        return "ambiguous", last                     # a failed CTS row followed by later stages
    return cts[0], last


def _cts_retry_outcome(retry: Path | None) -> tuple[str, Path | None, str]:
    """(outcome, retry_run, why) for a CTS recovery, judged on the retry INVOCATION'S OWN run (identified by
    _invocation_run, never the newest dir or one picked by stage_log presence). 'cleared' = its stage_log records CTS
    passing unambiguously (a later-stage abort still counts -- the recovery did its job); 'no_change' = it aborted at
    CTS again; 'inconclusive' = no identifiable retry run, missing/corrupt/empty log, ambiguous CTS status, or the retry
    stopped BEFORE CTS. 2026-12-20 cross-review + final review, finding 2."""
    if retry is None:
        return "inconclusive", None, "no_retry_run"
    ev, last = _cts_stage_evidence(retry)
    if ev == "unreadable":
        return "inconclusive", retry, "stage_log_missing_or_corrupt"
    if ev == "pass":
        return "cleared", retry, "cts_passed"
    if ev == "fail":
        return "no_change", retry, "cts_failed_again"
    if ev == "ambiguous":
        return "inconclusive", retry, "cts_status_ambiguous"
    return "inconclusive", retry, "stopped_before_cts:%s" % last


def _record_cts_fix(entry: dict, strategy: str, sig: str, *, outcome: str, before_run: Path | None,
                    retry_run: Path | None, why: str) -> None:
    """fix_log row for a CTS-abort recovery (mirrors _record_pdn_fix; check='orfs_stage', class='cts'), bound to the
    failed run and the retry run by name. Honest outcome from _cts_retry_outcome; 'inconclusive' records the attempt
    (after=None) without teaching either a win or a loss."""
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    run_tag = before_run.name if before_run else "norun"
    sid = "ctsfix_" + hashlib.sha1(f"{proj}:{run_tag}:{strategy}".encode("utf-8")).hexdigest()[:12]
    effect = _effect_fields(entry, cleared=outcome == "cleared")
    if outcome == "inconclusive":
        effect["verdict"] = "inconclusive"
    row = {
        "fix_session_id": sid, "iter": 1, "strategy": strategy,
        "check": "orfs_stage", "violation_class": "cts", "from_stage": "cts", "signature": sig,
        "recovery_kind": "fixed_rule", "before_run": run_tag,
        "retry_run": retry_run.name if retry_run else None, "outcome_evidence": why,
        "before": 1, "after": {"cleared": 0, "no_change": 1}.get(outcome),
        "before_status": "fail",
        "after_status": {"cleared": "clean", "no_change": "fail"}.get(outcome, "unknown"),
        "ts": _now(),
        **effect,
    }
    with (reports / "fix_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def _config_snapshot(entry: dict) -> dict[str, str]:
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if not cfg.is_file():
        return {}
    out: dict[str, str] = {}
    for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
        match = re.match(r"\s*(?:export\s+)?(\w+)\s*[?:+]?=\s*(.*?)\s*$", line)
        if match and not line.lstrip().startswith("#"):
            out[match.group(1)] = match.group(2)
    return out


def _config_effect(before: dict[str, str], after: dict[str, str]) -> dict:
    delta = {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    }
    canonical = json.dumps(delta, sort_keys=True, separators=(",", ":"))
    return {
        "before": before,
        "after": after,
        "delta": delta,
        "effect_fingerprint": hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if delta else None,
    }


def _effect_fields(entry: dict, *, cleared: bool) -> dict:
    effect = entry.pop("_r2g_config_effect", None) or {}
    delta = effect.get("delta") or {}
    verdict = "cleared" if cleared and delta else (
        "no_change" if not cleared else "inconclusive_nonpromotable")
    return {
        "verdict": verdict,
        "cumulative_config": json.dumps(effect.get("after") or {}, sort_keys=True),
        "config_delta": json.dumps(delta, sort_keys=True),
        "effect_fingerprint": effect.get("effect_fingerprint"),
    }


def _record_pdn_fix(entry: dict, *, cleared: bool) -> None:
    """Record the PDN-0185 die-floor (CORE_UTILIZATION -> explicit PDN-feasible DIE_AREA) as a
    fix_log row so the NEXT _ingest projects it into fix_events -> fix_trajectories -> a Tier-3
    recipe, making the recovery VISIBLE to learning (mirrors _record_resize_fix). Keyed
    check='orfs_stage' / class='floorplan' (DISTINCT from _record_resize_fix's class='place',
    so the PDN symptom stays separate from the FLW-0024 place-resize symptom). Honest outcome:
    clean retry -> cleared (before=1, after=0); a retry that still aborts -> no_change
    (before=after=1), preserving negative learning."""
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    runs = sorted(proj.glob("backend/RUN_*"))
    run_tag = runs[-1].name if runs else "norun"
    sid = "pdnfix_" + hashlib.sha1(f"{proj}:{run_tag}".encode("utf-8")).hexdigest()[:12]
    row = {
        "fix_session_id": sid, "iter": 1, "strategy": "pdn_die_floor",
        "check": "orfs_stage", "violation_class": "floorplan", "from_stage": "floorplan",
        "before": 1, "after": 0 if cleared else 1,
        "before_status": "fail", "after_status": "clean" if cleared else "fail",
        "ts": _now(),
        **_effect_fields(entry, cleared=cleared),
    }
    with (reports / "fix_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def _record_resize_fix(entry: dict, *, cleared: bool) -> None:
    """Record the FLW-0024 die-resize (DIE_AREA -> CORE_UTILIZATION) as a fix_log row
    so the NEXT _ingest projects it into fix_events -> fix_trajectories -> a Tier-3
    recipe — making the recovery VISIBLE to learning (honest accounting, a
    cross-design CORE_UTILIZATION prior, and fix-history subjects for the place
    symptom). Before this the resize left ZERO learning trace (2026-06-23 audit, bug
    #6).

    SCOPE (2026-06-23 review): this makes the resize LEARNABLE, not A/B-PROMOTABLE.
    The resize is a sticky, one-shot config change applied UNCONDITIONALLY in
    process_one (not selected via diagnose, and strategy 'core_util_relief' is not a
    diagnose --check strategy), and its A/B control is hard to reconstruct once the
    die is auto-sized — so the place-resize recipe is NOT driven through the
    candidate->A/B->promoted lifecycle, and promotion is moot while the recovery is
    hard-coded. Wiring a backend-abort A/B arm for class=place is deferred alongside
    #9b (see docs/superpowers/plans/r2g-loop-closure-audit-2026-06-23.md).

    Keyed check='orfs_stage' / class='place' (no predicates) so symptom.from_fix_log_row
    lands it under the place symptom af17c0ba7f62c48e — the symptom_id is computed at
    INGEST from these fields, so there is no separate-writer / symptom_id drift. The
    outcome is honest: clean retry -> cleared (before=1, after=0); a retry that still
    aborts -> no_change (before=after=1), preserving negative learning."""
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    runs = sorted(proj.glob("backend/RUN_*"))
    run_tag = runs[-1].name if runs else "norun"
    sid = "resize_" + hashlib.sha1(f"{proj}:{run_tag}".encode("utf-8")).hexdigest()[:12]
    row = {
        "fix_session_id": sid, "iter": 1, "strategy": "core_util_relief",
        "check": "orfs_stage", "violation_class": "place", "from_stage": "place",
        "before": 1, "after": 0 if cleared else 1,
        "before_status": "fail", "after_status": "clean" if cleared else "fail",
        "ts": _now(),
        **_effect_fields(entry, cleared=cleared),
    }
    with (reports / "fix_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def _record_pin_perimeter_fix(entry: dict, *, cleared: bool) -> None:
    """Record the PPL-0024 perimeter-targeted die action under its own identity.

    PPL-0024 is pin-capacity limited and sets an explicit die from the IO placer's
    requested perimeter. FLW-0024 is cell-area limited and changes utilization. They
    previously shared ``core_util_relief``, mixing two non-equivalent effects in one
    Recipe. Keep the same place-stage symptom for A/B subject discovery, while the
    strategy name and effect fingerprint preserve the causal distinction.
    """
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    runs = sorted(proj.glob("backend/RUN_*"))
    run_tag = runs[-1].name if runs else "norun"
    sid = "pinperim_" + hashlib.sha1(f"{proj}:{run_tag}".encode("utf-8")).hexdigest()[:12]
    row = {
        "fix_session_id": sid, "iter": 1, "strategy": "pin_perimeter_floor",
        "check": "orfs_stage", "violation_class": "place", "from_stage": "place",
        "before": 1, "after": 0 if cleared else 1,
        "before_status": "fail", "after_status": "clean" if cleared else "fail",
        "ts": _now(),
        **_effect_fields(entry, cleared=cleared),
    }
    with (reports / "fix_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


# ── Synth-stage abort classification + memory-cap recovery ───────────────────
# An early synth abort (rc!=0 before any reports) is NOT a mystery: the Yosys log
# names the cause. The loop used to collapse all of them into 'unseen_crash', which
# hid a MECHANICAL, documented recovery (raise SYNTH_MEMORY_MAX_BITS) for 15 designs
# and mislabeled 58 deterministic conditions (missing `include header / synth timeout)
# as crashes -> the learner saw mysteries, not actionable signatures (2026-06-28
# unseen_crash audit; only ~6 of 79 were genuine downstream crashes). Mirrors the
# FLW-0024 / PPL-0024 detectors above (signature-keyed read of the newest flow.log).
_SYNTH_MEM_BITS_RETRY = 65536   # the skill's documented per-memory cap (SKILL.md:634);
                                # 16x the ORFS default 4096, enough for register files /
                                # FIFOs that just overflow it, bounded so a huge memory
                                # cannot explode into millions of flops.
_SYNTH_MEM_CORE_UTIL = 20       # FF-expanded memory bloats the design ~16x, so a fixed
                                # DIE_AREA over-packs at place; pair the cap raise with an
                                # auto-sized low-util die (failure-patterns.md:1163).


def _newest_flow_log(entry: dict) -> str:
    """Text of the newest backend run's flow.log, or '' (best-effort, never raises).
    Shared reader for the synth-abort detectors."""
    proj = Path(entry["project_path"])
    logs = sorted(proj.glob("backend/RUN_*/flow.log"))
    if not logs:
        return ""
    try:
        return logs[-1].read_text(errors="ignore")
    except OSError:
        return ""


def _is_synth_memory_cap(entry: dict) -> bool:
    """True if synth aborted because an inferred memory exceeds SYNTH_MEMORY_MAX_BITS
    (Yosys' 'Synthesized memory size N exceeds SYNTH_MEMORY_MAX_BITS'). RECOVERABLE:
    the ORFS default 4096 is too tight for real register files / FIFOs -- raise the cap
    and re-flow (SKILL.md:395, failure-patterns.md:1149)."""
    return "exceeds SYNTH_MEMORY_MAX_BITS" in _newest_flow_log(entry)


# Above this many bits, FF-expanding the memory is the WRONG fix: it inflates the design
# into thousands of flops (a 17-41 Kbit memory -> a ~153 Kum^2 design) whose route TIMES OUT
# and whose KLayout LVS legitimately runs ~4h at 99% CPU -- tail-blocking the campaign for a
# design that mostly does not even sign off. Such a memory needs a fakeram HARD MACRO, not FF
# expansion (the skill's own intent is FF for "register files and FIFOs"). The recipe stays
# valid + promoted (it DOES clear the synth memcap; that is what the A/B arm validates); we
# only refine the in-loop APPLICATION policy to escalate these honestly (2026-06-28 iter-7,
# after the 17408/18944/40960-bit memcap re-queues tail-blocked wave 15 on 4h LVS).
_SYNTH_MEM_FF_LIMIT = 16384


def _synth_largest_memory_bits(entry: dict) -> int | None:
    """Largest inferred memory size (bits) from the yosys log's 'Largest single memory
    instance: N bits' line, or None if absent/unparseable. Lets the loop FF-expand only
    modest memories and route a large one to a fakeram macro instead."""
    m = re.findall(r"Largest single memory instance:\s*(\d+)\s*bits", _newest_flow_log(entry))
    return max(int(x) for x in m) if m else None


def _synth_memory_ff_expandable(entry: dict) -> bool:
    """True iff the memcap is small enough that FF-expansion is the right fix (<= the FF
    limit, or the size is unparseable -> keep the prior FF-expand default, do not regress)."""
    n = _synth_largest_memory_bits(entry)
    return n is None or n <= _SYNTH_MEM_FF_LIMIT


def _is_synth_missing_header(entry: dict) -> bool:
    """True if synth aborted on an unresolved `include (Yosys 'Can't open include
    file'): the harvested RTL never shipped the header -- genuinely INCOMPLETE upstream
    input, not a crash. setup_rtl_designs.py already flags these (metadata.json
    status=incomplete_missing_headers); they must escalate honestly, not as a mystery."""
    return "Can't open include file" in _newest_flow_log(entry)


def _is_synth_timeout(entry: dict) -> bool:
    """True if yosys synthesis hit the run_orfs.sh wrapper timeout (rc=124): the design
    is large enough that canonicalize/synth did not finish in the budget. Honest reason
    'synth_timeout' (the operator runbook can raise ORFS_TIMEOUT or simplify), never a
    mystery crash."""
    txt = _newest_flow_log(entry)
    return ("exit code 124" in txt and "synth" in txt) or "do-yosys-canonicalize] Terminated" in txt


def _raise_synth_memory_cap(entry: dict, bits: int = _SYNTH_MEM_BITS_RETRY) -> bool:
    """Memory-cap recovery: set/raise SYNTH_MEMORY_MAX_BITS in constraints/config.mk so
    Yosys infers the (now too-large-for-4096) memory into flip-flops instead of refusing.
    Replaces an existing lower value, appends when absent. Returns True iff it raised the
    cap; a no-op (False) when there is no config.mk, or the cap is already >= `bits`
    (already raised as far as the loop will go -> a retry would be pointless -> let it
    escalate as synth_memory_residual)."""
    cfg = Path(entry["project_path"]) / "constraints" / "config.mk"
    if not cfg.is_file():
        return False
    out, found, raised = [], False, False
    for ln in cfg.read_text().splitlines():
        if _config_knob(ln) == "SYNTH_MEMORY_MAX_BITS":
            found = True
            try:
                cur = int(ln.split("=", 1)[1].strip())
            except (IndexError, ValueError):
                cur = 0
            if cur < bits:
                out.append(f"export SYNTH_MEMORY_MAX_BITS = {bits}")
                raised = True
                continue
            out.append(ln)                       # already >= target -> keep, no-op
            continue
        out.append(ln)
    if not found:
        out.append(f"export SYNTH_MEMORY_MAX_BITS = {bits}")
        raised = True
    if raised:
        cfg.write_text("\n".join(out) + "\n")
    return raised


def _record_synth_mem_fix(entry: dict, *, cleared: bool) -> None:
    """Record the SYNTH_MEMORY_MAX_BITS raise as a fix_log row so the next _ingest
    projects it into fix_events -> a Tier-3 'synth_memory_relax' recipe -- the synth
    memory-cap recovery becomes VISIBLE to learning (a cross-design prior keyed to the
    synth symptom), exactly as _record_resize_fix does for the place die-resize. check=
    'orfs_stage' / class='synth' so symptom.from_fix_log_row keys it under the synth
    abort symptom. Honest outcome: clean retry -> cleared; a retry that still aborts ->
    no_change (negative learning)."""
    proj = Path(entry["project_path"])
    reports = proj / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    runs = sorted(proj.glob("backend/RUN_*"))
    run_tag = runs[-1].name if runs else "norun"
    sid = "synthmem_" + hashlib.sha1(f"{proj}:{run_tag}".encode("utf-8")).hexdigest()[:12]
    row = {
        "fix_session_id": sid, "iter": 1, "strategy": "synth_memory_relax",
        "check": "orfs_stage", "violation_class": "synth", "from_stage": "synth",
        "before": 1, "after": 0 if cleared else 1,
        "before_status": "fail", "after_status": "clean" if cleared else "fail",
        "ts": _now(),
        **_effect_fields(entry, cleared=cleared),
    }
    with (reports / "fix_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def _signoff_status(entry: dict) -> dict:
    """Return one normalized global signoff vector for the live-loop gate.

    A local DRC/LVS success is not a clean design when route, RCX, or fixed-target
    timing is incomplete. Keep every component in this shared status map so both
    the first-pass short circuit and the post-fix acceptance use the same gate.
    """
    reports = Path(entry["project_path"]) / "reports"
    out: dict[str, str] = {}
    for check in ("drc", "lvs", "route"):
        p = reports / f"{check}.json"
        try:
            out[check] = json.loads(p.read_text()).get("status", "unknown")
        except Exception:
            out[check] = "unknown"
    try:
        rcx = json.loads((reports / "rcx.json").read_text()).get("status", "unknown")
        out["rcx"] = "clean" if rcx in ("complete", "clean", "ok") else rcx
    except Exception:
        out["rcx"] = "unknown"
    try:
        timing = json.loads((reports / "timing_check.json").read_text())
        tier = timing.get("tier", "unknown")
        wns = timing.get("wns_ns", timing.get("wns"))
        # Fail closed on contradictory timing evidence: a label saying clean
        # cannot override a measured negative WNS.
        if tier == "clean" and isinstance(wns, (int, float)) and wns < 0:
            tier = "fail"
        out["timing"] = tier
    except Exception:
        out["timing"] = "unknown"
    return out


def _all_signoff_clean(status: dict) -> bool:
    return bool(status) and all(
        value in ("clean", "clean_beol", "skipped") for value in status.values()
    )


def _physical_signoff_clean(status: dict) -> bool:
    return all(
        status.get(check) in ("clean", "clean_beol", "skipped")
        for check in ("drc", "lvs", "route", "rcx")
    )


def _learn() -> dict:
    import learn_heuristics
    import knowledge_db
    try:
        db_path = Path(os.environ.get("R2G_KNOWLEDGE_DB")
                       or knowledge_db.DEFAULT_DB_PATH)
        heuristics_path = Path(os.environ.get("R2G_HEURISTICS_PATH")
                               or (db_path.parent / "heuristics.json"))
        return learn_heuristics.learn(db_path, heuristics_path)
    except Exception as exc:
        # learn() can raise on malformed session data (e.g. the mixed-check_type
        # trajectory assert). Ingest-time callers are wrapped; THIS one was not,
        # so one bad episode crashed the whole campaign's learn cycle
        # (2026-07-04 audit). Skip the cycle loudly; the next learn retries.
        print(f"[loop] WARNING: learn cycle failed "
              f"({type(exc).__name__}: {exc}); continuing without a rebuild",
              file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return {}


# ---- the loop ---------------------------------------------------------------

def _mark_clean(led: Ledger, conn, design: str, note: str) -> None:
    """Transition a design to `clean` AND auto-close any open escalations for it.
    A later successful flow/fix supersedes an earlier abort, so its escalation must
    not linger in the queue as a stale "still stuck" entry (2026-06-17)."""
    led.set_state(design, "clean")
    if conn is not None:
        try:
            import escalations
            n = escalations.resolve_for_design(conn, design, notes=note)
            if n:
                log_msg = f"[loop] {design}: clean -> auto-drained {n} stale escalation(s)"
                print(log_msg)
        except Exception:                       # reconciliation must never break the loop
            pass


def process_one(led: Ledger, entry: dict, conn, *,
                _resized: bool = False) -> str | None:
    """Run one design end-to-end. Returns the TERMINAL status it reached —
    'clean' | 'escalated' (or None for an A/B arm handled out-of-band) — so a
    caller (e.g. the FLW-0024 resize retry) can record the honest outcome without
    re-deriving it from the ledger (2026-06-23 audit, bug #6)."""
    design = entry["design"]
    if entry.get("kind") == "ab_arm":
        _journal_ab_launch(entry)           # Tier B1 — advisory decision telemetry
    # Backend-abort A/B arm (route congestion OR place FLW-0024 die-too-small OR synth
    # memcap): the flow itself fails at the backend stage, so the signoff "flow -> fix"
    # model does not apply — route it through the dedicated apply-then-flow arm runner. A
    # TIMING arm (check='timing') instead reaches a completed flow whose timing MISSES, so
    # it falls through to the normal signoff path below and is fixed via fix_signoff
    # --check timing (2026-06-17 route-relief; 2026-06-24 place + timing close; 2026-06-28
    # synth memcap so synth_memory_relax can promote).
    if entry.get("kind") == "ab_arm" and entry.get("check") in ("route", "place", "synth"):
        _process_backend_ab_arm(led, entry, conn)
        return None
    # Recipe-training cohorts may already have two digest-bound executions proving the
    # same baseline failure.  Re-running that baseline a third time before invoking the
    # fixer wastes the dominant EDA cost (often a full route timeout).  The training
    # runner therefore opts in with the verified second attempt's return code and
    # evidence path.  Consume the marker from this in-memory entry so any recursive
    # post-fix reflow below still executes normally.
    reused_flow_rc = entry.pop("reuse_existing_flow_returncode", None)
    flow_run = None                 # the run THIS invocation produced (None: reused evidence or ambiguous)
    if reused_flow_rc is None:
        if entry.get("kind") == "ab_arm":
            # A failed launch or missing ingest must not select an older run.
            led.set_state(design, "flow", ab_run_id=None, ab_fix_session_id=None, ab_session_error=None)
        else:
            led.set_state(design, "flow")
        _runs_before = _all_run_names(entry["project_path"]) if Path(entry["project_path"]).is_dir() else set()
        rc = _run_flow(entry)
        flow_run = _invocation_run(entry, _runs_before)
        entry.setdefault("_r2g_flow_runs", []).append(flow_run.name if flow_run else None)
    else:
        try:
            rc = int(reused_flow_rc)
        except (TypeError, ValueError):
            led.set_state(design, "escalated", reason="invalid_reused_flow_evidence")
            return "escalated"
        led.set_state(
            design,
            "flow",
            reuse_existing_flow_returncode=None,
            flow_evidence_reused=True,
            reused_flow_returncode=rc,
            replay_evidence=entry.get("replay_evidence"),
        )
    if rc == PROJECT_INPUTS_MISSING_RC:
        # No project dir => no flow ran => there is NOTHING to ingest. Falling through
        # would _ingest() an empty project (a junk/absent-report row) and then diagnose
        # the DESIGN for what is an infrastructure absence (2026-07-25,
        # failure-patterns #57).
        led.set_state(design, "escalated", reason="project_inputs_missing")
        return "escalated"
    if rc != 0:
        # Backend abort. Ingest first (partial runs still teach + record the fail
        # stage), then — if this is a KNOWN, recipe-backed backend-abort (route
        # congestion / DRT timeout) — let the loop FIX it in-loop (apply the
        # learned route_relief + reflow) instead of escalating it as an unseen
        # crash. The user directive: always run the loop's fixer on a failure case
        # rather than hand-fixing (2026-06-17). Only genuinely unhandled aborts
        # (synth/place/cts crashes, or a route fix that still fails) escalate.
        _ingest(entry)                      # partial runs still teach
        repair_config_before = _config_snapshot(entry)
        # FLW-0024 (place density > 1.0): the die is too small for the synthesized
        # cells -- a RECOVERABLE over-pack (the fixed DIE_AREA was sized from an RTL
        # line-count proxy, not gate count), NOT the irrecoverable NesterovSolve
        # divergence. Auto-size the die (DIE_AREA -> CORE_UTILIZATION) and retry the
        # flow ONCE; never touches PLACE_DENSITY_LB_ADDON. (2026-06-23)
        if (not _resized and entry.get("kind") != "ab_arm"
                and not _strategy_excluded("core_util_relief")
                and _fail_stage(entry) == "place" and _is_flw0024(entry)
                and _resize_to_core_util(entry)):
            entry["_r2g_config_effect"] = _config_effect(
                repair_config_before, _config_snapshot(entry))
            led.set_state(design, "fixing")
            result = process_one(led, entry, conn, _resized=True)
            # Record the die-resize as a learnable fix attempt so the recovery is
            # not invisible to the loop (2026-06-23 audit, bug #6). The retry's
            # returned terminal status is the honest outcome (clean -> the resize
            # cleared the abort); re-ingest projects the appended fix_log row into a
            # fix_event (idempotent UPSERT on the retry's run row — same ppa.json
            # mtime -> same run_id).
            _record_resize_fix(entry, cleared=(result == "clean"))
            _ingest(entry)
            return result
        # PPL-0024 (IO pins exceed die perimeter): the die is too small in PERIMETER for
        # the design's pin count -- recover by ENLARGING the die to provide enough perimeter
        # pin slots.  Keep this effect distinct from density-based core_util_relief so evidence
        # for the two physical causes cannot be pooled under one Recipe identity.  This was the
        # DOMINANT mislabeled-'unseen_crash' class (2026-06-26 audit: ~35 designs). Retry the
        # flow ONCE; the resize is recorded as a learnable fix.
        if (not _resized and entry.get("kind") != "ab_arm"
                and not _strategy_excluded("pin_perimeter_floor")
                and _fail_stage(entry) == "place" and _is_ppl0024(entry)
                and _relieve_pin_overflow(entry)):
            entry["_r2g_config_effect"] = _config_effect(
                repair_config_before, _config_snapshot(entry))
            led.set_state(design, "fixing")
            result = process_one(led, entry, conn, _resized=True)
            _record_pin_perimeter_fix(entry, cleared=(result == "clean"))
            _ingest(entry)
            return result
        # Synth memory-cap (Yosys refuses to infer a memory larger than the default
        # 4096-bit SYNTH_MEMORY_MAX_BITS): a RECOVERABLE synth abort -- raise the cap
        # and re-flow ONCE, recorded as a learnable fix. The remedy is documented
        # (SKILL.md:395, failure-patterns.md:1149) but the loop used to escalate it as
        # 'unseen_crash', hiding 15 mechanically-fixable designs and a learnable recipe
        # (2026-06-28 unseen_crash audit). Mirrors the FLW-0024 / PPL-0024 recoveries.
        if (not _resized and entry.get("kind") != "ab_arm"
                and not _strategy_excluded("synth_memory_relax")
                and _fail_stage(entry) == "synth" and _is_synth_memory_cap(entry)
                and _synth_memory_ff_expandable(entry)
                and _raise_synth_memory_cap(entry)):
            # Pair the cap raise with an auto-sized low-util die: the FF-expanded memory
            # bloats the design (a 4096->65536-bit RAM is ~16x the cells), so a fixed
            # DIE_AREA reliably over-packs at place after the cap raise (axis_fifo: 3072%
            # util -> FLW-0024). Converting a fixed DIE_AREA -> CORE_UTILIZATION=20 lets ORFS
            # size a die that FITS, so the SAME re-flow reaches signoff instead of clearing
            # synth only to abort at place (failure-patterns.md:1163; no-op if already
            # auto-sized -- the FF memory then just grows the existing die; 2026-06-28 pilot).
            _resize_to_core_util(entry, util=_SYNTH_MEM_CORE_UTIL)
            entry["_r2g_config_effect"] = _config_effect(
                repair_config_before, _config_snapshot(entry))
            led.set_state(design, "fixing")
            result = process_one(led, entry, conn, _resized=True)
            # The synth fix's verdict is whether the SYNTH abort cleared (the re-flow got
            # PAST synth), NOT whether the whole flow reached clean. Raising the cap expands
            # the RAM to flip-flops, so a memcap design can clear synth yet over-pack at
            # place -- tying 'cleared' to result=='clean' would record that downstream place
            # failure as the synth fix FAILING (false negative learning that teaches the loop
            # synth_memory_relax does not work when it does). _fail_stage reflects the retry.
            synth_cleared = _fail_stage(entry) != "synth"
            _record_synth_mem_fix(entry, cleared=synth_cleared)
            _ingest(entry)
            return result
        # PDN-0185 (floorplan pdngen: die too NARROW for met4/met5 power straps): a tiny
        # design auto-sizes (CORE_UTILIZATION) a die ~27um wide, but a sky130hd strap set
        # needs ~28.8um, so pdngen aborts REGARDLESS of utilization (mk_sky130_project.py
        # :199). RECOVERABLE by flooring the die to an explicit PDN-feasible size and
        # re-flowing ONCE -- DISTINCT from FLW-0024 (die too small for CELLS) / PPL-0024
        # (perimeter too short for PINS). Mislabeled 'unseen_crash' before this because the
        # loop had no PDN handler (2026-07-01 sky130 round). Mirrors the FLW/PPL recoveries.
        if (not _resized and entry.get("kind") != "ab_arm"
                and not _strategy_excluded("pdn_die_floor")
                and _fail_stage(entry) == "floorplan" and _is_pdn_strap_width(entry)
                and _relieve_pdn_strap_width(entry)):
            entry["_r2g_config_effect"] = _config_effect(
                repair_config_before, _config_snapshot(entry))
            led.set_state(design, "fixing")
            result = process_one(led, entry, conn, _resized=True)
            _record_pdn_fix(entry, cleared=(result == "clean"))
            _ingest(entry)
            return result
        # CTS abort with a known cause (RSZ-0060 hold buffer cap / ODB-0445 NDR undo): apply its recovery and re-flow
        # ONCE, recorded as a FIXED recovery rule (fix_log recovery_kind=fixed_rule; never an A/B arm). 'cleared' = the retry got past cts (a later-stage residual is not the CTS
        # fix failing). Anything else at cts still falls through to the honest `cts_crash` label below.
        # The failed stage, the error signature, the config edit and the attribution are all bound to the run THIS
        # invocation produced (flow_run); if that identity is ambiguous nothing is edited (final review, finding 2).
        cts_run = flow_run
        cts_sig = (_cts_abort_signature(entry, cts_run)
                   if not _resized and entry.get("kind") != "ab_arm" and cts_run is not None
                   and _cts_stage_evidence(cts_run)[0] == "fail" else None)
        cts_strategy = None
        if cts_sig and not _strategy_excluded(_CTS_RECOVERY_STRATEGY[cts_sig]):
            cts_strategy = _apply_cts_recovery(entry, cts_sig, cts_run)
        if cts_strategy:
            entry["_r2g_config_effect"] = _config_effect(
                repair_config_before, _config_snapshot(entry))
            led.set_state(design, "fixing")
            _mark = len(entry.get("_r2g_flow_runs") or [])
            result = process_one(led, entry, conn, _resized=True)
            _retry_names = (entry.get("_r2g_flow_runs") or [])[_mark:_mark + 1]
            retry_run = (Path(entry["project_path"]) / "backend" / _retry_names[0]
                         if _retry_names and _retry_names[0] else None)
            outcome, retry_run, why = _cts_retry_outcome(retry_run)
            _record_cts_fix(entry, cts_strategy, cts_sig, outcome=outcome, before_run=cts_run,
                            retry_run=retry_run, why=why)
            _ingest(entry)
            return result
        reason, notes = "unseen_crash", f"run_orfs rc={rc}"
        _route_abort_cleared = False
        if entry.get("kind") != "ab_arm" and _fail_stage(entry) == "route":
            led.set_state(design, "fixing")
            fix_rc = _run_fix({**entry, "check": "route"})
            _ingest(entry)
            if fix_rc == 0:
                # Route abort cleared -> the fix's re-flow built a FRESH GDS, but "the
                # flow completes" is a strictly WEAKER contract than the platform's
                # clean state (sky130hd: Magic DRC + Netgen LVS on that GDS). Marking
                # clean here fabricated 2 sky130hd cleans whose reports/ held NO
                # drc.json/lvs.json at all (ifft_core + bgm, 2026-07-02) -- fall
                # THROUGH to the signoff path below so `clean` only ever comes from
                # fresh DRC/LVS verdicts (failure-patterns.md "Fabricated clean").
                _route_abort_cleared = True
            else:
                # route_relief ran but did NOT clear the abort — a KNOWN, recipe-backed
                # backend residual (congestion past the CORE_UTILIZATION floor, or a
                # DIE_AREA-sized design with no util knob to relieve), NOT an "unseen
                # crash". Mislabeling it unseen_crash pollutes the escalation queue and
                # the learning signal (it reads as a novel symptom). Label it honestly so
                # the operator runbook can route it to the v2 DIE_AREA lever.
                reason = "route_congestion_residual"
                notes = (f"route abort (rc={rc}); route_relief exhausted or inapplicable "
                         f"(util at floor, or DIE_AREA-sized — no CORE_UTILIZATION knob)")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "place"
              and _is_flw0024(entry)):
            # FLW-0024 that survived the auto-resize retry (cells exceed even the
            # auto-sized routable die): an honest residual, NOT an unseen crash.
            reason = "place_density_residual"
            notes = (f"FLW-0024 place-density overflow (rc={rc}); auto-resize to "
                     f"CORE_UTILIZATION did not clear")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "place"
              and _is_ppl0024(entry)):
            # PPL-0024 that survived die enlargement (pin count exceeds even the enlarged
            # perimeter -- a genuinely pin-dense design): an honest residual, NOT an unseen
            # crash. A proper pin-aware floorplan (CORE_ASPECT_RATIO / explicit pad ring) is
            # the next lever; labeled honestly so the operator runbook can route it.
            reason = "pin_overflow_residual"
            notes = (f"PPL-0024 IO pins exceed die perimeter (rc={rc}); die enlargement "
                     f"(lower CORE_UTILIZATION) did not create enough pin positions")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "synth"
              and _is_synth_memory_cap(entry)):
            # memory-cap NOT FF-expanded -- either the memory is too LARGE to FF-expand
            # (> _SYNTH_MEM_FF_LIMIT: FF expansion would inflate it into thousands of flops,
            # a design that route-times-out + runs ~4h LVS and mostly never signs off -- it
            # needs a fakeram HARD MACRO), or the cap raise did not clear it. Either way an
            # honest residual, NOT an unseen crash, routed to the fakeram lever.
            _mem = _synth_largest_memory_bits(entry)
            reason = "synth_memory_residual"
            if _mem is not None and _mem > _SYNTH_MEM_FF_LIMIT:
                notes = (f"inferred memory {_mem} bits > FF-expand limit {_SYNTH_MEM_FF_LIMIT} "
                         f"(rc={rc}); FF expansion would tail-block on a route-timeout/4h-LVS "
                         f"design -- use a fakeram hard macro")
            else:
                notes = (f"inferred memory exceeds SYNTH_MEMORY_MAX_BITS (rc={rc}); raising the "
                         f"cap to {_SYNTH_MEM_BITS_RETRY} did not clear it (use a RAM macro)")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "synth"
              and _is_synth_missing_header(entry)):
            # an unresolved `include -- the harvested RTL is INCOMPLETE (the header was
            # never shipped upstream), not a crash. Honest, distinct from a mystery so
            # the queue/learner are not told this is a novel synth symptom.
            reason = "incomplete_missing_header"
            notes = (f"synth abort (rc={rc}): unresolved `include -- harvested RTL is "
                     f"missing a header (incomplete upstream; needs source completion)")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "synth"
              and _is_synth_timeout(entry)):
            # yosys synthesis hit the run_orfs.sh wrapper timeout -- a large design, not a
            # crash. Honest reason routes it to the ORFS_TIMEOUT / simplification runbook.
            reason = "synth_timeout"
            notes = (f"yosys synthesis timed out (rc={rc}); design too large to canonicalize "
                     f"in the stage budget (raise ORFS_TIMEOUT or reduce SYNTH_MEMORY_MAX_BITS)")
        elif (entry.get("kind") != "ab_arm" and _fail_stage(entry) == "floorplan"
              and _is_pdn_strap_width(entry)):
            # PDN-0185 that survived the die-floor retry (the explicit PDN-feasible die still
            # could not lay straps), or a die already >= the floor that PDN-failed for another
            # reason: an honest residual, NOT an unseen crash, routed to the PDN-grid /
            # strap-density runbook.
            reason = "pdn_strap_residual"
            notes = (f"PDN-0185 insufficient width for met4/met5 straps (rc={rc}); flooring "
                     f"the die to {_PDN_DIE_FLOOR_UM}um did not clear")
        elif entry.get("kind") != "ab_arm" and _fail_stage(entry) == "cts":
            # A crash at clock-tree synthesis -- commonly a TritonCTS initOneClockTree segfault
            # on a pathological clock structure. A TOOL crash, not a flow-config abort the loop
            # can fix, but a RECOGNIZABLE class, not an "unseen" mystery (failure-patterns.md #41,
            # 2026-07-12 i2c_master; continues the 2026-06-28 unseen_crash-reduction audit). Label
            # it honestly so the learner/operator can group CTS crashes rather than chase them as
            # novel symptoms; no speculative recovery of an OpenROAD internal segfault.
            reason = "cts_crash"
            notes = f"clock-tree synthesis (TritonCTS) crashed at the cts stage (rc={rc})"
        if not _route_abort_cleared:
            led.set_state(design, "escalated", reason=reason)
            if conn is not None:
                import escalations
                escalations.open_escalation(
                    conn, design=design, project_path=entry["project_path"],
                    run_id=None, reason=reason, notes=notes)
            return "escalated"
    led.set_state(design, "signoff")
    status = _signoff_status(entry)
    # A signoff A/B arm MUST always reach _run_fix for measurement-only A and
    # candidate-only B. Never short-circuit
    # it to clean on an inherited (or genuinely-empty) verdict (2026-06-23 audit,
    # bug #1, defense-in-depth alongside the reports/-exclude copytree fix above).
    if entry.get("kind") != "ab_arm" and _all_signoff_clean(status):
        _ingest(entry)
        _mark_clean(led, conn, design, "signoff clean on first pass")
        return "clean"
    led.set_state(design, "fixing")
    fix_rc = _run_fix(entry)
    run_id = _ingest(entry)
    if entry.get("kind") == "ab_arm":
        # Persist before publishing a terminal state to the incremental judge.
        led.set_state(design, "fixing", ab_run_id=run_id,
                      ab_fix_session_id=entry.get("ab_fix_session_id"),
                      ab_session_error=entry.get("ab_session_error"))
    post_fix_status = _signoff_status(entry)
    if fix_rc == 0 and _all_signoff_clean(post_fix_status):
        _mark_clean(led, conn, design, "signoff fix cleared residual")
        return "clean"
    # A normal fixed-target run commonly reaches this point after `--check both`:
    # DRC/LVS/route/RCX are clean, but timing is still violated. Do not fabricate
    # clean from the local checker return code; give the timing catalog its own
    # bounded repair turn, then require the full global vector to be clean.
    if (entry.get("kind") != "ab_arm"
            and post_fix_status.get("timing") not in ("clean", "clean_beol", "skipped")
            and _physical_signoff_clean(post_fix_status)):
        timing_entry = {**entry, "check": "timing"}
        timing_rc = _run_fix(timing_entry)
        _ingest(timing_entry)
        post_fix_status = _signoff_status(entry)
        if timing_rc == 0 and _all_signoff_clean(post_fix_status):
            _mark_clean(led, conn, design, "timing repair passed full signoff recheck")
            return "clean"
    # Record the POST-fix residual, NOT the pre-fix `status` snapshot. On a first signoff
    # pass `status` (line ~838) is read before any DRC/LVS ran, so it is usually
    # {drc:unknown,lvs:unknown}; recording it made 184 catalog_exhausted escalations all
    # read 'unknown,unknown' in the queue, hiding their genuinely diverse residuals
    # (80 drc=stuck / 67 lvs=fail / 29 both — 2026-06-28 audit). _run_fix has now run the
    # checks, so re-reading reflects WHAT the fixer could not clear: the honest residual.
    residual = post_fix_status
    reason = _signoff_escalation_reason(residual)
    led.set_state(design, "escalated", reason=reason)
    if conn is not None:
        import escalations
        escalations.open_escalation(
            conn, design=design, project_path=entry["project_path"],
            run_id=None, reason=reason,
            notes=json.dumps(residual, sort_keys=True))
        # P1-18 (2026-07-15): if this design has REVISITED a prior global signoff state
        # (a DRC<->timing ping-pong across check phases that check-local dead evidence
        # cannot see), surface a repair_cycle_nonconverged escalation so the operator
        # stops spending full-flow compute alternating between locally-successful repairs
        # that make no global progress.
        cycle_fp = _detect_repair_cycle(conn, entry["project_path"])
        if cycle_fp:
            escalations.open_escalation(
                conn, design=design, project_path=entry["project_path"],
                run_id=None, reason="repair_cycle_nonconverged", notes=cycle_fp)
    return "escalated"


def _signoff_escalation_reason(residual: dict) -> str:
    """Route a post-fix signoff residual to its honest escalation reason.

    A STUCK scan is NOT an exhausted catalog (2026-07-05 audit): 13 of 37
    catalog_exhausted escalations in the sky130 round were DRC scans that never
    finished (the documented big-die / KLayout-stuck pattern) where diagnose
    STOPs before ANY strategy runs — labeling them 'catalog exhausted' routed
    them to the tried-everything runbook and buried the real lead (die size vs
    deck scan bound; see failure-patterns.md "route_relief cleared route but
    DRC comes back stuck")."""
    if any(v == "stuck" for v in (residual or {}).values()):
        return "signoff_stuck_scan"
    return "catalog_exhausted"


def _localize_arm_sdc(dst: Path) -> None:
    """Repoint an A/B arm copy's config.mk SDC_FILE at its OWN constraints/constraint.sdc.
    The subject's config.mk pins SDC_FILE to an ABSOLUTE path in the ORIGINAL design dir,
    so without this the arm's flow (and any period_relax SDC edit) silently use the
    SUBJECT's SDC at the FAILING period — the relaxed clock has NO effect and a timing arm
    can never diverge (the 22f3e67 Fmax-pilot SDC-pinning bug, recurring in the A/B arm;
    2026-06-25). Mirrors fmax_search.clone_variant's repoint."""
    cfg = dst / "constraints" / "config.mk"
    sdc = (dst / "constraints" / "constraint.sdc").resolve()
    if not cfg.is_file() or not sdc.exists():
        return
    text = cfg.read_text(encoding="utf-8")
    new, n = re.subn(r"(?m)^(\s*(?:export\s+)?SDC_FILE\s*=).*$", rf"\g<1> {sdc}", text)
    if n == 0:
        new = text.rstrip("\n") + f"\nexport SDC_FILE = {sdc}\n"
    cfg.write_text(new, encoding="utf-8")


def _localize_arm_platform(dst: Path, platform: str) -> None:
    """Pin an A/B arm copy's config.mk PLATFORM to the TRIAL's platform (ab_key.platform).
    PLATFORM is ORFS **ground truth** -- run_orfs.sh/run_drc.sh build the design and pick the
    DRC deck from config.mk's PLATFORM, NOT the argument they are passed -- but `copytree`
    inherits the SUBJECT's config.mk PLATFORM verbatim. When the subject (or a reused arm
    dir) carries a PRIOR round's platform -- e.g. an asap7 arm-scratch dir reused as a
    nangate45 candidate's subject -- the arm runs the WRONG deck (KLayout `asap7.lydrc` on a
    nangate45 GDS) and HANGS at DRC (asap7 DRC is heavy), tail-blocking the whole wave
    (2026-07-01 sky130 round: 4 msrv32 antenna arms hung 32min@0%CPU). Idempotent regex
    repoint, mirroring _localize_arm_sdc; a no-op when there is no config.mk."""
    cfg = dst / "constraints" / "config.mk"
    if not cfg.is_file():
        return
    text = cfg.read_text(encoding="utf-8")
    new, n = re.subn(r"(?m)^(\s*(?:export\s+)?PLATFORM\s*=).*$", rf"\g<1> {platform}", text)
    if n == 0:
        new = text.rstrip("\n") + f"\nexport PLATFORM = {platform}\n"
    cfg.write_text(new, encoding="utf-8")


def _config_sha(dst: Path) -> str | None:
    """Semantic sha256 (12 hex) of an arm's baseline config.

    Arm-local absolute paths differ by construction, so hashing the raw file made
    equivalent A/B baselines look different. Hash parsed make knobs after replacing
    the arm root with a stable token; real constraint/config differences remain visible.
    """
    cfg = dst / "constraints" / "config.mk"
    if not cfg.is_file():
        return None
    knobs = _parse_mk_knobs(cfg.read_text(encoding="utf-8", errors="ignore"))
    root = str(dst.resolve())
    normalized = {key: value.replace(root, "<PROJECT>")
                  for key, value in knobs.items()}
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _structured_strategy_delta(source: Path, strategy: str) -> dict | None:
    """Return the latest trustworthy config delta for ``strategy`` on ``source``.

    Direct backend recoveries write bare make assignments, outside the removable
    diagnose auto-block. Their fix_log row is therefore the durable record of the
    pre-intervention baseline. Legacy value-only deltas cannot establish a control.
    """
    log = source / "reports" / "fix_log.jsonl"
    if not log.is_file():
        return None
    try:
        rows = log.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None
    for raw in reversed(rows):
        try:
            row = json.loads(raw)
            delta = json.loads(row.get("config_delta") or "{}")
        except (TypeError, ValueError):
            continue
        if row.get("strategy") != strategy or not isinstance(delta, dict) or not delta:
            continue
        if all(isinstance(change, dict)
               and "before" in change and "after" in change
               for change in delta.values()):
            if (strategy == "pin_perimeter_floor"
                    and not set(delta).issubset(
                        {"CORE_UTILIZATION", "DIE_AREA", "CORE_AREA"})):
                return None
            return delta
    return None


def _restore_structured_delta_before(dst: Path, delta: dict) -> bool:
    """Restore affected make knobs to a structured delta's ``before`` values.

    The copied subject must still match every recorded ``after`` value. A mismatch
    means stale or unrelated evidence, so restoration fails closed.
    """
    cfg = dst / "constraints" / "config.mk"
    if not cfg.is_file():
        return False
    current = _config_snapshot({"project_path": str(dst)})
    if any(current.get(key) != change.get("after")
           for key, change in delta.items()):
        return False
    affected = set(delta)
    kept = [line for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines()
            if _config_knob(line) not in affected]
    for key in sorted(affected):
        before = delta[key].get("before")
        if before is not None:
            kept.append(f"export {key} = {before}")
    cfg.write_text("\n".join(kept).rstrip("\n") + "\n", encoding="utf-8")
    restored = _config_snapshot({"project_path": str(dst)})
    return all(restored.get(key) == change.get("before")
               for key, change in delta.items())


def _apply_structured_delta_after(dst: Path, delta: dict) -> bool:
    """Replay the exact ``after`` side of a provenance-bound config delta."""
    cfg = dst / "constraints" / "config.mk"
    if not cfg.is_file() or not delta:
        return False
    current = _config_snapshot({"project_path": str(dst)})
    if any(current.get(key) != change.get("before")
           for key, change in delta.items()):
        return False
    affected = set(delta)
    kept = [line for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines()
            if _config_knob(line) not in affected]
    for key in sorted(affected):
        after = delta[key].get("after")
        if after is not None:
            kept.append(f"export {key} = {after}")
    cfg.write_text("\n".join(kept).rstrip("\n") + "\n", encoding="utf-8")
    applied = _config_snapshot({"project_path": str(dst)})
    return all(applied.get(key) == change.get("after")
               for key, change in delta.items())


def _reset_arm_config_baseline(dst: Path, *, source: Path | None = None,
                               strategy: str | None = None) -> str | None:
    """Reconstruct an A/B arm's PRE-RECIPE config baseline by stripping the r2g
    signoff-fix auto-block from its config.mk (P0-3, recipe-lifecycle audit 2026-07-14;
    failure-patterns #48).

    copytree materializes each arm from the SUBJECT project dir. When the subject is a
    previously-FIXED design, its config.mk already carries the fixer's auto-applied edits
    — density_relief/route_relief/antenna and every other `config_edits` strategy land in
    the '# >>> r2g signoff-fix (auto) >>>' marked block (diagnose_signoff_fix.apply_edits).
    Without this, BOTH arms inherit that post-repair config, so arm A is not a clean
    control and arm B's forced recipe may already be applied (_applied() no-ops) → the
    trial ties inconclusive and the causal reading of the verdict is lost. Stripping the
    block restores the human-authored baseline. Arm A measures it with zero fix
    iterations. Arm B may apply only the assigned recipe. Each arm regenerates
    its reports during the run. Returns the arm config's sha256 (12 hex) AFTER reset for
    the trial ledger, or None when there is no config.mk. Uses the CANONICAL block markers
    from diagnose_signoff_fix (scripts/reports on sys.path at module load) so the strip and
    the apply can never drift. NOTE: place/synth backend-abort relief writes BARE exports
    (not the marked block) via _apply_recipe_strategy; those subjects self-limit as A/B
    subjects (a place-fixed design no longer place-aborts) — see the audit doc."""
    cfg = dst / "constraints" / "config.mk"
    if not cfg.is_file():
        return None
    import diagnose_signoff_fix as _dsf     # scripts/reports on sys.path (module load)
    text = cfg.read_text(encoding="utf-8")
    out, skip = [], False
    for ln in text.splitlines():
        s = ln.strip()
        if s == _dsf.BLOCK_START:
            skip = True
            continue
        if s == _dsf.BLOCK_END:
            skip = False
            continue
        if not skip:
            out.append(ln)
    body = "\n".join(out).rstrip("\n")
    stripped = (body + "\n") if body else ""
    if stripped != text:
        cfg.write_text(stripped, encoding="utf-8")

    # PPL-0024's perimeter floor is a bare config rewrite, not an auto-block edit.
    # Reconstruct it from exact live evidence; otherwise arm A inherits treatment.
    if strategy == "pin_perimeter_floor":
        delta = _structured_strategy_delta(source or dst, strategy)
        if delta is None or not _restore_structured_delta_before(dst, delta):
            return None
    return _config_sha(dst)


_ARM_KNOB_RE = re.compile(r"(?:(override)\s+)?(?:export\s+)?([A-Za-z_]\w*)\s*([:+?]?=)\s*(.*)$")


def _arm_knob_digest(project_path: str | os.PathLike) -> tuple[str, int] | None:
    """(sha256[:12], knob_count) over an arm's FULL normalized config.mk knob set.

    This is the "what did this arm actually apply" fingerprint. Every strategy in
    the catalog applies through `config_edits` -- including antenna_diode_repair,
    whose edits are {SKIP_ANTENNA_REPAIR: 1, MAX_REPAIR_ANTENNAS_ITER_DRT: 10}
    (diagnose_signoff_fix._antenna_strategies) -- so a config fingerprint captures
    the intervention in full and no layout digest is needed.

    The WHOLE knob set is digested, not just the marked auto-block, so the few
    strategies that write BARE exports instead (pin_perimeter_floor and the
    place/synth relief that goes through _apply_recipe_strategy) are covered too.
    Both arms are reset to the same baseline at plan time
    (_reset_arm_config_baseline), so with an identical baseline any digest
    difference is the arms' own edits; a baseline that is NOT identical is
    contamination, which `_arm_baseline_divergence` already vetoes on its own.

    Comments and blank lines are dropped and knobs are sorted, so formatting or
    edit order cannot manufacture a difference. The arm's OWN directory path is
    normalized out of every value, because the arm dir name is unique per arm and
    per repeat: `_localize_arm_sdc` repoints SDC_FILE at the arm's own
    constraint.sdc, and VERILOG_FILES/VERILOG_INCLUDE_DIRS follow the copytree.
    Hashing those raw made every digest unique and _ab_no_contrast dead code --
    found by reading the digests of eight real arm dirs, where the two repeats of
    the SAME control arm, both with an empty fix block, hashed differently
    (f9e6972d2df5 vs d0c5670df51d).
    """
    cfg = Path(project_path) / "constraints" / "config.mk"
    if not cfg.is_file():
        return None
    knobs: dict[str, str] = {}
    overrides = set()
    for ln in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
        t = ln.strip()
        if not t or t.startswith("#"):
            continue
        m = _ARM_KNOB_RE.match(t)
        if not m:
            continue
        override, key, op, value = m.groups()
        if op == "?=" and key in knobs:
            continue
        # A same-value override can be the intervention (ASAP7 TECH_LEF).
        # Subsequent plain assignments cannot supersede it in GNU make.
        if override:
            overrides.add(key)
        elif key in overrides:
            continue
        knobs[key] = value.strip()
    _root = str(Path(project_path)).rstrip("/")
    canon = "\n".join(
        f"{'override ' if k in overrides else ''}{k}={knobs[k].replace(_root, '<ARM>') if _root else knobs[k]}"
        for k in sorted(knobs))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:12], len(knobs)


def _arm_layout_digest(project_path: str | os.PathLike) -> tuple[str, int] | None:
    """(sha256[:12], COMPONENTS) of the arm's final DEF -- "did the LAYOUT change".

    The knob digest answers "did the arm apply a different CONFIGURATION", which
    is complete only while every strategy lands in `config_edits`. A strategy
    that acts on the layout directly -- a targeted `repair_antennas -net`, a
    hook-driven insertion -- leaves both arms' knob sets identical, so a
    config-only fingerprint reads it as no contrast and `_ab_no_contrast` vetoes
    a trial that genuinely tested something. That is the shape of the antenna
    gap: on one apb_gpio layout `check_antennas -verbose` reports 0 net and 0 pin
    violations while the KLayout deck reports 16, so no config value can reach
    those nets and the repair has to name them.

    The DEF hash is usable as a contrast signal because two things were measured
    rather than assumed: the flow is DETERMINISTIC (one config, three runs, two
    different NUM_CORES, byte-identical DEF md5 fc4bd8bf9769 / COMPONENTS 1398),
    and the DEF is PATH-INDEPENDENT (those three runs lived in three different
    project directories and still hashed the same). So an identical DEF means the
    arms really did the same physical work, and a differing DEF means one of them
    changed the layout.

    None when no DEF exists -- an arm that never produced a layout is unknown,
    not identical.
    """
    root = Path(project_path or "")
    defs = sorted(root.glob("backend/RUN_*/results/6_final.def"),
                  key=lambda f: f.stat().st_mtime if f.exists() else 0,
                  reverse=True)
    if not defs:
        defs = sorted(root.glob("backend/RUN_*/6_final.def"), reverse=True)
    if not defs:
        return None
    try:
        data = defs[0].read_bytes()
    except OSError:
        return None
    m = re.search(rb"(?m)^COMPONENTS (\d+)", data)
    return hashlib.sha256(data).hexdigest()[:12], int(m.group(1)) if m else -1


def _ab_no_contrast(a_path: str, b_path: str,
                    arm_a_samples: list[dict | None] | None = None,
                    arm_b_samples: list[dict | None] | None = None) -> str | None:
    """Veto a decisive verdict whose two arms ended on the SAME configuration.

    An A/B trial is a comparison; if both arms ran byte-identical knobs there was
    no intervention to measure and the verdict describes flow jitter. The dominant
    shape is a subject drawn from fix history: ab_runner.plan_trial's Tier 2
    (`fixhist_platform`) resolves subjects straight out of fix_trajectories
    because "a recipe that SUCCEEDS clears the symptom, so Tier 1 is empty for
    exactly the recipes worth promoting" -- but a fix-history subject is already
    repaired, so arm B's fresh check reads clean, the fixer applies nothing, and
    both arms merely re-grade the same layout. antenna_diode_repair sits at
    94 trials / 0 promotions that way, 88 of them `fixhist_platform`, with the two
    arms' judgeable metrics identical in all 94.

    Identical knobs alone are NOT enough to call a trial void: contrast can live
    outside config.mk. A synth backend-abort pair is the counter-example -- arm A
    memcap-aborts at synth and arm B clears it, so the arms manifestly differ even
    where the recorded configs do not (the recovery knob is written by
    _apply_recipe_strategy at arm execution, and a flows-free replay may not show
    it). So the veto needs BOTH halves: the configs match AND the arms' judgeable
    results match. That conjunction also removes the reason outcome_score could
    not be used on its own -- it is a coarse stage-ladder reward that two
    genuinely different clean arms share, so here it only corroborates an already
    identical configuration.

    Complements `_arm_baseline_divergence`, which compares the region OUTSIDE the
    fix auto-block for contamination; this compares the full knob set for absence
    of any difference at all. Same semantics as the other vetoes: force
    `inconclusive`, never promote and never demote -- the trial is void, not
    decisive. A missing config.mk on either side returns None (unknown is not
    evidence of sameness).
    """
    a, b = _arm_knob_digest(a_path), _arm_knob_digest(b_path)
    if a is None or b is None or a[0] != b[0]:
        return None
    # The layout is the second half of "what did this arm apply". A strategy that
    # acts outside config.mk leaves the knob sets identical, so without this a
    # genuinely differing pair reads as no contrast. Unknown (no DEF on either
    # side) is not evidence of sameness, so it falls through to the result check.
    la, lb = _arm_layout_digest(a_path), _arm_layout_digest(b_path)
    if la is not None and lb is not None and la[0] != lb[0]:
        return None
    if arm_a_samples is None or arm_b_samples is None:
        return f"no_contrast:knobs_identical:{a[1]}"
    sa = [x for x in arm_a_samples if x]
    sb = [x for x in arm_b_samples if x]
    if not sa or not sb:
        return None
    fields = ("is_success", "fix_iters", "outcome_score", "judged_on")
    key = lambda ss: sorted(tuple(x.get(f) for f in fields) for x in ss)
    if key(sa) != key(sb):
        return None                  # the arms diverged somewhere config cannot see
    return f"no_contrast:knobs_and_results_identical:{a[1]}"


BACKEND_ABORT_ARM_CHECKS = ("synth", "place", "route")


def _ab_control_intervened(arm_a_samples: list[dict | None],
                           arm_check: str | None = None) -> str | None:
    """Veto a decisive verdict whose CONTROL arm performed repair work.

    SIGNOFF arms only. A signoff arm A is launched with `--max-iters 0` (see
    _run_fix): it runs the fresh check and applies no recipe, so it is a
    measurement-only baseline, and a sample reporting a truthy `fix_iters` is
    positive evidence that the control repaired something. A win or loss measured
    against a TREATED control is not a statement about the recipe -- it is a
    comparison of two treatments.

    BACKEND-ABORT arms (synth/place/route, routed through
    _process_backend_ab_arm) are exempt: they apply their recipe via
    _apply_recipe_strategy and never enter the fix loop at all, so `--max-iters 0`
    does not govern them and `fix_iters` is a property of the ingested run --
    an earlier in-loop fix on that project -- rather than of this arm's action.
    Applying the veto there vetoed a legitimate synth win whose arms differ in
    the stage log (arm A memcap-aborts, arm B clears), which is how this scope
    was found.

    Measured on the shipped store (2026-10-12): 9 of 444 trials have a control
    arm reporting fix_iters>=1, 8 of them `antenna_diode_repair` -- the same
    strategy that holds 53 `resolved` fix trajectories and 0 promotions.

    Deliberately keyed on the PRESENCE of iterations, never their absence. An
    absent `fix_iters` is ambiguous: a config-edit strategy lands its change in
    config.mk before the flow and never enters the fix loop, so it legitimately
    reports no iterations. `density_relief` shows BOTH shapes across its 122
    trials (15 with iterations, 106 without), which is why "arm B reported no
    iterations" cannot stand in for "arm B did not intervene". The honest
    contrast check needs a per-arm applied-change digest, which the trial
    ledger does not yet carry; until it does, this veto covers only the half
    that is decidable from the evidence on hand.

    Returns a veto reason string, or None when the control stayed a control.
    """
    if arm_check in BACKEND_ABORT_ARM_CHECKS:
        return None
    for s in arm_a_samples or ():
        if s and s.get("fix_iters"):
            return "control_intervened"
    return None


# The shell writes an iteration even when the reflow failed or the accepted
# bundle was restored. Only measured, retained interventions can be credited.
_NO_GAIN_TREATMENTS = ("no_improvement", "antenna_nonconverged")
_RETAINED_TREATMENTS = ("cleared", "applied", *_NO_GAIN_TREATMENTS)


def _ab_treatment_unverified(arm_b_entries: list[dict], strategy: str | None,
                             arm_check: str | None = None, *, win: bool = False) -> str | None:
    """Require the exact candidate in this execution of every signoff B repeat."""
    invalid, win_veto = _ab_treatment_vetoes(arm_b_entries, strategy, arm_check)
    return invalid or (win_veto if win else None)


def _ab_treatment_vetoes(arm_b_entries: list[dict], strategy: str | None,
                          arm_check: str | None) -> tuple[str | None, str | None]:
    """Return (invalid comparison, win-only veto) after checking every repeat.

    A measured, retained change can be negative evidence even if the session
    regressed. Never let that hide missing evidence from a later repeat.
    """
    if arm_check in BACKEND_ABORT_ARM_CHECKS:
        return None, None
    win_veto = None
    for e in arm_b_entries:
        design, sid = e.get("design"), e.get("ab_fix_session_id")
        missing = f"treatment_log_missing:{design}"
        if not sid or not design or not strategy:
            return missing, None
        error = e.get("ab_session_error")
        if error == "regression":
            win_veto = win_veto or f"treatment_session_regression:{design}"
        elif error:
            return f"treatment_session_{error}:{design}", None
        actions = []
        seen = False
        try:
            with (Path(e["project_path"]) / "reports" / "fix_log.jsonl").open(encoding="utf-8") as log:
                for line in log:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("fix_session_id") != sid:
                        continue
                    seen = True
                    if row.get("ab_arm") != design or row.get("ab_treatment") != strategy:
                        return missing, None
                    if row.get("strategy") == "none" and str(row.get("verdict")).startswith("stop_"):
                        continue
                    if row.get("strategy") != strategy:
                        return f"treatment_unrelated:{design}:{row.get('strategy')}", None
                    actions.append(row)
        except (OSError, ValueError, KeyError, TypeError):
            return missing, None
        if not seen:
            return missing, None
        if any(r.get("verdict") == "regression" or r.get("global_regressions") for r in actions):
            return f"treatment_rollback:{design}", None
        if not actions or any(r.get("verdict") not in _RETAINED_TREATMENTS for r in actions):
            return f"treatment_missing:{design}", None
        if all(r["verdict"] in _NO_GAIN_TREATMENTS for r in actions):
            win_veto = win_veto or f"treatment_no_gain:{design}"
    return None, win_veto


def _ab_complete_batch(entries: list[dict]) -> bool:
    """Require one A and one B for every planned repeat, even after restart."""
    k = entries[0]["ab_batch_repeats"]
    return (len(entries) == 2 * k and all(e.get("ab_batch_repeats") == k for e in entries)
            and {(e["arm"], e["repeat"]) for e in entries}
            == {(arm, r) for arm in ("A", "B") for r in range(k)})


def _ab_treatment_streak(conn, key: dict, generation: int | None) -> list[str]:
    """Recent treatment vetoes, newest first, across ledgers sharing this store.

    One row per judged subject, regardless of repeats. Only a valid comparison
    breaks the streak. A win-only restriction on a genuine tie is not a veto.
    Legacy records without a generation stamp cannot be assigned to this scope.
    """
    if conn is None:
        return []
    rows = conn.execute(
        "SELECT verdict, metrics_json FROM ab_trials WHERE symptom_id=? AND "
        "design_class=? AND platform=? AND strategy=? ORDER BY trial_id DESC",
        (key["symptom_id"], key["design_class"], key["platform"], key["strategy"]))
    streak = []
    for verdict, raw in rows:
        try:
            m = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(m, dict) or "recipe_generation" not in m or m["recipe_generation"] != generation:
            continue
        reason = str(m.get("veto") or m.get("reason") or "")
        if verdict == "inconclusive" and reason.startswith("treatment_"):
            streak.append(reason)
            if len(streak) >= _AB_TREATMENT_VETO_LIMIT:
                break
        elif (verdict in ("win", "loss", "inconclusive") and not m.get("veto")
              and m.get("provenance_complete") and not (verdict == "win" and m.get("win_veto"))):
            break
    return streak


def _ab_coverage_gap(conn, key: dict) -> bool:
    """True if an A/B trial for this candidate cannot produce a decisive verdict and so
    must NOT be planned (2026-06-24 audit, bugs #1/#2). Two cases: (1) the strategy
    applies no real edit (_NONDIVERGENT_STRATEGIES) so its arms are byte-identical;
    (2) the candidate has already accrued >= AB_INCONCLUSIVE_MAX inconclusive trials
    with ZERO decisive (win/loss) verdicts — the harness cannot differentiate it on the
    available subjects, so re-planning only burns compute. Neither case demotes the
    recipe (inconclusive is non-terminal); the caller surfaces an escalation instead.

    Only JUDGE-V2 inconclusives count toward the cap (2026-07-04): pre-v2 trials
    judged DRC/LVS signoff arms on the whole-run is_success, which ties whenever an
    UNRELATED residual keeps both arms non-clean — 193/228 trials inconclusive,
    38 candidates capped dead with the judge blind to the very symptom under test.
    Those verdicts prove nothing about the candidate under the v2 symptom-target
    judge, so they must not permanently bar it; decisive verdicts count from any era."""
    if key.get("strategy") in _NONDIVERGENT_STRATEGIES:
        return True
    if conn is None:
        return False
    try:
        rows = conn.execute(
            "SELECT verdict, metrics_json FROM ab_trials WHERE symptom_id=? AND "
            "design_class=? AND platform=? AND strategy=?",
            (key["symptom_id"], key["design_class"], key["platform"],
             key["strategy"])).fetchall()
    except Exception:
        return False
    incon_v2 = decisive = 0
    for v, mj in rows:
        if v in ("win", "loss"):
            decisive += 1
        elif v == "inconclusive":
            try:
                m = json.loads(mj) or {}
                jv = int(m.get("judge_version") or 1)
            except (TypeError, ValueError, AttributeError):
                m, jv = {}, 1
            # A treatment veto tells us about this attempt on this subject.
            # It cannot establish that the recipe ties on eligible designs.
            if str(m.get("veto") or m.get("reason") or "").startswith("treatment_"):
                continue
            # A v2 timing/DRC inconclusive was judged on reaching ZERO; the v3 reduction
            # judge can decide such a trial, so (like pre-v2 ones) it does not count
            # toward the cap. Every other check's v2 verdict means the same under v3.
            target_check = ((m.get("target") or {}).get("check")
                            if isinstance(m.get("target"), dict) else None)
            reduction_blind = jv == 2 and (key["strategy"] in _TIMING_STRATEGIES
                                           or target_check == "drc")
            if jv >= 2 and not reduction_blind:
                incon_v2 += 1
    return decisive == 0 and incon_v2 >= AB_INCONCLUSIVE_MAX


def _arm_awaiting_judge(led: Ledger, design: str) -> bool:
    """True iff an arm entry already exists in a TERMINAL state (clean/escalated/abandoned)
    but is NOT yet judged -- it ran and is waiting for its pair's verdict.

    plan_arms_for_candidates must NOT re-add (reset to 'pending') such an arm: led.add
    defaults state='pending' and drops `judged`, so a re-plan would knock the arm back to
    un-run BEFORE judge_finished_trials records the trial. Since the judge only fires when
    BOTH arms of a pair are terminal+unjudged at the SAME moment, resetting one arm each plan
    cycle means a complete A+B pair is never simultaneously terminal -> the candidate never
    promotes (the 2026-06-30 asap7 closure loop: ab_trials_asap7=0, arms cycling
    plan->clean->re-plan->clean). A *judged* terminal arm is NOT awaiting judging, so it is
    re-planned normally (a NEW trial; the 2026-06-27 Pattern-15 re-judge path is unchanged).
    See references/failure-patterns.md "A/B re-plan resets clean arms before judge"."""
    e = led.get(design)
    return bool(e and e.get("state") in ("clean", "escalated", "abandoned")
                and not e.get("judged"))


def _ledger_round_platform(led: "Ledger") -> str | None:
    """The dominant platform of the ledger's NON-arm (base design) entries -- i.e. THIS
    round's platform. A campaign is scoped to ONE platform (hard rule: "one platform per
    round"), so ab-drain should only validate candidates FOR that platform. Validating a
    cross-platform candidate (an asap7 candidate during a sky130 round) plans A/B arms that
    run the WRONG platform's signoff -- slow asap7.lydrc DRC that can NEVER promote (asap7 is
    not DRC-clean-able) -- and stalls the wave for HOURS (2026-07-01 FINDING #3: wave 1 wedged
    6h+ on asap7 arms). Returns None when the round platform is indeterminate (mixed / empty
    ledger) so scoping is SKIPPED -- fail-open, never wrongly starve a legitimate candidate."""
    from collections import Counter
    plats: Counter = Counter()
    for e in led.entries():
        if e.get("kind") == "ab_arm":          # arm entries may carry other platforms
            continue
        p = e.get("platform")
        if p:
            plats[p] += 1
    if not plats:
        return None
    top, n = plats.most_common(1)[0]
    # Require a clear majority so a genuinely mixed ledger is NOT mis-scoped (fail-open).
    return top if n >= 0.6 * sum(plats.values()) else None


def _ledger_round_subject_paths(led: "Ledger") -> set[str]:
    """Return the normal project roots this ledger explicitly owns.

    A/B planning consults a long-lived knowledge database, which may contain
    valid-looking paths from past campaigns.  Those paths are evidence, not
    permission to execute.  Only normal entries registered in the current
    ledger are legal A/B subjects; an empty set intentionally fails closed.
    """
    subjects: set[str] = set()
    for entry in led.entries():
        if entry.get("kind", "normal") != "normal":
            continue
        project_path = entry.get("project_path")
        if not project_path:
            continue
        try:
            path = Path(project_path)
            if path.is_dir():
                subjects.add(str(path.resolve()))
        except OSError:
            continue
    return subjects


def plan_arms_for_candidates(led: Ledger, conn, *, n_ab_designs: int = 2,
                             repeats: int | None = None) -> int:
    """For every pending candidate recipe, plan an A/B trial and append its arm
    entries to the ledger (the SAME loop — or ab_drain — executes them). Returns
    the number of arm entries appended. Idempotent on the arm dirs (skips a dst
    that already exists).

    Win 2: each arm side is replicated `repeats` times (default R2G_AB_REPEATS,
    k=2) so the verdict is taken over a lower-confidence bound, not a single lucky
    run. Repeat dirs are <design>_ab{arm}_{strat8}_{r}; they share the arm field
    so judge_finished_trials aggregates them per arm."""
    import ab_runner
    import recipe_lifecycle
    k = repeats if repeats is not None else ab_runner.ab_repeats()
    appended = 0
    # Platform-scope the drain to THIS round's platform (2026-07-01 FINDING #3). Deriving it
    # from the ledger (not a flag) covers every caller -- run / ab_drain / ab_enqueue -- with
    # one change and no arg-threading. None -> indeterminate -> scope disabled (fail-open).
    from collections import Counter as _Counter
    round_platform = _ledger_round_platform(led)
    round_subject_paths = _ledger_round_subject_paths(led)
    # Index once per drain. Only the B-side first repeat carries the subject's
    # consecutive veto count. This survives a restart without counting repeats
    # as independent trials or carrying exclusions into another campaign.
    vetoes, unfinished = {}, {}
    for e in led.entries():
        if e.get("kind") != "ab_arm" or not e.get("ab_key"):
            continue
        scope = (tuple(sorted(e["ab_key"].items())), e.get("recipe_generation"))
        if not e.get("judged") and e.get("ab_subject_path") and e.get("ab_batch_repeats"):
            unfinished.setdefault((scope, e["ab_subject_path"]), []).append(e)
        if (e.get("arm") == "B" and e.get("repeat") == 0
                and e.get("ab_subject_path") and e.get("treatment_veto_streak")):
            vetoes.setdefault(scope, {})[e["ab_subject_path"]] = e["treatment_veto_streak"]
    outstanding = set()
    for (scope, _), entries in unfinished.items():
        # Planning and marking judged both append one arm at a time. After a
        # crash, a partial cohort must neither block the key forever nor mix
        # terminal evidence with a newly planned arm.
        if _ab_complete_batch(entries) or any(e["state"] in TRANSIENT_STATES for e in entries):
            outstanding.add(scope)
            continue
        for e in entries:
            state = "abandoned" if e["state"] == "pending" else e["state"]
            led.set_state(e["design"], state, judged=True, ab_cancelled="incomplete_batch")
    _skipped_offplatform: _Counter = _Counter()
    # Self-heal: park pre-filter NONDIVERGENT candidate rows (guaranteed-inconclusive
    # arms) out of the work queue so they stop being re-skipped every drain — the
    # enqueue filter refuses new ones, this converges stores that predate it.
    if conn is not None:
        try:
            parked = recipe_lifecycle.park_nondivergent(conn)
            if parked:
                print(f"[loop] A/B parked {parked} non-divergent candidate(s) "
                      f"(no real edit -> arms cannot diverge)")
        except Exception:                       # healing must never break the drain
            pass
        try:
            # RMD-HO-P1-02: rows an earlier build let in from another pipeline
            # stage (rtl-acquire's acquire_exclude) leave the signoff queue here.
            foreign = recipe_lifecycle.park_foreign_domain(conn)
            if foreign:
                print(f"[loop] A/B parked {foreign} foreign-domain candidate(s) "
                      f"(owned by another pipeline stage -> no signoff handler)")
        except Exception:                       # healing must never break the drain
            pass
    for key in recipe_lifecycle.pending_candidates(conn):
        # Off-platform skip: a candidate for a DIFFERENT platform than this round plans arms
        # that run the wrong platform's signoff (asap7 arms on a sky130 round: slow asap7.lydrc
        # DRC that can NEVER promote) and wedges the wave. Leave it 'candidate' (validated when
        # a round on ITS platform runs); do NOT escalate/demote -- it is healthy, just not now.
        if round_platform and key.get("platform") and key["platform"] != round_platform:
            _skipped_offplatform[key["platform"]] += 1
            continue
        # No-op guard (P0-6, 2026-07-15): a candidate whose strategy has NO application
        # path (not a catalog/backend strategy AND never produced a real fix_event) can
        # only make byte-identical arms — every trial a guaranteed-inconclusive no-op.
        # PARK it (non-terminal) so it leaves the work queue instead of burning a full
        # signoff per drain forever; never plan or escalate it as a coverage gap.
        if key.get("strategy") in _FIXED_RECOVERY_STRATEGIES:
            # A fixed recovery rule (CTS abort) is never A/B-tested: no arm runner, recovery disabled in arms.
            print(f"[loop] A/B candidate PARKED (fixed recovery rule, not A/B-learnable): "
                  f"{key['strategy']} symptom={key['symptom_id']} "
                  f"{key['design_class']}/{key['platform']}")
            try:
                _park_provenance = "fixed_recovery_rule"          # park bookkeeping, not an escalation
                recipe_lifecycle.park(conn, reason=_park_provenance, **key)
            except Exception:                       # parking must never break the drain
                pass
            continue
        if not _known_apply_strategy(conn, key.get("strategy")):
            print(f"[loop] A/B candidate PARKED (no application path): "
                  f"{key['strategy']} symptom={key['symptom_id']} "
                  f"{key['design_class']}/{key['platform']}")
            _park_provenance = "nondivergent_unknown_strategy"   # park bookkeeping, not an escalation
            try:
                recipe_lifecycle.park(conn, reason=_park_provenance, **key)
            except Exception:                       # parking must never break the drain
                pass
            continue
        # Coverage guard (2026-06-24 audit, bugs #1/#2): never plan a trial whose arms
        # CANNOT diverge — a no-op strategy (lvs_resolve_unknown), or a candidate that has
        # already accrued AB_INCONCLUSIVE_MAX inconclusive trials with ZERO decisive
        # verdicts (the harness/subjects cannot differentiate it). Planning it only burns
        # a full multi-hour signoff per repeat for a guaranteed-inconclusive verdict (the
        # period_relax stall). Skip + surface an idempotent escalation; NEVER demote
        # (inconclusive is non-terminal — a later corpus change can make it learnable).
        if _ab_coverage_gap(conn, key):
            print(f"[loop] A/B candidate skipped (coverage gap): {key['strategy']} "
                  f"symptom={key['symptom_id']} {key['design_class']}/{key['platform']}")
            if conn is not None:
                try:
                    import escalations
                    escalations.open_escalation(
                        conn, design=f"recipe:{key['strategy']}:{key['symptom_id']}",
                        project_path="", run_id=None, reason="ab_coverage_gap",
                        symptom_id=key["symptom_id"],
                        notes=json.dumps(key, sort_keys=True))
                except Exception:               # surfacing must never break the drain
                    pass
            continue
        _rgen = _recipe_generation(conn, key)
        scope = (tuple(sorted(key.items())), _rgen)
        prior = vetoes.get(scope, {})
        try:
            check = _symptom_check(conn, key.get("symptom_id"), key.get("strategy"))
            batch_size = n_ab_designs
            if check not in BACKEND_ABORT_ARM_CHECKS:
                streak = _ab_treatment_streak(conn, key, _rgen)
                remaining = _AB_TREATMENT_VETO_LIMIT - len(streak)
                if remaining <= 0:
                    import escalations
                    design = (f"recipe:{key['strategy']}:{key['symptom_id']}:"
                              f"{key['design_class']}:{key['platform']}:gen{_rgen}")
                    print(f"[loop] A/B ab_treatment_ineligible: {design} ({len(streak)} vetoes)")
                    escalations.open_escalation(
                        conn, design=design, project_path="", run_id=None,
                        reason="ab_treatment_ineligible", symptom_id=key["symptom_id"],
                        notes=json.dumps({**key, "recipe_generation": _rgen,
                                          "treatment_vetoes": streak}, sort_keys=True))
                    continue
                # A restart may find an unfinished batch. Finish those arms
                # before assigning new subjects against the same budget.
                if scope in outstanding:
                    continue
                batch_size = min(batch_size, remaining)
            if batch_size <= 0:
                continue
            fresh = round_subject_paths.difference(prior)
            trial = ab_runner.plan_trial(
                conn, **key, n_designs=batch_size, allowed_project_paths=fresh)
            if trial is None and prior:
                retry = {path for path, count in prior.items()
                         if count < _AB_SUBJECT_VETO_LIMIT and path in round_subject_paths}
                if retry:
                    trial = ab_runner.plan_trial(
                        conn, **key, n_designs=batch_size, allowed_project_paths=fresh | retry,
                        retry_project_paths=retry)
        except Exception as exc:
            # plan_trial can raise TRANSIENTLY (a read racing the campaign's concurrent
            # heuristics.json/ingest writes — observed as an intermittent KeyError). ISOLATE
            # it: a single crashing candidate must NOT abort the whole planning loop and
            # strand every candidate AFTER it. `synth_memory_relax` (last of 33 pending
            # candidates) sat at 0 trials for hours this way — any transient crash earlier in
            # the list blocked it every drain (2026-06-28 audit). Skip + log; the candidate
            # stays 'candidate' and re-plans on the next drain. NEVER demote (non-terminal).
            print(f"[loop] A/B candidate plan_trial errored (skipped, retries next drain): "
                  f"{key['strategy']} symptom={key['symptom_id']} "
                  f"{key['design_class']}/{key['platform']}: {type(exc).__name__}: {exc}")
            continue
        if trial is None:
            # Gate B is unreachable for this candidate: fewer than n_ab_designs
            # resolvable on-disk subjects, so plan_trial returns None on EVERY drain
            # and the candidate would linger forever, silently (2026-06-23 audit,
            # bug #8). Do NOT demote it (demotion is terminal — diff_and_enqueue
            # won't re-enqueue a symptom that already has a recipe_status row), and
            # do NOT fabricate a 2nd subject (honesty: a 2-design trial is genuinely
            # impossible). Leave it 'candidate' so a later drain auto-retries when
            # the corpus regrows, but SURFACE it: log + an idempotent escalation so a
            # genuinely-good but unvalidatable recipe is visible to the operator.
            print(f"[loop] A/B candidate unvalidatable (insufficient subjects): "
                  f"{key['strategy']} symptom={key['symptom_id']} "
                  f"{key['design_class']}/{key['platform']}")
            if conn is not None:
                try:
                    import escalations
                    escalations.open_escalation(
                        conn, design=f"recipe:{key['strategy']}:{key['symptom_id']}",
                        project_path="", run_id=None,
                        reason="unvalidatable_insufficient_subjects",
                        symptom_id=key["symptom_id"],
                        notes=json.dumps(key, sort_keys=True))
                except Exception:               # surfacing must never break the drain
                    pass
            continue
        strat8 = key["strategy"][:8]
        # Per-trial discriminator (2026-07-16 issue 7): subject+arm+strat8+repeat
        # alone COLLIDED across candidates sharing a subject and strategy but
        # differing in symptom (or class/platform) — the second plan's led.add
        # merged onto the first's arm entries, overwriting ab_key and silently
        # dropping the first candidate's experiment. A short hash of the FULL
        # recipe key makes each trial's arm dirs unique. UPPERCASE hex on purpose:
        # a lowercase digest could embed "_ab" after a strat8 ending in "_a",
        # corrupting every `_ab`-suffix parse (subject stripping, judge grouping).
        trial_h6 = hashlib.sha1(
            "|".join([key["symptom_id"], key["design_class"], key["platform"],
                      key["strategy"]]).encode("utf-8")).hexdigest()[:6].upper()
        for d in trial["designs"]:
            src = Path(d["project_path"])
            d_recipe_delta = (_structured_strategy_delta(src, key["strategy"])
                              if key["strategy"] == "pin_perimeter_floor" else None)
            # For a PLACE arm, carry the SUBJECT's PPL-0024 required die perimeter: the arm
            # copy excludes the subject's backend, so arm B cannot re-read the placer message
            # itself. None for FLW-0024/other place aborts -> arm B falls back to the util
            # lever. This is what lets arm B size a perimeter-meeting die where the arm-A
            # control aborts -> a DECISIVE place verdict instead of a both-abort tie (2026-06-27).
            d_pin_target = (_ppl0024_required_perimeter(d["project_path"])
                            if check == "place" else None)
            for arm in ("A", "B"):
                for r in range(k):
                    dst = src.parent / f"{src.name}_ab{arm}_{strat8}{trial_h6}_{r}"
                    if not src.is_dir() and not dst.is_dir():
                        # A subject with no dir on disk (wiped round) and no
                        # already-materialized arm copy must NOT become a ledger
                        # arm: the copytree below would silently no-op and the
                        # ghost arm then flows against a nonexistent project every
                        # drain -> place_arm_incomplete forever, candidate starved
                        # (2026-07-03). plan_trial Tier 1 now isdir-filters
                        # subjects; this is defense-in-depth for stale plans.
                        print(f"[loop] A/B subject dir missing on disk, "
                              f"arm skipped: {dst.name}")
                        continue
                    if src.is_dir() and not dst.exists():
                        # CRITICAL (2026-06-23 audit, bug #1): exclude reports/ too,
                        # not just backend/+*.gds. A signoff arm's SUBJECT is a
                        # previously-FIXED CLEAN project, so its reports/drc.json,
                        # lvs.json, fix_log.jsonl are clean. If copied in, process_one
                        # reads the stale-clean verdict (_signoff_status) and
                        # short-circuits to _mark_clean BEFORE _run_fix ever runs — so
                        # arm A never measures the baseline, arm B never tries
                        # its assigned treatment, and NO
                        # nangate45 signoff recipe could ever earn a real win. A fresh
                        # arm must start with no inherited verdict and recompute its own
                        # signoff (the route arm reseeds reports/route.json itself).
                        # Also exclude the signoff STAGE dirs (lvs/drc/rcx), not just
                        # reports/: a fresh arm must not inherit the SUBJECT's stale
                        # lvs/6_lvs.lvsdb / drc artifacts. A DRC-only fix (e.g. antenna) never
                        # re-runs run_lvs, so without this extract_lvs reads the copied stale
                        # lvsdb and records lvs=clean for asap7 instead of the honest skipped
                        # (the 2026-06-30 arm lvs residual). The arm re-runs its own signoff.
                        shutil.copytree(src, dst,
                                        ignore=shutil.ignore_patterns(
                                            "backend", "*.gds", "reports",
                                            "lvs", "drc", "rcx"))
                        # Repoint SDC_FILE at the arm's OWN constraint.sdc so its flow (and
                        # period_relax's SDC edit) actually take effect, not the subject's
                        # failing-period SDC (2026-06-25 SDC-pinning fix).
                        _localize_arm_sdc(dst)
                        # P0-3 (recipe-lifecycle audit 2026-07-14, failure-patterns #48):
                        # strip the subject's r2g signoff-fix auto-block so BOTH arms start
                        # from the human-authored PRE-recipe baseline. Otherwise a
                        # previously-fixed subject makes arm A a treated (not control) arm
                        # and arm B's forced recipe a no-op, collapsing the trial to an
                        # uninformative tie. Each arm re-derives its own edits at fix time.
                        _reset_sha = _reset_arm_config_baseline(
                            dst, source=src, strategy=key["strategy"])
                        if key["strategy"] == "pin_perimeter_floor" and not _reset_sha:
                            # A perimeter-fixed subject cannot be a causal control unless
                            # its exact pre-fix values are recoverable. Remove the unused
                            # materialization so a later corrected fix_log can be retried.
                            print(f"[loop] A/B arm skipped (missing/stale pre-recipe "
                                  f"config evidence): {dst.name}")
                            shutil.rmtree(dst)
                            continue
                    # Pin the arm's config.mk PLATFORM to the TRIAL's platform on EVERY plan
                    # (idempotent, guarded on dst.is_dir() so it also corrects an ALREADY-
                    # materialized arm whose config.mk carries a stale prior-round PLATFORM).
                    # Without this the arm runs the wrong DRC deck and HANGS (asap7.lydrc on a
                    # nangate45 GDS), tail-blocking the wave (2026-07-01 sky130 round).
                    if dst.is_dir():
                        _localize_arm_platform(dst, key["platform"])
                    # Do NOT re-add an arm that already ran and is terminal+UNJUDGED: it is
                    # awaiting its pair's verdict, and led.add would reset it to 'pending'
                    # (dropping judged), knocking it back to un-run BEFORE judge_finished_trials
                    # records the trial -> a complete A+B pair is never both-terminal at one
                    # judge moment -> the candidate never promotes (the 2026-06-30 asap7 closure
                    # loop). Leave it for the judge. (A judged terminal arm is re-planned
                    # normally -- a fresh trial; Pattern 15.)
                    if _arm_awaiting_judge(led, dst.name):
                        continue
                    arm_entry = {"design": dst.name, "project_path": str(dst),
                                 "platform": key["platform"], "kind": "ab_arm",
                                 "arm": arm, "strategy": key["strategy"], "repeat": r,
                                 "check": check,
                                 "ab_key": key, "match_level": trial["match_level"]}
                    # P0-3 auditability: the arm's baseline (auto-block-stripped) config
                    # sha, so a trial's provenance shows both arms started from the same
                    # pre-recipe baseline (the audit's baseline_config_hash recommendation).
                    _cfg_sha = _config_sha(dst)
                    if _cfg_sha:
                        arm_entry["baseline_config_sha"] = _cfg_sha
                    # P1-15 (2026-07-15): stamp the recipe generation the arm was planned
                    # under, so a trial whose recipe was RE-LEARNED (changed) between
                    # planning and judging can be detected as stale and cancelled rather
                    # than judged against a moved target.
                    if check not in BACKEND_ABORT_ARM_CHECKS:
                        subject = str(src.resolve())
                        arm_entry.update(ab_subject_path=subject, ab_batch_repeats=k)
                        if arm == "B" and r == 0:
                            arm_entry["treatment_veto_streak"] = prior.get(subject, 0)
                    arm_entry["recipe_generation"] = _rgen
                    # 2026-07-16 issue 6: the lifecycle status_version at plan time.
                    # generation never moves on promote/demote, so this is the stamp
                    # that lets the judge see a demotion land mid-trial and cancel
                    # rather than let stale evidence re-promote a withdrawn recipe.
                    _rsv = _recipe_status_version(conn, key)
                    if _rsv is not None:
                        arm_entry["recipe_status_version"] = _rsv
                    if d_pin_target:
                        arm_entry["pin_perimeter_target"] = d_pin_target
                    if d_recipe_delta:
                        arm_entry["recipe_config_delta"] = d_recipe_delta
                    led.add(arm_entry)
                    appended += 1
    if _skipped_offplatform:                    # no silent caps: report the scope
        print(f"[loop] A/B platform-scope (round={round_platform}): skipped "
              f"{sum(_skipped_offplatform.values())} off-platform candidate(s) "
              f"{dict(_skipped_offplatform)} -- validated in their own platform's round")
    return appended


def learn_cycle(led: Ledger, conn, *, prev_heur: dict | None,
                n_ab_designs: int = 2) -> dict:
    """learn -> diff -> enqueue candidates -> plan A/B trials -> append arm
    entries to the ledger (the SAME loop executes them)."""
    import recipe_lifecycle
    heur = _learn()
    # diff_and_enqueue here is idempotent with learn()'s own enqueue (Gate A):
    # whichever ran first inserts the candidate rows; the second is a no-op.
    recipe_lifecycle.diff_and_enqueue(conn, heur, prev=prev_heur)
    plan_arms_for_candidates(led, conn, n_ab_designs=n_ab_designs)
    return heur


def _ondisk_timing(project_path: str) -> tuple[str | None, float | None]:
    """The arm's ON-DISK timing verdict — (timing_check.json tier, ppa.json setup_wns) —
    a fallback for _arm_metric when the runs row missed the timing signal (a --check
    timing reflow can ingest a ppa.json without finish timing). Best-effort; any read
    failure yields None for that component."""
    proj = Path(project_path)
    tier = wns = None
    try:
        tier = json.loads(
            (proj / "reports" / "timing_check.json").read_text()).get("tier")
    except Exception:
        pass
    try:
        ppa = json.loads((proj / "reports" / "ppa.json").read_text())
        wns = ((ppa.get("summary") or {}).get("timing") or {}).get("setup_wns")
        wns = float(wns) if wns is not None else None
    except Exception:
        pass
    return tier, wns


def _timing_violation(r: dict, project_path: str) -> float | None:
    """Setup-violation magnitude of a timing arm for judge v3: -TNS in ns (0 when timing
    is met). Only for a run whose flow COMPLETED -- an aborted arm has no comparable
    timing. TNS comes from the runs row, else the arm's ppa.json; a met run without a
    recorded TNS reads 0; anything else unmeasurable reads None (pass/fail judge).
    Unit: the platform's STA unit (ps on asap7, ns elsewhere). The judge only uses the
    ratio of the two arms of one trial, which share a platform, so the unit cancels."""
    if r.get("orfs_status") not in ("pass", "complete"):
        return None
    tns = r.get("tns_ns")
    if tns is None:
        try:
            ppa = json.loads((Path(project_path) / "reports" / "ppa.json").read_text())
            tns = ((ppa.get("summary") or {}).get("timing") or {}).get("setup_tns")
        except Exception:
            tns = None
    try:
        tns = float(tns) if tns is not None else None
    except (TypeError, ValueError):
        tns = None
    if tns is not None and tns == tns:
        return max(0.0, -tns)
    wns = r.get("wns_ns")
    if r.get("timing_tier") == "clean" or (isinstance(wns, (int, float)) and wns >= 0):
        return 0.0
    return None


def _drc_violation(conn, r: dict, vclass: str | None) -> float | None:
    """DRC violation magnitude of a DRC arm for judge v3: the count of the TARGET class
    (all classes when the symptom names none) on a DEFINITIVELY-run DRC; clean reads 0.
    The class is matched through symptom.normalize_class exactly like
    _drc_symptom_cleared, and a class absent from a failing run's categories reads 0
    (the same 'cleared' convention). None/stuck/skipped DRC -> None (pass/fail judge)."""
    status = r.get("drc_status")
    if status in ("clean", "clean_beol"):
        return 0.0
    if status != "fail":
        return None
    if not vclass:
        n = r.get("drc_violations")
        return float(n) if isinstance(n, (int, float)) and n >= 0 else None
    try:
        import symptom as _symptom
        row = conn.execute("SELECT drc_categories_json FROM run_violations WHERE run_id=?",
                           (r.get("run_id"),)).fetchone()
        if row is None:
            return None
        cats = json.loads(row[0] or "{}")
        want = _symptom.normalize_class(vclass)
        total = 0.0
        for cat, node in cats.items():
            if _symptom.normalize_class(cat) == want:
                total += float((node or {}).get("count") or 0)
        return total
    except Exception:
        return None


def _synth_cleared_ondisk(project_path: str) -> bool:
    """True iff the arm's newest backend run got PAST synth (synth stage status 0). Arm A
    (control) of a synth_memory_relax trial memcap-aborts at synth (status 2) -> False; arm
    B (recipe: raise cap + die-pair) clears it -> True. The judge metric for a synth arm,
    analogous to the timing arm's wns: judge on the symptom the recipe FIXES, since a
    synth-recovered FF-memory design may still carry downstream DRC/LVS residuals that would
    tie both arms on the generic is_success (2026-06-28).

    A FROM_STAGE resume has NO local synth row, and pre-#58 this read every
    resumed arm run as 'synth never cleared' — corrupting the synth-arm verdict.
    Now an absent local row is attributed through the shared effective-stage
    resolver (RMD3-P1-01): a digest-verified/reconstructed parent synth counts
    as cleared; an unattributable one honestly does not."""
    log = _newest_stage_log(project_path)
    if log is None:
        return False
    try:
        rows = [json.loads(ln) for ln in log.read_text().splitlines() if ln.strip()]
    except Exception:
        return False
    for r in rows:
        if r.get("stage") == "synth":
            return r.get("status") in (0, "0", "pass")
    try:
        import importlib.util
        p = Path(__file__).resolve().parent.parent / "flow" / "effective_stages.py"
        spec = importlib.util.spec_from_file_location("r2g_effective_stages_el", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        res = mod.resolve(str(log.parent))
        return "synth" in (res.get("lineage") or {})
    except Exception:
        return False


def _symptom_target(conn, symptom_id: str | None) -> tuple[str, str | None] | None:
    """(check_type, class) a signoff arm should be judged on, from the symptoms
    table. Only DRC/LVS symptoms yield a target — backend-abort (orfs_stage)
    symptoms are judged by their dedicated runners, and a missing symptoms row
    falls back to the legacy whole-signoff is_success. Best-effort: any DB error
    -> None (legacy judgment), never a crash in the judge."""
    if not symptom_id or conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT check_type, class FROM symptoms WHERE symptom_id=?",
            (symptom_id,)).fetchone()
    except Exception:
        return None
    if row and row[0] in ("drc", "lvs"):
        return (row[0], row[1])
    return None


def _drc_symptom_cleared(conn, run_id: str | None, drc_status: str | None,
                         vclass: str | None) -> bool:
    """Did THIS arm run clear the target DRC class? clean/clean_beol -> yes.
    A definitive 'fail' still counts as cleared when the TARGET class has no
    remaining count (an antenna fix that leaves an unrelated density residual DID
    clear the antenna symptom — the whole point of the v2 symptom-target judge).
    None/stuck/unknown DRC never demonstrates clearing -> False (honest)."""
    if drc_status in ("clean", "clean_beol"):
        return True
    if drc_status != "fail" or not vclass or not run_id:
        return False
    try:
        import symptom as _symptom
        row = conn.execute(
            "SELECT drc_categories_json FROM run_violations WHERE run_id=?",
            (run_id,)).fetchone()
        if row is None:
            return False
        cats = json.loads(row[0] or "{}")
        want = _symptom.normalize_class(vclass)
        for cat, node in cats.items():
            if _symptom.normalize_class(cat) == want and (
                    (node or {}).get("count") or 0) > 0:
                return False
        return True
    except Exception:
        return False       # unreadable residual snapshot: never claim a clear


def _tool_versions_map() -> dict:
    """Toolchain fingerprint for A/B trial provenance (failure-patterns #45).
    Fail-safe: any import/collection error yields {} rather than aborting a drain."""
    try:
        import tool_versions
        return tool_versions.collect()
    except Exception:
        return {}


# ── A/B causal-isolation + regression guards (P0-11/P0-12/P0-13, 2026-07-15) ──
_SPEC_KNOBS = ("CLOCK_PERIOD", "DIE_AREA", "CORE_AREA")


def _read_mk_value(cfg: Path, key: str) -> str | None:
    """Value of an `export KEY = ...` (or bare `KEY=...`) line in a config.mk, or None."""
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(rf"(?m)^\s*(?:export\s+)?{re.escape(key)}\s*=\s*(.*?)\s*$", text)
    return m.group(1).strip() if m else None


def _sdc_clock_period(text: str) -> str | None:
    """Diagnostic for literal clocks and the R2G and corpus Tcl templates."""
    m = re.search(r"(?m)^[ \t]*create_clock\b[^\n]*-period[ \t]+(\S+)", text)
    if not m:
        return None
    token = m.group(1)
    if token in ("$_per", "$clk_period"):
        values = re.findall(rf"(?m)^[ \t]*set[ \t]+{token[1:]}[ \t]+(\S+)", text)
        return values[0] if len(values) == 1 else None
    return token


def _arm_spec(dst: Path) -> dict:
    cfg = dst / "constraints" / "config.mk"
    spec = {k: _read_mk_value(cfg, k) for k in _SPEC_KNOBS}
    # A signoff pair starts from two copies of one SDC. Comparing a single
    # literal period misses edits to later clocks, uncertainty or Tcl expressions.
    # Keep exact content equality independent of our best-effort diagnostic.
    try:
        raw = (dst / "constraints" / "constraint.sdc").read_bytes()
    except OSError:
        raw = None
    spec["SDC_PERIOD"] = _sdc_clock_period(raw.decode(errors="replace")) if raw is not None else None
    spec["SDC_CONTENT"] = hashlib.sha256(raw).hexdigest() if raw is not None else None
    return spec


def _arm_spec_mismatch(a_path: str, b_path: str, check: str) -> str | None:
    """Spec-equality / causal-isolation guard (P0-11/P0-12, 2026-07-15). A SIGNOFF A/B
    trial (drc/lvs/route/both) must change ONLY the tested recipe knob — the design SPEC
    (SDC, clock period, die/core area) must be IDENTICAL in both arms. Otherwise arm B can win
    by making the design task EASIER (relaxing the clock / enlarging the die = reward
    hacking) or by carrying an unrelated edit A lacks. Timing/place/synth recipes
    legitimately move a spec knob, so they are EXEMPT. Returns a mismatch reason (the
    trial is invalid), or None when the specs agree."""
    if check not in ("drc", "lvs", "route", "both"):
        return None
    sa, sb = _arm_spec(Path(a_path)), _arm_spec(Path(b_path))
    diffs = sorted(k for k in sa if sa[k] != sb[k])
    return "spec_mismatch:" + ",".join(diffs) if diffs else None


def _ab_new_drc_regression(conn, a_run_id: str | None,
                           b_run_id: str | None) -> str | None:
    """Regression guard (P0-13, 2026-07-15): a recipe that clears its target symptom but
    opens a MATERIALLY WORSE new DRC class is NOT a win. Compares arm B's residual DRC
    classes to arm A's: a class present in B but not A is 'newly introduced'. But arms A
    and B can reach different flow stages (A stuck on the target, B progressed), so a
    benign UNRELATED residual that merely became visible in B must NOT veto a genuine
    clear — the veto fires only when the newly-introduced violation COUNT EXCEEDS arm A's
    total residual count (B is materially worse overall, e.g. 8 new shorts vs A's 1
    residual). Returns the new class(es), or None. Fails SAFE (None) on any unreadable
    snapshot — never fabricates a regression."""
    if not a_run_id or not b_run_id:
        return None
    def _cats(rid):
        try:
            row = conn.execute(
                "SELECT drc_categories_json FROM run_violations WHERE run_id=?",
                (rid,)).fetchone()
            return json.loads(row[0] or "{}") if row and row[0] else {}
        except Exception:
            return {}
    try:
        # RMD3-P0-01: the normalization AND the materiality policy live in
        # result_vector (shared with the live repair comparator) — one
        # definition of "a materially worse new DRC class" for both paths.
        import result_vector
        a_counts = result_vector._norm_classes(_cats(a_run_id))
        b_counts = result_vector._norm_classes(_cats(b_run_id))
        return result_vector.new_class_regression(a_counts, b_counts)
    except Exception:
        return None


def _parse_mk_knobs(text: str) -> dict:
    """All `export K = V` / `K = V` knob assignments in a config.mk, auto-block
    EXCLUDED (the marked r2g signoff-fix block is where each arm legitimately
    diverges — arm A control edits vs arm B forced recipe). Later assignment wins,
    mirroring make semantics."""
    import diagnose_signoff_fix as _dsf     # scripts/reports on sys.path (module load)
    knobs, skip = {}, False
    for ln in text.splitlines():
        s = ln.strip()
        if s == _dsf.BLOCK_START:
            skip = True
            continue
        if s == _dsf.BLOCK_END:
            skip = False
            continue
        if skip or not s or s.startswith("#"):
            continue
        m = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[:+?]?=\s*(.*)$", s)
        if m:
            knobs[m.group(1)] = m.group(2).strip()
    return knobs


def _arm_baseline_divergence(a_path: str, b_path: str, check: str) -> str | None:
    """Full-config causal-isolation guard (2026-07-16 agent-logic issue 3). The
    P0-11 spec guard compares only CLOCK_PERIOD/DIE_AREA/CORE_AREA + SDC, so
    an UNRELATED knob smuggled into one arm's config (PLACE_DENSITY_LB_ADDON,
    ABC_AREA, a disabled check...) was credited to the tested recipe. Invariant: the
    HUMAN-AUTHORED baseline region (config.mk minus the marked auto-block) must be
    knob-identical across arms — both arms are reset to the same baseline at plan
    time (_reset_arm_config_baseline) and every legitimate fix edit lands INSIDE the
    block, so any baseline-region delta is contamination, not recipe effect.
    Scoped to signoff checks like the spec guard: place/synth backend-abort relief
    writes BARE exports outside the block by design (_apply_recipe_strategy), and
    timing arms are judged on the SDC they legitimately edit. Arm-local values
    (each arm's own dir name in SDC_FILE etc.) are normalized before comparing.
    Returns 'baseline_divergence:<keys>' or None; fails SAFE (None) on unreadable
    configs — never fabricates a confound."""
    if check not in ("drc", "lvs", "route", "both"):
        return None
    try:
        pa, pb = Path(a_path), Path(b_path)
        ta = (pa / "constraints" / "config.mk").read_text(encoding="utf-8")
        tb = (pb / "constraints" / "config.mk").read_text(encoding="utf-8")
        ka, kb = _parse_mk_knobs(ta), _parse_mk_knobs(tb)
        def _norm(knobs: dict, arm_dir: Path) -> dict:
            return {k: v.replace(arm_dir.name, "<ARM>") for k, v in knobs.items()}
        ka, kb = _norm(ka, pa), _norm(kb, pb)
    except OSError:
        return None
    diffs = sorted(k for k in (set(ka) | set(kb)) if ka.get(k) != kb.get(k))
    return "baseline_divergence:" + ",".join(diffs) if diffs else None


# Cross-check severity vocabularies for the global-regression veto (2026-07-16
# agent-logic issue 4). RMD3-P0-01 moved the ONE definition into
# knowledge/result_vector.py so the LIVE repair loop and this A/B judge can never
# diverge on what "good->bad" means; the module-level aliases stay for callers.
from result_vector import (LVS_GOOD as _LVS_GOOD, LVS_BAD as _LVS_BAD,   # noqa: E402
                           DRC_GOOD as _DRC_GOOD, DRC_BAD as _DRC_BAD,
                           TIER_RANK as _TIER_RANK)


def _ab_global_regression(conn, a_run_id: str | None,
                          b_run_id: str | None) -> str | None:
    """Global-acceptability veto (2026-07-16 agent-logic issue 4): a recipe judged a
    'win' for clearing its TARGET symptom must not have made the design unusable on
    ANOTHER signoff check. _ab_new_drc_regression covers new DRC classes only; this
    compares the rest of the outcome vector — LVS, timing tier, ORFS completion, DRC
    status — between the arms' ingested runs and vetoes when arm B flipped a check
    arm A had POSITIVELY good to bad (or lost a check A definitively ran: a
    disappeared check is a disabled check, not a pass). Severity is a per-check
    partial order, NEVER folded into the scalar outcome_score (invariant H4).
    'unconstrained' timing ranks as severe: losing the clock constraint disables the
    check. Fails SAFE (None) on unreadable rows. The comparison itself is
    result_vector.compare_status_rows — the SAME comparator the live repair loop
    uses (RMD3-P0-01: one global comparator for live repair and A/B judgment)."""
    if not a_run_id or not b_run_id:
        return None
    try:
        def _row(rid):
            r = conn.execute(
                "SELECT orfs_status, drc_status, lvs_status, timing_tier "
                "FROM runs WHERE run_id=?", (rid,)).fetchone()
            return dict(zip(("orfs", "drc", "lvs", "tier"), r)) if r else None
        a, b = _row(a_run_id), _row(b_run_id)
    except Exception:
        return None
    if not a or not b:
        return None
    try:
        import result_vector
        return result_vector.compare_status_rows(a, b)
    except Exception:
        return None


# ── Cross-check repair-cycle detection (P1-18, 2026-07-15) ────────────────────
def _global_repair_state(conn, run_id: str | None) -> str | None:
    """A fingerprint of the WHOLE signoff state a run reached: the DRC violation-class
    set (with magnitudes) + DRC/LVS status + LVS mismatch class + timing tier. Two runs
    with the same fingerprint are in the SAME global signoff state — a repair that
    returns a design to a prior state made no global progress. None when unreadable.

    Magnitudes matter (failure-patterns.md #52; 2026-07-19 audit P1-R2). The class
    set alone discarded every count, so M1_SPACING x100 and M1_SPACING x10
    fingerprinted identically and _detect_repair_cycle called a 90% reduction a
    cycle — escalating repair_cycle_nonconverged and stopping a campaign that was
    converging. Raw counts are the opposite error: 100 vs 99 would be a "new"
    state and no real ping-pong would ever be caught. So each class carries a
    MAGNITUDE bucket (count.bit_length(): 1-1, 2-3, 4-7, 8-15, ...), i.e. the
    documented tolerance is a factor of ~2 — a halving is material progress,
    anything less is the same state. Bucketing also errs the safe way: a boundary
    straddle lets the campaign continue rather than ending it early, and a genuine
    ping-pong returns to the same bucket anyway."""
    if not run_id:
        return None
    try:
        row = conn.execute(
            "SELECT drc_status, drc_categories_json, lvs_status, lvs_mismatch_class, "
            "timing_tier FROM run_violations WHERE run_id=?", (run_id,)).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    try:
        import symptom as _symptom
        cats = json.loads(row[1] or "{}")
        mags: dict[str, int] = {}
        for k, v in cats.items():
            count = int((v or {}).get("count") or 0)
            if count <= 0:
                continue
            cls = _symptom.normalize_class(k)
            # Same class from two raw keys -> keep the worst magnitude.
            mags[cls] = max(mags.get(cls, 0), count.bit_length())
        drc = sorted(mags.items())
    except Exception:
        drc = []
    return json.dumps({"drc": drc, "drc_status": row[0], "lvs": row[2],
                       "lvs_class": row[3], "timing": row[4]}, sort_keys=True)


def _detect_repair_cycle(conn, project_path: str) -> str | None:
    """A cross-check repair cycle: the design REVISITS a prior global signoff state (the
    same fingerprint recurs across its run history) — e.g. a fix that clears DRC while
    breaking timing alternating with one that clears timing while restoring the DRC
    problem. Each individual repair 'succeeds' on its own check, so check-local negative
    evidence never marks either dead; only a state fingerprint spanning DRC/LVS/timing
    catches the ping-pong (which the per-invocation 8-iter cap in fix_signoff.sh cannot
    see — it spans check phases / sessions). Returns the repeated fingerprint, or None."""
    try:
        rows = conn.execute(
            "SELECT run_id FROM runs WHERE project_path=? "
            "ORDER BY julianday(ingested_at), run_id", (project_path,)).fetchall()
    except Exception:
        return None
    seen: set[str] = set()
    for (rid,) in rows:
        fp = _global_repair_state(conn, rid)
        if fp is None:
            continue
        if fp in seen:
            return fp                    # a global state revisited -> cycling
        seen.add(fp)
    return None


def _arm_metric(conn, project_path: str, *, timing: bool = False,
                synth: bool = False, run_id: str | None = None,
                target: tuple[str, str | None] | None = None) -> dict | None:
    """Bound run (latest for legacy callers) for an arm dir -> the metric dict judge_repeated consumes
    (or None if the arm produced no judgeable run). outcome_score is captured as
    an ORDERING HINT only — the verdict never depends on it (invariant H4).

    For a TIMING arm, success is whether the design CLOSED timing (timing_tier is
    clean or WNS>=0) AND retained strict ORFS/DRC/LVS/RCX usability, NOT the
    generic is_success: a timing miss does NOT abort
    the flow, so both arms reach a GDS and knowledge_db.is_success reads true for both
    -> every timing trial would be a tie -> inconclusive forever (2026-06-24 audit,
    bug #3-timing). The timing signal is the ingested wns_ns/timing_tier.

    For a SIGNOFF arm with a DRC/LVS `target` (the recipe's symptom), success is
    whether the TARGET symptom cleared — drc: the target class count reached 0 on a
    definitively-run DRC; lvs: lvs_status clean — NOT the whole-run is_success.
    The generic is_success ties both arms whenever an UNRELATED residual keeps the
    run non-clean, which made antenna_diode_repair 0-decisive-in-93-trials while
    the fix demonstrably cleared its class (2026-07-04; the same metric-granularity
    lesson as the timing/synth arms, finally generalized to DRC/LVS)."""
    import knowledge_db
    row = conn.execute(
        "SELECT run_id, total_elapsed_s, fix_iters_to_clean, drc_status, "
        "lvs_status, rcx_status, lvs_mismatch_class, orfs_status, outcome_score, "
        "wns_ns, timing_tier, tns_ns, drc_violations "
        "FROM runs WHERE project_path=? AND (? IS NULL OR run_id=?) "
        "ORDER BY julianday(ingested_at) DESC LIMIT 1",
        (project_path, run_id, run_id)).fetchone()
    if row is None:
        return None
    cols = ("run_id", "total_elapsed_s", "fix_iters_to_clean", "drc_status",
            "lvs_status", "rcx_status", "lvs_mismatch_class", "orfs_status",
            "outcome_score", "wns_ns", "timing_tier", "tns_ns", "drc_violations")
    r = dict(zip(cols, row))
    judged_on = "signoff"
    if timing:
        judged_on = "timing"
        tier, wns = r.get("timing_tier"), r.get("wns_ns")
        if tier is None and wns is None:
            # A --check timing reflow can leave the latest runs row's wns_ns/timing_tier
            # null (ingest read a ppa.json without finish timing); fall back to the arm's
            # ON-DISK timing verdict so a genuinely-closed arm isn't judged a failure
            # (2026-06-25). The verdict is the timing_check.json tier / ppa setup_wns.
            tier, wns = _ondisk_timing(project_path)
        # ``minor`` means the live loop is allowed to ATTEMPT an automatic repair;
        # it is still negative slack and therefore cannot certify an A/B promotion.
        # Treating minor as success collapses a strict timing-repair experiment into
        # a cost tiebreak (the untreated arm already "succeeds"), which can demote a
        # real closure action merely because arm B performed the necessary reflow.
        timing_closed = tier == "clean" or (wns is not None and wns >= 0)
        strict_signoff = (
            r.get("orfs_status") in ("pass", "complete")
            and r.get("drc_status") in ("clean", "clean_beol")
            and r.get("lvs_status") == "clean"
            and r.get("rcx_status") == "complete"
        )
        success = timing_closed and strict_signoff
        judged_on = "timing+strict_signoff"
    elif synth:
        # synth_memory_relax fixes the SYNTH memcap abort: judge on whether the flow got
        # PAST synth, not full signoff (an FF-expanded design may carry downstream DRC/LVS
        # residuals that would tie both arms on is_success — the timing-arm lesson).
        judged_on = "synth"
        success = _synth_cleared_ondisk(project_path)
    elif target is not None and target[0] == "drc":
        judged_on = f"symptom:drc:{target[1]}"
        success = _drc_symptom_cleared(conn, r.get("run_id"), r.get("drc_status"),
                                       target[1])
    elif target is not None and target[0] == "lvs":
        # LVS carries a single mismatch_class per run, so 'this class cleared' and
        # 'lvs clean' coincide; anything short of clean never demonstrates a clear.
        judged_on = f"symptom:lvs:{target[1]}"
        success = r.get("lvs_status") == "clean"
    else:
        success = knowledge_db.is_success(r)
        # A signoff arm that reads SUCCESS with no signoff check actually EXECUTED is
        # not judgeable. On a deck-less platform (gf180 ships no drc/ and no lvs/ at
        # all) run_drc/run_lvs honestly record 'skipped', the flow still completes six
        # stages, and knowledge_db.is_success takes its strict orfs_status='pass' path
        # -> BOTH arms read is_success=True no matter what the recipe did. The verdict
        # then turns entirely on wall-clock, so a noise-level cost difference could
        # promote a signoff recipe backed by ZERO signoff evidence (observed
        # 2026-08-01: four gf180 pdn_die_floor trials, every arm is_success with
        # outcome_score 1.0, separated only by 78 vs 79.5s). Marking the sample
        # unverifiable makes both arms non-success, so judge v2 returns the honest
        # never-succeeded inconclusive instead of a cost tiebreak.
        #
        # Same metric-granularity lesson as the timing/synth/DRC/LVS branches above,
        # finally applied to the DEFAULT branch. Three deliberate narrowings:
        #  * only when `success` is already True — a BACKEND-ABORT arm (orfs_status
        #    'fail', null signoff) never reached signoff because the flow DIED, and
        #    its honest whole-run False judgment keeps the legacy judged_on.
        #  * only on an EXPLICIT 'skipped', never NULL. 'skipped' is a positive
        #    statement by run_drc/run_lvs that the check was deliberately not run
        #    because the platform has no deck. NULL merely means no signoff data was
        #    recorded — which is the normal state of a ROUTE arm, whose success is
        #    legitimately established by the flow getting past route, not by DRC/LVS
        #    (treating NULL as unverifiable made route_relief unjudgeable).
        #  * only when BOTH checks are skipped — a DRC-only platform (ihp-sg13g2,
        #    no KLayout LVS deck) still carries real DRC evidence.
        # failure-patterns.md #32c.
        if (success
                and r.get("drc_status") == "skipped"
                and r.get("lvs_status") == "skipped"):
            judged_on = "signoff:unverifiable"
            success = False
    # Judge v3 (2026-12-13): the violation MAGNITUDE the recipe is judged on reducing.
    # None whenever it cannot be measured honestly -> that trial uses the pass/fail judge.
    violation = violation_kind = None
    if timing:
        violation_kind = "timing:tns_ns"
        violation = _timing_violation(r, project_path)
    elif target is not None and target[0] == "drc":
        violation_kind = f"drc:{target[1] or 'all'}"
        violation = _drc_violation(conn, r, target[1])
    return {"is_success": bool(success), "judged_on": judged_on,
            "violation": violation, "violation_kind": violation_kind,
            "wall_s": r["total_elapsed_s"], "fix_iters": r["fix_iters_to_clean"],
            "outcome_score": r["outcome_score"],
            # Back-reference to the ingested run that produced this arm sample, so
            # an A/B trial is traceable to its two arms' runs (failure-patterns #45).
            "run_id": r["run_id"]}


def judge_finished_trials(led: Ledger, conn) -> None:
    """Group finished A/B arm REPEATS by (base design, strategy) and record a
    variance-aware (LCB) verdict per trial (Win 2).

    Cohort-wait (2026-07-04): a pair is judged only when EVERY repeat of both
    arms is terminal. Judging whatever subset happened to be terminal at each
    pass FRAGMENTED a k=2 trial into a 2-vs-1 (repeats {A:2,B:1} — the cost
    tiebreak needs >=2 per side, so success-ties landed
    success_tie_insufficient_repeats) or two 1-vs-1 fragment trials, and the
    straggler repeat could then strand unjudged forever (its siblings judged
    -> a one-sided pair the {A,B} check skips every drain; observed live:
    koios_tdarknet route_relief arm-B r1). Zombie entries stuck non-terminal
    but already judged (historical fragments) do not block the cohort."""
    import ab_runner
    _TERMINAL = ("clean", "escalated", "abandoned")

    def _trial_key(e) -> tuple:
        # Full trial identity (2026-07-16 issue 7): grouping by parsed
        # (base, strategy) merged two DIFFERENT candidates sharing a subject and
        # strategy (different symptom/class) into one pair — evidence attributed
        # across symptoms. The ab_key IS the planned trial's identity; the parsed
        # base still separates subjects. Legacy entries lacking ab_key fall back
        # to the old strategy key (identical behavior for old ledgers).
        base = e["design"].rsplit("_ab", 1)[0]
        ak = e.get("ab_key")
        return (base, tuple(sorted(ak.items())) if isinstance(ak, dict)
                else e.get("strategy"))

    arms = [e for e in led.entries() if e["kind"] == "ab_arm"
            and e["state"] in _TERMINAL
            and not e.get("judged")]
    # Full cohort per trial key — ALL arm entries regardless of state or
    # judged flag — so a still-running repeat defers the whole trial's verdict.
    cohort: dict[tuple, list] = {}
    for e in led.entries():
        if e.get("kind") != "ab_arm":
            continue
        cohort.setdefault(_trial_key(e), []).append(e)
    by_pair: dict[tuple, dict[str, list]] = {}
    for e in arms:
        by_pair.setdefault(_trial_key(e), {}).setdefault(e["arm"], []).append(e)
    for tkey, pair in by_pair.items():
        strat = next(iter(pair.values()))[0].get("strategy")
        if set(pair) != {"A", "B"}:
            continue
        if any(c.get("state") not in _TERMINAL and not c.get("judged")
               for c in cohort.get(tkey, ())):
            continue        # a repeat is still running: judge the FULL cohort later
        batch = pair["A"] + pair["B"]
        if batch[0].get("ab_batch_repeats") and not _ab_complete_batch(batch):
            continue  # the next planner retires the interrupted batch
        # A timing recipe's arms both reach a GDS (a timing miss never aborts the flow),
        # so judge on the ingested timing verdict (wns_ns/timing_tier), not is_success.
        timing = strat in _TIMING_STRATEGIES
        synth = strat in _SYNTH_STRATEGIES
        # A DRC/LVS signoff arm is judged on ITS OWN symptom clearing, not the
        # whole-run is_success (judge v2, 2026-07-04): an unrelated residual must
        # not tie the arms when the strategy demonstrably cleared its class.
        target = None
        if not timing and not synth:
            ab_key = next(iter(pair.values()))[0].get("ab_key") or {}
            target = _symptom_target(conn, ab_key.get("symptom_id"))
        arm_check = pair["B"][0].get("check")

        def _metric_for_arm(e: dict) -> dict | None:
            if "ab_run_id" in e and not e["ab_run_id"]:
                return None
            binding = {"run_id": e["ab_run_id"]} if "ab_run_id" in e else {}
            metric = _arm_metric(conn, e["project_path"], timing=timing,
                                 synth=synth, target=target, **binding)
            if metric is not None and e.get("ab_fix_session_id"):
                metric = {**metric, "fix_session_id": e["ab_fix_session_id"]}
            if metric is not None and arm_check in ("route", "place"):
                # ORFS pass alone is deliberately accepted by knowledge_db for
                # legacy history, but it is insufficient for NEW backend A/B
                # promotion.  Require the arm-local strict manifest so missing,
                # skipped, or dirty signoff evidence cannot become a win.
                metric = dict(metric)
                metric["is_success"] = bool(
                    metric.get("is_success")
                    and _strict_signoff_manifest_clean(e["project_path"]))
                metric["judged_on"] = "backend+strict_signoff"
            return metric

        samples = {arm: [_metric_for_arm(e) for e in entries]
                   for arm, entries in pair.items()}
        # If an arm produced NO judgeable run at all (incomplete clone/flow — see
        # _process_backend_ab_arm, bug #3), record NO verdict: a trial that never
        # actually ran must not demote a recipe. Mark the arms judged (so the loop
        # does not re-scan + re-query them every drain — unbounded per-turn DB work
        # over a multi-day campaign); the candidate stays 'candidate' and is
        # re-planned with fresh arm entries on the next drain (2026-06-23 review).
        if any(all(s is None for s in samples[arm]) for arm in pair):
            for entries in pair.values():
                for e in entries:
                    led.set_state(e["design"], e["state"], judged=True)
            continue
        # Freshness guard (P1-15, 2026-07-15): if the recipe was RE-LEARNED (its
        # generation advanced) between planning these arms and judging them, the trial
        # tests a stale version — cancel it (mark judged, no verdict recorded) so a fresh
        # trial is planned next drain, rather than judging against a moved target.
        _planned_gen = pair["B"][0].get("recipe_generation")
        if _planned_gen is not None:
            _cur_gen = _recipe_generation(conn, pair["B"][0]["ab_key"])
            if _cur_gen is not None and _cur_gen != _planned_gen:
                print(f"[loop] A/B trial CANCELLED (stale recipe: generation "
                      f"{_planned_gen}->{_cur_gen}): {strat}")
                for entries in pair.values():
                    for e in entries:
                        led.set_state(e["design"], e["state"], judged=True)
                continue
        # Lifecycle staleness (2026-07-16 issue 6): generation is blind to
        # promote/demote (recipe_lifecycle._set never bumps it), so ALSO compare
        # the monotonic status_version stamped at plan time. A demotion landing
        # between plan and judge cancels the trial — its evidence was planned
        # under a lifecycle state the safety system has since withdrawn, and must
        # not re-promote over that withdrawal. (Absent stamp = legacy plan or
        # pre-versioning row: grandfathered, no cancellation.)
        _planned_sv = pair["B"][0].get("recipe_status_version")
        if _planned_sv is not None:
            _cur_sv = _recipe_status_version(conn, pair["B"][0]["ab_key"])
            if (_cur_sv is not None and _cur_sv != _planned_sv
                    and not _lifecycle_move_is_same_ab_corpus(
                        conn, pair["B"][0]["ab_key"])):
                print(f"[loop] A/B trial CANCELLED (lifecycle moved: "
                      f"status_version {_planned_sv}->{_cur_sv}): {strat}")
                for entries in pair.values():
                    for e in entries:
                        led.set_state(e["design"], e["state"], judged=True)
                continue
        verdict, reason = ab_runner.judge_repeated_ex(samples["A"], samples["B"])
        reduction = ab_runner.reduction_summary(samples["A"], samples["B"])
        # Back-reference each arm to the ingested run(s) it produced so a trial is
        # verifiable — before this, EVERY ab_trial stored NULL run_ids and no
        # promotion could be traced to its evidence (failure-patterns #45). The
        # single columns take the first judgeable repeat; the full per-repeat run_id
        # lists ride metrics_json. provenance_complete gates honest replay.
        def _run_ids(samps):
            return [s.get("run_id") for s in samps if s and s.get("run_id")]
        a_run_ids, b_run_ids = _run_ids(samples["A"]), _run_ids(samples["B"])
        arm_a_run_id = a_run_ids[0] if a_run_ids else None
        arm_b_run_id = b_run_ids[0] if b_run_ids else None
        provenance_complete = bool(
            arm_a_run_id and arm_b_run_id and arm_a_run_id != arm_b_run_id)
        # Causal-isolation + regression vetoes (P0-11/P0-12/P0-13, 2026-07-15): an A/B
        # win must reflect the tested recipe ALONE. Force a non-promoting 'inconclusive'
        # when the arms' SPEC diverged (relaxed clock / enlarged die / an unrelated edit
        # arm A lacked) or arm B introduced a NEW DRC class arm A did not have. Neither
        # confound may promote OR demote — the trial is invalid, not decisive.
        # Persist evidence vetoes even on statistical ties. Offline reconciliation
        # may recompute the score, but cannot reconstruct missing interventions.
        _check_eff = arm_check or _symptom_check(
            conn, (pair["B"][0].get("ab_key") or {}).get("symptom_id"), strat)
        win_veto = None
        veto = _ab_control_intervened(samples["A"], _check_eff)
        if not veto and _check_eff not in BACKEND_ABORT_ARM_CHECKS:
            if any(m is None for arm in samples.values() for m in arm):
                veto = "treatment_incomplete_pair"
            else:
                veto, win_veto = _ab_treatment_vetoes(pair["B"], strat, _check_eff)
        if verdict in ("win", "loss") and not veto:
            # No intervention to measure -> the verdict describes flow jitter.
            veto = _ab_no_contrast(pair["A"][0]["project_path"],
                                   pair["B"][0]["project_path"],
                                   samples["A"], samples["B"])
        if not veto:
            # A later repeat can relax the clock independently of repeat zero.
            # Preserve this veto on ties too, for subsequent reconciliation.
            for entry in batch[1:]:
                veto = _arm_spec_mismatch(batch[0]["project_path"], entry["project_path"], _check_eff)
                if veto:
                    break
        if verdict in ("win", "loss") and not veto:
            # Full-config causal isolation (2026-07-16 issue 3): any knob delta in
            # the arms' HUMAN-AUTHORED baseline region (outside the fix auto-block)
            # is contamination no matter which arm carries it — a decisive verdict
            # either way is confounded, so both directions are vetoed.
            veto = _arm_baseline_divergence(pair["A"][0]["project_path"],
                                            pair["B"][0]["project_path"],
                                            _check_eff)
        if verdict == "win" and not veto and not win_veto:
            veto = _ab_new_drc_regression(conn, arm_a_run_id, arm_b_run_id)
        if verdict == "win" and not veto and not win_veto:
            # Global-acceptability veto (2026-07-16 issue 4): clearing the target
            # symptom while breaking LVS/timing/ORFS elsewhere is not a win.
            veto = _ab_global_regression(conn, arm_a_run_id, arm_b_run_id)
        blocked = veto or (win_veto if verdict == "win" else None)
        if blocked:
            verdict = "inconclusive"
            reason = blocked
        # Deterministic trial identity (P0-16): a crash/retry that re-judges the SAME
        # planned trial (same arm runs) reuses this uuid -> record_trial is idempotent.
        _rid_parts = (sorted(str(x) for x in a_run_ids)
                      + sorted(str(x) for x in b_run_ids))
        # tkey embeds subject base + the FULL recipe key (issue 7), so two
        # same-subject same-strategy trials on different symptoms get distinct
        # idempotency uuids as well as distinct arm dirs.
        _uuid_src = "|".join([repr(tkey), *_rid_parts])
        trial_uuid = (hashlib.sha1(_uuid_src.encode("utf-8")).hexdigest()[:16]
                      if a_run_ids and b_run_ids else None)
        # judge_version 2 = symptom-target metric for DRC/LVS signoff arms + reason
        # codes. _ab_coverage_gap counts ONLY v2 inconclusives toward the re-plan
        # cap: pre-v2 verdicts were blind to the target symptom and must not
        # permanently bar a candidate the v2 judge could differentiate.
        ab_runner.record_trial(
            conn, key=pair["B"][0]["ab_key"], verdict=verdict,
            arm_a_run_id=arm_a_run_id, arm_b_run_id=arm_b_run_id,
            metrics={"A_samples": samples["A"], "B_samples": samples["B"],
                     "repeats": {"A": len(samples["A"]), "B": len(samples["B"])},
                     "arm_a_run_ids": a_run_ids, "arm_b_run_ids": b_run_ids,
                     "provenance_complete": provenance_complete,
                     # "what did each arm actually apply" -- the full normalized
                     # config.mk knob fingerprint. Equal digests mean the trial
                     # had no intervention to measure (see _ab_no_contrast); a
                     # recorded pair makes that auditable for every future trial
                     # instead of only for the ones whose arm dirs still exist.
                     "arm_knob_digest": {
                         "A": (_arm_knob_digest(pair["A"][0]["project_path"]) or (None, None))[0],
                         "B": (_arm_knob_digest(pair["B"][0]["project_path"]) or (None, None))[0]},
                     # the layout half: a strategy acting outside config.mk shows
                     # up here and nowhere else.
                     "arm_layout_digest": {
                         "A": (_arm_layout_digest(pair["A"][0]["project_path"]) or (None, None))[0],
                         "B": (_arm_layout_digest(pair["B"][0]["project_path"]) or (None, None))[0]},
                     "tool_versions": _tool_versions_map(),
                     # judge_version 3 = violation-REDUCTION verdict (timing TNS / DRC
                     # count, 2026-12-13); 2 = pass/fail symptom-target verdict.
                     "judge_version": 3 if reduction else 2, "reason": reason,
                     "reduction": reduction,
                     "veto": veto, "win_veto": win_veto,
                     "recipe_generation": _planned_gen,
                     # Before/after global signoff vectors (2026-07-16 issue 4):
                     # the cross-check state each arm ended in, for replay/review
                     # of exactly what the global-regression veto compared.
                     "global_state": {"A": _global_repair_state(conn, arm_a_run_id),
                                      "B": _global_repair_state(conn, arm_b_run_id)},
                     "target": ({"check": target[0], "class": target[1]}
                                if target else None)},
            match_level=pair["B"][0].get("match_level"),
            trial_uuid=trial_uuid)
        for entries in pair.values():
            for e in entries:
                extra = {}
                if e.get("ab_subject_path") and e["arm"] == "B" and e.get("repeat") == 0:
                    previous = e.get("treatment_veto_streak", 0)
                    extra["treatment_veto_streak"] = (
                        previous + 1 if (blocked or "").startswith("treatment_") else 0)
                led.set_state(e["design"], e["state"], judged=True, **extra)


def ab_workers() -> int:
    """How many A/B arm flows to run CONCURRENTLY (R2G_AB_WORKERS, default 1).
    Each arm is a full ORFS flow; the 96-core host comfortably runs several at
    once, so the drain wall-clock drops from sum-of-arms to slowest-arm-batch."""
    try:
        return max(1, int(os.environ.get("R2G_AB_WORKERS", "1")))
    except ValueError:
        return 1


def _drain_arm(led: "Ledger", entry: dict, db_path: Path | str | None) -> None:
    """Run ONE arm in its OWN db connection — sqlite3 connections are not
    thread-shareable, and the heavy work (flow/fix/ingest) is subprocess-based, so
    each worker thread just needs a private conn for the occasional escalation
    write. The Ledger is lock-guarded (thread-safe)."""
    import knowledge_db
    conn = knowledge_db.connect(db_path) if db_path else knowledge_db.connect()
    try:
        process_one(led, entry, conn)
    finally:
        conn.close()


def ab_drain(ledger_path: Path, *, n_ab_designs: int = 2,
             db_path: Path | str | None = None, max_workers: int | None = None) -> int:
    """Fire A/B trials for already-enqueued candidate recipes WITHOUT re-running
    the normal designs. This is the production "drain the A/B queue" button: the
    batch driver ingests + learns (which now enqueues candidates, Gate A), then a
    periodic ab_drain plans the arms, runs only those arm flows, and judges.

    Arm flows run CONCURRENTLY when R2G_AB_WORKERS > 1 (or max_workers is passed):
    arms are independent ORFS flows, so parallelism turns sum-of-arms wall-clock
    into slowest-batch wall-clock on the multi-core host. Returns trials judged.
    """
    import knowledge_db
    led = Ledger(ledger_path)
    led.reclaim_orphans()          # crash-orphaned A/B arms re-run + re-judge (#31)
    led.reroot_project_paths()     # a moved/renamed corpus heals itself (#57)
    conn = knowledge_db.connect(db_path) if db_path else knowledge_db.connect()
    knowledge_db.ensure_schema(conn)
    plan_arms_for_candidates(led, conn, n_ab_designs=n_ab_designs)
    pending = [e for e in led.pending() if e.get("kind") == "ab_arm"]
    workers = max_workers if max_workers is not None else ab_workers()
    before = conn.execute("SELECT COUNT(*) FROM ab_trials").fetchone()[0]
    # Judge INCREMENTALLY: a pair's verdict is recorded the instant BOTH its arms reach a
    # terminal state, instead of waiting for the whole drain to finish. A drain bundles fast
    # place arms with slow timing/large-rerun arms, and the old end-of-drain judge made a
    # finished promotion wait hours on the slowest unrelated arm (2026-06-27 latency finding:
    # wave 11 surfaced its place wins only after a ~12h drain). judge_finished_trials only
    # acts on pairs whose arms are BOTH terminal (a still-running arm's pair is skipped) and
    # is idempotent (it marks judged), so per-completion calls never partial-judge or
    # double-record; the Ledger is in-memory + lock-guarded so the rescans are cheap.
    if workers > 1 and len(pending) > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_drain_arm, led, e, db_path) for e in pending]
            for f in as_completed(futs):
                f.result()
                judge_finished_trials(led, conn)
    else:
        for entry in pending:
            process_one(led, entry, conn)
            judge_finished_trials(led, conn)
    judge_finished_trials(led, conn)                 # final sweep (covers the empty-pending case)
    after = conn.execute("SELECT COUNT(*) FROM ab_trials").fetchone()[0]
    conn.close()
    return after - before


def _safe_process(led: Ledger, entry: dict) -> None:
    """Run one design in a worker thread; a crash in ONE design must never abort
    the whole parallel batch, so escalate-and-continue on any unexpected error.

    Capture the exception MESSAGE + full traceback, not just its type: a bare
    `worker_exc:ValueError` reason is undiagnosable (2026-06-29 wbscope crash — 4
    designs escalated worker_exc:ValueError with the traceback swallowed, so the root
    cause could not be found post-hoc once the on-disk state moved on). The traceback
    goes to the wave log (stderr) and the one-line message is stamped on the ledger
    `note` so the escalation is triage-able; the `reason` key stays `worker_exc:<Type>`
    for stable triage/honesty. See references/failure-patterns.md
    ("worker_exc — undiagnosable worker crash")."""
    try:
        _drain_arm(led, entry, None)        # private conn per thread + lock-guarded ledger
    except Exception as exc:                # noqa: BLE001 — last-resort batch guard
        msg = f"{type(exc).__name__}: {exc}".strip()
        print(f"[loop] worker crashed on {entry.get('design')}: {msg}\n"
              f"{traceback.format_exc()}", file=sys.stderr)
        try:
            led.set_state(entry["design"], "escalated",
                          reason=f"worker_exc:{type(exc).__name__}", note=msg)
        except Exception:
            pass


def _run_parallel(led: Ledger, conn, prev_heur: dict | None, *,
                  max_designs: int | None, max_workers: int,
                  learn: bool = True) -> None:
    """Parallel campaign mode (engineer_loop run --workers N). Run pending NORMAL
    design flows CONCURRENTLY — each is an isolated ORFS subprocess with a private
    DB connection; the Ledger is lock-guarded, so this reuses ab_drain's proven
    thread model. THEN learn once over the batch, enqueue candidate recipes
    (Gate A), plan the A/B arms and drain them in parallel, and judge — so the
    full closed-loop A/B semantics of the serial run are preserved, but the
    wall-clock collapses from sum-of-flows to slowest-batch.

    SAFETY: cap per-flow openroad threads with the NUM_CORES env var so that
    `NUM_CORES * max_workers <= host cores` (no oversubscription). Distinct project
    dirs give distinct FLOW_VARIANTs, so concurrent flows never collide on the
    DESIGN_NAME+FLOW_VARIANT hard rule. Keep workers low when >100K-cell LVS jobs
    may run concurrently (skill hard rule)."""
    import recipe_lifecycle
    pending = [e for e in led.pending() if e.get("kind", "normal") == "normal"]
    if max_designs:
        pending = pending[:max_designs]
    if pending:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            list(ex.map(lambda e: _safe_process(led, e), pending))
    if not learn:
        return
    # Learn once over the batch results, then enqueue candidate recipes. This is
    # the Gate A step (learn() also enqueues; diff_and_enqueue is idempotent).
    heur = _learn()
    recipe_lifecycle.diff_and_enqueue(conn, heur, prev=prev_heur)
    # Plan A/B arms for the freshly-enqueued candidates, drain them concurrently,
    # then judge -> records the ab_trials verdict + promotes/demotes the recipe.
    plan_arms_for_candidates(led, conn)
    arms = [e for e in led.pending() if e.get("kind") == "ab_arm"]
    if arms:
        # Judge INCREMENTALLY as each arm pair completes (2026-06-27 latency fix): a finished
        # place win surfaces + promotes mid-drain instead of waiting on the slowest unrelated
        # arm (a ~12h wave-11 drain hid its promotions until the end). judge_finished_trials
        # skips pairs not BOTH-terminal and is idempotent, so per-completion calls are safe.
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = [ex.submit(_safe_process, led, e) for e in arms]
            for f in as_completed(futs):
                f.result()
                judge_finished_trials(led, conn)
    judge_finished_trials(led, conn)


# ---- Fmax pre-pass (search the best closing period for each design) ----------

def _sdc_clk_period(sdc_text: str) -> float | None:
    """The current `set clk_period <N>` value in an SDC, or None (mirrors fmax_model's
    _CLK_RE). Used to make the Fmax stamp IDEMPOTENT on the SDC content itself."""
    m = re.search(r"set\s+clk_period\s+([0-9.]+)", sdc_text)
    return float(m.group(1)) if m else None


def _period_stamped(cur: float | None, period: float) -> bool:
    """True iff the SDC's clk_period equals `period` AS STAMPED. rewrite_clk_period writes
    `{period:g}` (6 sig-figs), so the old full-precision compare with a 1e-9 tolerance
    falsely rejected ~28% of CORRECT stamps (2026-06-26 audit, fmax bug #1): a winner of
    0.69180034 is written as '0.6918', read back as 0.6918, and |0.6918-0.69180034|=3.5e-7
    > 1e-9 -> the stamp returned None and was counted as a no-op (under-reporting the
    characterized count + defeating the anti-no-op honesty defense). Compare against the
    %g-formatted value so a real stamp counts; a genuine no-op (clockless / wrong value)
    still returns False."""
    return cur is not None and cur == float(f"{period:g}")


def _fmax_one(entry: dict, *, place_fast: bool = True) -> float | str | None:
    """Characterize ONE design's best closing period (the proxy Fmax search) and STAMP
    its constraints/constraint.sdc with the winner so the campaign flow signs off at the
    fastest clock that still closes. Shells out to the tested fmax_search.py CLI (which
    writes reports/fmax_search.json — the user-facing Fmax deliverable). Returns the
    winner period (float) ONLY when the SDC was actually stamped to it, the search status
    string on a non-ok/clockless result, or None when nothing usable was produced.

    Idempotency keys on the SDC STAMP, not report existence (2026-06-24 review L4-02):
    fmax_search.py always writes the report even when the canonical SDC was never stamped
    (it only rewrites ephemeral variant SDCs), so re-running compares the SDC's current
    clk_period to the winner and re-stamps on drift — never short-circuits on the report
    alone. The stamp is then VERIFIED (re-read) so a silent no-op returns None and is not
    counted (defends against the L4-01 import-mask). `import fmax_model` resolves because
    scripts/reports/ is on sys.path at module load (not swallowed in a bare except)."""
    import fmax_model                            # scripts/reports on sys.path (module load)
    proj = Path(entry["project_path"])
    rep = proj / "reports" / "fmax_search.json"
    sdc = proj / "constraints" / "constraint.sdc"

    def _report_period():
        try:
            data = json.loads(rep.read_text())
        except Exception:
            return None, None
        if data.get("status") != "ok" or "winner" not in data:
            return None, data.get("status")
        return (data.get("winner") or {}).get("period"), "ok"

    period, status = _report_period()
    # Already stamped to this winner? -> truly idempotent (no re-run, no rewrite).
    if isinstance(period, (int, float)) and sdc.exists():
        cur = _sdc_clk_period(sdc.read_text())
        if _period_stamped(cur, period):
            return period
    # No usable winner on disk yet -> run the proxy search (bounded cost; no --verify).
    if not isinstance(period, (int, float)):
        fmax = _script("R2G_LOOP_FMAX", REPORTS / "fmax_search.py")
        cmd = [sys.executable, fmax, str(proj), entry.get("platform", "asap7")]
        if place_fast:
            cmd.append("--place-fast")
        subprocess.run(cmd)
        period, status = _report_period()
        if not isinstance(period, (int, float)):
            return status                       # no_clock_constraint / inconclusive / None
    # Stamp the canonical SDC. A one-time PRE-flow config change (not a re-derivation of
    # history): the subsequent flow regenerates ppa.json -> a fresh run_id, so multi-run
    # history holds. config.mk already pins SDC_FILE at this constraint.sdc.
    if not sdc.exists():
        return status
    try:
        new = fmax_model.rewrite_clk_period(sdc.read_text(), period)
    except ValueError:                          # clockless SDC: leave as-is, honest
        return status
    sdc.write_text(new, encoding="utf-8")
    # VERIFY the stamp landed — a no-op must be uncountable (review L4-01/L4-02). Compare
    # against the %g-formatted value (rewrite_clk_period's format), not full precision, so
    # a correct stamp is not falsely rejected by float rounding (2026-06-26 audit).
    cur = _sdc_clk_period(sdc.read_text())
    return period if _period_stamped(cur, period) else None


def fmax_drain(ledger_path: Path, *, platform: str | None = None,
               max_workers: int = 1, place_fast: bool = True,
               max_designs: int | None = None) -> int:
    """Run the proxy Fmax search for the pending NORMAL designs in the ledger and stamp
    each one's SDC with its best closing period (so the subsequent `run` flows + signs
    off at Fmax). Cross-design parallelism via max_workers (the per-design search is
    sequential ~7-8 place probes; cap max_workers*NUM_CORES <= host cores per the
    parallel-ORFS hard rule). `max_designs` bounds the batch to the first N pending — the
    SAME prefix `run --max N` picks — so a driver can interleave Fmax + signoff per wave
    (fast feedback) rather than Fmax-ing all pending up front. Returns the count of
    designs that got a real period."""
    led = Ledger(ledger_path)
    led.reclaim_orphans()          # keep the fmax prefix == run's drain prefix (#31)
    led.reroot_project_paths()     # a moved/renamed corpus heals itself (#57)
    pending = [e for e in led.pending() if e.get("kind", "normal") == "normal"]
    if platform:
        pending = [e for e in pending if e.get("platform") == platform]
    if max_designs:
        pending = pending[:max_designs]

    def _one(e: dict):
        try:
            return _fmax_one(e, place_fast=place_fast)
        except Exception:                       # one degenerate design must not abort all
            return None

    if max_workers > 1 and len(pending) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            results = list(ex.map(_one, pending))
    else:
        results = [_one(e) for e in pending]
    return sum(1 for r in results if isinstance(r, (int, float)))


def fmax_retry(ledger_path: Path, *, platform: str | None = None,
               max_workers: int = 1, place_fast: bool = True) -> int:
    """Re-search Fmax for designs whose FIRST search was blocked by a backend abort
    that the repair loop has since fixed, and re-queue them to flow at the winner.

    fmax-drain runs BEFORE any repair, so a design whose place stage aborts at the
    template config (e.g. PPL-0024: more IO pins than the die perimeter holds) gets
    `inconclusive` — then `run` repairs it (pin_perimeter_floor grows DIE_AREA in
    config.mk) and it signs off at the seed period with NO Fmax (2026-09-29 AIC
    cohort: RequestBlock1CH_BRIDGE / inputDMAfifo / hbm_controller). Eligible: a
    normal, `clean` design, inconclusive search, config.mk edited after the search
    (a repair landed), not yet retried. The old report is kept as
    fmax_search.pre_repair.json; one retry per design. Returns the re-queued count."""
    led = Ledger(ledger_path)
    led.reclaim_orphans()
    led.reroot_project_paths()
    todo = []
    for e in led.entries():
        if e.get("kind", "normal") != "normal" or e.get("state") != "clean":
            continue
        if e.get("fmax_retried") or (platform and e.get("platform") != platform):
            continue
        proj = Path(e["project_path"])
        rep, cfg = proj / "reports" / "fmax_search.json", proj / "constraints" / "config.mk"
        try:
            status = json.loads(rep.read_text()).get("status")
        except (OSError, ValueError):
            continue
        if status != "inconclusive" or not cfg.exists():
            continue
        if cfg.stat().st_mtime <= rep.stat().st_mtime:
            continue                       # no repair landed since -> retry is pointless
        todo.append(e)

    def _one(e: dict):
        proj = Path(e["project_path"])
        rep = proj / "reports" / "fmax_search.json"
        os.replace(rep, rep.with_name("fmax_search.pre_repair.json"))
        try:
            return _fmax_one(e, place_fast=place_fast)
        except Exception:
            return None

    if max_workers > 1 and len(todo) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            results = list(ex.map(_one, todo))
    else:
        results = [_one(e) for e in todo]
    n = 0
    for e, r in zip(todo, results):
        if isinstance(r, (int, float)):
            led.add({"design": e["design"], "project_path": e["project_path"],
                     "platform": e.get("platform", "sky130hd"), "fmax_retried": True})
            n += 1
        else:
            led.set_state(e["design"], "clean", fmax_retried=True)
    return n


def run(ledger_path: Path, *, max_designs: int | None = None,
        max_workers: int = 1, learn: bool = True) -> None:
    import knowledge_db
    led = Ledger(ledger_path)
    led.reclaim_orphans()          # crash-orphaned transients rejoin the drain (#31)
    led.reroot_project_paths()     # a moved/renamed corpus heals itself (#57)
    conn = knowledge_db.connect()
    knowledge_db.ensure_schema(conn)
    prev_heur = None
    db_path = Path(os.environ.get("R2G_KNOWLEDGE_DB")
                   or knowledge_db.DEFAULT_DB_PATH)
    hp = Path(os.environ.get("R2G_HEURISTICS_PATH")
              or (db_path.parent / "heuristics.json"))
    if hp.exists():
        prev_heur = json.loads(hp.read_text())
    if max_workers and max_workers > 1:
        _run_parallel(led, conn, prev_heur, max_designs=max_designs,
                      max_workers=max_workers, learn=learn)
        conn.close()
        return
    done = 0
    while True:
        pending = led.pending()
        if not pending or (max_designs and done >= max_designs):
            break
        entry = pending[0]
        process_one(led, entry, conn)
        done += 1
        if learn:
            heur = learn_cycle(led, conn, prev_heur=prev_heur)
            judge_finished_trials(led, conn)
            prev_heur = heur
    conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("run")
    pr.add_argument("--ledger", required=True, type=Path)
    pr.add_argument("--max", type=int, default=None)
    pr.add_argument("--workers", type=int, default=1,
                    help="run this many design flows concurrently (cap NUM_CORES so "
                         "workers*NUM_CORES <= host cores; see SKILL hard rules)")
    pr.add_argument(
        "--no-learn",
        action="store_true",
        help="use the frozen knowledge snapshot without learning or planning A/B trials",
    )
    pa = sub.add_parser("add")
    pa.add_argument("--ledger", required=True, type=Path)
    pa.add_argument("--project", required=True)
    pa.add_argument("--platform", default="sky130hd")
    pa.add_argument("--reuse-flow-returncode", type=int, default=None,
                    help="reuse a prevalidated failed flow result instead of running a "
                         "third baseline (training/replay callers only)")
    pa.add_argument("--replay-evidence", default=None,
                    help="path to the stable replay evidence authorizing flow reuse")
    ps = sub.add_parser("status")
    ps.add_argument("--ledger", required=True, type=Path)
    pd = sub.add_parser("ab-drain", help="fire A/B trials for pending candidates")
    pd.add_argument("--ledger", required=True, type=Path)
    pd.add_argument("--n-designs", type=int, default=2)
    pd.add_argument("--workers", type=int, default=None,
                    help="run this many arm flows concurrently (default R2G_AB_WORKERS or 1)")
    pf = sub.add_parser("fmax-drain",
                        help="proxy-search the best closing period for each pending "
                             "design + stamp its SDC (run BEFORE `run`)")
    pf.add_argument("--ledger", required=True, type=Path)
    pf.add_argument("--platform", default=None,
                    help="only Fmax-search designs on this platform")
    pf.add_argument("--max", type=int, default=None,
                    help="bound to the first N pending (the same prefix `run --max N` "
                         "picks) so Fmax + signoff can interleave per wave")
    pf.add_argument("--workers", type=int, default=1,
                    help="characterize this many designs concurrently (each search is "
                         "sequential; cap workers*NUM_CORES <= host cores)")
    pf.add_argument("--no-place-fast", action="store_true",
                    help="disable PLACE_FAST in the place probes (slower, more accurate)")
    pr2 = sub.add_parser("fmax-retry",
                         help="re-search Fmax for clean designs whose first search was "
                              "blocked by a since-repaired backend abort, and re-queue them")
    pr2.add_argument("--ledger", required=True, type=Path)
    pr2.add_argument("--platform", default=None)
    pr2.add_argument("--workers", type=int, default=1)
    pr2.add_argument("--no-place-fast", action="store_true")
    pe = sub.add_parser("ab-enqueue",
                        help="force a (grandfathered) recipe into A/B candidate")
    pe.add_argument("--symptom", required=True)
    pe.add_argument("--design-class", required=True)
    pe.add_argument("--platform", required=True)
    pe.add_argument("--strategy", required=True)
    pm = sub.add_parser("demote",
                        help="flip a recipe to 'shadow' (operator-gated; the verb "
                             "detect_contradictions.py emits). Never auto-applied.")
    pm.add_argument("--symptom", required=True)
    pm.add_argument("--design-class", required=True)
    pm.add_argument("--platform", required=True)
    pm.add_argument("--strategy", required=True)
    pm.add_argument("--reason", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "run":
        run(args.ledger, max_designs=args.max, max_workers=args.workers,
            learn=not args.no_learn)
    elif args.cmd == "add":
        led = Ledger(args.ledger)
        entry = {"design": Path(args.project).name,
                 "project_path": str(Path(args.project).resolve()),
                 "platform": args.platform}
        if args.reuse_flow_returncode is not None:
            if not args.replay_evidence:
                ap.error("--reuse-flow-returncode requires --replay-evidence")
            entry["reuse_existing_flow_returncode"] = args.reuse_flow_returncode
            entry["replay_evidence"] = str(Path(args.replay_evidence).resolve())
        led.add(entry)
    elif args.cmd == "ab-drain":
        n = ab_drain(args.ledger, n_ab_designs=args.n_designs,
                     max_workers=args.workers)
        print(f"ab_drain judged {n} trial(s)")
    elif args.cmd == "fmax-drain":
        n = fmax_drain(args.ledger, platform=args.platform,
                       max_workers=args.workers, max_designs=args.max,
                       place_fast=not args.no_place_fast)
        print(f"fmax_drain characterized {n} design(s)")
    elif args.cmd == "fmax-retry":
        n = fmax_retry(args.ledger, platform=args.platform, max_workers=args.workers,
                       place_fast=not args.no_place_fast)
        print(f"fmax_retry re-queued {n} design(s)")
    elif args.cmd == "ab-enqueue":
        import knowledge_db
        import recipe_lifecycle
        conn = knowledge_db.connect()
        knowledge_db.ensure_schema(conn)
        why = _enqueue_check_mismatch(conn, args.symptom, args.strategy)
        if why:
            conn.close()
            print(f"ab-enqueue refused: {why}", file=sys.stderr)
            return 2
        created = recipe_lifecycle.enqueue_candidate(
            conn, symptom_id=args.symptom, design_class=args.design_class,
            platform=args.platform, strategy=args.strategy)
        conn.close()
        print("enqueued" if created else "already in lifecycle (no-op)")
    elif args.cmd == "demote":
        import knowledge_db
        import recipe_lifecycle
        # Open the canonical store explicitly (module global, so tests that patch
        # knowledge_db.DEFAULT_DB_PATH redirect this). recipe_lifecycle.demote is an
        # idempotent UPSERT to status='shadow', stamping reason into provenance.
        conn = knowledge_db.connect(knowledge_db.DEFAULT_DB_PATH)
        knowledge_db.ensure_schema(conn)
        recipe_lifecycle.demote(
            conn, reason=args.reason, symptom_id=args.symptom,
            design_class=args.design_class, platform=args.platform,
            strategy=args.strategy)
        conn.commit()
        conn.close()
        print(f"demoted {args.strategy} for symptom {args.symptom} "
              f"({args.design_class}/{args.platform}) -> shadow")
    else:
        led = Ledger(args.ledger)
        from collections import Counter
        for state, n in Counter(e["state"] for e in led.entries()).items():
            print(f"{state:10s} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
