#!/usr/bin/env python3
"""Inline recipe A/B planner + judge (engineer-loop spec §5.4).

plan_trial(): pick matched designs from run_violations history (same symptom,
decision-8 relaxation, CHEAPEST first — Phase-0 small-design-first), and define
the two arms. The ORCHESTRATOR executes arms as ordinary ledger entries with
distinct FLOW_VARIANT project dirs; this module never runs flows.

judge(): honest verdict — arm B must be a USABLE signed-off result AND better
(cheaper wall-clock, or equal-cost with fewer fix iters). Both-fail or crashed
arm -> inconclusive, NEVER a win (inherits eval_heuristics invariant 11).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import statistics
import sys

import recipe_lifecycle
from knowledge_db import now_local as _now  # invariant 32: the ONE stamp

HEUR_PATH = os.path.join(os.path.dirname(__file__), "heuristics.json")


def _heur_path() -> str:
    """Resolve the same isolated heuristic store used by ingest and the loop.

    A/B subject selection is part of the experiment state.  Reading the shipped
    heuristics.json while R2G_KNOWLEDGE_DB/R2G_HEURISTICS_PATH points at a sandbox
    silently mixes main-store evidence into an isolated campaign.
    """
    return os.environ.get("R2G_HEURISTICS_PATH") or HEUR_PATH

# An A/B trial copies each subject to <name>_ab{A,B}_<strat8>_<r>. Those copies get
# ingested (they carry the recipe's symptom), so without this guard plan_trial would
# re-select an arm dir as a SUBJECT — copying it again into <...>_abA_..._abA_... and
# polluting run_violations with ever-deeper nests. A/B subjects must be REAL designs.
_ARM_DIR_RE = re.compile(r"_ab[AB]_")


def _is_arm_dir(project_path: str | None) -> bool:
    return bool(project_path) and bool(_ARM_DIR_RE.search(os.path.basename(project_path)))


# ── Evidence-validity guards (P1-16 / P0-10 / P1-11, 2026-07-15) ─────────────
def _is_true(v) -> bool:
    """Strict success coercion: only a real True/1 counts. Guards is_success against
    a NaN (which is truthy in Python — `bool(float('nan'))` is True) leaking a corrupt
    sample in as a 'success' (P1-16)."""
    return v is True or v == 1


def _finite_nonneg(x) -> bool:
    """A usable non-negative finite measurement. A negative wall time or a NaN/Inf
    duration is a corrupt A/B sample that would otherwise drive a bogus cost_tiebreak
    win (P1-16); such values simply drop out of the cost comparison."""
    try:
        xf = float(x)
    except (TypeError, ValueError):
        return False
    return math.isfinite(xf) and xf >= 0.0


def _json_safe(obj):
    """Recursively replace non-finite floats (NaN/Inf) with None so metrics serialize
    with allow_nan=False — a NaN emitted by json.dumps' lax default round-trips as a
    decisive-but-corrupt sample on replay (P1-16)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    return obj


def _runs_exist(conn, *run_ids) -> bool:
    """True iff every run_id is a REAL row in `runs`. A/B evidence must trace to two
    runs that were actually ingested (P0-10, 2026-07-15): a decisive trial citing
    fabricated/foreign run_ids cannot establish a causal experiment, so it must not
    count toward promotion. Any None or unresolved id -> False."""
    for rid in run_ids:
        if not rid:
            return False
        try:
            if conn.execute("SELECT 1 FROM runs WHERE run_id=?",
                            (rid,)).fetchone() is None:
                return False
        except sqlite3.Error:
            return False
    return True


_ARM_OWN_RE = re.compile(r"^(?P<base>.+)_ab(?P<arm>[AB])_(?P<rest>.+)$")


def _arms_owned(conn, key: dict, arm_a_run_id, arm_b_run_id) -> bool:
    """Ownership predicate (2026-07-16 agent-logic issue 1): the two run_ids must
    BE this trial's arms, not merely EXIST in `runs` — two real-but-foreign runs
    (other projects, other platforms) could otherwise certify a decisive win.
    Derived entirely from the database: each run's project_path basename must
    parse as `<base>_ab<ROLE>_<strat8>_<r>` with the CORRECT role (A run in the A
    column, B in B — swapped roles are not an experiment), both arms must share
    the SAME base subject and same `<strat8>_<r>` tail (one planned trial, not a
    mix of two), the tail's strat8 must be THIS trial's strategy prefix (a
    density_relief arm pair cannot certify an antenna trial), and each run's
    platform must match the trial key's (a NULL/empty run platform carries no
    signal and is not held against legacy rows)."""
    strat8 = (key.get("strategy") or "")[:8]
    parsed = {}
    for role, rid in (("A", arm_a_run_id), ("B", arm_b_run_id)):
        try:
            row = conn.execute("SELECT project_path, platform FROM runs "
                               "WHERE run_id=?", (rid,)).fetchone()
        except sqlite3.Error:
            return False
        if not row or not row[0]:
            return False
        m = _ARM_OWN_RE.match(os.path.basename(str(row[0]).rstrip("/")))
        if not m or m.group("arm") != role:
            return False
        if row[1] and key.get("platform") and row[1] != key["platform"]:
            return False
        parsed[role] = (m.group("base"), m.group("rest"))
    if parsed["A"] != parsed["B"]:
        return False              # different subjects or different trial tails
    if strat8 and not parsed["A"][1].startswith(strat8):
        return False              # an arm pair planned for ANOTHER strategy
    # FULL-KEY binding (2026-07-19 audit P0-R2, failure-patterns #52). Everything
    # above constrains subject, role, tail, strategy PREFIX and platform -- but
    # never symptom_id or design_class, so one physical experiment could certify
    # every recipe key that happened to share a subject, strategy and platform.
    # That is not hypothetical: in the committed store arm pair 80696de2/ce5b719f
    # is the SOLE decisive evidence promoting THREE density_relief keys
    # (logic/unknown + bus_heavy/medium + crypto/small, trials 395/397/401), and
    # 8949e7f8/937964ec shadows two core_util_relief keys (400/403).
    #
    # The planner already solved this and the verifier just never read it back:
    # engineer_loop stamps trial_h6 = sha1(symptom|class|platform|strategy)[:6]
    # UPPERCASE into the arm dir (`..._ab<ROLE>_<strat8><TRIAL_H6>_<r>`). So
    # re-derive it and require the tail to carry THIS key's hash.
    #
    # GRANDFATHERED where the tail has no hash: those dirs predate the trial_h6
    # scheme (all 6 decisive committed trials look like `density__0`). Rejecting
    # them would not flip a verdict today -- judge_recipe would simply see no
    # decisive evidence and leave the row unchanged -- but it would make 6 live
    # keys un-re-derivable from evidence nobody can regenerate. Same principle as
    # the absent-provenance_complete carve-out: bind what was recorded, do not
    # retroactively invalidate what predates the recording.
    tail = parsed["A"][1][len(strat8):]
    if re.match(r"^[0-9A-F]{6}", tail):
        want = hashlib.sha1("|".join([
            str(key.get("symptom_id") or ""), str(key.get("design_class") or ""),
            str(key.get("platform") or ""), str(key.get("strategy") or ""),
        ]).encode("utf-8")).hexdigest()[:6].upper()
        if not tail.startswith(want):
            return False          # arms planned for a DIFFERENT recipe key
    return True


