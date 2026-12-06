#!/usr/bin/env bash
set -euo pipefail
course_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ "${1:-}" != t3 ]]; then
  echo "usage: bash run.sh t3 {smoke|baseline|compare|verify|predict|score|paper} [options]" >&2
  exit 2
fi
shift
export PYTHONPATH="${T3_TEHM_MEMORY_DIR:-$course_dir/../..}${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
if [[ "${1:-}" == paper ]]; then
  shift
  exec "${T3_PYTHON:-python3}" "$course_dir/paper_run.py" "$@"
fi
exec "${T3_PYTHON:-python3}" "$course_dir/course.py" "$@"
