#!/usr/bin/env bash
set -euo pipefail

# usage: run_orfs.sh <project-dir> [platform] [flow_variant]
# Runs OpenROAD-flow-scripts backend for the given project.
# Expects <project-dir>/constraints/config.mk and constraint.sdc to exist.
# Results are collected back into <project-dir>/backend/
# Optional flow_variant (default: derived from project dir) isolates ORFS work directories.
# Set ORFS_TIMEOUT (seconds) to limit runtime (default: 7200 = 2 hours).
# Set ORFS_MAX_CPUS=N to cap the flow at N threads (NUM_CORES, when that is unset).
# It is a thread cap, not a cpuset. Set ORFS_CPU_SET to pin the flow to an explicit
# taskset-compatible CPU list; concurrent workers need DISJOINT sets.
# Set R2G_ORFS_WORK_HOME to override the writable ORFS output root.  It defaults
# to <project-dir>/.orfs-work so a production run never requires write access to
# the shared ORFS checkout under /opt.

PROJECT_DIR="${1:-}"
PLATFORM="${2:-sky130hd}"   # Product support is checked by platform_capability below.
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
_r2g_record_action() {  # backend_dir run_tag : write <run>/r2g_action.json when R2G_ACTION_ID is set
  # Chain log v1 (T2 design draft §8d, user 2026-10-17): the action that launched this run is
  # written BY THE RUN, at creation, so the action -> run link is explicit and survives a crash
  # or a kill (run-meta.json is only written at the end). Absent id -> no file, never a guess.
  [[ -n "${R2G_ACTION_ID:-}" ]] || return 0
  python3 -c 'import json,sys,time
json.dump({"action_id": sys.argv[2], "run_tag": sys.argv[3], "written_at": int(time.time())},
          open(sys.argv[1], "w"))' "$1/r2g_action.json" "$R2G_ACTION_ID" "$2" 2>/dev/null \
    || echo "WARN: could not record the launching action ($R2G_ACTION_ID) in $1" >&2
  return 0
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

# Product-scope gate: refuse a platform this version does not support BEFORE any ORFS
# work. The single source of truth is platform_capability.UNSUPPORTED_PLATFORMS, so the
# flow and the capability table can never disagree. Exit 65 == R2G_UNSUPPORTED_PLATFORM.
# Deliberate experimentation stays available via R2G_ALLOW_UNSUPPORTED_PLATFORM=1.
_UNSUP=$(python3 -c '
import os, sys
sys.path.insert(0, os.path.dirname("'"${BASH_SOURCE[0]}"'") or ".")
try:
    import platform_capability as pc
except Exception:
    sys.exit(0)                     # never block a flow on a probe import failure
r = pc.unsupported_reason(sys.argv[1])
print(r or "", end="")
' "$PLATFORM" 2>/dev/null || true)
if [[ -n "$_UNSUP" ]]; then
  echo "ERROR: platform '$PLATFORM' is NOT SUPPORTED in this version: $_UNSUP" >&2
  echo "       Supported: nangate45, sky130hd, sky130hs, gf180, ihp-sg13g2." >&2
  echo "       Re-target this project with:" >&2
  echo "         python3 tools/setup_rtl_designs.py --platform sky130hd --force" >&2
  echo "       To experiment anyway (results are NOT sign-off quality):" >&2
  echo "         R2G_ALLOW_UNSUPPORTED_PLATFORM=1 $0 $*" >&2
  exit 65
fi

if [[ ! -f "$SDC_FILE" ]]; then
  echo "ERROR: constraint.sdc not found at $SDC_FILE" >&2
  exit 1
fi

# An opt-in executor must grade its own platform on every successful stage.
if [[ -n "${R2G_ENGINEER_EXECUTOR:-}" ]]; then
  case "$PLATFORM:$R2G_ENGINEER_EXECUTOR" in
    sky130hd:sky130hd-abc-cts-v1|asap7:asap7-rvt-nldm-v1) ;;
    *) echo "ERROR: mismatched engineer executor $R2G_ENGINEER_EXECUTOR for $PLATFORM" >&2; exit 76 ;;
  esac
  if [[ -z "${R2G_TASK_MANIFEST:-}" || ! -f "${R2G_TEHM_ROOT:-}/scripts/engineer_executor.py" ]]; then
    echo "ERROR: engineer executor requires a task manifest and audit script" >&2
    exit 76
  fi