def _trial_subject(conn, arm_a_run_id, arm_b_run_id, fallback) -> str:
    """Resolve the independent evidence unit exercised by a trial.

    Prefer ``runs.design_family`` so multiple tops or aliases from one RTL family
    remain one vote. Fall back to the base subject directory when family provenance
    is absent. Repeated arm runs on either identity are pseudo-replicates, not new
    corroboration (P1-11).
    """
    for rid in (arm_b_run_id, arm_a_run_id):
        if not rid:
            continue
        try:
            row = conn.execute("SELECT project_path, design_family, platform "
                               "FROM runs WHERE run_id=?",
                               (rid,)).fetchone()
        except sqlite3.Error:
            row = None
        # A family equal to the run's own PLATFORM is not a family. infer_family
        # takes the project dir's leading token, so any ingest path that names
        # projects `<platform>__...` collapses its entire corpus into one family
        # per platform -- and then every trial on that platform is the SAME
        # subject, wins can never exceed 1, and nothing can clear
        # ab_min_independent_wins()=2. The 2026-10-12 campaign bridge did exactly
        # that: two genuine wins on two unrelated repos both resolved to
        # `family:nangate45` and netted 1w, one short of the gate. Fall through to
        # the per-project subject key, which is still a conservative (never
        # OVER-counting) identity.
        if row and row[1] and (not row[2] or str(row[1]).lower() != str(row[2]).lower()):
            return f"family:{row[1]}"
        if row and row[0]:
            base = _ARM_DIR_RE.split(os.path.basename(str(row[0]).rstrip("/")))[0]
            return f"subj:{base}" if base else f"run:{rid}"
    return f"legacy:{fallback}"

N_DESIGNS_DEFAULT = 2     # min matched designs per trial (spec §5.4)
AB_REPEATS_DEFAULT = 2    # Win 2: k repeats per arm for variance-aware promotion
AB_MIN_INDEPENDENT_WINS_DEFAULT = 2
AB_LCB_Z = 1.0            # z for the lower-confidence bound (mean − z·stderr)
COST_FLOOR = 0.08         # success-tie cost tiebreak: min |Δwall| as a fraction of the
                          # combined mean before it can flip win/loss (2026-06-24 bug #4:
                          # was 1% — promoted on ~3% scheduler jitter)
REDUCTION_FLOOR_DEFAULT = 0.10   # judge v3: min fraction of the control's violation a recipe
                                 # must CREDIBLY remove (LCB) to win. Measured placement noise:
                                 # five no-effect knobs moved summed TNS by 3-6 % with even
                                 # better/worse splits (asap7_timing_20261208, 2026-12-11).


def reduction_floor() -> float:
    """Noise floor for the violation-reduction judge (env R2G_AB_REDUCTION_FLOOR,
    default 0.10 = 10 % of the control's violation). Clamped to [0.01, 0.9]."""
    try:
        v = float(os.environ.get("R2G_AB_REDUCTION_FLOOR", REDUCTION_FLOOR_DEFAULT))
    except (TypeError, ValueError):
        return REDUCTION_FLOOR_DEFAULT
    return min(0.9, max(0.01, v)) if v == v else REDUCTION_FLOOR_DEFAULT


def judge_reduction_ex(a: list[dict], b: list[dict], *,
                       z: float = AB_LCB_Z) -> tuple[str, str] | None:
    """Judge v3 (2026-12-13, user decision): a TIMING or DRC recipe is judged on how much
    of the violation it removes, not on whether the arm reaches zero. Applies only when
    EVERY sample of both arms carries a finite, non-negative ``violation`` magnitude of
    the SAME ``violation_kind`` (timing: TNS magnitude in ns; drc: count of the target
    class, or all classes) -- otherwise None and the caller falls back to the pass/fail
    judge, so a stored pre-v3 trial re-judges exactly as before (reconcile_verdicts).

    r_j = 1 - violation(B_j) / mean(violation(A)) is the fraction of the control's
    violation each recipe repeat removed. win iff LCB(r) > floor, loss iff the upper
    bound < -floor (the recipe credibly made it worse), else inconclusive -- which
    never demotes. floor = max(reduction_floor(), z * coefficient of variation of the
    control repeats), so a jittery control demands a larger effect. A control with no
    violation has nothing to reduce: None (legacy judge, incl. the cost tiebreak)."""
    def _mag(s):
        v = s.get("violation")
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v == v and v >= 0 and v != float("inf") else None
    kinds = {s.get("violation_kind") for s in a + b}
    if len(kinds) != 1 or None in kinds:
        return None
    va, vb = [_mag(s) for s in a], [_mag(s) for s in b]
    if None in va or None in vb:
        return None
    ma = sum(va) / len(va)
    if ma <= 0:
        return None
    r = [1.0 - x / ma for x in vb]
    cv_a = statistics.stdev(va) / ma if len(va) >= 2 else 0.0
    floor = max(reduction_floor(), z * cv_a)
    mean_r = sum(r) / len(r)
    se_r = statistics.stdev(r) / (len(r) ** 0.5) if len(r) >= 2 else 0.0
    if mean_r - z * se_r > floor:
        return "win", "reduction_lcb"
    if mean_r + z * se_r < -floor:
        return "loss", "increase_ucb"
    return "inconclusive", "reduction_within_noise"


def reduction_summary(arm_a_samples: list[dict | None],
                      arm_b_samples: list[dict | None]) -> dict | None:
    """The numbers judge_reduction_ex compared, for metrics_json (None when the trial
    was not reduction-judged): control/recipe mean magnitude, fraction removed, kind."""
    a = [s for s in arm_a_samples if s is not None]
    b = [s for s in arm_b_samples if s is not None]
    if not a or not b or judge_reduction_ex(a, b) is None:
        return None
    va = [float(s["violation"]) for s in a]
    vb = [float(s["violation"]) for s in b]
    ma, mb = sum(va) / len(va), sum(vb) / len(vb)
    return {"kind": a[0].get("violation_kind"), "control_mean": ma, "recipe_mean": mb,
            "fraction_removed": 1.0 - mb / ma, "floor": reduction_floor()}


def ab_repeats() -> int:
    """k repeats per arm (env R2G_AB_REPEATS, default 2). k=2 bounds the k×
    wall-clock multiplier on the already-slow A/B path; k=3 is opt-in for
    high-stakes promotions. <1 is clamped to 1."""
    try:
        return max(1, int(os.environ.get("R2G_AB_REPEATS", AB_REPEATS_DEFAULT)))
    except (TypeError, ValueError):
        return AB_REPEATS_DEFAULT


def ab_min_independent_wins() -> int:
    """Minimum independent RTL-family wins required for automatic promotion."""
    try:
        return max(2, int(os.environ.get(
            "R2G_AB_MIN_INDEPENDENT_WINS", AB_MIN_INDEPENDENT_WINS_DEFAULT)))
    except (TypeError, ValueError):
        return AB_MIN_INDEPENDENT_WINS_DEFAULT


def lcb(samples: list[float], z: float = AB_LCB_Z) -> float:
    """Lower confidence bound = mean − z·stderr. Penalizes a high-variance arm so
    one lucky win cannot promote a recipe (the documented LVS-crash heisenbug).
    A single sample has stderr 0 -> returns the mean; empty -> 0.0."""
    if not samples:
        return 0.0
    n = len(samples)
    mean = sum(samples) / n
    if n < 2:
        return mean
    stderr = statistics.stdev(samples) / (n ** 0.5)
    return mean - z * stderr


def judge_repeated(arm_a_samples: list[dict | None],
                   arm_b_samples: list[dict | None], *,
                   z: float = AB_LCB_Z) -> str:
    """Backward-compatible wrapper: verdict only. See judge_repeated_ex."""
    return judge_repeated_ex(arm_a_samples, arm_b_samples, z=z)[0]


