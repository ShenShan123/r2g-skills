# Source this file with the same workspace passed to setup.sh.
if [[ $# -ne 1 ]]; then
  echo "usage: source paper/env.sh WORK_DIRECTORY" >&2
  return 2
fi
t3_paper_dir="$(cd -- "$1" && pwd)" || return 1
if [[ ! -x "$t3_paper_dir/oss-cad-suite/bin/verilator" || ! -d "$t3_paper_dir/python-deps" ]]; then
  echo "Build the course paper environment in $t3_paper_dir first." >&2
  return 1
fi
export PATH="$t3_paper_dir/oss-cad-suite/bin:$PATH"
export PYTHONPATH="$t3_paper_dir/python-deps${PYTHONPATH:+:$PYTHONPATH}"
unset t3_paper_dir