fi

# Create a project-local design-config directory.  The ORFS checkout, platform
# files, PDK, and template RTL are immutable inputs; only the copied config/SDC
# and WORK_HOME outputs belong to this run.  Keeping these writes out of
# $FLOW_DIR is required on production installations mounted read-only.
# Key fix: include FLOW_VARIANT in the path so concurrent runs that share
# DESIGN_NAME (e.g. all ICCAD benchmarks use DESIGN_NAME=top) do not overwrite
# each other's config.mk at the shared $FLOW_DIR/designs/<platform>/<name>/ path.
DESIGN_NAME=$(grep -E '^[[:space:]]*export[[:space:]]+DESIGN_NAME[[:space:]]*=' "$CONFIG_MK" | head -1 | sed 's/.*=\s*//' | tr -d ' ')
# ORFS deliberately separates the logical top cell (DESIGN_NAME) from the
# workspace key (DESIGN_NICKNAME).  Several production designs use that split
# (aes/aes_cipher_top, riscv32i/riscv); all results/logs/objects/reports paths
# are keyed by the nickname in variables.mk.  Falling back preserves legacy
# configs which do not declare a nickname.
DESIGN_NICKNAME=$(grep -E '^[[:space:]]*export[[:space:]]+DESIGN_NICKNAME[[:space:]]*=' "$CONFIG_MK" | head -1 | sed 's/.*=\s*//' | tr -d ' ' || true)
DESIGN_NICKNAME="${DESIGN_NICKNAME:-$DESIGN_NAME}"

ORFS_DESIGN_DIR="$PROJECT_DIR/.orfs-design/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT"

# variables.mk honors these environment variables through ?=.  DESIGN_HOME
# deliberately remains the canonical ORFS designs tree because stock configs
# use $(DESIGN_HOME)/src and platform-specific io.tcl paths.  WORK_HOME is the
# independently writable results/logs/objects/reports root.
export DESIGN_HOME="${R2G_ORFS_DESIGN_HOME:-$FLOW_DIR/designs}"
export WORK_HOME="${R2G_ORFS_WORK_HOME:-$PROJECT_DIR/.orfs-work}"
mkdir -p "$WORK_HOME"

# Serialize the shared ORFS workspace BEFORE any write/EDA (config copy, clean_all,
# stage builds); keyed on WORK_HOME, so it is taken as soon as WORK_HOME is fixed.
# Contention = the DESIGN_NAME+FLOW_VARIANT hard-rule violation: fail fast with a
# clear message rather than corrupt both runs (full-pipeline Issue 9).
# The lock is fd-scoped — released automatically when this script exits.
if [[ "${R2G_SKIP_WORKSPACE_LOCK:-0}" != "1" ]]; then
  _r2g_acquire_workspace_lock "$PLATFORM" "$DESIGN_NICKNAME" "$FLOW_VARIANT" || exit 1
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

# Overlay checkouts may share designs/ through a symlink. The workspace
# lock cannot protect another project's WORK_HOME. Stage only in our project.
if [[ "$(realpath -m "$ORFS_DESIGN_DIR")" != "$(realpath "$PROJECT_DIR")/.orfs-design/$PLATFORM/$DESIGN_NAME/$FLOW_VARIANT" ]]; then
  echo "ERROR: invalid or redirected project-local ORFS configuration directory" >&2
  exit 66
fi
mkdir -p "$ORFS_DESIGN_DIR"
cp --remove-destination "$CONFIG_MK" "$ORFS_DESIGN_DIR/config.mk"
cp --remove-destination "$SDC_FILE" "$ORFS_DESIGN_DIR/constraint.sdc"

