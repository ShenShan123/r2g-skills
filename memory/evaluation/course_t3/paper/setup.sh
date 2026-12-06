#!/usr/bin/env bash
set -euo pipefail
if [[ $# -ne 1 ]]; then
  echo "usage: bash paper/setup.sh WORK_DIRECTORY" >&2
  exit 2
fi
paper_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
config="$paper_dir/../config.json"
python_bin="${T3_PYTHON:-python3}"
mkdir -p -- "$1"
work="$(cd -- "$1" && pwd)"
upstream="$work/rtl-repair"
pins="$("$python_bin" -c 'import json, sys; c=json.load(open(sys.argv[1])); print(c["upstream_url"]);print(c["upstream_commit"])' "$config")"
upstream_url="${pins%%$'\n'*}"
upstream_commit="${pins##*$'\n'}"
if [[ "$(uname -s)/$(uname -m)" != Linux/x86_64 ]]; then
  echo "This bootstrap uses the pinned Linux x86-64 artifact. Use its Linux x86-64 image or host." >&2
  exit 1
fi
if [[ ! -d "$upstream/.git" ]]; then
  git init --quiet "$upstream"
fi
if ! git -C "$upstream" cat-file -e "$upstream_commit^{commit}" 2>/dev/null; then
  git -C "$upstream" fetch --depth 1 "$upstream_url" "$upstream_commit"
fi
if ! git -C "$upstream" rev-parse --verify HEAD >/dev/null 2>&1; then
  git -C "$upstream" checkout --detach "$upstream_commit"
fi
if [[ "$(git -C "$upstream" rev-parse HEAD)" != "$upstream_commit" ]]; then
  echo "Existing rtl-repair checkout differs from $upstream_commit" >&2
  exit 1
fi

suite_url=https://github.com/YosysHQ/oss-cad-suite-build/releases/download/2022-06-22/oss-cad-suite-linux-x64-20220622.tgz
suite_sha=fe05e8b2a4e7e183cb40abe024366bfa08a8105caa273d96fb044afd8b61f049
archive="${T3_OSS_ARCHIVE:-$work/oss-cad-suite-linux-x64-20220622.tgz}"
if [[ ! -d "$work/oss-cad-suite" ]]; then
  scratch="$(mktemp -d -- "$work/setup.XXXXXX")"
  trap 'rm -rf -- "$scratch"' EXIT
  if [[ ! -f "$archive" && -z "${T3_OSS_ARCHIVE:-}" ]]; then
    curl --http1.1 -fLsS --retry 3 --retry-all-errors --max-time 300 --output "$scratch/suite.tgz" "$suite_url?download=1"
    printf '%s  %s\n' "$suite_sha" "$scratch/suite.tgz" | sha256sum --check -
    mv -- "$scratch/suite.tgz" "$archive"
  fi
  printf '%s  %s\n' "$suite_sha" "$archive" | sha256sum --check -
  tar -xzf "$archive" -C "$scratch"
  mv -- "$scratch/oss-cad-suite" "$work/oss-cad-suite"
fi
"$work/oss-cad-suite/bin/verilator" --version
"$python_bin" -m pip install --upgrade --disable-pip-version-check --target "$work/python-deps" -r "$paper_dir/requirements.txt"
cargo build --release --locked --manifest-path "$upstream/synth/Cargo.toml"
