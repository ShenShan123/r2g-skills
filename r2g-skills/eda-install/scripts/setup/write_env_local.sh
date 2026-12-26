#!/usr/bin/env bash
# Generate references/env.local.sh for BOTH skills from the currently-resolved
# toolchain, so a bootstrapped environment (conda binaries on /proj, a torch venv,
# a non-standard ORFS) is auto-discovered on the next session with no manual edit.
#
# Layer 4 of the bootstrap (detect → plan → install → PIN → verify).
# See docs/superpowers/plans/r2g-skills-bootstrap-2026-07-08.md.
#
# It sources scripts/flow/_env.sh to resolve every path, then writes only the
# lines that autodetect would otherwise miss:
#   - ORFS_ROOT (pinned always — makes discovery deterministic)
#   - openroad/yosys/sta ONLY when they are NOT under $ORFS_ROOT/tools/install
#     (i.e. they came from conda/PATH, which a fresh shell might not find)
#   - the conda-env signoff tools (iverilog/vvp/verilator/klayout/magic/netgen)
#   - PDK_ROOT (+ derived SKY130A_DIR)
#   - R2G_GRAPH_PYTHON (the torch venv for the graph stage)
# Every existing env.local.sh is backed up once before it is replaced.
set -uo pipefail

SETUP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
FLOW_DIR_SH="$(cd -- "$SETUP_DIR/../flow" && pwd)"        # sibling _env.sh (byte-identical copy)
SKILL_ROOT="$(cd -- "$SETUP_DIR/../.." && pwd)"           # …/r2g-skills/eda-install
SKILLS_ROOT="$(cd -- "$SKILL_ROOT/.." && pwd)"            # …/r2g-skills (targets are sibling skills)

graph_python="${R2G_GRAPH_PYTHON:-}"
do_dry=0
declare -a TARGETS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --graph-python) graph_python="${2:-}"; shift 2 ;;
    --dry-run)      do_dry=1; shift ;;
    --target)       TARGETS+=("${2:-}"); shift 2 ;;   # override output dir(s), repeatable
    -h|--help)
      echo "usage: write_env_local.sh [--graph-python PATH] [--dry-run] [--target references-dir]..."; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

# Default targets: every consumer skill's references/ dir (rtl-acquire delegates
# to the same shared _env.sh + pins, incl. R2G_GRAPH_PYTHON for netlist graphs).
if [[ "${#TARGETS[@]}" -eq 0 ]]; then
  TARGETS=(
    "$SKILLS_ROOT/signoff-loop/references"
    "$SKILLS_ROOT/def-graph/references"
    "$SKILLS_ROOT/rtl-acquire/references"
  )
  # A standalone package can be installed before any of the flow skills.
  # Keep its fallback outside the path sourced unconditionally by _env.sh.
  if [[ -d "$SKILL_ROOT/_support" && ! -d "${TARGETS[0]}" && ! -d "${TARGETS[1]}" && ! -d "${TARGETS[2]}" ]]; then
    TARGETS=("$SKILL_ROOT/references/standalone")
    if [[ "$do_dry" != 1 ]]; then mkdir -p -- "${TARGETS[0]}" || exit 1; fi
  fi
fi

# Self-heal (2026-07-09, failure-patterns.md #29, generalizing #26): we resolve
# through the eda-install copy of _env.sh, and eda-install has NO
# references/env.local.sh of its own (it is not a pin target) — so a value that
# exists ONLY as a pin in the TARGETS' env.local.sh (conda signoff tools, a
# staged PDK_ROOT) used to be silently DROPPED on every regeneration. Pre-source
# the first existing target pin file so previously pinned values enter _env.sh
# at resolution order #1; its -x / contains-sky130A validation still discards
# stale pins (fail-closed), and autodetect refills them where possible.
for _t in "${TARGETS[@]}"; do
  # An explicit toolchain wins over the saved standalone fallback.
  if [[ "$_t" == "$SKILL_ROOT/references/standalone" && -n "${R2G_ENV_FILE:-}${ORFS_ROOT:-}${PDK_ROOT:-}" ]]; then
    break
  fi
  if [[ -f "$_t/env.local.sh" ]]; then
    set +u   # pin files are user snippets; _env.sh sources them under +u too
    # shellcheck disable=SC1090,SC1091
    source "$_t/env.local.sh" 1>&2
    set -u
    echo "[write_env_local] recalled existing pins from $_t/env.local.sh" >&2
    break
  fi
done

# Resolve the toolchain (regenerating from resolved values is idempotent).
# Chatter to stderr; keep our stdout clean.
export R2G_GRAPH_PYTHON="$graph_python"
# shellcheck source=/dev/null
source "$FLOW_DIR_SH/_env.sh" 1>&2

# The first consumer installed after standalone setup has no previous pin
# file. Its selected environment can still carry the graph interpreter.
if [[ -z "$graph_python" && -f "${R2G_GRAPH_PYTHON:-}" && -x "${R2G_GRAPH_PYTHON:-}" ]]; then
  graph_python="$R2G_GRAPH_PYTHON"
fi