# Some deployed ORFS revisions carry official designs with
# ``SYNTH_HDL_FRONTEND = slang`` but their synth_preamble.tcl still invokes
# read_verilog for both canonicalization and synthesis.  That makes valid
# package-using SystemVerilog (for example Ibex) fail before synthesis.  Keep
# the shared ORFS checkout immutable: stage a complete project-local scripts
# overlay and replace only the preamble with a bridge that feeds Slang-produced
# RTLIL into the canonical ORFS pipeline.  The bridge is fail-closed on a
# missing plugin and is included in the stage toolchain fingerprint below.
R2G_SYNTH_FRONTEND=$(grep -E '^[[:space:]]*export[[:space:]]+SYNTH_HDL_FRONTEND[[:space:]]*=' \
  "$ORFS_DESIGN_DIR/config.mk" | head -1 | sed -E 's/^[^=]*=[[:space:]]*//' | tr -d ' ' || true)
R2G_FRONTEND_BRIDGE_SHA=""
if [[ "$R2G_SYNTH_FRONTEND" == "slang" ]]; then
  R2G_SLANG_BRIDGE="$FLOW_SCRIPTS_DIR/synth_preamble_slang_bridge.tcl"
  if [[ ! -f "$R2G_SLANG_BRIDGE" ]]; then
    echo "ERROR: SYNTH_HDL_FRONTEND=slang but bridge is missing: $R2G_SLANG_BRIDGE" >&2
    exit 69
  fi
  # Both legacy yosys-slang and current sv-elab help formats are supported.
  # Capture all output first: grep -q in a pipe can SIGPIPE a valid Yosys.
  if ! R2G_SLANG_HELP=$("$YOSYS_EXE" -m slang -p 'help read_slang' 2>&1) ||
     ! grep -Eq 'Slang-based SystemVerilog frontend|^[[:space:]]*read_slang \[options\]' <<< "$R2G_SLANG_HELP"; then
    echo "ERROR: SYNTH_HDL_FRONTEND=slang requires a Yosys read_slang plugin: $YOSYS_EXE" >&2
    exit 69
  fi
  R2G_ORFS_SCRIPT_OVERLAY="$ORFS_DESIGN_DIR/flow-scripts"
  mkdir -p "$R2G_ORFS_SCRIPT_OVERLAY"
  cp -a "$FLOW_DIR/scripts/." "$R2G_ORFS_SCRIPT_OVERLAY/"
  cp "$R2G_SLANG_BRIDGE" "$R2G_ORFS_SCRIPT_OVERLAY/synth_preamble.tcl"
  export R2G_ORFS_CANONICAL_SCRIPTS_DIR="$FLOW_DIR/scripts"
  R2G_FRONTEND_BRIDGE_SHA="$(sha256sum "$R2G_SLANG_BRIDGE" | awk '{print $1}')"
  export YOSYS_FLAGS="${YOSYS_FLAGS:--v 3} -m slang"
  echo "run_orfs: bound Slang frontend bridge sha256=$R2G_FRONTEND_BRIDGE_SHA yosys=$YOSYS_EXE"
fi

# Hierarchical ORFS designs resolve each BLOCK's config relative to
# dirname(DESIGN_CONFIG), not DESIGN_HOME (Makefile GENERATE_ABSTRACT_RULE).
# A project-local staged parent config therefore must carry the canonical block
# config subtree too; otherwise recursive make sees a missing DESIGN_CONFIG and
# aborts before synthesis with "PLATFORM variable not set".
_R2G_BLOCKS=$(grep -E '^[[:space:]]*export[[:space:]]+BLOCKS[[:space:]]*=' \
  "$ORFS_DESIGN_DIR/config.mk" | head -1 | sed -E 's/^[^=]*=[[:space:]]*//' || true)
for _R2G_BLOCK in $_R2G_BLOCKS; do
  _R2G_BLOCK_SRC="$DESIGN_HOME/$PLATFORM/$DESIGN_NICKNAME/$_R2G_BLOCK"
  if [[ ! -f "$_R2G_BLOCK_SRC/config.mk" ]]; then
    echo "ERROR: hierarchical BLOCK '$_R2G_BLOCK' config missing at $_R2G_BLOCK_SRC/config.mk" >&2
    exit 66
  fi
  mkdir -p "$ORFS_DESIGN_DIR/$_R2G_BLOCK"
  cp -r "$_R2G_BLOCK_SRC"/. "$ORFS_DESIGN_DIR/$_R2G_BLOCK"/
  if [[ "${R2G_DISABLE_IO_CONSTRAINTS:-0}" == "1" ]]; then
    sed -i -E 's|^([[:space:]]*export[[:space:]]+IO_CONSTRAINTS[[:space:]]*=).*$|\1 |' \
      "$ORFS_DESIGN_DIR/$_R2G_BLOCK/config.mk"
  fi