def judge_repeated_ex(arm_a_samples: list[dict | None],
                      arm_b_samples: list[dict | None], *,
                      z: float = AB_LCB_Z) -> tuple[str, str]:
    """Variance-aware (verdict, reason) over k repeats per arm (Win 2). Each sample
    is an arm-result dict {is_success, wall_s?, fix_iters?, outcome_score?} or None
    (crash). Promotion (`win`) requires arm B to sign off at least once AND a
    higher LCB over the binary success-rate than arm A — never a single lucky run.
    On a success tie the cost (wall-clock) tiebreaker decides ONLY if the delta
    clears a variance-aware bound; with <2 repeats per arm (no variance estimate) a
    cost-only difference is 'inconclusive'.

    The reason code makes an inconclusive corpus QUERYABLE (2026-07-04 audit: 193
    of 228 trials were inconclusive with no recorded cause — the dominant failure
    mode, both-arms-never-succeed, was invisible in aggregate and the planner kept
    re-burning flow compute on it). Reasons: arm_no_samples, both_arms_never_succeed,
    b_never_succeeds, success_lcb_delta, cost_tiebreak, success_tie_insufficient_
    repeats, success_tie_cost_within_noise.

    is_success is the authority for a win on every pass/fail check: a never-clean
    arm B can never win there (invariant H4); outcome_score is NOT used to flip the
    verdict. Judge v3 exception (2026-12-13): when both arms carry a measured violation
    magnitude (timing TNS, DRC count) the verdict is the violation REDUCTION
    (judge_reduction_ex) -- a recipe that removes most of a violation without reaching
    zero wins; reasons reduction_lcb / increase_ucb / reduction_within_noise."""
    a = [s for s in arm_a_samples if s is not None]
    b = [s for s in arm_b_samples if s is not None]
    if not a or not b:
        return "inconclusive", "arm_no_samples"   # an arm produced no judgeable result
    reduced = judge_reduction_ex(a, b, z=z)
    if reduced is not None:
        return reduced
    # is_success strictly coerced (P1-16): a NaN is_success is truthy in Python and
    # would otherwise count as a clean arm — the sole authority for a 'win'.
    a_succ = [1.0 if _is_true(s.get("is_success")) else 0.0 for s in a]
    b_succ = [1.0 if _is_true(s.get("is_success")) else 0.0 for s in b]
    if sum(b_succ) == 0:                       # B never signed off -> never a win
        if sum(a_succ) == 0:
            return "inconclusive", "both_arms_never_succeed"
        return "loss", "b_never_succeeds"
    lcb_a, lcb_b = lcb(a_succ, z), lcb(b_succ, z)
    if lcb_b > lcb_a:
        return "win", "success_lcb_delta"
    if lcb_b < lcb_a:
        return "loss", "success_lcb_delta"
    # Tie on success LCB (e.g. both arms reliably sign off): fall back to a
    # wall-clock cost tiebreaker, BUT only flip the verdict when the cost delta
    # clears the COMBINED sampling noise (a variance-aware bound), not a flat ±2%
    # of raw means. Two equally-correct arms doing identical work otherwise
    # oscillate win<->loss on pure flow-time jitter — the 2026-06-23 audit (bug #2)
    # found nangate45 antenna trials 15/16 flipping win/loss on <12s of identical
    # work, demoting a genuinely-good recipe to shadow at random. With <2 repeats
    # per arm there is NO variance estimate, so a cost-only tie is 'inconclusive':
    # a cost-neutral correct recipe stays shadow HONESTLY rather than being
    # promoted/demoted on noise.
    # Only finite, non-negative wall times participate (P1-16): a negative or NaN
    # duration must never manufacture a cost_tiebreak win.
    wa = [float(s["wall_s"]) for s in a if _finite_nonneg(s.get("wall_s"))]
    wb = [float(s["wall_s"]) for s in b if _finite_nonneg(s.get("wall_s"))]
    if len(wa) >= 2 and len(wb) >= 2:
        ma, mb = statistics.mean(wa), statistics.mean(wb)
        se = ((statistics.stdev(wa) ** 2) / len(wa)
              + (statistics.stdev(wb) ** 2) / len(wb)) ** 0.5
        # A success-tie means both arms reliably sign off, so the recipe did NOT change
        # correctness — only a LARGE, DETERMINISTIC wall-clock difference is real signal.
        # Two guards keep flow-time JITTER from flipping the verdict (2026-06-24 audit
        # bug #4: the lone nangate45 antenna promotion rested on a ~3s/3% noise 'win',
        # A=[101,102] vs B=[98,101]):
        #   (a) the delta must clear a variance-aware bound floored at COST_FLOOR=8% of
        #       the combined mean (was 1% — far too small; 3% jitter promoted), AND
        #   (b) it must be SIGN-CONSISTENT across repeats: every cheaper-arm repeat below
        #       every dearer-arm repeat (max(cheaper) < min(dearer)) so k=2 noise with
        #       overlapping distributions can't decide.
        # ZERO variance is still MAXIMAL confidence: a real large cost win (route_relief
        # 37s vs 5400s) clears the 8% floor + strict separation and promotes, preserving
        # the 2026-06-23 se==0 invariant (a deterministic delta must still decide).
        bound = z * max(se, COST_FLOOR * (ma + mb) / 2.0)
        if (ma - mb) > bound and max(wb) < min(wa):
            return "win", "cost_tiebreak"      # B robustly + consistently cheaper than A
        if (mb - ma) > bound and max(wa) < min(wb):
            return "loss", "cost_tiebreak"     # B robustly + consistently dearer than A
        return "inconclusive", "success_tie_cost_within_noise"
    return "inconclusive", "success_tie_insufficient_repeats"


def _evidence_designs(symptom_id: str) -> list[str]:
    """Designs the learner recorded as having EXHIBITED this symptom (pre-fix)."""
    try:
        with open(_heur_path()) as fh:
            heur = json.load(fh)
    except (OSError, ValueError):
        return []
    sym = (heur.get("symptoms") or {}).get(symptom_id) or {}
    return list(sym.get("evidence_designs") or [])


def _allowed_subject(path: str | None, allowed_project_paths: set[str] | None) -> bool:
    """Return whether this historical path is executable in the current A/B round.

    A knowledge store is long-lived, but the current ledger is the authority for
    which project directories a new round may execute.  Passing an allowlist
    therefore makes selection fail closed.  ``None`` preserves read-only legacy
    callers; production planning always supplies a ledger-derived allowlist.
    """
    if not path:
        return False
    if allowed_project_paths is None:
        return True
    try:
        return os.path.realpath(path) in allowed_project_paths
    except OSError:
        return False


def _resolve_evidence(conn, ev_names: list[str], want_platform: str | None,
                      allowed_project_paths: set[str] | None = None) -> list[dict]:
    """Map recipe evidence-design names -> on-disk re-runnable project dirs.

    fix_events/heuristics record the project-dir basename as the design name; the
    runs table carries the absolute project_path. We match a runs row whose
    project_path basename is an evidence name (optionally stripping a `__<plat>`
    suffix), keep the latest row per project, require the dir to still exist, and
    order cheapest-first (Phase-0 small-design-first)."""
    if not ev_names:
        return []
    names = set(ev_names)
    rows = conn.execute(
        "SELECT design_name, project_path, cell_count, platform, "
        "ROW_NUMBER() OVER (PARTITION BY project_path ORDER BY julianday(ingested_at) DESC, run_id DESC) rn "
        "FROM runs").fetchall()
    out, seen = [], set()
    for design_name, project_path, cell_count, plat, rn in rows:
        if rn != 1 or not project_path or project_path in seen:
            continue
        base = os.path.basename(project_path.rstrip("/"))
        if _is_arm_dir(base):
            continue                       # never A/B an A/B arm copy
        stem = base.split("__", 1)[0]
        if base not in names and stem not in names:
            continue
        if want_platform and plat != want_platform:
            continue
        if not _allowed_subject(project_path, allowed_project_paths):
            continue
        if not os.path.isdir(project_path):
            continue
        seen.add(project_path)
        out.append({"design_name": design_name, "project_path": project_path,
                    "cell_count": cell_count or 0})
    out.sort(key=lambda d: d["cell_count"])
    return out


