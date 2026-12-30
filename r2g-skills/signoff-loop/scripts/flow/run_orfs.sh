#!/usr/bin/env bash
set -euo pipefail

# Optional accounting starts before preflight: a wrapper call is not proof that
# make ran. The PATH shim separately records actual make starts and exits.
if [[ -n "${R2G_ORFS_AUDIT_FILE:-}" && "${R2G_SOURCE_ONLY:-0}" != 1 ]]; then
  _R2G_AUDIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  export R2G_ORFS_AUDIT_FILE="$(realpath -m "$R2G_ORFS_AUDIT_FILE")"
  export R2G_ORFS_AUDIT_WRAPPER_ID="orfs-$$-$(date +%s%N)"
  export R2G_ORFS_AUDIT_PROJECT="$(realpath -m "${1:-.}")"
  export R2G_ORFS_AUDIT_PLATFORM="${2:-sky130hd}"
  _r2g_audit_wrapper() {
    env -u PYTHONHOME -u PYTHONPATH -u PYTHONSAFEPATH \
      "${R2G_ORFS_AUDIT_PYTHON:-python3}" "$_R2G_AUDIT_DIR/orfs_audit.py" \
      wrapper "$1" "$$" "${2:-0}" || true
  }
  _r2g_audit_wrapper wrapper_start
  trap '_r2g_audit_wrapper wrapper_end "$?"' EXIT
fi

# usage: run_orfs.sh <project-dir> [platform] [flow_variant]
# Runs OpenROAD-flow-scripts backend for the given project.
# Expects <project-dir>/constraints/config.mk and constraint.sdc to exist.
# Results are collected back into <project-dir>/backend/
# Optional flow_variant (default: derived from project dir) isolates ORFS work directories.
# Set ORFS_TIMEOUT (seconds) to limit runtime (default: 7200 = 2 hours).
# Set ORFS_MAX_CPUS=N to cap the flow at N threads (NUM_CORES, when that is unset).
# It is a thread cap, not a cpuset. Set ORFS_CPU_SET to pin the flow to an explicit
# taskset-compatible CPU list; concurrent workers need DISJOINT sets.

PROJECT_DIR="${1:-}"
PLATFORM="${2:-sky130hd}"   # sky130hd is the reference platform: STRICT-READY and
                            # clean-able. asap7 is CONDITIONAL (#57): it runs only on a
                            # host with the Calibre apparatus, see the gate below
# Derive FLOW_VARIANT from project directory basename to isolate ORFS work dirs
# per project config (e.g., swerv_cfg1 vs swerv_cfg2 get separate directories).
# This prevents directory collisions when multiple configs share the same DESIGN_NAME.
if [[ -n "${3:-}" ]]; then
  FLOW_VARIANT="$3"
elif [[ -n "$PROJECT_DIR" && -d "$PROJECT_DIR" ]]; then
  FLOW_VARIANT="$(basename "$(cd "$PROJECT_DIR" && pwd)")"
else
  FLOW_VARIANT="base"
fi
FROM_STAGE="${FROM_STAGE:-}"

# --- Self-heal stale ORFS stage-hook paths (failure-patterns.md #39) ---
# The skill tree moved r2g-rtl2gds/ -> r2g-skills/signoff-loop/ (2026-07-07 split),
# orphaning absolute POST_*_TCL hook paths baked into config.mk — especially old
# A/B-arm copies generated PRE-split and never regenerated (primaries were). A dead
# hook path makes ORFS `source` abort the stage (global_place.tcl: "couldn't read
# file ... no such file or directory"), which the loop then mislabels 'unseen_crash'
# — an arm that dies on a dead hook never diverges, starving the A/B evidence.
# Repoint any *_TCL hook whose file is MISSING to the same-basename file under THIS
# script's canonical orfs_hooks/ sibling. Conservative: only ever rewrites a BROKEN
# path; a valid path (even outside orfs_hooks/) is left untouched. Atomic in-place so
# a concurrently-spawned reader never sees a truncated config.mk.
HOOKS_DIR="${R2G_ORFS_HOOKS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/orfs_hooks" 2>/dev/null && pwd || true)}"
_heal_hook_paths() {  # $1 = config.mk to heal in place
  local cfg="$1" changed=0 tmp line prefix path base cand
  [[ -f "$cfg" ]] || return 0
  tmp="$(mktemp "${cfg}.heal.XXXXXX" 2>/dev/null)" || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^([[:space:]]*export[[:space:]]+[A-Z0-9_]*_TCL[[:space:]]*=[[:space:]]*)(.+\.tcl)[[:space:]]*$ ]]; then
      prefix="${BASH_REMATCH[1]}"; path="${BASH_REMATCH[2]}"
      if [[ ! -f "$path" ]]; then
        base="$(basename "$path")"; cand="$HOOKS_DIR/$base"
        if [[ -n "$HOOKS_DIR" && -f "$cand" ]]; then
          line="${prefix}${cand}"; changed=1
          echo "run_orfs: healed stale hook path -> $cand (was: $path)" >&2
        else
          echo "run_orfs: WARNING stale hook path '$path' and no '$base' in '$HOOKS_DIR' — stage may abort" >&2
        fi
      fi
    fi
    printf '%s\n' "$line" >>"$tmp"
  done <"$cfg"
  if [[ "$changed" == 1 ]]; then mv -f "$tmp" "$cfg"; else rm -f "$tmp"; fi
}
# Self-test hook: heal a given config.mk and exit (lets the pytest suite exercise the
# migration without a full ORFS project). Mirrors campaign_resume_waves.sh's
# R2G_GUARD_SELFTEST (#37).
if [[ -n "${R2G_SELFTEST_HEAL_HOOKS:-}" ]]; then
  _heal_hook_paths "$R2G_SELFTEST_HEAL_HOOKS"; exit 0
fi

# --- Tier-0 journal hooks (engineer-loop spec §5.2) — never break the flow ---
KNOWLEDGE_DIR_J="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../knowledge" && pwd)"
JOURNAL="${R2G_JOURNAL_CLI:-$KNOWLEDGE_DIR_J/journal_db.py}"

_journal_stage() {  # stage status elapsed_s log_file — never breaks the flow
  local stage="$1" status="$2" elapsed="$3" log="$4"
  python3 "$JOURNAL" action --project "$PROJECT_DIR" --actor loop \
    --type tool_invoke --platform "${PLATFORM:-}" \
    --payload "{\"stage\":\"$stage\",\"status\":\"$status\",\"elapsed_s\":$elapsed,\"log\":\"$log\",\"cmd\":\"make $stage\"}" \
    ${R2G_JOURNAL_DB:+--db "$R2G_JOURNAL_DB"} 2>/dev/null || true
  [[ -f "$log" ]] && python3 "$JOURNAL" summarize --project "$PROJECT_DIR" \
    --stage "$stage" --tool openroad --log "$log" --status "$status" \
    ${R2G_JOURNAL_DB:+--db "$R2G_JOURNAL_DB"} 2>/dev/null || true
}

# --- Collision-resistant run identity + per-workspace lock (full-pipeline Issue 9) ---
# Two same-second invocations used to share one backend/RUN_<ts> dir (1s timestamp, no
# PID) and interleave stage_log.jsonl rows; and nothing serialized the shared ORFS
# workspace, so same-variant runs raced clean_all-vs-build. Defined before the
# source-only return so the pytest suite can exercise them in isolation.
_r2g_new_backend_dir() {  # base -> echoes "<dir>\t<RUN_TAG>" for a freshly-CREATED unique dir
  # Keep the sortable RUN_<ts> prefix (consumers glob RUN_* and sort lexically/by-mtime;
  # none parse the timestamp back out) and append PID + randomness. mkdir (no -p on the
  # leaf) fails on an existing dir, so a collision regenerates the suffix (bounded).
  local base="$1" tag dir i
  mkdir -p "$base" || return 1
  for i in 1 2 3 4 5 6 7 8; do
    tag="RUN_$(date +%Y-%m-%d_%H-%M-%S)_$$_$(printf '%04x' "$RANDOM")"
    dir="$base/$tag"
    if mkdir "$dir" 2>/dev/null; then
      printf '%s\t%s' "$dir" "$tag"
      return 0
    fi
  done
  return 1
}

