#!/usr/bin/env bash
# Standalone installer for either the four-skill checkout or a skill ZIP.
set -euo pipefail
unset CDPATH

catalog=(signoff-loop def-graph eda-install rtl-acquire)
src_dir="$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
mode=install
agent=claude
scope=""
project_dir=""
do_link=0
do_force=0
requested=()

print_help() {
  cat <<'EOF'
Install R2G skills for Claude Code (default) or Codex.

Usage
  bash install.sh --list
  bash install.sh [--skill NAME] [--codex] [--user | --project DIR] [--link] [--force] [--src DIR]
  bash install.sh --uninstall [--skill NAME] [--codex] [--user | --project DIR]

Options
  --list           List the available skills, one per line, and exit.
  --skill NAME     Choose a skill. Repeat or use commas, e.g. --skill rtl-acquire,def-graph.
                   The default is every skill in this package, including for --uninstall.
  --codex          Install for OpenAI Codex instead of Claude Code.
  --user           Use $HOME/.claude/skills/ or ${CODEX_HOME:-$HOME/.codex}/skills/.
  --project DIR    Use DIR/.claude/skills/ or DIR/.agents/skills/ for Codex.
  --link           Link to the source directory. Keep the source in place.
  --force          Overwrite an existing install of the selected skills.
  --src DIR        Read skills from DIR (default is this script's directory).
  --uninstall      Remove only the selected skills.
  -h, --help       Show this help.

With no scope flag, choose interactively or default to user in a non-interactive shell.
EOF
}

invalid() { echo "error: $*" >&2; exit 2; }
has_name() {
  local target="$1" name
  shift
  for name in "$@"; do
    if [[ "$name" == "$target" ]]; then return 0; fi
  done
  return 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skill|--skill=*)
      if [[ "$1" == --skill ]]; then value="${2:-}"; shift; else value="${1#*=}"; fi
      [[ "$value" =~ ^[a-z0-9-]+(,[a-z0-9-]+)*$ ]] || invalid "expected --skill NAME[,NAME...]"
      IFS=, read -r -a names <<<"$value"
      requested+=("${names[@]}")
      ;;
    --list|--uninstall)
      [[ "$mode" == install ]] || invalid "choose either --list or --uninstall"
      mode="${1#--}" ;;
    --codex) agent=codex ;;
    --user|--project)
      [[ -z "$scope" ]] || invalid "choose one of --user and --project DIR"
      scope="${1#--}"
      if [[ "$scope" == project ]]; then
        [[ -n "${2:-}" && "$2" != --* ]] || invalid "expected --project DIR"
        project_dir="$2"; shift
      fi ;;
    --link) do_link=1 ;;
    --force) do_force=1 ;;
    --src)
      [[ -n "${2:-}" && "$2" != --* ]] || invalid "expected --src DIR"
      src_dir="$(cd -P -- "$2" && pwd)" || invalid "cannot open source directory '$2'"
      shift ;;
    -h|--help) print_help; exit 0 ;;
    *) invalid "unknown argument '$1' (see --help)" ;;
  esac
  shift
done