def _symptom_designs(conn, symptom_id: str, want_platform: str | None,
                     allowed_project_paths: set[str] | None = None) -> list[dict]:
    """Designs that DEMONSTRABLY exhibited this symptom, taken from the fix history.

    A successfully-fixed symptom (e.g. ``antenna_diode_repair`` clearing DRC to 0)
    leaves NO row in run_violations — that table is the POST-fix residual snapshot,
    so plan_trial's Tier 1 is structurally blind to exactly the recipes that work.
    But fix_trajectories/fix_events recorded the precise ``project_path`` that hit
    the symptom (resolved OR abandoned), keyed by ``symptom_id``. Resolving from
    there is symptom-confirmed AND on-disk-exact — strictly better than the
    heuristics ``evidence_designs`` name-list (Tier 3 below), which stores the bare
    DESIGN_NAME (``can_tx``) and so (a) misses the campaign's repo-prefixed project
    dirs (``CAN_Bus_Controller_can_tx``) and (b) collides with generic module names
    (``test``/``top``) shared by dozens of unrelated designs.

    (2026-06-22: this was the third reason the live A/B loop never fired — after
    Gate A and the run_violations-only gap — and the one that kept every *successful*
    nangate45 recipe, antenna chief among them, permanently stuck as ``candidate``.)
    """
    paths: set[str] = set()
    for tbl in ("fix_trajectories", "fix_events"):
        try:
            for (pp,) in conn.execute(
                    f"SELECT DISTINCT project_path FROM {tbl} WHERE symptom_id=?",
                    (symptom_id,)):
                if pp:
                    paths.add(pp)
        except sqlite3.OperationalError:
            pass                              # table/column absent on a legacy DB
    if not paths:
        return []
    # Join through runs for cell_count/platform and latest-row-per-project, mirroring
    # _resolve_evidence (cheapest-first, real dirs only, never an A/B arm copy).
    rows = conn.execute(
        "SELECT design_name, project_path, cell_count, platform, "
        "ROW_NUMBER() OVER (PARTITION BY project_path ORDER BY julianday(ingested_at) DESC, run_id DESC) rn "
        "FROM runs").fetchall()
    out, seen = [], set()
    for design_name, project_path, cell_count, plat, rn in rows:
        if rn != 1 or project_path not in paths or project_path in seen:
            continue
        if _is_arm_dir(project_path):
            continue
        if want_platform and plat != want_platform:
            continue
        if not _allowed_subject(project_path, allowed_project_paths):
            continue
        if not os.path.isdir(project_path):
            continue
        seen.add(project_path)
        out.append({"design_name": design_name, "project_path": project_path,
                    "cell_count": cell_count or 0})
    out.sort(key=lambda d: d["cell_count"])
    return out


_EXPORT_RE = re.compile(r"(?m)^\s*(?:override\s+)?export\s+(\w+)\s*=\s*(.*)$")
# An absolute token whose basename carries an extension is a FILE the flow will
# open. Checking every such token -- rather than a hand-picked knob list -- is
# the point: a VERILOG_FILES/SDC_FILE-only check passed 7,491 harvested configs
# that also carry `PDN_TCL = /work/pdn_override.cfg` and
# `TAPCELL_TCL = /work/tapcell_override.tcl`, container paths from the flow that
# produced them, and every gf180 flow then died at
# `No rule to make target '/work/tapcell_override.tcl'` 5 s into floorplan.
_PATHISH = re.compile(r"^/\S*/[^/]+\.[A-Za-z0-9]+$")


def _is_flowable(project_path: str, *, strict: bool = False) -> bool:
    """True when an A/B arm could actually RUN the flow on this subject.

    `os.path.isdir` is not the test. An arm materializes the subject and flows it,
    so the subject's config.mk must still resolve: every VERILOG_FILES entry
    present, and SDC_FILE -- if set -- pointing at a file that exists. A harvested
    corpus run fails the second half on its own, because its config.mk names
    `/work/constraint.sdc`, the CONTAINER path of the flow that produced it.

    Without this, Tier 0/1 would hand plan_arms subjects that abort on their first
    stage, which is the 2026-07-03 ghost-subject failure (`place_arm_incomplete`
    every drain, candidate starved) wearing different clothes: back then the dirs
    were gone, here they exist but cannot flow.

    `strict` splits the two callers, following this module's "unknown is not
    evidence" convention. Tier 0 selects FOR judgeability and demands positive
    proof (strict=True): no config.mk, no subject. Tier 1 only needs to exclude
    subjects it can prove are broken, so a project with no config.mk at all
    passes -- that is an unreadable project, not a stale one, and treating it as
    broken would retire the pre-existing tiers by accident.
    """
    cfg = os.path.join(project_path or "", "constraints", "config.mk")
    if not os.path.isfile(cfg):
        return not strict

    try:
        txt = open(cfg, encoding="utf-8", errors="ignore").read()
    except OSError:
        return False
    knobs = {k: v.strip() for k, v in _EXPORT_RE.findall(txt)}
    # RTL is mandatory: a config with no source cannot flow at all.
    srcs = knobs.get("VERILOG_FILES", "").split()
    if not srcs or not all(os.path.isfile(x) for x in srcs):
        return False
    # Every other file-valued knob must resolve. Only absolute tokens that look
    # like files are judged, so a directory knob or a make expression is left
    # alone rather than guessed at.
    for k, v in knobs.items():
        if k == "VERILOG_FILES":
            continue
        for tok in v.split():
            if _PATHISH.match(tok) and not os.path.exists(tok):
                return False
    return True