done
if [[ "${R2G_DISABLE_IO_CONSTRAINTS:-0}" == "1" ]]; then
  sed -i -E 's|^([[:space:]]*export[[:space:]]+IO_CONSTRAINTS[[:space:]]*=).*$|\1 |' \
    "$ORFS_DESIGN_DIR/config.mk"
fi
unset _R2G_BLOCKS _R2G_BLOCK _R2G_BLOCK_SRC 2>/dev/null || true

# Ensure RTL path in config.mk is absolute
# (The config.mk should already use absolute paths, but let's verify)
if grep -q 'VERILOG_FILES' "$ORFS_DESIGN_DIR/config.mk"; then
  echo "config.mk has VERILOG_FILES entry"
else
  echo "WARNING: config.mk missing VERILOG_FILES" >&2
fi

# Shared total budget (P1a; resource_ledger.py, protocol v1 sections 7.2/10): every flow is
# admitted against ONE cap per attempt, whoever launches it (initial flow, catalogue repair,
# memory trial, LLM repair); the caller tags R2G_BUDGET_COMPONENT. Refusal = exit 75 and no
# flow. Without R2G_BUDGET_FILE the ledger only records; with one, a ledger error fails closed.
_R2G_LEDGER="$FLOW_SCRIPTS_DIR/resource_ledger.py"
if [[ -f "$_R2G_LEDGER" && "${R2G_LEDGER_DISABLE:-0}" != "1" ]]; then
  _lrc=0
  python3 "$_R2G_LEDGER" admit "$PROJECT_DIR" --resource flows --amount 1 --ref "${FROM_STAGE:-full}" || _lrc=$?
  if [[ $_lrc -eq 75 ]]; then
    echo "ERROR: shared budget exhausted; flow not launched (resource_ledger.py)" >&2
    exit 75
  elif [[ $_lrc -ne 0 ]]; then
    if [[ -n "${R2G_BUDGET_FILE:-}" ]]; then
      echo "ERROR: resource ledger accounting error (rc=$_lrc) with a budget configured; refusing to run unbudgeted" >&2
      exit 76   # accounting error: neither exhaustion (75) nor permission
    fi
    echo "WARNING: resource ledger failed (rc=$_lrc); this flow is not ledgered" >&2
  fi
  # Record the outcome on EVERY exit path after admission (a charged flow always gets a flow_run).
  _r2g_ledger_end() {
    local rc=$?
    python3 "$_R2G_LEDGER" flow-run "$PROJECT_DIR" --run-dir "${BACKEND_DIR:-}" --rc "$rc" \
      || echo "WARNING: could not ledger the flow_run event" >&2
    return $rc
  }
  trap _r2g_ledger_end EXIT
  # The attempt's wall-time deadline bounds every stage below (not only this launch).
  _R2G_DEADLINE=""
  if [[ -n "${R2G_BUDGET_FILE:-}" ]]; then
    _R2G_DEADLINE="$(python3 "$_R2G_LEDGER" remaining "$PROJECT_DIR" \
      | python3 -c 'import json,sys; d=json.load(sys.stdin).get("deadline_epoch"); print("" if d is None else int(d))')" \
      || { echo "ERROR: could not read the attempt deadline from the ledger" >&2; exit 76; }
  fi
fi

# Create this run's unique backend dir + collision-resistant RUN_TAG (full-pipeline
# Issue 9). The helper mkdir's a fresh dir, regenerating the PID/random suffix on the
# (vanishingly rare) collision, so two same-second runs never share one dir.
_bd_pair="$(_r2g_new_backend_dir "$PROJECT_DIR/backend")" \
  || { echo "ERROR: could not create a unique backend RUN dir under $PROJECT_DIR/backend" >&2; exit 1; }