# A missing or damaged source tree must not silently change the default set.
# Read names as data and restrict them to the fixed catalog before using paths.
bundle="$src_dir/BUNDLED_SKILLS"
available=("${catalog[@]}")
if [[ -e "$bundle" || -L "$bundle" ]]; then
  [[ -f "$bundle" && -r "$bundle" && ! -L "$bundle" ]] || invalid "invalid BUNDLED_SKILLS"
  available=()
  while IFS= read -r s || [[ -n "$s" ]]; do
    s="${s%$'\r'}"
    has_name "$s" "${catalog[@]}" || invalid "invalid skill '$s' in BUNDLED_SKILLS"
    if has_name "$s" "${available[@]}"; then invalid "duplicate skill '$s' in BUNDLED_SKILLS"; fi
    available+=("$s")
  done < "$bundle"
  [[ ${#available[@]} -gt 0 ]] || invalid "empty BUNDLED_SKILLS"
fi

if [[ ${#requested[@]} -eq 0 ]]; then requested=("${available[@]}"); fi
selected=()
for s in "${requested[@]}"; do
  has_name "$s" "${available[@]}" || invalid "unknown or unavailable skill '$s' (see --list)"
  if has_name "$s" "${selected[@]}"; then continue; fi
  [[ -f "$src_dir/$s/SKILL.md" ]] || invalid "'$src_dir' is missing $s/SKILL.md"
  selected+=("$s")
done

if [[ "$mode" == list ]]; then
  printf '%s\n' "${selected[@]}"
  exit 0
fi

if [[ -z "$scope" ]]; then
  scope=user
  if [[ -t 0 ]]; then
    echo "Selected for $agent ($mode): ${selected[*]}"
    printf "Choose [1] user or [2] current project (default 1): "
    read -r choice
    case "${choice:-1}" in
      1|user|U|u) ;;
      2|project|P|p) scope=project; project_dir="$PWD" ;;
      *) invalid "unknown choice '$choice'" ;;
    esac
  else
    echo "Defaulting to user scope. Pass --project DIR for one project."
  fi
fi

if [[ "$scope" == project ]]; then
  project_dir="$(cd -P -- "$project_dir" && pwd)" || invalid "cannot open project directory"
  if [[ "$agent" == codex ]]; then dest_root="$project_dir/.agents/skills"
  else dest_root="$project_dir/.claude/skills"; fi
elif [[ "$agent" == codex ]]; then
  dest_root="${CODEX_HOME:-$HOME/.codex}/skills"
else
  dest_root="$HOME/.claude/skills"
fi

if [[ "$mode" == uninstall && ! -d "$dest_root" ]]; then
  echo "Nothing to remove at $dest_root"
  exit 0
fi

mkdir -p -- "$dest_root"
dest_root="$(cd -P -- "$dest_root" && pwd)"
# Check the entire batch before removing or replacing any installed skill.
# Removing a link to a source is safe. Removing the source itself is not.
[[ "$dest_root" != "$src_dir" ]] || invalid "source and destination are the same directory"
for s in "${selected[@]}"; do
  dest="$dest_root/$s"
  if [[ -e "$dest" || -L "$dest" ]]; then
    if [[ "$mode" == install && "$do_force" -eq 0 ]]; then
      echo "destination already exists: $dest" >&2
      echo "Re-run with --force to overwrite, or --uninstall first." >&2
      exit 1
    fi
  fi
  [[ "$src_dir/" != "$dest/"* ]] || invalid "destination contains the source directory"
  for other in "${selected[@]}"; do
    source_path="$(cd -P -- "$src_dir/$other" && pwd)"
    if [[ "$source_path/" == "$dest/"* || "$dest_root/" == "$source_path/"* ]]; then
      invalid "overlapping source and destination for $other"
    fi
  done
done

if [[ "$mode" == uninstall ]]; then
  for s in "${selected[@]}"; do
    dest="$dest_root/$s"
    if [[ -e "$dest" || -L "$dest" ]]; then
      rm -rf -- "$dest"; echo "removed: $dest"
    else
      echo "nothing to remove at $dest"
    fi
  done
  exit 0
fi

# A ZIP embeds these helpers. A checkout keeps them at repository-relative
# paths shared with signoff-loop. Copy only the explicitly declared files.
stage_eda_support() {
  local package="$1" path parent repo bundled=0
  local manifest="$1/references/standalone-support.txt"
  # Older checkouts may have no manifest. In a ZIP, never fall back to files
  # outside the extracted directory if the archive is incomplete.
  if [[ ! -e "$bundle" && ! -e "$manifest" && ! -L "$manifest" ]]; then return 0; fi
  [[ -f "$manifest" && ! -L "$manifest" && -s "$manifest" && ! -L "$package/_support" ]] ||
    invalid "invalid EDA support manifest or directory"
  if [[ -e "$bundle" || -e "$package/_support" ]]; then
    bundled=1
    repo="$package/_support"
    [[ -d "$repo" ]] || invalid "missing bundled EDA support directory"
  else
    repo="$(cd -P -- "$src_dir/.." && pwd)"
  fi
  while IFS= read -r path || [[ -n "$path" ]]; do
    path="${path%$'\r'}"
    [[ "$path" =~ ^(tools|r2g-skills/signoff-loop)/[A-Za-z0-9_-][A-Za-z0-9_.-]*(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*$ ]] ||
      invalid "invalid EDA support path '$path'"
    parent="$(cd -P -- "$repo/${path%/*}" && pwd)" || invalid "missing EDA support directory for '$path'"
    [[ "$parent" == "$repo/${path%/*}" && -f "$repo/$path" && ! -L "$repo/$path" ]] ||
      invalid "missing or linked EDA support file '$path'"
    if [[ "$bundled" == 0 ]]; then
      mkdir -p -- "$package/_support/${path%/*}"
      cp -- "$repo/$path" "$package/_support/$path"
    fi
  done < "$manifest"
}

# Prepare every copy first. A copy failure (e.g. no disk space) leaves the
# existing installations usable, even with --force.
stage="$(mktemp -d "$dest_root/.r2g-install.XXXXXXXX")"
publishing=()
cleanup() {
  local status=$? name
  if [[ "$status" != 0 ]]; then
    # Keep old installs on the same filesystem until all renames succeed.
    # If a restore itself fails, leave the backup directory for recovery.
    for name in "${publishing[@]}"; do
      if [[ ! -e "$stage/$name" && ! -L "$stage/$name" ]]; then
        mv -- "$dest_root/$name" "$stage/$name" || return 1
      fi
      if [[ -e "$stage/$name.old" || -L "$stage/$name.old" ]]; then
        mv -- "$stage/$name.old" "$dest_root/$name" || return 1
      fi
    done
  fi
  rm -rf -- "$stage"
}
trap 'cleanup || echo "Restore failed. Check backups at $stage" >&2' EXIT
for s in "${selected[@]}"; do
  if [[ "$do_link" -eq 1 ]]; then
    if [[ "$s" == eda-install && -e "$bundle" ]]; then stage_eda_support "$src_dir/$s"; fi
    ln -s -- "$src_dir/$s" "$stage/$s"
  else
    cp -R -- "$src_dir/$s/." "$stage/$s"
    if [[ "$s" == eda-install ]]; then stage_eda_support "$stage/$s"; fi
  fi
done

for s in "${selected[@]}"; do
  dest="$dest_root/$s"
  publishing+=("$s")
  if [[ -e "$dest" || -L "$dest" ]]; then
    [[ "$do_force" -eq 1 ]] || invalid "destination already exists: $dest"
    mv -- "$dest" "$stage/$s.old"
  fi
  mv -- "$stage/$s" "$dest"
done

publishing=()
for s in "${selected[@]}"; do echo "installed: $dest_root/$s"; done
echo "Install complete (${selected[*]})."
if [[ "$agent" == codex ]]; then
  echo "Start a new Codex session to load the selected skills."
else
  echo "Restart Claude Code or run /reload to load the selected skills."
fi
if has_name eda-install "${selected[@]}"; then
  echo "Preview the toolchain plan with bash \"$dest_root/eda-install/bootstrap.sh\" --dry-run"
fi