# ORFS extracts the first '-period' token literally. For the agent's SDC
# that token is $_per, so make's shell writes an empty clock_period.txt.
# Read the current project SDC on every staging pass, including old projects
# and branches which edit the clock after sizing. Never evaluate Tcl here.
_r2g_stage_abc_clock() {
  local staged_config="$1" project_sdc="$2" platform="$3"
  [[ ! -v ABC_CLOCK_PERIOD_IN_PS ]] || return 0
  grep -Eq '^[[:blank:]]*set[[:blank:]]+_per[[:blank:]]' "$project_sdc" || return 0
  python3 - "$staged_config" "$project_sdc" "$platform" <<'PY'
from decimal import Decimal
from pathlib import Path
import re
import sys

config, sdc, platform = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
# Match project.SDC_TEMPLATE only. Leave custom and multi-clock SDCs to ORFS.
scale = {"asap7": 1, "nangate45": 1000, "sky130hd": 1000, "gf180": 1000}.get(platform)
cfg = config.read_text(errors="replace")


def assigned(key):
    return re.findall(r"(?m)^[ \t]*(?:override[ \t]+)?(?:export[ \t]+)?" + key +
                      r"[ \t]*[:?+]?=[ \t]*(.*?)[ \t]*$", cfg)


if (not scale or assigned("PLATFORM") != [platform] or assigned("SDC_FILE") != [str(sdc)]
        or assigned("ABC_CLOCK_PERIOD_IN_PS")):
    sys.exit(0)
text = sdc.read_text(errors="replace")
# Match command positions so a top named 'source' or 'create_clock' also works.
commands = re.findall(r"(?m)(?:^|[;{\[])[ \t]*(create_clock|create_generated_clock|set_units|source)\b", text)
if commands != ["create_clock", "create_clock"]:
    sys.exit(0)
if re.findall(r"(?m)^[ \t]*(create_clock\b.*)$", text) != [
    "create_clock -name core_clk -period $_per [lindex $cand 0]",
    "create_clock -name virtual_clk -period $_per",
]:
    sys.exit(0)
values = re.findall(r"(?m)^[ \t]*set[ \t]+_per[ \t]+(.*?)[ \t]*$", text)
if len(values) != 1 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?", values[0]):
    sys.exit(0)
period = Decimal(values[0]) * scale
if period > 0:
    # This is only the disposable copy. Project/recipe and make overrides win.
    with config.open("a") as out:
        out.write(f"\nexport ABC_CLOCK_PERIOD_IN_PS ?= {period.normalize():f}\n")
PY
}

# The workspace lock helpers are shared with the signoff checkers, which restage
# into the same workspace (_restage_for_signoff.sh).
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/_workspace_lock.sh"

# Test seam: allow sourcing helpers without executing the flow.
[[ "${R2G_SOURCE_ONLY:-0}" == "1" ]] && return 0 2>/dev/null
# --- end Tier-0 journal hooks ---

# ORFS_MAX_CPUS used to be `taskset -c 0-(N-1)`: the SAME cores 0..N-1 for every
# flow, so N concurrent flows contended for N cores (15 flows at ORFS_MAX_CPUS=4
# drove loadavg past 700; CORRECTIONS #17). It is now a thread cap: it becomes
# NUM_CORES, which sizes openroad's -threads and, through _env.sh, the OpenMP/MKL
# pools. An explicit NUM_CORES wins. Set before _env.sh so the pools follow it.
if [[ -n "${ORFS_MAX_CPUS:-}" ]]; then
  if [[ ! "$ORFS_MAX_CPUS" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: ORFS_MAX_CPUS='$ORFS_MAX_CPUS' is not a positive integer" >&2
    exit 2
  fi
  export NUM_CORES="${NUM_CORES:-$ORFS_MAX_CPUS}"
fi
# An explicit ORFS_CPU_SET with no count sizes the budget from the set. Measured
# here, not left to _env.sh: _env.sh runs before taskset applies, so its nproc
# would be the host's, and GNU nproc (ORFS's own default) honours the exported
# OMP_NUM_THREADS over the affinity mask.
if [[ -n "${ORFS_CPU_SET:-}" ]]; then
  if [[ ! "$ORFS_CPU_SET" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]]; then
    echo "ERROR: ORFS_CPU_SET must be a taskset CPU list, got '$ORFS_CPU_SET'" >&2
    exit 64
  fi
  if [[ -z "${NUM_CORES:-}" ]]; then
    NUM_CORES="$(env -u OMP_NUM_THREADS -u OMP_THREAD_LIMIT taskset -c "$ORFS_CPU_SET" nproc)" \
      || { echo "ERROR: ORFS_CPU_SET='$ORFS_CPU_SET' is not usable here" >&2; exit 64; }
    export NUM_CORES
  fi
fi

# Auto-detect ORFS + tools (honors ORFS_ROOT / *_EXE env overrides)
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"

if [[ -n "${R2G_ORFS_AUDIT_FILE:-}" ]]; then
  if [[ -z "${R2G_ORFS_REAL_MAKE:-}" ]]; then
    _r2g_make_path="$(command -v make || true)"
    if [[ "$_r2g_make_path" != "$_R2G_AUDIT_DIR/orfs_audit_bin/make" ]]; then
      export R2G_ORFS_REAL_MAKE="$_r2g_make_path"
    fi
  fi
  export PATH="$_R2G_AUDIT_DIR/orfs_audit_bin:$PATH"
fi

# Absolute path to this script dir BEFORE any cd (resume_lineage.py lives here).
FLOW_SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -z "${ORFS_ROOT:-}" || ! -d "$FLOW_DIR" ]]; then
  echo "ERROR: ORFS not found. Set ORFS_ROOT to your OpenROAD-flow-scripts checkout." >&2
  exit 1
fi

if [[ -z "$PROJECT_DIR" ]]; then
  echo "usage: run_orfs.sh <project-dir> [platform]" >&2
  exit 1
fi

PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
CONFIG_MK="$PROJECT_DIR/constraints/config.mk"
SDC_FILE="$PROJECT_DIR/constraints/constraint.sdc"

if [[ ! -f "$CONFIG_MK" ]]; then
  echo "ERROR: config.mk not found at $CONFIG_MK" >&2
  exit 1
fi

