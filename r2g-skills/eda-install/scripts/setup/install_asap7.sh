#!/usr/bin/env bash
# OPTIONAL: build an OpenROAD with the ASAP7 pin-access fix and pin it as R2G_ASAP7_OPENROAD_EXE.
# ASAP7 does not need this: by default the pinned stock OpenROAD routes ASAP7 with the side-safe
# cell LEF (signoff-loop/references/calibre-signoff.md "Pin access"). Use it to run the `patched`
# route (the lab baseline). OPT-IN: `bootstrap.sh --with-asap7` or run this directly.
# The patch is NOT shipped with r2g: pass it with --patch FILE (or R2G_ASAP7_OPENROAD_PATCH).
# It never replaces, relinks over, or edits the OpenROAD the other platforms use.
#
# Two modes, chosen automatically:
#   incremental  (default when an OpenROAD CMake build tree exists, i.e. ORFS was built from
#                source): compile the ONE patched file out of tree, put the object into a PRIVATE
#                copy of libdrt_lib.a, relink.  ~15 min on 4 cores, ~0.4 GB of disk.
#   full         (--full): copy the source tree, apply the patch, configure + build with CMake.
#                1-2 h on 8 cores, ~15 GB of disk, and it needs OpenROAD's build dependencies
#                (etc/DependencyInstaller.sh). Never run unless asked for with --full.
# With neither a build tree nor sources (a pre-built binary install) it stops and says so:
# build OpenROAD 26Q3-318-g6b9d7fb806 with the patch yourself and set R2G_ASAP7_OPENROAD_EXE.
#
# usage: install_asap7.sh [--patch FILE] [--src DIR] [--build DIR] [--out DIR] [--jobs N]
#                         [--full] [--yes] [--no-pin]
#   --patch  the pin-access patch         (required; or $R2G_ASAP7_OPENROAD_PATCH)
#   --src    OpenROAD source root         (default: $ORFS_ROOT/tools/OpenROAD)
#   --build  its CMake build tree         (default: first $src/build*/ with compile_commands.json)
#   --out    where the binary goes        (default: $ORFS_ROOT/tools/install/OpenROAD-asap7, else
#                                          $R2G_PREFIX/asap7-openroad)
# ASAP7 additionally needs things no installer can provide: a Calibre installation, a licence,
# and the official ASAP7 r1p7 DRC/LVS decks — see signoff-loop/references/calibre-signoff.md.
set -euo pipefail

SETUP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SKILLS_ROOT="$(cd -- "$SETUP_DIR/../../.." && pwd)"
PATCH="${R2G_ASAP7_OPENROAD_PATCH:-}"
REL="src/drt/src/pa/FlexPA_acc_point.cpp"

src=""; build=""; out=""; jobs="${NUM_CORES:-4}"; full=0; pin=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --patch) PATCH="${2:-}"; shift 2 ;;
    --src) src="${2:-}"; shift 2 ;;
    --build) build="${2:-}"; shift 2 ;;
    --out) out="${2:-}"; shift 2 ;;
    --jobs) jobs="${2:-}"; shift 2 ;;
    --full) full=1; shift ;;
    --yes|-y) shift ;;                       # accepted for bootstrap's tier runner; changes nothing
    --no-pin) pin=0; shift ;;
    -h|--help) sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
die() { echo "install_asap7: $*" >&2; exit 1; }
[[ -n "$PATCH" && -f "$PATCH" ]] || die "no pin-access patch given${PATCH:+ (not a file: $PATCH)}.
  The patch is not shipped with r2g: pass --patch FILE or set R2G_ASAP7_OPENROAD_PATCH.
  ASAP7 does not need this build -- without it the stock OpenROAD + side-safe cell LEF is used."

if [[ -z "${ORFS_ROOT:-}" ]]; then
  # shellcheck source=/dev/null
  source "$SETUP_DIR/../flow/_env.sh" >/dev/null 2>&1 || true