# Self-heal (2026-07-09, failure-patterns.md "Dataset-Extraction" #26): a pin
# regeneration from a shell WITHOUT R2G_GRAPH_PYTHON used to silently DROP the
# graph-venv pin from every target — run_graphs.sh then SKIPs the PyG stage
# (graph_skipped) on a fully provisioned machine. _env.sh has no venv autodetect,
# so recall the pin from the targets' existing env.local.sh (validated with -x)
# before writing; an explicit --graph-python always wins and is never filtered.
if [[ -z "$graph_python" ]]; then
  for _t in "${TARGETS[@]}"; do
    _prev="$(sed -n 's/^export R2G_GRAPH_PYTHON="\(.*\)"$/\1/p' "$_t/env.local.sh" 2>/dev/null | head -1)"
    if [[ -n "$_prev" && -x "$_prev" ]]; then
      graph_python="$_prev"
      echo "[write_env_local] recalled R2G_GRAPH_PYTHON=$_prev from $_t/env.local.sh" >&2
      break
    fi
  done
fi

# ASAP7 conditional platform (signoff-loop/references/calibre-signoff.md): the operator's
# Calibre/deck pins are not autodetectable, so a regeneration must carry them over or it
# would silently switch ASAP7 off. Non-secret paths are re-emitted from the recalled
# environment; the LICENCE lines are copied VERBATIM from the previous pin file only —
# a licence server named in the ambient shell is never written into a file by this script.
_a7_licence_lines=""
for _t in "${TARGETS[@]}"; do
  if [[ -f "$_t/env.local.sh" ]]; then
    _a7_licence_lines="$(grep -E '^export (MGLS_LICENSE_FILE|SALT_LICENSE_SERVER|LM_LICENSE_FILE|USE_CALIBRE_VCO)=' \
                          "$_t/env.local.sh" 2>/dev/null || true)"
    break
  fi
done

# Auto-detect what the operator did not set (2026-12-05): a Calibre install and the official decks found on this
# host by detect_asap7.sh are pinned like any other tool, so a licensed site gets ASAP7 from the one-click
# install. The licence itself is never guessed or written from the ambient shell (see above).
_a7_detected=""
if [[ -f "$SETUP_DIR/detect_asap7.sh" && "${R2G_ASAP7_DETECT:-1}" != "0" ]]; then
  while IFS='=' read -r _k _v; do
    case "$_k" in
      CALIBRE_DETECTED)        [[ -n "$_v" && -z "${CALIBRE_EXE:-}${MGC_HOME:-}" ]] && { export CALIBRE_EXE="$_v"; _a7_detected+=" calibre"; } ;;
      CALIBRE_VCO_HINT)        [[ -n "$_v" && -z "${USE_CALIBRE_VCO:-}" && "$_a7_licence_lines" != *USE_CALIBRE_VCO* ]] && \
                                 _a7_licence_lines+="${_a7_licence_lines:+$'\n'}export USE_CALIBRE_VCO=\"$_v\"   # detected from the install tree" ;;
      ASAP7_DRC_DECK_DETECTED) [[ -n "$_v" && -z "${ASAP7_CALIBRE_DRC_DECK:-}" ]] && { export ASAP7_CALIBRE_DRC_DECK="$_v"; _a7_detected+=" drc_deck"; } ;;
      ASAP7_LVS_DECK_DETECTED) [[ -n "$_v" && -z "${ASAP7_CALIBRE_LVS_DECK:-}" ]] && { export ASAP7_CALIBRE_LVS_DECK="$_v"; _a7_detected+=" lvs_deck"; } ;;
    esac
  done < <(bash "$SETUP_DIR/detect_asap7.sh" 2>/dev/null)
  [[ -n "$_a7_detected" ]] && echo "[asap7] detected on this host:$_a7_detected" >&2
fi

_orfs_install_prefix="${ORFS_ROOT:-}/tools/install/"