# Platform gate: refuse BEFORE any ORFS work a platform this host cannot sign off.
# The single source of truth is platform_capability.unsupported_reason(), so the flow,
# check_env.sh, the agent and the UI can never disagree. asap7 is CONDITIONAL: it runs
# exactly when the Calibre apparatus is present (Calibre, a reachable licence, the
# official r1p7 DRC and LVS decks, the ASAP7-capable OpenROAD); the refusal lists what
# is missing. Exit 65 == R2G_UNSUPPORTED_PLATFORM.
# R2G_ALLOW_UNSUPPORTED_PLATFORM=1 lets a deliberate FLOW experiment through; signoff
# still reads `skipped` without the apparatus, never clean.
_UNSUP=$(python3 -c '
import os, sys
sys.path.insert(0, os.path.dirname("'"${BASH_SOURCE[0]}"'") or ".")
try:
    import platform_capability as pc
except Exception:
    sys.exit(0)                     # never block a flow on a probe import failure
r = pc.unsupported_reason(sys.argv[1], env=dict(os.environ), flow_dir=os.environ.get("FLOW_DIR"))
print(r or "", end="")
' "$PLATFORM" 2>/dev/null || true)
if [[ -n "$_UNSUP" ]]; then
  echo "ERROR: platform '$PLATFORM' is NOT AVAILABLE on this host: $_UNSUP" >&2
  echo "       '$PLATFORM' is a conditional platform: it is enabled automatically once every" >&2
  echo "       item is configured (references/calibre-signoff.md). See what is missing with:" >&2
  echo "         bash $(dirname "${BASH_SOURCE[0]}")/check_env.sh --platform $PLATFORM" >&2
  echo "       Always available: nangate45, sky130hd, sky130hs, gf180, ihp-sg13g2." >&2
  echo "       Re-target this project with:" >&2
  echo "         python3 tools/setup_rtl_designs.py --platform sky130hd --force" >&2
  echo "       To run the flow anyway (signoff will read SKIPPED, never clean):" >&2
  echo "         R2G_ALLOW_UNSUPPORTED_PLATFORM=1 $0 $*" >&2
  exit 65
fi

if [[ "$PLATFORM" == "asap7" ]]; then
  # ASAP7 runs its own OpenROAD only when one is declared (the pin-access-fix build);
  # otherwise the pinned stock OpenROAD with the side-safe cell LEF. Every other platform
  # is untouched either way.
  if [[ -n "${R2G_ASAP7_OPENROAD_EXE:-}" ]]; then
    export OPENROAD_EXE="$R2G_ASAP7_OPENROAD_EXE"
    echo "NOTE: asap7 flow uses R2G_ASAP7_OPENROAD_EXE=$OPENROAD_EXE (pin-access route: patched)"
  else
    echo "NOTE: asap7 flow uses the stock OpenROAD + side-safe cell LEF (pin-access route: stock)"
  fi
  # The frozen baseline apparatus (asymmetric-VIA12 tech LEF, the route's pin-window cell
  # LEF, M1/M2/M3 PDN, via-in-pin on M1) is part of the platform: a config that does not set
  # it gets it appended, so config.mk stays the record of what ran. A repair recipe's
  # or the user's own TECH_LEF/SC_LEF is left alone. R2G_ASAP7_NO_APPARATUS=1 opts out.
  if [[ "${R2G_ASAP7_NO_APPARATUS:-0}" != "1" ]]; then
    _A7_ADDED="$(python3 "$(dirname "${BASH_SOURCE[0]}")/platform_capability.py" \
                  --ensure-asap7-config "$CONFIG_MK" || true)"
    [[ -n "$_A7_ADDED" ]] && echo "NOTE: asap7 frozen apparatus appended to config.mk: $_A7_ADDED"
  fi
fi

if [[ ! -f "$SDC_FILE" ]]; then
  echo "ERROR: constraint.sdc not found at $SDC_FILE" >&2
  exit 1
fi

# Create a design directory inside ORFS for this project.
# Key fix: include FLOW_VARIANT in the path so concurrent runs that share
# DESIGN_NAME (e.g. all ICCAD benchmarks use DESIGN_NAME=top) do not overwrite
# each other's config.mk at the shared $FLOW_DIR/designs/<platform>/<name>/ path.
DESIGN_NAME=$(grep 'DESIGN_NAME' "$CONFIG_MK" | head -1 | sed 's/.*=\s*//' | tr -d ' ')

# Serialize the shared ORFS workspace BEFORE any write/EDA (config copy, clean_all,
# stage builds). Contention = the DESIGN_NAME+FLOW_VARIANT hard-rule violation: fail
# fast with a clear message rather than corrupt both runs (full-pipeline Issue 9).
# The lock is fd-scoped — released automatically when this script exits.
if [[ "${R2G_SKIP_WORKSPACE_LOCK:-0}" != "1" ]]; then
  _r2g_acquire_workspace_lock "$PLATFORM" "$DESIGN_NAME" "$FLOW_VARIANT" || exit 1
fi

# Repoint any dead stage-hook path (skill-relocation staleness; #39) before copy so
# the durable source AND this run's working copy are both corrected.
_heal_hook_paths "$CONFIG_MK"

# The input files config.mk names must actually EXIST. Presence of the KEY is not presence of the
# INPUTS: when the repo was renamed agent-r2g -> r2g-skills, all 848 config.mk files
# kept absolute VERILOG_FILES/SDC_FILE paths under the dead root. The key was there, so
# this check passed, ORFS launched, and make died with "No rule to make target
# '<dead>/rtl/foo.v'" -- which the loop ingested as 24 honest-looking `fail`/synth runs
# with orfs-fail-synth events. Infrastructure absence became a DESIGN symptom in the
# learner (failure-patterns #57 RENAME-P0-03). Exit 66 == R2G_INPUTS_MISSING, the same
# infra code engineer_loop maps to 'project_inputs_missing' (never a design diagnosis,
# never ingested). Checked on the project's config.mk BEFORE anything is written into
# the shared ORFS tree: a read-only or foreign checkout must not turn exit 66 into a
# generic mkdir failure (exit 1).
_missing_inputs=()
while IFS= read -r _tok; do
  [[ -e "$_tok" ]] || _missing_inputs+=("$_tok")
done < <(sed -n 's/^[[:space:]]*export[[:space:]]\+\(VERILOG_FILES\|SDC_FILE\|VERILOG_INCLUDE_DIRS\)[[:space:]]*=[[:space:]]*//p' \
           "$CONFIG_MK" | tr ' ' '\n' | sed 's/\\$//' | grep '^/' || true)
if (( ${#_missing_inputs[@]} > 0 )); then
  echo "ERROR: config.mk references ${#_missing_inputs[@]} input file(s) that do not exist:" >&2
  printf '         %s\n' "${_missing_inputs[@]:0:5}" >&2
  echo "       This is INFRASTRUCTURE absence (a moved/renamed corpus, or RTL never" >&2
  echo "       vendored), NOT a design failure -- refusing to run so it cannot be" >&2
  echo "       ingested as a synth abort. Repair with:" >&2
  echo "         python3 tools/reroot_project_paths.py --apply   # moved/renamed repo" >&2
  echo "         python3 tools/setup_rtl_designs.py --force      # regenerate config.mk" >&2
  exit 66
fi

ORFS_DESIGN_DIR="$FLOW_DIR/designs/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
mkdir -p "$ORFS_DESIGN_DIR"

# Copy config.mk and constraint.sdc
cp "$CONFIG_MK" "$ORFS_DESIGN_DIR/config.mk"
cp "$SDC_FILE" "$ORFS_DESIGN_DIR/constraint.sdc"
_r2g_stage_abc_clock "$ORFS_DESIGN_DIR/config.mk" "$SDC_FILE" "$PLATFORM"

# Ensure RTL path in config.mk is absolute
# (The config.mk should already use absolute paths, but let's verify)
if grep -q 'VERILOG_FILES' "$ORFS_DESIGN_DIR/config.mk"; then
  echo "config.mk has VERILOG_FILES entry"
else
  echo "WARNING: config.mk missing VERILOG_FILES" >&2
fi

# Create this run's unique backend dir + collision-resistant RUN_TAG (full-pipeline
# Issue 9). The helper mkdir's a fresh dir, regenerating the PID/random suffix on the
# (vanishingly rare) collision, so two same-second runs never share one dir.
_bd_pair="$(_r2g_new_backend_dir "$PROJECT_DIR/backend")" \
  || { echo "ERROR: could not create a unique backend RUN dir under $PROJECT_DIR/backend" >&2; exit 1; }
BACKEND_DIR="${_bd_pair%%$'\t'*}"; RUN_TAG="${_bd_pair#*$'\t'}"; unset _bd_pair
[[ -z "${R2G_ORFS_AUDIT_FILE:-}" ]] || export R2G_ORFS_AUDIT_RUN_ID="$RUN_TAG"
# Run identity for the caller (engineer_loop._invocation_run): which RUN dir THIS invocation created, written before
# the first stage row so a run that never writes a stage_log is still identified (2026-12-20 final review, finding 2).
if [[ -n "${R2G_RUN_TAG_FILE:-}" ]]; then
  printf '%s\n' "$RUN_TAG" > "$R2G_RUN_TAG_FILE" 2>/dev/null || echo "WARNING: could not write R2G_RUN_TAG_FILE" >&2
fi
unset R2G_RUN_TAG_FILE
echo "Starting ORFS run: $RUN_TAG"
echo "Design: $DESIGN_NAME"
echo "Platform: $PLATFORM"
echo "Flow variant: $FLOW_VARIANT"
echo "Config: $ORFS_DESIGN_DIR/config.mk"

# Run the ORFS flow
cd "$FLOW_DIR"

# Prevent env collision: ORFS Makefile uses SCRIPTS_DIR internally
unset SCRIPTS_DIR 2>/dev/null || true

# A new attempt can replace part of a restaged workspace before failing.
# Invalidate the fast-path markers so a retry of the parent restores its files.
for _tree in results logs reports objects; do
  rm -f "$FLOW_DIR/$_tree/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT/.r2g_restaged"
done

if [[ -z "$FROM_STAGE" ]]; then
  echo "Cleaning previous ORFS state for variant=$FLOW_VARIANT ..."
  make DESIGN_CONFIG="$ORFS_DESIGN_DIR/config.mk" FLOW_VARIANT="$FLOW_VARIANT" clean_all 2>&1 | tail -5 || echo "WARNING: clean_all returned non-zero (may be first run)" >&2
else
  echo "Skipping clean_all (resuming from stage: $FROM_STAGE)"
fi

# BACKEND_DIR was created up-front with the unique RUN_TAG (see _r2g_new_backend_dir).

# Timeout and CPU limit support
ORFS_TIMEOUT="${ORFS_TIMEOUT:-7200}"
MAKE_CMD="make DESIGN_CONFIG=\"$ORFS_DESIGN_DIR/config.mk\" FLOW_VARIANT=\"$FLOW_VARIANT\""

# Hard-macro designs: keep the DEF's placement blockages out of the GDS.
# The platform KLayout tech asks the DEF reader to PRODUCE placement blockages on
# a layer (PLACEMENT_BLK) its layer map does not carry, so KLayout gives it a free
# layer number — on nangate45 that is 24/0 = via7, and every macro halo lands in
# 6_final.gds as a giant via7 polygon (VIA7.3/VIA7.4 on every macro design).
# A placement blockage is not mask geometry: hand make a copy of the tech with
# that output off. Only macro designs carry such blockages, so only they are
# touched; a KLAYOUT_TECH_FILE in the project config.mk wins, and
# R2G_GDS_PLACEMENT_BLK=keep restores the stock behaviour.
# See references/failure-patterns.md "Hard-macro designs: placement blockages in
# the GDS + macro masters missing from the LVS CDL".
if [[ "${R2G_GDS_PLACEMENT_BLK:-drop}" != "keep" ]] \
   && ! grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+KLAYOUT_TECH_FILE' "$CONFIG_MK"; then
  _PLAT_DIR="$FLOW_DIR/platforms/$PLATFORM"
  _PLAT_LYT=$(grep -E '^[[:space:]]*export[[:space:]]+KLAYOUT_TECH_FILE' "$_PLAT_DIR/config.mk" 2>/dev/null \
    | head -1 | sed 's/.*=[[:space:]]*//' \
    | sed -e "s|\$(PLATFORM_DIR)|$_PLAT_DIR|g" -e "s|\$(PLATFORM)|$PLATFORM|g" | tr -d ' ' || true)
  if [[ -n "$_PLAT_LYT" && ( -f "$_PLAT_LYT" || "$PLATFORM" == gf180 ) ]]; then
    _R2G_LYT="$PROJECT_DIR/constraints/r2g_klayout_tech.lyt"
    _LYT_RES=$(python3 "$(dirname "${BASH_SOURCE[0]}")/macro_support.py" lyt \
      --config "$CONFIG_MK" --platform-dir "$_PLAT_DIR" --platform "$PLATFORM" \
      --template "$_PLAT_LYT" --out "$_R2G_LYT" 2>/dev/null || true)
    if [[ "$_LYT_RES" == *'"changed": true'* && -s "$_R2G_LYT" ]]; then
      MAKE_CMD="$MAKE_CMD KLAYOUT_TECH_FILE=\"$_R2G_LYT\""
      echo "macro design: placement blockages kept out of the GDS (KLAYOUT_TECH_FILE=$_R2G_LYT)"
    fi
  fi
  unset _PLAT_DIR _PLAT_LYT _LYT_RES 2>/dev/null || true
fi

# Hard-macro designs: tell the router about ALL of a macro's metal.
# A macro's LEF is the only thing the router and pdngen know of its metal. The
# sky130 platform SRAMs' LEFs leave part of it out (sky130_sram_1rw1r_44x64_8:
# all 98 met4 shapes and 8-13% of the met1-met3 area are in the GDS and in no
# PIN/OBS), so wires, vias and power straps were placed next to or ON metal the
# flow never saw: 273 spacing violations and 106 overlaps on a 1.2k-cell design,
# none of them visible to a black-box LVS. For every macro that ships a real
# GDS, macro_support.py lef (KLayout, cached per LEF+GDS) writes a copy of the
# LEF with the undeclared metal added -- to the pin when it is the pin's own
# polygon, as OBS otherwise -- and make gets the completed list.
# An abstract macro (fakeram45: no GDS of its own) is not touched.
# R2G_MACRO_LEF=stock restores the platform LEF as shipped.
# See references/failure-patterns.md "Hard-macro designs".
if [[ "${R2G_MACRO_LEF:-complete}" != "stock" ]] \
   && grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+ADDITIONAL_GDS' "$CONFIG_MK"; then
  _PLAT_DIR="$FLOW_DIR/platforms/$PLATFORM"
  _LEF_RES=$(python3 "$(dirname "${BASH_SOURCE[0]}")/macro_support.py" lef \
    --config "$CONFIG_MK" --platform-dir "$_PLAT_DIR" --platform "$PLATFORM" \
    --klayout "${KLAYOUT_CMD:-}" --out-dir "$PROJECT_DIR/constraints/macros" 2>/dev/null || true)
  _R2G_LEFS=$(printf '%s' "$_LEF_RES" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin).get("lefs", ""))
except ValueError:
    print("")' 2>/dev/null || true)
  if [[ -n "$_R2G_LEFS" ]]; then
    MAKE_CMD="$MAKE_CMD ADDITIONAL_LEFS=\"$_R2G_LEFS\""
    echo "macro design: macro LEFs completed from their GDS (ADDITIONAL_LEFS=$_R2G_LEFS)"
  elif [[ "$_LEF_RES" == *'"unchecked"'* ]]; then
    echo "HINT: this design's macros ship a GDS but KLayout is not available, so their LEFs were not" >&2
    echo "      checked against it. Undeclared macro metal shows up at DRC as r2g.macro_overlap." >&2
  fi
  unset _PLAT_DIR _LEF_RES _R2G_LEFS 2>/dev/null || true
fi

# Hard-macro designs: no two macros may share a cell name in the final GDS.
# ORFS reads every macro GDS into one layout (util/def2stream.py) and KLayout
# merges a cell read under an existing name into it. The sky130 platform SRAMs
# share 43-62 sub-cell names with different contents, so a design with two SRAM
# sizes had each macro's bank drawn over the other's (1.97M DRC markers, LVS
# clean). macro_support.py gds writes per-project copies with the sub-cells named
# <master>__<cell>; make gets that list. R2G_MACRO_GDS=stock restores the files
# as shipped. See references/failure-patterns.md "Hard macros with a real layout".
if [[ "${R2G_MACRO_GDS:-unique}" != "stock" ]] \
   && grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+ADDITIONAL_GDS' "$CONFIG_MK"; then
  _GDS_RES=$(python3 "$(dirname "${BASH_SOURCE[0]}")/macro_support.py" gds \
    --config "$CONFIG_MK" --platform-dir "$FLOW_DIR/platforms/$PLATFORM" --platform "$PLATFORM" \
    --klayout "${KLAYOUT_CMD:-}" --out-dir "$PROJECT_DIR/constraints/macros" 2>/dev/null || true)
  _R2G_GDS=$(printf '%s' "$_GDS_RES" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin).get("gds", ""))
except ValueError:
    print("")' 2>/dev/null || true)
  if [[ -n "$_R2G_GDS" ]]; then
    MAKE_CMD="$MAKE_CMD ADDITIONAL_GDS=\"$_R2G_GDS\""
    echo "macro design: macro GDS sub-cells given unique names (ADDITIONAL_GDS=$_R2G_GDS)"
  elif [[ "$_GDS_RES" == *'"unchecked"'* ]]; then
    echo "HINT: KLayout is not available, so the macro GDS files go into the final GDS as shipped;" >&2
    echo "      two macros with same-named sub-cells would be drawn over each other." >&2
  fi
  unset _GDS_RES _R2G_GDS 2>/dev/null || true
fi

# Hard-macro designs: power the macros the platform PDN script does not serve.
# The sky130 platform SRAMs (platforms/sky130ram) name their supply pins vdd/gnd
# and draw them as met3 squares; sky130hd/pdn.tcl connects VPWR/VGND-style names
# and joins macro pins on met4 only. The macro is then unpowered and floorplan
# stops with "[ERROR PDN-0217] No grid found with name: CORE_macro_grid_1".
# macro_support.py pdn reads the supply pins from the macro LEFs and, only when
# the platform script misses them, writes a wrapper (connect the pin names,
# source the platform script unchanged, add straps + vias on the macro grids).
# A PDN_TCL in the project config.mk wins; R2G_MACRO_PDN=off restores stock.
# See references/failure-patterns.md "Hard-macro designs".
if [[ "${R2G_MACRO_PDN:-auto}" != "off" ]] \
   && ! grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+PDN_TCL' "$CONFIG_MK"; then
  _PLAT_DIR="$FLOW_DIR/platforms/$PLATFORM"
  _PLAT_PDN=$(grep -E '^[[:space:]]*export[[:space:]]+PDN_TCL' "$_PLAT_DIR/config.mk" 2>/dev/null \
    | head -1 | sed 's/.*=[[:space:]]*//' \
    | sed -e "s|\$(PLATFORM_DIR)|$_PLAT_DIR|g" -e "s|\$(PLATFORM)|$PLATFORM|g" | tr -d ' ' || true)
  if [[ -n "$_PLAT_PDN" && -f "$_PLAT_PDN" ]]; then
    _R2G_PDN="$PROJECT_DIR/constraints/r2g_macro_pdn.tcl"
    _PDN_RES=$(python3 "$(dirname "${BASH_SOURCE[0]}")/macro_support.py" pdn \
      --config "$CONFIG_MK" --platform-dir "$_PLAT_DIR" --platform "$PLATFORM" \
      --template "$_PLAT_PDN" --out "$_R2G_PDN" 2>/dev/null || true)
    if [[ "$_PDN_RES" == *'"out": "/'* && -s "$_R2G_PDN" ]]; then
      MAKE_CMD="$MAKE_CMD PDN_TCL=\"$_R2G_PDN\""
      echo "macro design: power grid extended to the macro supply pins (PDN_TCL=$_R2G_PDN)"
      # The wrapper lays temporary keep-out rectangles so the straps stay off the
      # macro's own metal; this hook removes them once pdngen has run (and then
      # sources the project's own POST_PDN_TCL, if config.mk names one).
      _R2G_PDN_POST="${_R2G_PDN%.tcl}_post.tcl"
      if [[ "$_PDN_RES" == *'"post": "/'* && -s "$_R2G_PDN_POST" ]]; then
        MAKE_CMD="$MAKE_CMD POST_PDN_TCL=\"$_R2G_PDN_POST\""
      fi
    elif [[ "$_PDN_RES" == *'unserved_pin_layers'* ]]; then
      echo "HINT: the platform PDN script does not reach this design's macro supply pins and no" >&2
      echo "      wrapper could be derived ($_PDN_RES). Expect PDN-0217; set PDN_TCL in config.mk." >&2
    fi
  fi
  unset _PLAT_DIR _PLAT_PDN _PDN_RES 2>/dev/null || true
fi

# --- Hard macros: a second placement when rtl_macro_placer gives up -----------
# rtl_macro_placer aborts on designs it cannot partition ("[ERROR MPL-0045]
# Cannot find a balanced partitioning for the clusters": a real 12k-cell SoC with
# two SRAMs in a core twice the size they need), which ends the flow at floorplan
# with nothing to repair. orfs_hooks/macro_place_fallback.tcl wraps that command:
# it runs as ORFS asks and, only if it errors, the macros are placed in rows with
# the platform halo. A MACRO_PLACEMENT_TCL in the project (or platform) config
# wins; R2G_MACRO_PLACE=stock restores the bare placer.
# See references/failure-patterns.md "Hard macros with a real layout", item 6.
_R2G_MPL_HOOK="$(dirname "${BASH_SOURCE[0]}")/orfs_hooks/macro_place_fallback.tcl"
if [[ "${R2G_MACRO_PLACE:-auto}" != "stock" && -f "$_R2G_MPL_HOOK" ]] \
   && grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+ADDITIONAL_LEFS[[:space:]]*[:?+]?=[[:space:]]*[^[:space:]]' "$CONFIG_MK" \
   && ! grep -qE '^[[:space:]]*(override[[:space:]]+)?export[[:space:]]+MACRO_PLACEMENT_TCL' \
        "$CONFIG_MK" "$FLOW_DIR/platforms/$PLATFORM/config.mk" 2>/dev/null; then
  MAKE_CMD="$MAKE_CMD MACRO_PLACEMENT_TCL=\"$(cd "$(dirname "$_R2G_MPL_HOOK")" && pwd)/macro_place_fallback.tcl\""
  echo "macro design: rtl_macro_placer runs with a row-placement fallback (MACRO_PLACEMENT_TCL)"
fi
unset _R2G_MPL_HOOK

# Allow config.mk to opt into PLACE_FAST / ROUTE_FAST without requiring the
# caller to set the env var. A line like `export ROUTE_FAST = 1` in
# config.mk gets respected here. Env var still wins if already set.
# IMPORTANT: temporarily disable -e/pipefail around the grep|head|sed pipeline
# because a missing knob (most common case) makes grep exit 1, which would
# otherwise abort the entire script under `set -eo pipefail`.
set +e +o pipefail
for _knob in PLACE_FAST ROUTE_FAST ROUTE_FAST_SKIP_DRT ROUTE_FAST_DRT_ITERS; do
  if [[ -z "${!_knob:-}" ]]; then
    _val=$(grep -E "^[[:space:]]*export[[:space:]]+${_knob}[[:space:]]*=" "$CONFIG_MK" 2>/dev/null | head -1 | sed -E "s/^[[:space:]]*export[[:space:]]+${_knob}[[:space:]]*=[[:space:]]*//" | tr -d ' "')
    if [[ -n "$_val" ]]; then
      export "$_knob=$_val"
      echo "config.mk supplied $_knob=$_val"
    fi
  fi
done
set -e -o pipefail
unset _knob _val 2>/dev/null || true

# PLACE_FAST escape hatch: disable timing-driven + routability-driven global
# placement. Required for very-large netlists (>1M nets) where the timing
# repair loop in `gpl` would otherwise spin for hours after the placement
# overflow target is already met. Applies to BOOM-class CPUs and similar.
# Set PLACE_FAST=1 in the env OR add `export PLACE_FAST = 1` to config.mk.
if [[ "${PLACE_FAST:-0}" == "1" ]]; then
  MAKE_CMD="$MAKE_CMD GPL_TIMING_DRIVEN=0 GPL_ROUTABILITY_DRIVEN=0"
  echo "PLACE_FAST=1 → disabling GPL_TIMING_DRIVEN and GPL_ROUTABILITY_DRIVEN"
fi

# ROUTE_FAST escape hatch: cap GRT/DRT iterations and skip the optional
# repair/antenna passes that dominate runtime on >M-net netlists. Required
# for BOOM ChipTop class where each GRT extra-iteration phase has 30
# iterations × 2 phases × ~2.4M nets and never converges in <24h.
# Set ROUTE_FAST=1 in the env to enable.
#
# Knobs applied (read by ORFS Makefile from env):
#   GLOBAL_ROUTE_ARGS=-congestion_iterations 5 -allow_congestion -verbose
#     -congestion_report_iter_step 1
#       — cap initial GRT extra-iteration phase at 5 (vs default 30) and
#         accept the result even with congestion violations.
#   SKIP_INCREMENTAL_REPAIR=1
#       — skip repair_design_helper + incremental GRT + repair_timing_helper
#         block inside global_route.tcl. Dominates GRT stage runtime.
#   SKIP_ANTENNA_REPAIR=1
#       — skip antenna repair iterations (each rebuilds affected nets).
#   DETAILED_ROUTE_END_ITERATION=10  (default 64)
#       — cap detailed-routing iterations.
#
# Optional further fallback: ROUTE_FAST_SKIP_DRT=1 also enables
# SKIP_DETAILED_ROUTE=1 — produces DEF + global routes but no GDS.
if [[ "${ROUTE_FAST:-0}" == "1" ]]; then
  # GLOBAL_ROUTE_ARGS is passed as a quoted make cmdline arg so it survives
  # ORFS's per-step variable scrub (see references/orfs-playbook.md).
  GRT_FAST_ARGS='-congestion_iterations 5 -allow_congestion -verbose -congestion_report_iter_step 1'
  # GRT_INCREMENTAL_ALLOW_CONGESTION enables a SKILL-LOCAL patch in
  # OpenROAD-flow-scripts/flow/scripts/global_route.tcl that adds
  # -allow_congestion to the post-recover_power -end_incremental GRT call.
  # Without this patch, the initial GRT call may pass with congestion
  # (allowed via GLOBAL_ROUTE_ARGS) but the recover_power_helper's
  # incremental GRT then aborts with ERROR GRT-0116 on the same residual
  # congestion. ChipTop-class designs cannot reach 0 overflow on this
  # OpenROAD/nangate45, so this is required for any ROUTE_FAST run.
  # DRT iteration cap: default 10. Override with ROUTE_FAST_DRT_ITERS for an
  # even faster (dirtier) detailed-route pass — e.g. =1 produces a GDS quickly
  # for congestion-bound designs that would never converge.
  DRT_ITERS="${ROUTE_FAST_DRT_ITERS:-10}"
  MAKE_CMD="$MAKE_CMD SKIP_INCREMENTAL_REPAIR=1 SKIP_ANTENNA_REPAIR=1 DETAILED_ROUTE_END_ITERATION=$DRT_ITERS GLOBAL_ROUTE_ARGS='$GRT_FAST_ARGS' GRT_INCREMENTAL_ALLOW_CONGESTION=1"
  echo "ROUTE_FAST=1 → SKIP_INCREMENTAL_REPAIR + SKIP_ANTENNA_REPAIR + DRT_END_ITER=$DRT_ITERS"
  echo "             → GLOBAL_ROUTE_ARGS='$GRT_FAST_ARGS'"
  echo "             → GRT_INCREMENTAL_ALLOW_CONGESTION=1 (requires patched global_route.tcl)"
  if [[ "${ROUTE_FAST_SKIP_DRT:-0}" == "1" ]]; then
    MAKE_CMD="$MAKE_CMD SKIP_DETAILED_ROUTE=1"
    echo "ROUTE_FAST_SKIP_DRT=1 → SKIP_DETAILED_ROUTE=1 (no GDS, DEF only)"
  fi
fi

# Pin to an explicit CPU set only when one is given. A multi-worker campaign must
# not map every worker's four-core allocation to host CPUs 0-3, so ORFS_MAX_CPUS
# alone never pins (it is the NUM_CORES thread cap applied before _env.sh).
if [[ -n "${ORFS_CPU_SET:-}" ]]; then        # validated before _env.sh
  CPU_LIST="$ORFS_CPU_SET"
  MAKE_CMD="taskset -c $CPU_LIST $MAKE_CMD"
  echo "Pinning ORFS to explicit CPU set ($CPU_LIST)"
fi
if [[ -n "${NUM_CORES:-}" ]]; then
  echo "Thread cap: NUM_CORES=$NUM_CORES (OMP/MKL/OpenBLAS pools follow)"
fi

echo "Timeout: ${ORFS_TIMEOUT}s"

# Stage-by-stage execution support
ORFS_STAGES_LIST="${ORFS_STAGES:-synth floorplan place cts route finish}"

# Guard: if FROM_STAGE is set but doesn't match any known stage, abort loudly.
# Without this, the stage loop silently skips every stage and exits 0, which has
# caused ghost "passes" in batch runners that accidentally passed a timeout value
# (e.g. "14400") to FROM_STAGE.
if [[ -n "$FROM_STAGE" ]]; then
  stage_known=false
  for _s in $ORFS_STAGES_LIST; do
    if [[ "$_s" == "$FROM_STAGE" ]]; then
      stage_known=true
      break
    fi
  done
  if [[ "$stage_known" != "true" ]]; then
    echo "ERROR: FROM_STAGE='$FROM_STAGE' does not match any stage in ORFS_STAGES_LIST='$ORFS_STAGES_LIST'" >&2
    echo "       Valid stages: $ORFS_STAGES_LIST" >&2
    exit 2
  fi
fi

# Stage-scoped invalidation on resume (failure-patterns.md #35): config.mk is
# NOT a make prerequisite in ORFS, so resuming FROM_STAGE over intact artifacts
# makes `make <stage>` a NO-OP — a just-applied config edit silently never takes
# effect. Cleaning exactly the resumed stage forces it (and, via the odb
# dependency chain, everything downstream) to rebuild while every stage BEFORE
# it is REUSED — this is what makes FROM_STAGE both correct for config edits
# and cheaper than the clean_all full rebuild. Opt out with
# R2G_RESUME_NO_CLEAN=1 (pure crash-resume of an interrupted flow, unchanged
# config — e.g. the finish-stage GDS resume).
# Resume provenance (failure-patterns.md #38 / codex #3, hardened RMD2-P0-02):
# make the rerun decision auditable AND digest-complete. The old inline recorder
# fingerprinted a NONEXISTENT canonical synth artifact (1_synth.v) so every
# repair run carried synth.sha256=null, and it silently attributed reused stages
# to the newest clean-looking sibling. Now resume_lineage.py (one versioned
# stage→artifact contract, stage_artifacts.py) verifies — BEFORE anything is
# cleaned or rerun — that every reused stage's workspace artifact exists, hashes
# it, and matches it against a parent run's recorded stage digest; a missing,
# unhashable, or unattributable artifact STOPS the resume (exit 4). The decision
# + per-stage {artifact, sha256, parent_run, verified} land in resume_meta.json.
if [[ -n "$FROM_STAGE" ]]; then
  RERUN_REASON="${R2G_RERUN_REASON:-stage-scoped resume: config edit forces clean_$FROM_STAGE; earlier stages reused}"
  _RESUME_RDIR="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
  [[ -d "$_RESUME_RDIR" ]] || _RESUME_RDIR="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME"
  _RESUME_NO_CLEAN=0
  [[ "${R2G_RESUME_NO_CLEAN:-0}" == "1" ]] && _RESUME_NO_CLEAN=1
  set +e +o pipefail
  python3 "$FLOW_SCRIPTS_DIR/resume_lineage.py" verify \
    --backend "$PROJECT_DIR/backend" --run-dir "$BACKEND_DIR" \
    --from-stage "$FROM_STAGE" --stages "$ORFS_STAGES_LIST" \
    --results-dir "$_RESUME_RDIR" --reason "$RERUN_REASON" \
    --no-clean "$_RESUME_NO_CLEAN" --platform "$PLATFORM" \
    --design "$DESIGN_NAME" --flow-variant "$FLOW_VARIANT" \
    2>&1 | tee -a "$BACKEND_DIR/flow.log"
  _RESUME_RC=${PIPESTATUS[0]}
  set -e -o pipefail
  if [[ $_RESUME_RC -ne 0 ]]; then
    echo "ERROR: resume lineage verification failed (rc=$_RESUME_RC) — stopping BEFORE" \
      | tee -a "$BACKEND_DIR/flow.log"
    echo "  clean_$FROM_STAGE / rerun so no downstream artifact is mutated (RMD2-P0-02)." \
      | tee -a "$BACKEND_DIR/flow.log"
    exit "$_RESUME_RC"
  fi
  if [[ "$_RESUME_NO_CLEAN" != "1" ]]; then
    echo "Invalidating resumed stage: make clean_$FROM_STAGE — reason: $RERUN_REASON (earlier stages reused)" \
      | tee -a "$BACKEND_DIR/flow.log"
    make DESIGN_CONFIG="$ORFS_DESIGN_DIR/config.mk" FLOW_VARIANT="$FLOW_VARIANT" "clean_$FROM_STAGE" 2>&1 | tail -3 \
      || echo "WARNING: clean_$FROM_STAGE returned non-zero (stage may have no artifacts yet)" >&2
  else
    echo "Resuming FROM_STAGE=$FROM_STAGE (R2G_RESUME_NO_CLEAN=1: pure crash-resume, no clean) — reason: $RERUN_REASON" \
      | tee -a "$BACKEND_DIR/flow.log"
  fi
fi

# Toolchain fingerprint for the stage-artifact manifest (RMD2-P0-02 §5.2):
# ORFS commit + resolved tool paths. Best-effort, computed once.
_R2G_ORFS_COMMIT="$(git -C "$ORFS_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
_R2G_TOOLCHAIN_FP="orfs=$ORFS_ROOT@$_R2G_ORFS_COMMIT openroad=${OPENROAD_EXE:-} yosys=${YOSYS_EXE:-}"

# A failed finish must never publish a layout or parasitics. Keep only a
# diagnostic line if this finish wrote the SPEF and reported a parse error.
_spef_stamp() {
  if [[ -e "$1" || -L "$1" ]]; then
    stat -c '%d:%i:%s:%y' "$1"
  else
    echo "absent"
  fi
}

_record_failed_spef() {
  local source="$1" previous="$2" offset="$3" evidence
  [[ -n "$previous" && -f "$source" && ! -L "$source" && -s "$source" ]] || return 0
  local stamp
  stamp=$(_spef_stamp "$source") || return 1
  [[ "$stamp" != "$previous" ]] || return 0
  tail -c "+$((offset+1))" "$BACKEND_DIR/flow.log" |
    grep -E '\[ERROR STA-1670\].*6_final\.spef.*syntax error' >/dev/null || return 0
  evidence=$(LC_ALL=C grep -am1 -E '(^|[^\\])\[\\?-[0-9]+\]' "$source") || return 0
  mkdir -p "$BACKEND_DIR/diagnostics" &&
    printf '%s\n' "$evidence" > "$BACKEND_DIR/diagnostics/spef-index.txt"
}

run_stage() {
  local stage="$1"
  echo ""
  echo "=== Running ORFS stage: $stage ==="
  local stage_start
  stage_start=$(date +%s)

  local base="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME" previous="" flat="" offset=0
  if [[ "$stage" == finish ]]; then
    previous=$(_spef_stamp "$base/$FLOW_VARIANT/6_final.spef") || previous=""
    flat=$(_spef_stamp "$base/6_final.spef") || flat=""
    if [[ -e "$BACKEND_DIR/flow.log" ]]; then
      offset=$(stat -c %s "$BACKEND_DIR/flow.log") || offset=""
    fi
  fi

  local STAGE_STATUS=0
  set +e +o pipefail
  # Reap the ENTIRE stage tree on timeout (failure-patterns.md #40). GNU `timeout` forks the
  # command into a NEW process group and signals that whole group (SIGTERM, then SIGKILL after
  # --kill-after) — BUT ONLY when timeout is not itself a process-group leader. The old
  # `setsid timeout ...` made timeout a session/group leader, so `setpgid(0,0)` failed and
  # timeout fell back to signaling only its direct `bash -c` child. On a stage that actually
  # hit ORFS_TIMEOUT (e.g. a 143K-cell design's ~2h KLayout DRC), the deep tool grandchild
  # (klayout/openroad) was orphaned (reparented to init) and KEPT RUNNING — holding the stdout
  # pipe open so `tee` never saw EOF, hanging run_orfs.sh and freezing the whole campaign for
  # hours behind one design. Dropping `setsid` lets timeout become the new group's leader and
  # group-kill the whole tree. (Empirically: `setsid timeout` leaves orphans; plain `timeout`
  # reaps them — test_run_orfs_timeout_reaping.py.)
  timeout --signal=TERM --kill-after=60 "$ORFS_TIMEOUT" \
    bash -c "$MAKE_CMD $stage" 2>&1 | tee -a "$BACKEND_DIR/flow.log"
  STAGE_STATUS=${PIPESTATUS[0]}
  set -e -o pipefail

  local stage_end
  stage_end=$(date +%s)
  local stage_elapsed=$((stage_end - stage_start))
  # Per-stage provenance (failure-patterns.md #38 / codex #3): absolute timestamps
  # + the newest output ODB the stage produced, so a later resume's reuse of an
  # earlier stage is auditable (WHAT it produced, WHEN). Best-effort, fail-soft.
  # The {stage,status,elapsed_s} contract is PRESERVED (many readers key on
  # status per row) — the new keys are purely additive.
  local _rdir="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
  [[ -d "$_rdir" ]] || _rdir="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME"
  local _extra="\"ts_start\": $stage_start, \"ts_end\": $stage_end"
  if [[ $STAGE_STATUS -eq 0 && -d "$_rdir" ]]; then
    local _art _artmt
    _art=$(ls -t "$_rdir"/*.odb 2>/dev/null | head -1 || true)
    if [[ -n "$_art" ]]; then
      _artmt=$(date -r "$_art" +%s 2>/dev/null || echo "")
      _extra="$_extra, \"artifact\": \"$(basename "$_art")\""
      [[ -n "$_artmt" ]] && _extra="$_extra, \"artifact_mtime\": $_artmt"
    fi
  fi
  echo "{\"stage\": \"$stage\", \"status\": $STAGE_STATUS, \"elapsed_s\": $stage_elapsed, $_extra}" >> "$BACKEND_DIR/stage_log.jsonl"
  _journal_stage "$stage" "$([[ "$STAGE_STATUS" -eq 0 ]] && echo pass || echo fail)" "$stage_elapsed" "$BACKEND_DIR/flow.log"

  # Stage-artifact evidence row (RMD2-P0-02 §5.2): canonical artifact path,
  # size + sha256, identity, toolchain. The PRODUCER is fail-soft (a recording
  # miss must not fail a good stage) but loud — the CONSUMERS (resume
  # verification + the def-graph gate) are fail-closed on the missing evidence.
  if [[ $STAGE_STATUS -eq 0 ]]; then
    python3 "$FLOW_SCRIPTS_DIR/resume_lineage.py" record \
      --run-dir "$BACKEND_DIR" --run-tag "$RUN_TAG" --stage "$stage" \
      --status "$STAGE_STATUS" --results-dir "$_rdir" --platform "$PLATFORM" \
      --design "$DESIGN_NAME" --flow-variant "$FLOW_VARIANT" \
      --toolchain "$_R2G_TOOLCHAIN_FP" \
      || echo "WARNING: stage-artifact manifest row not recorded for '$stage' — a future resume over this run will degrade to legacy lineage (RMD2-P0-02)" >&2
    # Agent-only previews: read the completed stage's database, preserve a small
    # view before later stages/slimming, and never change the flow verdict.
    if [[ -n "${R2G_STAGE_VIEW_PYTHON:-}" ]]; then
      env -u PYTHONHOME -u PYTHONPATH -u PYTHONSAFEPATH "$R2G_STAGE_VIEW_PYTHON" -P -m r2g_agent.stage_views \
        --project "$PROJECT_DIR" --run "$BACKEND_DIR" --results "$_rdir" \
        --stage "$stage" --phase "${R2G_STAGE_VIEW_PHASE:-flow}" \
        || echo "WARNING: stage preview unavailable for '$stage' (flow result unchanged)" >&2
    fi
  fi

  if [[ $STAGE_STATUS -ne 0 ]]; then
    if [[ "$stage" == finish && -n "$offset" ]]; then
      [[ "$_rdir" != "$base" ]] || previous="$flat"
      _record_failed_spef "$_rdir/6_final.spef" "$previous" "$offset" ||
        echo "WARNING: unable to record failed SPEF diagnostic" >&2
    fi
    echo "ERROR: Stage '$stage' failed (exit code $STAGE_STATUS) after ${stage_elapsed}s" | tee -a "$BACKEND_DIR/flow.log"
    if [[ $STAGE_STATUS -eq 124 || $STAGE_STATUS -eq 137 ]]; then
      echo "  (timed out after ${ORFS_TIMEOUT}s, exit code $STAGE_STATUS)" | tee -a "$BACKEND_DIR/flow.log"
    fi
    return $STAGE_STATUS
  fi
  echo "Stage '$stage' completed in ${stage_elapsed}s"
  return 0
}

# Run stages
MAKE_STATUS=0
FINISH_COMPLETED=false
SKIP_STAGES=true
if [[ -z "$FROM_STAGE" ]]; then
  SKIP_STAGES=false
fi

for stage in $ORFS_STAGES_LIST; do
  if [[ "$SKIP_STAGES" == "true" ]]; then
    if [[ "$stage" == "$FROM_STAGE" ]]; then
      SKIP_STAGES=false
    else
      # Persist the reuse decision (codex #3): tee to flow.log, not stdout-only.
      echo "Reusing stage: $stage (artifacts from a prior run; resuming from $FROM_STAGE)" \
        | tee -a "$BACKEND_DIR/flow.log"
      continue
    fi
  fi

  run_stage "$stage" || { MAKE_STATUS=$?; break; }
  if [[ "$stage" == finish ]]; then FINISH_COMPLETED=true; fi
done

# Detect routing failure and suggest recovery
if [[ $MAKE_STATUS -ne 0 ]]; then
  FAILED_STAGE=$(tail -1 "$BACKEND_DIR/stage_log.jsonl" 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('stage','unknown'))" 2>/dev/null || echo "unknown")
  if [[ "$FAILED_STAGE" == "grt" || "$FAILED_STAGE" == "route" ]]; then
    echo "" | tee -a "$BACKEND_DIR/flow.log"
    # Distinguish the two route-stage failure modes — the old HINT called every
    # route abort "congestion", but the common case is a wall-clock TIMEOUT killing
    # detailed routing mid-grind (exit 124/137), NOT a global-route GRT-0116 abort.
    # The learnable, A/B-validated fix for BOTH is route_relief (lower CORE_UTILIZATION
    # so DRT has room to converge within budget); see references/failure-patterns.md
    # "Routing Congestion" and the route-relief note.
    if [[ $MAKE_STATUS -eq 124 || $MAKE_STATUS -eq 137 ]] \
       && ! grep -q "GRT-0116" "$BACKEND_DIR/flow.log" 2>/dev/null; then
      echo "HINT: Detailed routing was KILLED by the ${ORFS_TIMEOUT}s wall-clock (exit $MAKE_STATUS)," | tee -a "$BACKEND_DIR/flow.log"
      echo "      not a global-route congestion abort. Two levers:" | tee -a "$BACKEND_DIR/flow.log"
      echo "  1. route_relief (PREFERRED, learnable): lower CORE_UTILIZATION so DRT converges" | tee -a "$BACKEND_DIR/flow.log"
      echo "       fix_signoff.sh $PROJECT_DIR $PLATFORM --check route" | tee -a "$BACKEND_DIR/flow.log"
      echo "  2. Or just give it more time: ORFS_TIMEOUT=14400 FROM_STAGE=route scripts/flow/run_orfs.sh $PROJECT_DIR $PLATFORM" | tee -a "$BACKEND_DIR/flow.log"
    else
      echo "HINT: Routing congestion detected. Try re-running with:" | tee -a "$BACKEND_DIR/flow.log"
      echo "  1. route_relief (learnable): fix_signoff.sh $PROJECT_DIR $PLATFORM --check route" | tee -a "$BACKEND_DIR/flow.log"
      echo "     (lowers CORE_UTILIZATION to open routing channels; deck never relaxed)" | tee -a "$BACKEND_DIR/flow.log"
      echo "  2. Or: add export ROUTING_LAYER_ADJUSTMENT = 0.10 and resume FROM_STAGE=route" | tee -a "$BACKEND_DIR/flow.log"
    fi
    # Auto-suggest ROUTE_FAST when failure is on a ChipTop/BOOM-scale design
    # (large 4_cts.odb is the cheapest signal; no need to walk the netlist).
    CTS_ODB="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT/4_cts.odb"
    CTS_SIZE=0
    if [[ -f "$CTS_ODB" ]]; then
      CTS_SIZE=$(stat -c%s "$CTS_ODB" 2>/dev/null || echo 0)
    fi
    # >1 GB CTS database ≈ ChipTop/BOOM scale. Recommend ROUTE_FAST.
    if (( CTS_SIZE > 1073741824 )); then
      echo "  3. ChipTop-scale CTS ODB detected (${CTS_SIZE} bytes). Add ROUTE_FAST=1:" | tee -a "$BACKEND_DIR/flow.log"
      echo "       ROUTE_FAST=1 FROM_STAGE=route scripts/flow/run_orfs.sh $PROJECT_DIR $PLATFORM" | tee -a "$BACKEND_DIR/flow.log"
      echo "       (skips post-GRT incremental repair + antenna; caps DRT to 10 iters)" | tee -a "$BACKEND_DIR/flow.log"
    fi
  elif [[ "$FAILED_STAGE" == "floorplan" ]]; then
    if grep -q "PDN-0179\|Insufficient width to add straps\|Unable to repair all channels" "$BACKEND_DIR/flow.log" 2>/dev/null; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: PDN channel repair failure (PDN-0179) detected during floorplan." | tee -a "$BACKEND_DIR/flow.log"
      echo "  The design has too many cells for the current die area." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Possible fixes:" | tee -a "$BACKEND_DIR/flow.log"
      echo "  1. Increase DIE_AREA/CORE_AREA by 10-20% in config.mk" | tee -a "$BACKEND_DIR/flow.log"
      echo "  2. Reduce PLACE_DENSITY in config.mk" | tee -a "$BACKEND_DIR/flow.log"
      echo "  3. Remove SYNTH_HIERARCHICAL=1 if set (reduces cell count)" | tee -a "$BACKEND_DIR/flow.log"
      echo "  4. Remove ABC_AREA=1 if set (changes cell mix)" | tee -a "$BACKEND_DIR/flow.log"
    fi
  elif [[ "$FAILED_STAGE" == "place" ]]; then
    # Two distinct stalls live inside the place stage. Diagnose which:
    # - 3_3_place_gp stuck in `Timing-driven iteration N/2` (gpl resizer pass)
    #   → PLACE_FAST=1 fixes this (disables GPL_TIMING_DRIVEN/ROUTABILITY_DRIVEN).
    # - 3_4_place_resized stuck in `repair_design -verbose` (resize.tcl) on a
    #   multi-M-net design (Iteration|Area|Resized|Buffers|Nets repaired|Remaining).
    #   PLACE_FAST does NOT help here — repair_design is a separate code path.
    #   Observed on arm_core (2026-05-26, 8h budget exhausted at iter 785K/1.36M).
    GP_STUCK=0
    RESIZED_STUCK=0
    if grep -qE "Timing-driven iteration .*virtual.*false" "$BACKEND_DIR/flow.log" 2>/dev/null; then
      GP_STUCK=1
    fi
    if [[ -n "${FLOW_DIR:-}" ]]; then
      # `|| true`: under pipefail a missing log (failure before 3_4) made this
      # assignment exit the script before the archive below (nangate45 C01347:
      # no logs/ archived, so the agent's PPL-0024 die correction never ran).
      LATEST_PLACE_TMP=$(ls -t "$FLOW_DIR/logs/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT/3_4_place_resized.tmp.log" 2>/dev/null | head -1 || true)
      if [[ -f "$LATEST_PLACE_TMP" ]] && tail -200 "$LATEST_PLACE_TMP" 2>/dev/null | grep -qE "Iteration\s+\|.*Resized.*Buffers.*Nets repaired"; then
        RESIZED_STUCK=1
      fi
    fi
    if [[ $GP_STUCK -eq 1 ]]; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: Place_gp timing-driven repair appears stuck on a very large netlist." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Validated workaround for BOOM-class designs (place_gp only):" | tee -a "$BACKEND_DIR/flow.log"
      echo "  1. PLACE_FAST=1 FROM_STAGE=place scripts/flow/run_orfs.sh $PROJECT_DIR $PLATFORM" | tee -a "$BACKEND_DIR/flow.log"
      echo "  2. Or add to config.mk: export GPL_TIMING_DRIVEN=0; export GPL_ROUTABILITY_DRIVEN=0" | tee -a "$BACKEND_DIR/flow.log"
    fi
    if [[ $RESIZED_STUCK -eq 1 ]]; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: 3_4_place_resized's repair_design appears stuck on buffer insertion." | tee -a "$BACKEND_DIR/flow.log"
      echo "  This is a DIFFERENT hang from place_gp — PLACE_FAST does not fix it." | tee -a "$BACKEND_DIR/flow.log"
      echo "  No ORFS knob currently skips repair_design at place stage." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Reduce design size (smaller CORE_UTILIZATION, less aggressive synth)" | tee -a "$BACKEND_DIR/flow.log"
      echo "  or accept the design is intractable on this OpenROAD version." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Reference: arm_core (Amber a25 + 4 single_port_ram_*) hit this 2026-05-26." | tee -a "$BACKEND_DIR/flow.log"
    fi
  elif [[ "$FAILED_STAGE" == "synth" ]]; then
    # Synth-stage failures fall into three documented shapes, none fixable by a P&R
    # knob (see references/failure-patterns.md). Emit a targeted HINT so the operator
    # does not waste budget re-running with bigger timeouts / lower utilization.
    if grep -qE "Executing AST frontend in derive mode" "$BACKEND_DIR/flow.log" 2>/dev/null \
       && [[ $MAKE_STATUS -eq 124 || $MAKE_STATUS -eq 137 ]]; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: Synth timed out inside Yosys AST 'derive mode' — a const-function" | tee -a "$BACKEND_DIR/flow.log"
      echo "  elaboration blowup (classic parametric LFSR/CRC lfsr_mask), NOT scale." | tee -a "$BACKEND_DIR/flow.log"
      echo "  A longer ORFS_TIMEOUT / lower utilization will NOT help (pre-floorplan)." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Intractable without RTL surgery. See failure-patterns.md:" | tee -a "$BACKEND_DIR/flow.log"
      echo "  'LFSR / CRC parametric function expansion in Yosys AST frontend'." | tee -a "$BACKEND_DIR/flow.log"
    elif grep -qE "GTECH_[A-Z0-9_]+.* referenced .* not part of the design" "$BACKEND_DIR/flow.log" 2>/dev/null; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: Synth failed on a missing Synopsys GTECH/DesignWare primitive —" | tee -a "$BACKEND_DIR/flow.log"
      echo "  the RTL bundle is incomplete (vendor cell library absent). No config" | tee -a "$BACKEND_DIR/flow.log"
      echo "  knob supplies it; do NOT stub sequential/MUX cells (corrupts netlist)." | tee -a "$BACKEND_DIR/flow.log"
      echo "  See failure-patterns.md: 'Missing proprietary primitive library'." | tee -a "$BACKEND_DIR/flow.log"
    elif [[ $MAKE_STATUS -eq 124 || $MAKE_STATUS -eq 137 ]]; then
      echo "" | tee -a "$BACKEND_DIR/flow.log"
      echo "HINT: Synth timed out with no AST-derive or GTECH signature — likely a pure" | tee -a "$BACKEND_DIR/flow.log"
      echo "  SCALE timeout (huge multiplier/array design stuck in OPT/FLATTEN/ABC)." | tee -a "$BACKEND_DIR/flow.log"
      echo "  Triage per failure-patterns.md 'Synth timeout triage: AST pathology vs" | tee -a "$BACKEND_DIR/flow.log"
      echo "  scale timeout'. If genuinely scale-bound (e.g. koios_lenet LeNet CNN), it" | tee -a "$BACKEND_DIR/flow.log"
      echo "  may be intractable on this host; a longer ORFS_TIMEOUT only sometimes helps." | tee -a "$BACKEND_DIR/flow.log"
    fi
  fi
fi

# Collect results (ORFS uses FLOW_VARIANT as subdirectory)
RESULTS_DIR="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
LOGS_DIR="$FLOW_DIR/logs/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
OBJECTS_DIR="$FLOW_DIR/objects/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"
REPORTS_DIR="$FLOW_DIR/reports/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"

# Fallback: if variant dir doesn't exist, try without it
if [[ ! -d "$RESULTS_DIR" ]]; then
  RESULTS_DIR="$FLOW_DIR/results/$PLATFORM/$DESIGN_NAME"
  LOGS_DIR="$FLOW_DIR/logs/$PLATFORM/$DESIGN_NAME"
  OBJECTS_DIR="$FLOW_DIR/objects/$PLATFORM/$DESIGN_NAME"
  REPORTS_DIR="$FLOW_DIR/reports/$PLATFORM/$DESIGN_NAME"
fi

# A resumed make can fail at place with the parent's 6_final.* still in
# scratch. Keep checkpoints and diagnostics, but never publish inherited
# finish results, STA or signoff output under a new, unfinished RUN tag.
# Filter on the way in: another reader must not see a stale GDS even briefly.
_archive_stage_tree() {
  local src="$1" dst="$2"
  [[ -d "$src" ]] || return 0
  if [[ $MAKE_STATUS -eq 0 && "$FINISH_COMPLETED" == true ]]; then
    cp -r "$src" "$dst"
  else
    mkdir -p "$dst" || return 1
    find "$src" -mindepth 1 -maxdepth 1 ! -name '6_*' ! -name '*.gds' \
      ! -name '.r2g_restaged' -exec cp -r -t "$dst" -- {} +
  fi
}
_archive_stage_tree "$RESULTS_DIR" "$BACKEND_DIR/results" 2>/dev/null || true
_archive_stage_tree "$LOGS_DIR" "$BACKEND_DIR/logs" 2>/dev/null || true
_archive_stage_tree "$REPORTS_DIR" "$BACKEND_DIR/reports_orfs" 2>/dev/null || true

# Preserve objects/ too (pilot P1-2, 2026-07-21): ORFS stage rules also depend on
# objects/ (merged libs, klayout .lyt, ABC scripts). A later signoff restage that
# recovers results/ but not objects/ leaves `make drc` seeing missing/older
# prerequisites and IMPLICITLY REBUILDING synth→finish before KLayout. Best-effort
# like the copies above; _restage_for_signoff.sh restages it identity-aware.
if [[ -d "$OBJECTS_DIR" ]]; then
  cp -r "$OBJECTS_DIR" "$BACKEND_DIR/objects" 2>/dev/null || true
fi

# Copy key artifacts. A partial run must not flatten an old layout into final/.
_archive_source="$RESULTS_DIR"
if [[ $MAKE_STATUS -ne 0 || "$FINISH_COMPLETED" != true ]]; then
  _archive_source="$BACKEND_DIR/results"
fi
GDS_FILES=$(find "$_archive_source" -maxdepth 1 -name "*.gds" 2>/dev/null || true)
DEF_FILES=$(find "$_archive_source" -maxdepth 1 -name "*.def" 2>/dev/null || true)
ODB_FILES=$(find "$_archive_source" -maxdepth 1 -name "*.odb" 2>/dev/null || true)

mkdir -p "$BACKEND_DIR/final"

for f in $GDS_FILES; do
  cp "$f" "$BACKEND_DIR/final/" 2>/dev/null || true
done
for f in $DEF_FILES; do
  cp "$f" "$BACKEND_DIR/final/" 2>/dev/null || true
done
for f in $ODB_FILES; do
  cp "$f" "$BACKEND_DIR/final/" 2>/dev/null || true
done

# HONESTY GUARD (2026-07-04 audit M7): the copies above swallow failures
# (`|| true` keeps a partial resume usable), but a SUCCESSFUL flow whose GDS
# never reached backend/final/ (disk full, permissions) must not report
# success — signoff would later find no GDS and misdiagnose the design.
# Downgrade to failure with an explicit reason; run-meta records the new status.
if [[ $MAKE_STATUS -eq 0 && -n "$GDS_FILES" ]] && ! ls "$BACKEND_DIR"/final/*.gds >/dev/null 2>&1; then
  echo "ERROR: flow succeeded but no GDS reached $BACKEND_DIR/final (result copy failed — disk full?)" | tee -a "$BACKEND_DIR/flow.log"
  MAKE_STATUS=1
fi

# Write run metadata
cat > "$BACKEND_DIR/run-meta.json" <<METAEOF
{
  "run_tag": "$RUN_TAG",
  "design_name": "$DESIGN_NAME",
  "platform": "$PLATFORM",
  "flow_variant": "$FLOW_VARIANT",
  "config_mk": "$CONFIG_MK",
  "sdc_file": "$SDC_FILE",
  "make_status": $MAKE_STATUS,
  "finish_completed": $FINISH_COMPLETED,
  "orfs_results": "$RESULTS_DIR",
  "orfs_logs": "$LOGS_DIR"
}
METAEOF

if [[ $MAKE_STATUS -eq 0 ]]; then
  echo ""
  echo "ORFS run completed successfully: $RUN_TAG"
  echo "Results: $BACKEND_DIR"
else
  echo ""
  echo "ORFS run FAILED (exit code $MAKE_STATUS): $RUN_TAG"
  echo "Check logs: $BACKEND_DIR/flow.log"
fi

exit $MAKE_STATUS
