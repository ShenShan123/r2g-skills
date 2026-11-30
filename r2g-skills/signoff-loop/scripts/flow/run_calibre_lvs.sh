#!/usr/bin/env bash
set -euo pipefail

# usage: run_calibre_lvs.sh <project-dir> [platform] [flow_variant]
#
# The ASAP7 LVS of record: Calibre with the official r1p7 LVS deck, layout = the final
# GDS, source = OpenROAD write_cdl of 6_final.odb against the transistor-level ASAP7
# cell library. run_lvs.sh hands every asap7 call to this script (there is no open
# ASAP7 LVS deck). Procedure + honesty rules: calibre_signoff.py and
# references/calibre-signoff.md.
#
# Verdict: <project>/lvs/calibre_lvs_result.json  {status: clean|fail|timeout|error|skipped,
# verdict: CORRECT|INCORRECT, tool: "calibre", ...}; extract_lvs.py turns it into
# reports/lvs.json. `clean` only on "LVS completed. CORRECT."; missing apparatus reads
# `skipped` (exit 0), which is not a pass.
#
# Env: as run_calibre_drc.sh, plus ASAP7_CALIBRE_LVS_DECK, ASAP7_LVS_CELL_CDL (optional
#      override of the shipped cell library), R2G_ASAP7_OPENROAD_EXE | OPENROAD_EXE,
#      CALIBRE_LVS_TIMEOUT (default LVS_TIMEOUT or 21600), CALIBRE_LVS_TURBO (default 4).

PROJECT_DIR="${1:-}"
PLATFORM="${2:-asap7}"
if [[ -n "${3:-}" ]]; then
  FLOW_VARIANT="$3"
elif [[ -n "$PROJECT_DIR" && -d "$PROJECT_DIR" ]]; then
  FLOW_VARIANT="$(basename "$(cd "$PROJECT_DIR" && pwd)")"
else
  FLOW_VARIANT="base"
fi

_HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$_HERE/_env.sh"

if [[ -z "$PROJECT_DIR" ]]; then
  echo "usage: run_calibre_lvs.sh <project-dir> [platform] [flow_variant]" >&2
  exit 1
fi
if [[ -z "${ORFS_ROOT:-}" || ! -d "$FLOW_DIR" ]]; then
  echo "ERROR: ORFS not found. Set ORFS_ROOT to your OpenROAD-flow-scripts checkout." >&2
  exit 1
fi
PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"
KNOWLEDGE_DIR_J="$(cd "$_HERE/../../knowledge" && pwd)"
CONFIG_MK="$PROJECT_DIR/constraints/config.mk"
if [[ ! -f "$CONFIG_MK" ]]; then
  echo "ERROR: config.mk not found at $CONFIG_MK" >&2
  exit 1
fi
DESIGN_NAME=$(grep 'DESIGN_NAME' "$CONFIG_MK" | head -1 | sed 's/.*=\s*//' | tr -d ' ')

# shellcheck source=/dev/null
source "$_HERE/_restage_for_signoff.sh"
ART_DIR="$ORFS_RESULTS_DIR"
RUN_TAG=""; RUN_LVS_DIR=""
if [[ -n "${R2G_BACKEND_RUN:-}" && -d "${R2G_BACKEND_RUN:-}" ]]; then
  RUN_TAG="$(basename "$R2G_BACKEND_RUN")"
  RUN_LVS_DIR="$R2G_BACKEND_RUN/lvs"
  for _sub in results final; do
    if [[ -f "$R2G_BACKEND_RUN/$_sub/6_final.gds" && -f "$R2G_BACKEND_RUN/$_sub/6_final.odb" ]]; then
      ART_DIR="$R2G_BACKEND_RUN/$_sub"; break
    fi
  done
fi
GDS_FILE="$ART_DIR/6_final.gds"
ODB_FILE="$ART_DIR/6_final.odb"
if [[ ! -f "$GDS_FILE" ]]; then
  echo "ERROR: No 6_final.gds found at $GDS_FILE after restage" >&2
  echo "Re-run the ORFS backend first: run_orfs.sh <project-dir> $PLATFORM" >&2
  exit 1
fi

LVS_DIR="$PROJECT_DIR/lvs"
mkdir -p "$LVS_DIR"
# HONESTY: a stale skip marker or another tool's old verdict must not outlive this run.
rm -f "$LVS_DIR/lvs_result.json" "$LVS_DIR/calibre_lvs_result.json" "$LVS_DIR/6_lvs.lvsdb" \
      "$LVS_DIR/6_lvs.log" "$LVS_DIR/lvs_run.log" 2>/dev/null || true

# the ASAP7 flow's OpenROAD writes the source netlist (same database reader as the flow)
[[ -n "${R2G_ASAP7_OPENROAD_EXE:-}" ]] && export OPENROAD_EXE="$R2G_ASAP7_OPENROAD_EXE"
export OPENROAD_EXE KLAYOUT_CMD

WORK="${RUN_LVS_DIR:-$LVS_DIR}/calibre"
TOP_CELL="${CALIBRE_TOP_CELL:-$DESIGN_NAME}"
echo "Calibre LVS: design=$DESIGN_NAME top=$TOP_CELL platform=$PLATFORM"
echo "  gds:  $GDS_FILE"
echo "  odb:  $ODB_FILE"
echo "  work: $WORK"

RC=0
python3 "$_HERE/calibre_signoff.py" lvs --gds "$GDS_FILE" --odb "$ODB_FILE" --top "$TOP_CELL" \
  --work "$WORK" --result "$LVS_DIR/calibre_lvs_result.json" --run-tag "$RUN_TAG" \
  --timeout "${CALIBRE_LVS_TIMEOUT:-${LVS_TIMEOUT:-21600}}" || RC=$?

rm -f "$WORK/lvs.gds" "$WORK/design_with_physical.cdl" 2>/dev/null || true
if [[ -f "$LVS_DIR/calibre_lvs_result.json" && -n "$RUN_LVS_DIR" ]]; then
  mkdir -p "$RUN_LVS_DIR"
  cp "$LVS_DIR/calibre_lvs_result.json" "$RUN_LVS_DIR/" 2>/dev/null || true
fi
echo "Results: $LVS_DIR/calibre_lvs_result.json"

[[ -f "$WORK/run.log" ]] && python3 "$KNOWLEDGE_DIR_J/journal_db.py" summarize \
  --project "$PROJECT_DIR" --stage lvs --tool calibre --log "$WORK/run.log" \
  ${R2G_JOURNAL_DB:+--db "$R2G_JOURNAL_DB"} 2>/dev/null || true
exit $RC