fi
[[ -n "$src" ]] || src="${ORFS_ROOT:+$ORFS_ROOT/tools/OpenROAD}"
if [[ -z "$out" ]]; then
  if [[ -n "${ORFS_ROOT:-}" && -w "$ORFS_ROOT/tools/install" ]]; then out="$ORFS_ROOT/tools/install/OpenROAD-asap7"
  elif [[ -n "${R2G_PREFIX:-}" ]]; then out="$R2G_PREFIX/asap7-openroad"
  else die "no writable output directory: pass --out DIR"; fi
fi
[[ -n "$src" && -f "$src/$REL" ]] || die "OpenROAD sources not found (looked for ${src:-<unset>}/$REL).
  This host has a pre-built OpenROAD only. Build OpenROAD 26Q3-318-g6b9d7fb806 with
  $PATCH
  and set R2G_ASAP7_OPENROAD_EXE to the result (references/calibre-signoff.md)."

if [[ -z "$build" && "$full" == 0 ]]; then
  for cand in "$src"/build*/; do
    if [[ -f "$cand/compile_commands.json" && -f "$cand/src/CMakeFiles/openroad.dir/link.txt" ]]; then
      build="${cand%/}"; break
    fi
  done
fi
EXE="$out/bin/openroad"
mkdir -p "$out/bin"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/r2g-asap7-openroad.XXXXXX")"
cleanup() { [[ -n "${WORK:-}" && -d "$WORK" && "$WORK" == */r2g-asap7-openroad.* ]] && rm -r -- "$WORK"; return 0; }
trap cleanup EXIT
base="$(git -C "$src" describe --tags --always 2>/dev/null || echo unknown)"
commit="$(git -C "$src" rev-parse HEAD 2>/dev/null || echo unknown)"

# The patch must apply to THESE sources (a different OpenROAD version is refused, not guessed at).
patch --silent -o "$WORK/FlexPA_acc_point.cpp" "$src/$REL" < "$PATCH" \
  || die "the patch does not apply to $src/$REL (OpenROAD $base; it is written for 26Q3-318-g6b9d7fb806)"
before="$(sha256sum "$src/$REL" | cut -d' ' -f1)"

if [[ -n "$build" && "$full" == 0 ]]; then
  mode="incremental"
  echo "[asap7] incremental build from $build (OpenROAD $base), $jobs jobs -> $EXE"
  python3 - "$src" "$build" "$WORK" "$EXE" "$jobs" <<'PY'
import json, os, shlex, shutil, subprocess, sys
src, build, work, exe, jobs = sys.argv[1:6]
rel = "src/drt/src/pa/FlexPA_acc_point.cpp"
target = os.path.realpath(os.path.join(src, rel))
entry = next((c for c in json.load(open(os.path.join(build, "compile_commands.json")))
              if os.path.basename(c["file"]) == "FlexPA_acc_point.cpp"), None)
if entry is None:
    sys.exit("no compile command for %s in %s/compile_commands.json" % (rel, build))
cmd = shlex.split(entry["command"]) if "command" in entry else list(entry["arguments"])
obj = os.path.join(work, "FlexPA_acc_point.cpp.o")          # same member name as in the archive
cmd[cmd.index("-o") + 1] = obj
orig = entry["file"]
cmd[cmd.index(orig) if orig in cmd else len(cmd) - 1] = os.path.join(work, "FlexPA_acc_point.cpp")
# the patched copy sits outside the tree: the original's directory must stay on the include path
cmd[1:1] = ["-I" + os.path.dirname(orig)]


def run(args, cwd):
    print("RUN", " ".join(shlex.quote(a) for a in args)[:300], flush=True)
    subprocess.run(args, cwd=cwd, check=True)


run(cmd, entry["directory"])
link_dir = os.path.join(build, "src")
link = shlex.split(open(os.path.join(link_dir, "CMakeFiles/openroad.dir/link.txt")).read())
libs = [a for a in link if a.endswith("libdrt_lib.a")]
if len(libs) != 1:
    sys.exit("expected exactly one libdrt_lib.a on the link line, found %d" % len(libs))