def plan_trial(conn, *, symptom_id: str, design_class: str, platform: str,
               strategy: str, n_designs: int = N_DESIGNS_DEFAULT,
               allowed_project_paths: set[str] | None = None,
               retry_project_paths: set[str] | None = None) -> dict | None:
    """Plan within the allowed paths. Prefer fresh projects to retries in each tier."""
    def _q(extra_sql: str, params: tuple) -> list[dict]:
        cur = conn.execute(
            "SELECT r.design_name, r.project_path, r.cell_count "
            "FROM run_violations v JOIN runs r USING(run_id) "
            f"WHERE v.symptom_id=? {extra_sql} "
            "GROUP BY r.design_name ORDER BY MIN(r.cell_count)",
            (symptom_id, *params))
        # Same on-disk filter as _symptom_designs/_resolve_evidence: runs/
        # run_violations are IMMUTABLE history, so a wiped round (clean-slate
        # reset) leaves exhibitor rows whose project dir is gone. Without this,
        # Tier 1 selected ghost subjects (cheapest-first even ranked the tiny
        # wiped `<design>__sky130hd` clones ahead of real dirs) and plan_arms
        # ledger'd arms that could never flow -> place_arm_incomplete every
        # drain, candidate starved (2026-07-03).
        # _is_flowable in EVERY tier, not just Tier 0: an arm materializes the
        # subject and flows it, so a subject that cannot flow aborts on its first
        # stage no matter which tier offered it. A repaired subject, by contrast,
        # legitimately stays reachable here -- engineer_loop._ab_no_contrast is
        # what declares the resulting tie void, rather than this filter hiding it.
        return [dict(zip(("design_name", "project_path", "cell_count"), x))
                for x in cur.fetchall()
                if not _is_arm_dir(x[1]) and x[1] and os.path.isdir(x[1])
                and _allowed_subject(x[1], allowed_project_paths)
                and _is_flowable(x[1])]

    def _trial(designs, level):
        if retry_project_paths:
            # Stable sort keeps the cheapest-first order within each group.
            designs.sort(key=lambda d: os.path.realpath(d["project_path"]) in retry_project_paths)
        return {
            "designs": designs[:n_designs],
            "match_level": level,
            "arm_a": {"exclude_strategy": strategy},
            "arm_b": {"rank_first_strategy": strategy},
            "key": {"symptom_id": symptom_id, "design_class": design_class,
                    "platform": platform, "strategy": strategy},
        }

    # This named physical scope spans timing severity labels, not arbitrary symptoms.
    # Keep the original per-run labels intact; plan only measured eligible subjects.
    import setup_scope
    if dict(symptom_id=symptom_id, design_class=design_class,
            platform=platform, strategy=strategy) == setup_scope.KEY:
        rows = conn.execute(
            "SELECT r.design_name,r.project_path,r.cell_count FROM runs r "
            "JOIN run_violations v USING(run_id) JOIN symptoms s ON s.symptom_id=v.symptom_id "
            "WHERE r.platform='sky130hd' AND r.abc_area=1 AND r.orfs_status='pass' "
            "AND r.wns_ns>=-3.0 AND r.wns_ns<0 AND s.check_type='timing' "
            "AND r.drc_status IN ('clean','clean_beol') AND r.lvs_status='clean' "
            "ORDER BY r.cell_count,r.project_path").fetchall()
        designs, seen = [], set()
        for row in rows:
            name, path, cells = row
            if (name in seen or _is_arm_dir(path) or not path or not os.path.isdir(path)
                    or not _allowed_subject(path, allowed_project_paths)):
                continue
            try:
                with open(os.path.join(path, 'reports', 'route.json')) as f:
                    if json.load(f).get('status') != 'clean':
                        continue
            except (OSError, ValueError):
                continue
            seen.add(name)
            designs.append(dict(design_name=name, project_path=path, cell_count=cells))
        return _trial(designs, 'measured_setup_scope') if len(designs) >= n_designs else None

    # Tier 0 — CURRENT exhibitors on a FLOWABLE project (2026-10-12). The tier
    # that makes a repair recipe judgeable at all.
    #
    # Tier 1 below asks `run_violations` for the symptom over ALL history, and
    # Tier 2 resolves out of fix history. Both can only offer a subject that is
    # already repaired -- Tier 1 because runs/run_violations are immutable
    # history, so a design's OLD violating run still matches after a later run
    # cleared it, and Tier 2 by construction ("a recipe that SUCCEEDS clears the
    # symptom"). A repaired subject makes arm A a treated arm and arm B's forced
    # recipe a no-op, so both arms re-grade the same layout and the trial ties.
    # Measured: antenna_diode_repair holds 94 trials / 0 promotions, 88 of them
    # `fixhist_platform`, with both arms' judgeable metrics identical in all 94 --
    # while carrying 53 `resolved` fix trajectories. engineer_loop's
    # _ab_no_contrast now NAMES that state; this tier is how a trial avoids it.
    #
    # So: the symptom must sit on the design's LATEST ingested run, and the
    # project must still be able to flow. Signoff must also not be blocked on a
    # DIFFERENT check -- an LVS that produced no verdict leaves `is_success`
    # unable to speak for the DRC symptom under test.
    for extra, params, level in (
            ("AND r.design_class=? AND r.platform=?", (design_class, platform),
             "current_exhibitor"),
            ("AND r.platform=?", (platform,), "current_exhibitor_pooled_class")):
        cur = conn.execute(
            "SELECT r.design_name, r.project_path, r.cell_count "
            "FROM run_violations v JOIN runs r USING(run_id) "
            "WHERE v.symptom_id=? "
            "  AND r.run_id = (SELECT r2.run_id FROM runs r2 "
            "                  WHERE r2.project_path = r.project_path "
            "                  ORDER BY r2.ingested_at DESC, r2.run_id DESC "
            "                  LIMIT 1) "
            "  AND (r.lvs_status IS NULL OR r.lvs_status IN ('clean','skipped')) "
            f"{extra} "
            "GROUP BY r.design_name ORDER BY MIN(r.cell_count)",
            (symptom_id, *params))
        designs = [dict(zip(("design_name", "project_path", "cell_count"), x))
                   for x in cur.fetchall()
                   if not _is_arm_dir(x[1]) and x[1] and os.path.isdir(x[1])
                   and _allowed_subject(x[1], allowed_project_paths)
                   and _is_flowable(x[1], strict=True)]
        if len(designs) >= n_designs:
            return _trial(designs, level)

    # Tier 1 — run_violations (POST-fix residual exhibitors of the symptom). NEVER pool
    # across platforms (2026-06-25): an A/B arm flows at the recipe's `platform`, so a
    # sky130hd subject under a nangate45 recipe runs the WRONG platform and the verdict is
    # meaningless. Pool across design_CLASS only (same platform). A recipe with no
    # same-platform subject is honestly unvalidatable (plan_arms escalates it), not
    # validated on a foreign platform.
    for extra, params, level in (
            ("AND r.design_class=? AND r.platform=?", (design_class, platform),
             "exact"),
            ("AND r.platform=?", (platform,), "pooled_class")):
        designs = _q(extra, params)
        if len(designs) >= n_designs:
            return _trial(designs, level)

    # Tier 2 — fix-history exhibitors (symptom-confirmed, on-disk-precise). A recipe
    # that SUCCEEDS clears the symptom, so Tier 1 (run_violations residuals) is empty
    # for exactly the recipes worth promoting. fix_trajectories/fix_events recorded
    # the precise project that hit this symptom_id; resolve straight from there.
    # (2026-06-22: without this, every successful nangate45 recipe — antenna chief
    # among them — was unreachable and stuck forever as a candidate.)
    for want_plat, level in ((platform, "fixhist_platform"),):   # same-platform only
        designs = _symptom_designs(conn, symptom_id, want_plat,
                                   allowed_project_paths)
        if len(designs) >= n_designs:
            return _trial(designs, level)

    # Tier 3 — recipe evidence designs (PRE-fix exhibitors). Last resort: the learner
    # records who exhibited the symptom in heuristics.symptoms[sid].evidence_designs,
    # but as bare DESIGN_NAMEs, so this resolves only legacy same-name project dirs.
    # (2026-06-16: this gap, on top of Gate A, was the second reason the A/B loop had
    # never fired; Tier 2 above now covers the repo-prefixed campaign dirs it misses.)
    for want_plat, level in ((platform, "evidence_platform"),):   # same-platform only
        designs = _resolve_evidence(conn, _evidence_designs(symptom_id), want_plat,
                                    allowed_project_paths)
        if len(designs) >= n_designs:
            return _trial(designs, level)
    return None