# emit_export VAR VALUE [skip_if_under_prefix]
emit_export() {
  local var="$1" val="$2" skip_prefix="${3:-}"
  [[ -z "$val" ]] && return 0
  # The shared detector may leave a recalled value in place when it finds
  # no replacement. Check only the executable fields it resolves. Paths to
  # operator-provided Calibre resources may be mounted on another machine.
  case "$var" in
    OPENROAD_EXE|YOSYS_EXE|STA_EXE|IVERILOG_EXE|VVP_EXE|VERILATOR_EXE|KLAYOUT_CMD|MAGIC_EXE|NETGEN_EXE)
      if [[ "$val" != */* ]]; then val="$(type -P -- "$val")" || return 0; fi
      [[ -f "$val" && -x "$val" ]] || return 0 ;;
  esac
  if [[ -n "$skip_prefix" && "$val" == "$skip_prefix"* ]]; then
    return 0   # under ORFS tools/install → _env.sh already finds it, don't pin
  fi
  printf 'export %s="%s"\n' "$var" "$val"
}

build_content() {
  cat <<'HDR'
# Local environment overrides for the r2g-skills toolchain.
#
# GENERATED by scripts/setup/write_env_local.sh (bootstrap pin step). Pins tool
# discovery in scripts/flow/_env.sh to the paths resolved on this machine so a
# no-sudo / conda / /proj-staged toolchain is found with no manual edit.
# Regenerate:  bash <skill>/scripts/setup/write_env_local.sh
# Every value is optional; delete a line to fall back to autodetection.
HDR
  echo
  if [[ -n "${R2G_RUNTIME_BIN:-}" && -x "$R2G_RUNTIME_BIN/make" ]]; then
    emit_export R2G_RUNTIME_BIN "$R2G_RUNTIME_BIN"
    echo 'case ":$PATH:" in *":$R2G_RUNTIME_BIN:"*) ;; *) export PATH="$R2G_RUNTIME_BIN:$PATH" ;; esac'
    echo
  fi
  echo "# --- OpenROAD-flow-scripts checkout --------------------------------------"
  emit_export ORFS_ROOT "${ORFS_ROOT:-}"
  echo
  echo "# --- Tool binaries (pinned only when outside \$ORFS_ROOT/tools/install) ----"
  emit_export OPENROAD_EXE  "${OPENROAD_EXE:-}"  "$_orfs_install_prefix"
  emit_export YOSYS_EXE     "${YOSYS_EXE:-}"     "$_orfs_install_prefix"
  emit_export R2G_SLANG_YOSYS "${R2G_SLANG_YOSYS:-}"
  emit_export STA_EXE       "${STA_EXE:-}"       "$_orfs_install_prefix"
  emit_export IVERILOG_EXE  "${IVERILOG_EXE:-}"
  emit_export VVP_EXE       "${VVP_EXE:-}"
  emit_export VERILATOR_EXE "${VERILATOR_EXE:-}"
  emit_export KLAYOUT_CMD   "${KLAYOUT_CMD:-}"
  emit_export MAGIC_EXE     "${MAGIC_EXE:-}"
  emit_export NETGEN_EXE    "${NETGEN_EXE:-}"
  echo
  echo "# --- PDK root (sky130 DRC/LVS with Magic / Netgen) -----------------------"
  # -d guard: never pin a deleted tree (a stale pin would be recalled forever)
  if [[ -n "${PDK_ROOT:-}" && -d "${PDK_ROOT}" ]]; then
    printf 'export PDK_ROOT="%s"\n' "$PDK_ROOT"
    printf '[ -d "$PDK_ROOT/sky130A" ] && export SKY130A_DIR="$PDK_ROOT/sky130A"\n'
  fi
  if [[ -n "${R2G_ASAP7_OPENROAD_EXE:-}${CALIBRE_EXE:-}${MGC_HOME:-}${ASAP7_CALIBRE_DRC_DECK:-}${ASAP7_CALIBRE_LVS_DECK:-}${_a7_licence_lines}" ]]; then
    echo
    echo "# --- ASAP7 conditional platform (on only when ALL of these resolve) -------"
    [[ -x "${R2G_ASAP7_OPENROAD_EXE:-}" ]] && emit_export R2G_ASAP7_OPENROAD_EXE "$R2G_ASAP7_OPENROAD_EXE"
    emit_export CALIBRE_EXE            "${CALIBRE_EXE:-}"
    emit_export MGC_HOME               "${MGC_HOME:-}"
    emit_export ASAP7_CALIBRE_DRC_DECK "${ASAP7_CALIBRE_DRC_DECK:-}"
    emit_export ASAP7_CALIBRE_LVS_DECK "${ASAP7_CALIBRE_LVS_DECK:-}"
    emit_export ASAP7_PDK_DIR          "${ASAP7_PDK_DIR:-}"
    emit_export ASAP7_LVS_CELL_CDL     "${ASAP7_LVS_CELL_CDL:-}"
    [[ -n "$_a7_licence_lines" ]] && printf '%s\n' "$_a7_licence_lines"
  fi
  echo
  echo "# --- Graph-dataset stage (def-graph run_graphs.sh) -----------------------"
  if [[ -n "${graph_python:-}" ]]; then
    emit_export R2G_GRAPH_PYTHON "$graph_python"
  else
    echo '# HINT: R2G_GRAPH_PYTHON is NOT pinned — the def-graph / rtl-acquire graph'
    echo '#       stage will SKIP (designs record graph_skipped, which is NOT success).'
    echo '#       Provision: bootstrap.sh --tiers graph, or re-run'
    echo '#       write_env_local.sh --graph-python /path/to/venv/bin/python'
  fi
}

CONTENT="$(build_content)"

if [[ "$do_dry" == "1" ]]; then
  echo "# (dry-run) would write the following to: ${TARGETS[*]}" >&2
  echo "$CONTENT"
  exit 0
fi

_ts="$(date +%s)"
for dir in "${TARGETS[@]}"; do
  [[ -d "$dir" ]] || { echo "skip (no dir): $dir" >&2; continue; }
  dst="$dir/env.local.sh"
  if [[ -f "$dst" ]]; then
    cp -- "$dst" "$dst.bak-$_ts"
    echo "backed up: $dst -> $dst.bak-$_ts" >&2
  fi
  printf '%s\n' "$CONTENT" > "$dst"
  echo "wrote: $dst" >&2
done