BACKEND_DIR="${_bd_pair%%$'\t'*}"; RUN_TAG="${_bd_pair#*$'\t'}"; unset _bd_pair
_r2g_record_action "$BACKEND_DIR" "$RUN_TAG"
echo "Starting ORFS run: $RUN_TAG"
echo "Design: $DESIGN_NAME"
echo "ORFS workspace nickname: $DESIGN_NICKNAME"
echo "Platform: $PLATFORM"
echo "Flow variant: $FLOW_VARIANT"
echo "Config: $ORFS_DESIGN_DIR/config.mk"
echo "Writable ORFS work home: $WORK_HOME"

# Run the immutable ORFS Makefile from the writable work root.  A few
# hierarchical rules still use relative results/... paths even when WORK_HOME
# is absolute; launching from $FLOW_DIR would redirect those reads into the
# read-only checkout and lose block-generated LIB/LEF artifacts.
cd "$WORK_HOME"

# Prevent env collision: ORFS Makefile uses SCRIPTS_DIR internally
unset SCRIPTS_DIR 2>/dev/null || true
source "$FLOW_SCRIPTS_DIR/_formal_make_args.sh"
r2g_formal_make_args "$PROJECT_DIR" || exit 76
if [[ "$R2G_SYNTH_FRONTEND" == "slang" ]]; then
  export SCRIPTS_DIR="$R2G_ORFS_SCRIPT_OVERLAY"
fi

if [[ -z "$FROM_STAGE" ]]; then
  echo "Cleaning previous ORFS state for variant=$FLOW_VARIANT ..."
  _r2g_clean_rc=0
  make -f "$FLOW_DIR/Makefile" DESIGN_CONFIG="$ORFS_DESIGN_DIR/config.mk" FLOW_VARIANT="$FLOW_VARIANT" "${R2G_FORMAL_MAKE_ARGS[@]}" clean_all 2>&1 | tail -5 || _r2g_clean_rc=$?
  _r2g_clean_status=PASS
  [[ $_r2g_clean_rc -eq 0 ]] || _r2g_clean_status=FAIL
  printf '{"from_stage":"","clean_all_rc":%d,"status":"%s"}\n' \
    "$_r2g_clean_rc" "$_r2g_clean_status" > "$BACKEND_DIR/cleanup.json"
  if [[ $_r2g_clean_rc -ne 0 ]]; then
    if [[ -n "${R2G_TASK_MANIFEST:-}" ]]; then
      echo "ERROR: clean_all failed; strict task workspace cannot be certified fresh" >&2
      exit 76
    fi
    echo "WARNING: clean_all returned non-zero (may be first run)" >&2
  fi
else
  echo "Skipping clean_all (resuming from stage: $FROM_STAGE)"
fi

# BACKEND_DIR was created up-front with the unique RUN_TAG (see _r2g_new_backend_dir).

# Timeout and CPU limit support
ORFS_TIMEOUT="${ORFS_TIMEOUT:-7200}"
MAKE_CMD="make -f \"$FLOW_DIR/Makefile\" DESIGN_CONFIG=\"$ORFS_DESIGN_DIR/config.mk\" FLOW_VARIANT=\"$FLOW_VARIANT\""
for _formal_arg in "${R2G_FORMAL_MAKE_ARGS[@]}"; do
  printf -v _formal_quoted '%q' "$_formal_arg"
  MAKE_CMD+=" $_formal_quoted"
done

# Formal T2a runs require an execution-bound configuration receipt, not merely
# a parser's prediction of Make precedence. All arms use this identical query.
if [[ -n "${R2G_TASK_MANIFEST:-}" ]]; then
  python3 "$FLOW_SCRIPTS_DIR/t2a_effective_config.py" --project "$PROJECT_DIR" --backend "$BACKEND_DIR" \
    --flow "$FLOW_DIR" --design-config "$ORFS_DESIGN_DIR/config.mk" --variant "$FLOW_VARIANT" \
    || { echo "ERROR: task-envelope effective configuration could not be verified" >&2; exit 76; }
fi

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
# The synth equivalence cache fingerprints the SKY130HD library only. ASAP7
# always continues through all requested physical stages, including on a hit.
_synth_guard_enabled=false
if [[ "$PLATFORM" == sky130hd && "${R2G_ENGINEER_EXECUTOR:-}" == sky130hd-abc-cts-v1 && "${R2G_INCREMENTAL_SIGNOFF:-}" == 1 &&
      -n "${R2G_TASK_MANIFEST:-}" && "$ORFS_STAGES_LIST" == "synth floorplan place cts route finish" ]]; then
  [[ "${R2G_SKIP_WORKSPACE_LOCK:-0}" != 1 ]] && _synth_guard_enabled=true