def judge(arm_a: dict | None, arm_b: dict | None) -> str:
    """arm dicts: {is_success: bool, wall_s: float|None, fix_iters: int|None}.
    None = the arm crashed / produced no judgeable result."""
    if arm_a is None or arm_b is None:
        return "inconclusive"
    # Strict success + finite-measurement guards (P1-16): a NaN is_success or a
    # negative/NaN wall time / iteration count must not decide a verdict.
    if not _is_true(arm_b.get("is_success")):
        return "inconclusive" if not _is_true(arm_a.get("is_success")) else "loss"
    if not _is_true(arm_a.get("is_success")):
        return "win"                      # B usable where A was not
    wa = float(arm_a["wall_s"]) if _finite_nonneg(arm_a.get("wall_s")) else None
    wb = float(arm_b["wall_s"]) if _finite_nonneg(arm_b.get("wall_s")) else None
    if wa is not None and wb is not None and wb < wa * 0.98:
        return "win"
    ia = arm_a.get("fix_iters") if _finite_nonneg(arm_a.get("fix_iters")) else None
    ib = arm_b.get("fix_iters") if _finite_nonneg(arm_b.get("fix_iters")) else None
    if ia is not None and ib is not None and ib < ia:
        return "win"
    if wa is not None and wb is not None and wb > wa * 1.02:
        return "loss"
    return "inconclusive"


def _journal_verdict(key: dict, verdict: str, tid: int) -> None:
    """Best-effort Tier-B2 journal of the A/B promote/demote DECISION. ADVISORY only
    — knowledge.sqlite (ab_trials + recipe_status) stays the sole source of truth, so
    a silenced or failed journal write must never affect the verdict. Carries
    trial_id so each winning trial maps to exactly one promote action (acceptance
    #4). Runs in record_trial's SERIAL post-join section (engineer-loop spec)."""
    if os.environ.get("R2G_JOURNAL", "1") == "0":
        return
    try:
        import journal_db
        conn = journal_db.connect(
            os.environ.get("R2G_JOURNAL_DB") or journal_db.DEFAULT_JOURNAL_PATH)
        journal_db.ensure_schema(conn)
        atype = "promote" if verdict == "win" else "demote"
        journal_db.append_action(
            conn, project_path="", actor="loop", action_type=atype,
            design=f"recipe:{key['strategy']}", platform=key.get("platform"),
            payload={"strategy": key["strategy"], "symptom_id": key["symptom_id"],
                     "design_class": key.get("design_class"),
                     "trial_id": tid, "verdict": verdict},
            symptom_id=key["symptom_id"])
        conn.close()
    except Exception:                          # telemetry must never break the verdict
        pass


def _vetoed(metrics: dict, verdict: str) -> bool:
    """A retained regression or lack of gain rules out a win, even on replay."""
    return bool(metrics.get("veto") or (verdict == "win" and metrics.get("win_veto")))


def record_trial(conn, *, key: dict, verdict: str, arm_a_run_id: str | None,
                 arm_b_run_id: str | None, metrics: dict,
                 match_level: str | None = None,
                 trial_uuid: str | None = None) -> int:
    # Provenance honesty (failure-patterns #45 + P0-10, 2026-07-15; OWNERSHIP added
    # 2026-07-16 issue 1): a decisive trial is VERIFIABLE only if it traces to two
    # DISTINCT, REAL runs that ARE this trial's own arms (_arms_owned: correct
    # `_ab[AB]_` role per column, same base subject + trial tail, this strategy's
    # strat8, the key's platform). Existence alone let any two real-but-foreign
    # runs certify a decisive win. The write is not refused (a real inconclusive/
    # one-armed trial still carries information), but `provenance_complete` is
    # stamped AUTHORITATIVELY here so a caller cannot self-certify a fabricated
    # pair via metrics. judge_recipe filters the unverifiable rows at the consumer
    # (the "record the truth, filter at the consumer" firewall). A decisive verdict
    # lacking it warns.
    distinct = bool(arm_a_run_id and arm_b_run_id and arm_a_run_id != arm_b_run_id)
    prov_complete = bool(distinct and _runs_exist(conn, arm_a_run_id, arm_b_run_id)
                         and _arms_owned(conn, key, arm_a_run_id, arm_b_run_id))
    metrics = _json_safe(dict(metrics))
    metrics["provenance_complete"] = prov_complete
    # Keep the samples and reason for audit even for a raw numeric verdict.
    if _vetoed(metrics, verdict):
        verdict = "inconclusive"
    if verdict in ("win", "loss") and not prov_complete:
        print(f"WARNING: decisive A/B trial for {key.get('strategy')} "
              f"({key.get('symptom_id')}) lacks two distinct REAL runs OWNED by "
              f"this trial's arms (a={arm_a_run_id}, b={arm_b_run_id}); "
              f"evidence is unverifiable", file=sys.stderr)
    # Idempotent retry guard (P0-16, 2026-07-15): a crash between the trial insert and
    # the arms being marked 'judged' must not double-count the SAME planned trial on
    # restart. A deterministic trial_uuid (engineer_loop derives it from the arm run_ids)
    # makes the insert idempotent — a retry reuses the existing row and only re-judges
    # (judge_recipe is a pure function of the corpus, so re-judging is safe).
    tid = None
    if trial_uuid:
        row = conn.execute("SELECT trial_id FROM ab_trials WHERE trial_uuid=?",
                           (trial_uuid,)).fetchone()
        if row:
            tid = row[0]
    if tid is None:
        cur = conn.execute(
            "INSERT INTO ab_trials (symptom_id, design_class, platform, strategy, "
            "arm_a_run_id, arm_b_run_id, verdict, metrics_json, match_level, ts, "
            "trial_uuid) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (key["symptom_id"], key["design_class"], key["platform"],
             key["strategy"], arm_a_run_id, arm_b_run_id, verdict,
             json.dumps(metrics, sort_keys=True, allow_nan=False), match_level,
             _now(), trial_uuid))
        conn.commit()
        tid = cur.lastrowid
    # 2026-06-24 loop-closure (bugs #2 + #5): derive recipe_status from the recipe's
    # FULL ab_trials corpus, NOT this single verdict. The old `win -> promote / else ->
    # demote` rule (a) demoted a candidate to TERMINAL shadow on a single `inconclusive`
    # (no information) trial with no re-enqueue path, burying recipes the inline harness
    # simply could not differentiate, and (b) let the LAST trial overwrite the status,
    # defeating the per-trial variance-aware LCB (a trailing noisy loss demoted a
    # net-winning recipe). judge_recipe aggregates win/loss over the whole corpus so an
    # inconclusive never demotes and a later win can revive a shadow.
    transition = judge_recipe(conn, **key)
    # Journal the ACTUAL lifecycle transition (Tier B2, advisory), not the raw per-trial
    # verdict: with corpus aggregation a single loss on a net-winning recipe leaves the
    # status unchanged, so journaling 'demote' there would mislead operator forensics
    # (2026-06-24 review L1-02). None -> no transition -> no journal action.
    if transition == "promoted":
        _journal_verdict(key, "win", tid)
    elif transition == "shadow":
        _journal_verdict(key, "loss", tid)
    return tid


