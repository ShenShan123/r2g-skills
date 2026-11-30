#!/usr/bin/env bash
set -euo pipefail

# usage: run_calibre_drc.sh <project-dir> [platform] [flow_variant]
#
# The ASAP7 DRC of record: Calibre with the official (licensed, encrypted) r1p7 deck,
# on a completed ORFS backend run. run_drc.sh hands every asap7 call to this script —
# the community KLayout `asap7.lydrc` carries an irreducible false-violation floor and
# is never what an ASAP7 verdict is read from (references/failure-patterns.md "ASAP7
# residual-DRC-by-design", references/calibre-signoff.md).
#
# The work is done by calibre_signoff.py (procedure + honesty rules documented there).
# This wrapper selects the frozen layout exactly like run_drc.sh does and writes the
# verdict to <project>/drc/drc_result.json with `engine: "calibre"`, which
# extract_drc.py turns into reports/drc.json.
#
# Without the apparatus (Calibre, a licence, the deck, KLayout) the result is
# {"status": "skipped", "reason": "asap7_calibre_apparatus_missing: ..."} and exit 0:
# a skipped DRC is NOT signed off, and nothing here can turn it into a pass.
#
# Env: CALIBRE_EXE | MGC_HOME, MGLS_LICENSE_FILE | SALT_LICENSE_SERVER | LM_LICENSE_FILE,
#      ASAP7_CALIBRE_DRC_DECK, ASAP7_PDK_DIR (optional), KLAYOUT_CMD,
#      CALIBRE_DRC_TIMEOUT (seconds per rule group; default DRC_TIMEOUT or 21600),
#      CALIBRE_TOP_CELL, R2G_CALIBRE_MAX_JOBS (default 1), R2G_CALIBRE_DRC_KEEP_GOING.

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
  echo "usage: run_calibre_drc.sh <project-dir> [platform] [flow_variant]" >&2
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
GDS_FILE="$ORFS_RESULTS_DIR/6_final.gds"
RUN_TAG=""; RUN_DRC_DIR=""
if [[ -n "${R2G_BACKEND_RUN:-}" && -d "${R2G_BACKEND_RUN:-}" ]]; then
  RUN_TAG="$(basename "$R2G_BACKEND_RUN")"
  RUN_DRC_DIR="$R2G_BACKEND_RUN/drc"
  for _sub in results final; do
    if [[ -f "$R2G_BACKEND_RUN/$_sub/6_final.gds" ]]; then
      GDS_FILE="$R2G_BACKEND_RUN/$_sub/6_final.gds"; break
    fi
  done
fi
if [[ ! -f "$GDS_FILE" ]]; then
  echo "ERROR: No 6_final.gds found at $GDS_FILE after restage" >&2
  echo "Re-run the ORFS backend first: run_orfs.sh <project-dir> $PLATFORM" >&2
  exit 1
fi

DRC_DIR="$PROJECT_DIR/drc"
mkdir -p "$DRC_DIR"
# HONESTY: nothing an earlier run (or an earlier platform's KLayout run) left here may
# be read as this run's verdict (the 2026-06-30 fabricated-clean lesson).
rm -f "$DRC_DIR/6_drc.lyrdb" "$DRC_DIR/6_drc_count.rpt" "$DRC_DIR/6_drc.log" \
      "$DRC_DIR/drc_run.log" "$DRC_DIR/drc_result.json" "$DRC_DIR/calibre_drc_result.json" 2>/dev/null || true

WORK="${RUN_DRC_DIR:-$DRC_DIR}/calibre"
TOP_CELL="${CALIBRE_TOP_CELL:-$DESIGN_NAME}"
echo "Calibre DRC: design=$DESIGN_NAME top=$TOP_CELL platform=$PLATFORM"
echo "  gds:  $GDS_FILE"
echo "  work: $WORK"

RC=0
python3 "$_HERE/calibre_signoff.py" drc --gds "$GDS_FILE" --top "$TOP_CELL" --work "$WORK" \
  --result "$DRC_DIR/drc_result.json" --run-tag "$RUN_TAG" \
  --timeout "${CALIBRE_DRC_TIMEOUT:-${DRC_TIMEOUT:-21600}}" || RC=$?

# the renamed layout copy is the size of the GDS; the reports and logs are what is kept
rm -f "$WORK/drc.gds" "$WORK/group_A/test.gds" "$WORK/group_B/test.gds" 2>/dev/null || true
if [[ -f "$DRC_DIR/drc_result.json" && -n "$RUN_DRC_DIR" ]]; then
  mkdir -p "$RUN_DRC_DIR"
  cp "$DRC_DIR/drc_result.json" "$RUN_DRC_DIR/" 2>/dev/null || true
fi
echo "Results: $DRC_DIR/drc_result.json"

[[ -f "$WORK/group_A/run.log" ]] && python3 "$KNOWLEDGE_DIR_J/journal_db.py" summarize \
  --project "$PROJECT_DIR" --stage drc --tool calibre --log "$WORK/group_A/run.log" \
  ${R2G_JOURNAL_DB:+--db "$R2G_JOURNAL_DB"} 2>/dev/null || true
exit $RC