archive = os.path.join(work, "libdrt_lib.a")
shutil.copyfile(libs[0] if os.path.isabs(libs[0]) else os.path.join(link_dir, libs[0]), archive)
cache = open(os.path.join(build, "CMakeCache.txt")).read()


def tool(key, default):
    for line in cache.splitlines():
        if line.startswith(key + ":"):
            v = line.split("=", 1)[1].strip()
            if v and os.path.exists(v):
                return v
    return default


run([tool("CMAKE_AR", "ar"), "r", archive, obj], work)
run([tool("CMAKE_RANLIB", "ranlib"), archive], work)
link[link.index("-o") + 1] = exe + ".new"
link[link.index(libs[0])] = archive
link = ["-flto=%s" % jobs if a == "-flto=auto" else a for a in link]
run(link, link_dir)
os.replace(exe + ".new", exe)
PY
elif [[ "$full" == 1 ]]; then
  mode="full"
  echo "[asap7] FULL build of OpenROAD $base with the patch (1-2 h, ~15 GB) -> $out"
  SCRATCH="$(mktemp -d "${R2G_PREFIX:-$out}/r2g-asap7-openroad-build.XXXXXX")"
  cp -a "$src" "$SCRATCH/OpenROAD"
  cp "$WORK/FlexPA_acc_point.cpp" "$SCRATCH/OpenROAD/$REL"
  cmake -S "$SCRATCH/OpenROAD" -B "$SCRATCH/build" -DCMAKE_BUILD_TYPE=Release -DBUILD_GUI=OFF -DENABLE_TESTS=OFF
  cmake --build "$SCRATCH/build" --target openroad -j "$jobs"
  cp "$SCRATCH/build/src/openroad" "$EXE"
  echo "[asap7] build tree left at $SCRATCH (delete it when you no longer need it)"
else
  die "no OpenROAD build tree under $src (ORFS was not built from source here).
  A full build takes 1-2 h and ~15 GB and needs OpenROAD's build dependencies.
  Re-run with --full to do it, or build elsewhere and set R2G_ASAP7_OPENROAD_EXE."
fi

[[ "$(sha256sum "$src/$REL" | cut -d' ' -f1)" == "$before" ]] || die "the shared OpenROAD source changed during the build"
chmod +x "$EXE"
ver="$("$EXE" -version 2>/dev/null | head -1 || true)"
[[ -n "$ver" ]] || die "the built binary does not run: $EXE -version
  (missing runtime libraries? it needs the same LD_LIBRARY_PATH as the stock openroad)"
python3 - "$EXE" "$PATCH" "$base" "$commit" "$mode" "$ver" <<'PY'
import hashlib, json, sys, time
exe, patch, base, commit, mode, ver = sys.argv[1:7]
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
json.dump({"patch": "strict_via_in_pin.patch", "patch_sha256": sha(patch), "base_version": base,
           "base_commit": commit, "build_mode": mode, "openroad_version": ver.strip(),
           "binary_sha256": sha(exe), "built_at": int(time.time())},
          open(exe + ".r2g-asap7.json", "w"), indent=1)
PY
echo "[asap7] built $EXE  ($ver, $mode)"

if [[ "$pin" == 1 ]]; then
  export R2G_ASAP7_OPENROAD_EXE="$EXE"
  bash "$SETUP_DIR/write_env_local.sh" >/dev/null \
    && echo "[asap7] pinned R2G_ASAP7_OPENROAD_EXE in references/env.local.sh"
fi
echo "[asap7] still needed, and never installed by r2g: Calibre, its licence, the official ASAP7 r1p7 decks."
echo "        bash $SKILLS_ROOT/signoff-loop/scripts/flow/check_env.sh --platform asap7   # shows what is missing"