fi
_synth_guard() {
  python3 "$R2G_TEHM_ROOT/scripts/synth_guard.py" "$1" "$BACKEND_DIR" \
    "$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT" "$FLOW_DIR" "$OPENROAD_EXE" "$YOSYS_EXE" || exit 76
}

if [[ -n "$FROM_STAGE" ]]; then
  RERUN_REASON="${R2G_RERUN_REASON:-stage-scoped resume: config edit forces clean_$FROM_STAGE; earlier stages reused}"
  _RESUME_RDIR="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
  [[ -d "$_RESUME_RDIR" ]] || _RESUME_RDIR="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME"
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
    if $_synth_guard_enabled && [[ "$FROM_STAGE" == synth && -n "${R2G_SYNTH_PARENT:-}" ]]; then
      _synth_guard prepare
    fi
    # Clean the resumed stage AND every later stage (failure-patterns #61, 2026-10-18): cleaning
    # only clean_$FROM_STAGE left the previous flow's downstream results/logs/reports in the
    # shared ORFS workspace whenever this rerun aborted early, and the collect step below then
    # copied them (fresh mtimes) into this run's backend dir -- e.g. an old 6_report.json and
    # 6_final.* inside a run that aborted at global route.
    _r2g_downstream=0
    for _r2g_st in synth floorplan place cts route finish; do
      [[ "$_r2g_st" == "$FROM_STAGE" ]] && _r2g_downstream=1
      [[ $_r2g_downstream -eq 1 ]] || continue
      echo "Invalidating resumed/downstream stage: make clean_$_r2g_st (from clean_$FROM_STAGE) — reason: $RERUN_REASON (earlier stages reused)" \
        | tee -a "$BACKEND_DIR/flow.log"
      make -f "$FLOW_DIR/Makefile" DESIGN_CONFIG="$ORFS_DESIGN_DIR/config.mk" FLOW_VARIANT="$FLOW_VARIANT" "${R2G_FORMAL_MAKE_ARGS[@]}" "clean_$_r2g_st" 2>&1 | tail -3 \
        || echo "WARNING: clean_$_r2g_st returned non-zero (stage may have no artifacts yet)" >&2
    done
  else
    echo "Resuming FROM_STAGE=$FROM_STAGE (R2G_RESUME_NO_CLEAN=1: pure crash-resume, no clean) — reason: $RERUN_REASON" \
      | tee -a "$BACKEND_DIR/flow.log"
  fi
fi

# Toolchain fingerprint for the stage-artifact manifest (RMD2-P0-02 §5.2):
# ORFS commit + resolved tool paths. Best-effort, computed once.
_R2G_ORFS_COMMIT="$(git -C "$ORFS_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
_R2G_TOOLCHAIN_FP="orfs=$ORFS_ROOT@$_R2G_ORFS_COMMIT openroad=${OPENROAD_EXE:-} yosys=${YOSYS_EXE:-} frontend=${R2G_SYNTH_FRONTEND:-default} frontend_bridge_sha256=${R2G_FRONTEND_BRIDGE_SHA:-none}"