def judge_recipe(conn, *, symptom_id: str, design_class: str, platform: str,
                 strategy: str) -> str | None:
    """Set recipe_status from the recipe's FULL ab_trials corpus (2026-06-24 bug #5),
    not the last trial. Only DECISIVE verdicts (win/loss) count — an `inconclusive`
    carries no information (bug #2: never demotes, never buries). Net-positive decisive
    evidence promotes; net-negative demotes to shadow; no/tied decisive evidence leaves
    the status unchanged (a candidate stays candidate and is re-planned next drain; a
    later win can flip a shadow back to promoted). Each trial's verdict is itself already
    k-repeat LCB-gated (Win 2), so the trials ARE the samples — don't double-count repeats.
    Returns the new status, or None when left unchanged."""
    key = dict(symptom_id=symptom_id, design_class=design_class,
               platform=platform, strategy=strategy)
    # A PARKED recipe is never judgeable (2026-07-19 audit P0-N1,
    # failure-patterns #52). 'parked' means precisely "the A/B harness cannot
    # differentiate this strategy's arms", so ANY decisive verdict carrying its
    # key is spurious by construction — typically a trial planned before the
    # park that outlived it. Leaving the corpus unread here (rather than only
    # blocking promote) also stops such a trial from demoting or re-opening the
    # row. record_trial still writes the trial: honest history, filtered at the
    # consumer — the same firewall the provenance filter below uses.
    if recipe_lifecycle.get_status(conn, default="", **key) == "parked":
        return None
    rows = conn.execute(
        "SELECT verdict, metrics_json, arm_a_run_id, arm_b_run_id, trial_id "
        "FROM ab_trials WHERE symptom_id=? AND "
        "design_class=? AND platform=? AND strategy=?",
        (symptom_id, design_class, platform, strategy)).fetchall()
    # P0-1 (failure-patterns #48, 2026-07-14): a DECISIVE trial whose metrics stamp
    # provenance_complete EXPLICITLY False cannot be traced back to two DISTINCT REAL
    # arm runs (missing/identical/fabricated run_ids — #45 + P0-10), so its win/loss is
    # UNVERIFIABLE and must NOT drive a lifecycle transition. record_trial still WRITES
    # the row (honest history + the loud warning) — the firewall is "record the truth,
    # filter at the consumer" — but the judge excludes it HERE. An ABSENT
    # provenance_complete key is a legacy pre-#45 trial, grandfathered as countable so
    # the committed corpus's verdicts stay stable (0 rows are explicitly False today).
    # P0-R3 (2026-07-19 audit, failure-patterns #52) — QUARANTINE FORWARD ONLY,
    # per the 2026-07-20 operator ruling. An ABSENT provenance_complete used to be
    # grandfathered as countable, so 77 decisive legacy trials with NULL arm
    # run_ids — evidence nobody can trace to two distinct real runs — could still
    # drive a NEW promotion. They no longer count for any transition.
    #
    # This does NOT demote anything. A key whose only decisive evidence is legacy
    # simply nets 0w0l, and judge_recipe's `return None` leaves its lifecycle
    # state exactly as it stands — so the 21 keys currently promoted on legacy
    # evidence stay promoted (the standing 0-flips discipline) while no legacy row
    # can move a key from here on. New verified evidence still governs normally,
    # including demoting a legacy-promoted key that now loses.
    #
    # An absent-provenance row that DOES carry both arm run_ids is reconstructible,
    # so it gets the same live re-derivation as a True-stamped row rather than
    # being written off.
    excluded_legacy = 0

    def _verifiable(mj, a_rid, b_rid, verdict) -> bool:
        nonlocal excluded_legacy
        try:
            m = json.loads(mj) if mj else {}
        except (TypeError, ValueError):
            m = {}
        # An older replay may have changed the verdict without clearing its
        # original veto. Never let that row vote for promotion or demotion.
        if not isinstance(m, dict) or _vetoed(m, verdict):
            return False
        pc = m.get("provenance_complete")
        if pc is False:
            return False
        if pc is None and (a_rid is None or b_rid is None):
            excluded_legacy += 1               # legacy_unverified: visible, not countable
            return False
        # Defense-in-depth (2026-07-16 issue 1): a stamped-True flag is RE-DERIVED
        # against the LOCAL store at judge time — a merged bundle's (or rerouted
        # caller's) self-certified stamp whose runs don't resolve locally as this
        # trial's own arms must not drive a transition here.
        return (_runs_exist(conn, a_rid, b_rid)
                and _arms_owned(conn, dict(key), a_rid, b_rid))
    # Collapse the decisive corpus to INDEPENDENT SUBJECTS before counting (P1-11,
    # 2026-07-15): N pseudo-replicated trials on ONE base design are ONE vote, not N,
    # so a reused subject cannot masquerade as N-fold corroboration. Each subject nets
    # its own win/loss balance; a net-positive subject counts as one win, net-negative
    # one loss, a tie no vote. Legacy NULL-run_id rows fall back to a per-row subject
    # key (_trial_subject), so every committed verdict is byte-for-byte unchanged
    # (each such row already counted once).
    net: dict[str, int] = {}
    for v, mj, a_rid, b_rid, tid in rows:
        if v not in ("win", "loss") or not _verifiable(mj, a_rid, b_rid, v):
            continue
        subj = _trial_subject(conn, a_rid, b_rid, tid)
        net[subj] = net.get(subj, 0) + (1 if v == "win" else -1)
    wins = sum(1 for bal in net.values() if bal > 0)
    losses = sum(1 for bal in net.values() if bal < 0)
    if excluded_legacy and not (wins or losses) and os.environ.get("R2G_AB_VERBOSE"):
        # Silence here would look identical to "no evidence exists", which is the
        # state the quarantine exists to make visible — but a full re-judge walks
        # ~114 keys, so this is opt-in rather than default stderr noise. The
        # durable, always-available view is observe.solution_origin, which reports
        # these rows under transfer_evidence/legacy_unverified.
        print(f"NOTE: {excluded_legacy} decisive legacy trial(s) with untraceable arm "
              f"run_ids not counted for {key['symptom_id'][:8]}/{key['design_class']}/"
              f"{key['platform']}/{key['strategy']}; state unchanged (legacy_promoted). "
              f"Re-validate via `engineer_loop ab-enqueue`.", file=sys.stderr)
    min_wins = ab_min_independent_wins()
    if wins > losses and wins >= min_wins:
        recipe_lifecycle.promote(conn, evidence=f"ab_corpus:{wins}w{losses}l", **key)
        return "promoted"
    if losses > wins:
        recipe_lifecycle.demote(conn, reason=f"ab_corpus:{wins}w{losses}l", **key)
        return "shadow"
    if wins or losses:
        # TIED decisive evidence (2026-07-16 agent-logic issue 2): the state must be
        # a pure function of the corpus, not of insertion order. Returning None here
        # let the FIRST decisive row's transition survive the tie (win-then-loss
        # stayed promoted, loss-then-win stayed shadow — opposite lifecycle states
        # from the SAME net corpus). A tie is unresolved evidence: back to
        # 'candidate' for re-validation, never an inherited transient promotion.
        reason = (f"ab_corpus_tie:{wins}w{losses}l" if wins == losses else
                  f"ab_corpus_insufficient:{wins}w{losses}l:need{min_wins}")
        recipe_lifecycle.revalidate(conn, reason=reason, **key)
        return "candidate"
    return None                                # no decisive evidence: unchanged