run_stage() {
  local stage="$1"
  echo ""
  echo "=== Running ORFS stage: $stage ==="
  local stage_start
  stage_start=$(date +%s)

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
  # drv_route_margin (failure-patterns "finish-stage max-slew/max-cap"): the route-only
  # margins reach ORFS's repair_design as SLEW_MARGIN/CAP_MARGIN for THIS stage alone,
  # so the placement-stage repair passes are untouched.
  local _stage_env="" _knob _val
  if [[ "$stage" == "route" ]]; then
    for _knob in SLEW CAP; do
      _val=$(grep -E "^[[:space:]]*export[[:space:]]+R2G_ROUTE_${_knob}_MARGIN[[:space:]]*=" "$CONFIG_MK" | tail -1 | sed 's/.*=\s*//' | tr -d ' ' || true)
      [[ "$_val" =~ ^[0-9]+([.][0-9]+)?$ ]] && _stage_env+="${_knob}_MARGIN=$_val "
    done
    [[ -n "$_stage_env" ]] && echo "Route-stage repair_design margins: $_stage_env"
  fi
  # Shared budget (P1a): bound the stage by the attempt's deadline, less the 60 s kill grace,
  # so a flow admitted near the end cannot run on into the final-acceptance reserve.
  local _stage_to="$ORFS_TIMEOUT" _deadline_bound=0
  if [[ -n "${_R2G_DEADLINE:-}" ]]; then
    local _left=$(( _R2G_DEADLINE - $(date +%s) - 60 ))
    if (( _left < _stage_to )); then _stage_to=$_left; _deadline_bound=1; fi
  fi
  if (( _stage_to <= 0 )); then
    echo "Attempt deadline reached (shared budget): stage '$stage' not started" | tee -a "$BACKEND_DIR/flow.log"
    STAGE_STATUS=75
  else
    timeout --signal=TERM --kill-after=60 "$_stage_to" \
      bash -c "$_stage_env$MAKE_CMD $stage" 2>&1 | tee -a "$BACKEND_DIR/flow.log"
    STAGE_STATUS=${PIPESTATUS[0]}
    if (( _deadline_bound )) && [[ $STAGE_STATUS -eq 124 || $STAGE_STATUS -eq 137 ]]; then
      echo "Stage '$stage' stopped at the attempt deadline (shared budget)" | tee -a "$BACKEND_DIR/flow.log"
      STAGE_STATUS=75
    fi
  fi
  set -e -o pipefail

  if [[ -n "${R2G_ENGINEER_EXECUTOR:-}" && "$STAGE_STATUS" == 0 ]]; then
    local _suffix="$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
    python3 "$R2G_TEHM_ROOT/scripts/engineer_executor.py" "$BACKEND_DIR" "$stage" \
      "$WORK_HOME/logs/$_suffix" "$WORK_HOME/objects/$_suffix" || STAGE_STATUS=76
  fi
  local stage_end
  stage_end=$(date +%s)
  local stage_elapsed=$((stage_end - stage_start))
  # Per-stage provenance (failure-patterns.md #38 / codex #3): absolute timestamps
  # + the newest output ODB the stage produced, so a later resume's reuse of an
  # earlier stage is auditable (WHAT it produced, WHEN). Best-effort, fail-soft.
  # The {stage,status,elapsed_s} contract is PRESERVED (many readers key on
  # status per row) — the new keys are purely additive.
  local _rdir="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
  [[ -d "$_rdir" ]] || _rdir="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME"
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
  fi

  if [[ $STAGE_STATUS -ne 0 ]]; then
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
  if $_synth_guard_enabled && [[ "$stage" == synth ]]; then
    _synth_guard record
    if [[ -f "$BACKEND_DIR/synth-match.json" ]]; then
      echo "Equivalent synthesis inputs. Original workspace restored. No new signoff." | tee -a "$BACKEND_DIR/flow.log"
      exit 77
    fi
  fi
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
      if [[ "${R2G_ROUTE_POLICY:-}" == explicit-hook-v1 ]]; then
        echo "  2. Capacity edits require FROM_STAGE=floorplan. Check detailed routing and DRC after any reduction of ROUTING_LAYER_ADJUSTMENT." | tee -a "$BACKEND_DIR/flow.log"
      else
        echo "  2. Or: add export ROUTING_LAYER_ADJUSTMENT = 0.10 and resume FROM_STAGE=route" | tee -a "$BACKEND_DIR/flow.log"
      fi
    fi
    # Auto-suggest ROUTE_FAST when failure is on a ChipTop/BOOM-scale design
    # (large 4_cts.odb is the cheapest signal; no need to walk the netlist).
    CTS_ODB="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT/4_cts.odb"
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
      # A detail-place failure commonly has no resized tmp log.  This is an
      # optional diagnostic probe: no match must not trigger set -e/pipefail
      # and skip the mandatory run-meta.json failure receipt below.
      LATEST_PLACE_TMP=$(ls -t "$WORK_HOME/logs/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT/3_4_place_resized.tmp.log" 2>/dev/null | head -1 || true)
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
RESULTS_DIR="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
LOGS_DIR="$WORK_HOME/logs/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
OBJECTS_DIR="$WORK_HOME/objects/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"
REPORTS_DIR="$WORK_HOME/reports/$PLATFORM/$DESIGN_NICKNAME/$FLOW_VARIANT"

# Fallback: if variant dir doesn't exist, try without it
if [[ ! -d "$RESULTS_DIR" ]]; then
  RESULTS_DIR="$WORK_HOME/results/$PLATFORM/$DESIGN_NICKNAME"
  LOGS_DIR="$WORK_HOME/logs/$PLATFORM/$DESIGN_NICKNAME"
  OBJECTS_DIR="$WORK_HOME/objects/$PLATFORM/$DESIGN_NICKNAME"
  REPORTS_DIR="$WORK_HOME/reports/$PLATFORM/$DESIGN_NICKNAME"
fi

# Preserve a private snapshot even after a failed stage, for diagnosis/resume.
# final/ shares read-only files with this RUN's results/ only. Either name
# survives unlinking the other. Edit a separate copy, never chmod a snapshot.
# Nested block files stay under results/ to avoid flattening duplicate names.
if [[ -d "$RESULTS_DIR" ]] && ! python3 "$FLOW_SCRIPTS_DIR/snapshot_orfs_results.py" "$RESULTS_DIR" "$BACKEND_DIR"; then
  echo "ERROR: could not freeze ORFS results in $BACKEND_DIR" | tee -a "$BACKEND_DIR/flow.log"
  if [[ $MAKE_STATUS -eq 0 ]]; then MAKE_STATUS=1; fi
fi

if [[ -d "$LOGS_DIR" ]]; then
  cp -r "$LOGS_DIR" "$BACKEND_DIR/logs" 2>/dev/null || true
fi

if [[ -d "$REPORTS_DIR" ]]; then
  cp -r "$REPORTS_DIR" "$BACKEND_DIR/reports_orfs" 2>/dev/null || true
fi

# Preserve objects/ too (pilot P1-2, 2026-07-21): ORFS stage rules also depend on
# objects/ (merged libs, klayout .lyt, ABC scripts). A later signoff restage that
# recovers results/ but not objects/ leaves `make drc` seeing missing/older
# prerequisites and IMPLICITLY REBUILDING synth→finish before KLayout. Best-effort
# like the copies above; _restage_for_signoff.sh restages it identity-aware.
if [[ -d "$OBJECTS_DIR" ]]; then
  cp -r "$OBJECTS_DIR" "$BACKEND_DIR/objects" 2>/dev/null || true
fi

# A nested or intermediate GDS cannot establish a successful final layout.
if [[ $MAKE_STATUS -eq 0 && ! -s "$BACKEND_DIR/final/6_final.gds" ]]; then
  echo "ERROR: flow succeeded but expected ORFS GDS was absent or did not reach $BACKEND_DIR/final (workspace=$DESIGN_NICKNAME/$FLOW_VARIANT)" | tee -a "$BACKEND_DIR/flow.log"
  MAKE_STATUS=1
fi

# Write run metadata
cat > "$BACKEND_DIR/run-meta.json" <<METAEOF
{
  "run_tag": "$RUN_TAG",
  "design_name": "$DESIGN_NAME",
  "design_nickname": "$DESIGN_NICKNAME",
  "platform": "$PLATFORM",
  "flow_variant": "$FLOW_VARIANT",
  "synth_hdl_frontend": "${R2G_SYNTH_FRONTEND:-default}",
  "frontend_bridge_sha256": "${R2G_FRONTEND_BRIDGE_SHA:-}",
  "openroad_exe": "${OPENROAD_EXE:-}",
  "yosys_exe": "${YOSYS_EXE:-}",
  "toolchain_fingerprint": "$_R2G_TOOLCHAIN_FP",
  "orfs_work_home": "$WORK_HOME",
  "config_mk": "$CONFIG_MK",
  "sdc_file": "$SDC_FILE",
  "make_status": $MAKE_STATUS,
  "orfs_results": "$RESULTS_DIR",
  "orfs_logs": "$LOGS_DIR",
  "orfs_objects": "$OBJECTS_DIR",
  "orfs_reports": "$REPORTS_DIR"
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