def auto_demote_on_regression(conn, *, key: dict, window: int = 2) -> bool:
    """Spec §7: a PROMOTED recipe with `window` consecutive live regressions on
    its symptom IN ITS OWN VALIDATED DOMAIN is auto-demoted + escalated.

    Scoped (2026-07-16 agent-logic issue 8 — was symptom+strategy only, so two
    asap7/cpu failures demoted the nangate45/crypto recipe they never touched):
    evidence counts ONLY when it is (a) provenance 'live' — a backfilled
    historical import is not a live regression; (b) the lifecycle key's OWN
    platform; and (c) the key's OWN design_class, resolved through the event
    project's latest ingested run (an event whose project has no ingested run
    carries no class evidence and is excluded — exact-domain demotion only).
    Cross-platform/cross-class failures are TRANSFER signal for the learner's
    ranking, never grounds to disable a recipe in the exact domain that
    validated it. Returns True if demoted."""
    rows = conn.execute(
        "SELECT fe.verdict FROM fix_events fe "
        "LEFT JOIN (SELECT project_path, design_class, "
        "   ROW_NUMBER() OVER (PARTITION BY project_path "
        "     ORDER BY julianday(ingested_at) DESC, run_id DESC) rn FROM runs) r "
        "  ON r.project_path = fe.project_path AND r.rn = 1 "
        "WHERE fe.symptom_id=? AND fe.strategy=? AND fe.platform=? "
        "  AND fe.provenance='live' AND r.design_class=? "
        "ORDER BY fe.fix_event_id DESC LIMIT ?",
        (key["symptom_id"], key["strategy"], key["platform"],
         key["design_class"], window)).fetchall()
    if len(rows) == window and all(r[0] == "regression" for r in rows):
        recipe_lifecycle.demote(conn, reason="repeated_regression", **key)
        import escalations
        escalations.open_escalation(
            conn, design=f"recipe:{key['strategy']}", project_path="",
            run_id=None, reason="repeated_regression",
            symptom_id=key["symptom_id"],
            notes=json.dumps(key, sort_keys=True))
        return True
    return False


# --- Verdict reconciliation (formerly reconcile_ab_verdicts.py, 2026-06-26 honesty fix;
# folded in 2026-07-18 — it is pure A/B-trial maintenance over THIS module's judge) ----
#
# A trial's verdict is FROZEN at record time. When judge_repeated's math is later
# hardened (e.g. the 2026-06-25 success-tie tiebreak: COST_FLOOR + strict
# max(wb) < min(wa) separation that stopped wall-clock JITTER from deciding a tie
# between two equally-correct arms), verdicts recorded under the OLD rule stay in
# the corpus, and judge_recipe counts those frozen strings — a recipe can sit
# promoted/shadow on evidence the current code would never emit (observed on
# nangate45, 2026-06-26 adversarial audit: antenna_diode_repair promoted on
# ab_corpus:3w1l where every trial's arms diverged only on wall_s by 2-11s).
#
# reconcile_verdicts() re-derives each trial's verdict from its stored
# metrics_json via the CURRENT judge_repeated for trials with full samples.
# Full vetoes force inconclusive. A win_veto only excludes a win. Sparse records keep their
# stored verdict. Reconciliation then re-runs judge_recipe per
# affected key. Because judge_recipe leaves an already-promoted/shadow recipe
# UNCHANGED when its corpus nets to ZERO decisive evidence, this also EXPLICITLY
# reverts such an ab_corpus-provenanced recipe back to `candidate` so it
# re-validates honestly. A REAL divergent win (is_success differs) survives.
# Idempotent and single-transaction; touches only ab_trials.verdict +
# recipe_status, never runs/failure_events, so the honesty gates stay green.

def _recompute_verdict(metrics_json: str | None, stored: str) -> str:
    """Re-derive a trial's verdict from its stored A_samples/B_samples via the
    CURRENT judge_repeated. Vetoes take precedence even on sparse records."""
    try:
        m = json.loads(metrics_json) if metrics_json else {}
    except (TypeError, ValueError):
        return stored
    if not isinstance(m, dict):
        return stored
    # The sample judge cannot reconstruct eligibility, rollback or regression
    # checks from final scores. A persisted veto survives every re-score.
    if m.get("veto"):
        return "inconclusive"
    a, b = m.get("A_samples"), m.get("B_samples")
    verdict = stored
    if isinstance(a, list) and isinstance(b, list) and a and b:
        verdict = judge_repeated(a, b)
    return "inconclusive" if _vetoed(m, verdict) else verdict


def reconcile_verdicts(conn, *, dry_run: bool = False) -> dict:
    """Re-judge every ab_trial from its metrics, re-derive recipe_status per
    affected key, and revert any now-evidence-less promoted/shadow recipe to
    candidate. Returns a summary dict (verdicts_flipped, keys_rejudged,
    reverted_to_candidate)."""
    rows = conn.execute(
        "SELECT trial_id, symptom_id, design_class, platform, strategy, verdict, "
        "metrics_json FROM ab_trials").fetchall()
    flipped, affected = [], set()
    for tid, sym, dc, plat, strat, verdict, mj in rows:
        nv = _recompute_verdict(mj, verdict)
        if nv != verdict:
            flipped.append({"trial_id": tid, "from": verdict, "to": nv,
                            "key": (sym, dc, plat, strat)})
            affected.add((sym, dc, plat, strat))
            if not dry_run:
                conn.execute("UPDATE ab_trials SET verdict=? WHERE trial_id=?", (nv, tid))
    rejudged, reverted = [], []
    if not dry_run:
        for sym, dc, plat, strat in sorted(affected):
            key = dict(symptom_id=sym, design_class=dc, platform=plat, strategy=strat)
            d = conn.execute(
                "SELECT SUM(verdict='win'), SUM(verdict='loss') FROM ab_trials WHERE "
                "symptom_id=? AND design_class=? AND platform=? AND strategy=?",
                (sym, dc, plat, strat)).fetchone()
            wins, losses = d[0] or 0, d[1] or 0
            transition = judge_recipe(conn, **key)
            if transition:
                rejudged.append({"key": key, "to": transition})
            # judge_recipe returns None (status UNCHANGED) when the corpus nets to zero
            # decisive evidence, so a recipe promoted/demoted under the old judge stays put.
            # Revert it: its A/B strength was fabricated, so re-validate it as a candidate.
            prov_row = conn.execute(
                "SELECT provenance FROM recipe_status WHERE symptom_id=? AND design_class=? "
                "AND platform=? AND strategy=?", (sym, dc, plat, strat)).fetchone()
            prov = (prov_row[0] if prov_row else "") or ""
            status = recipe_lifecycle.get_status(conn, **key)
            if (wins == 0 and losses == 0 and status in ("promoted", "shadow")
                    and prov.startswith("ab_corpus")):
                recipe_lifecycle._set(conn, "candidate",
                                      "reconcile:no_decisive_evidence", **key)
                reverted.append({"key": key, "from": status})
        conn.commit()
    return {"trials_scanned": len(rows), "verdicts_flipped": flipped,
            "keys_rejudged": rejudged, "reverted_to_candidate": reverted}


def main(argv=None) -> int:
    """CLI: `ab_runner.py reconcile-verdicts [--db PATH] [--dry-run]`."""
    import argparse
    import knowledge_db
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("reconcile-verdicts",
                        help="re-judge stored trials with the CURRENT judge")
    pr.add_argument("--db", default=None, help="knowledge.sqlite (default: autodetect)")
    pr.add_argument("--dry-run", action="store_true",
                    help="report what WOULD change without writing")
    args = ap.parse_args(argv)
    conn = knowledge_db.connect(args.db) if args.db else knowledge_db.connect()
    knowledge_db.ensure_schema(conn)
    out = reconcile_verdicts(conn, dry_run=args.dry_run)
    tag = " (DRY RUN)" if args.dry_run else ""
    print(f"trials_scanned={out['trials_scanned']} "
          f"verdicts_flipped={len(out['verdicts_flipped'])} "
          f"keys_rejudged={len(out['keys_rejudged'])} "
          f"reverted_to_candidate={len(out['reverted_to_candidate'])}{tag}")
    for f in out["verdicts_flipped"]:
        print(f"  trial {f['trial_id']}: {f['from']} -> {f['to']}  "
              f"{'/'.join(str(x) for x in f['key'])}")
    for r in out["reverted_to_candidate"]:
        k = r["key"]
        print(f"  REVERT {r['from']} -> candidate: {k['strategy']} "
              f"{k['design_class']}/{k['platform']} sym={k['symptom_id'][:8]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
