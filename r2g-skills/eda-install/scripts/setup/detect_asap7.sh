#!/usr/bin/env bash
# Find what ASAP7 needs that no installer can provide -- a Calibre installation and the official ASAP7 r1p7
# Calibre decks -- so a site that HAS them gets ASAP7 without exporting variables by hand (2026-12-05).
#
# Prints KEY=VALUE lines only (detect_env.sh contract; empty value == not found). Never prints a licence value:
# a licence cannot be guessed, only reported as configured or not.
#   CALIBRE_DETECTED          the calibre launcher found (CALIBRE_EXE > MGC_HOME > CALIBRE_HOME > PATH > site roots)
#   CALIBRE_DETECTED_FROM     where it came from (env | path | search)
#   CALIBRE_VCO_HINT          `aok` when the install is an aok_cal_* tree (such sites run Calibre with USE_CALIBRE_VCO)
#   CALIBRE_LICENCE_VAR       which licence variable is set (MGLS_LICENSE_FILE | SALT_LICENSE_SERVER | LM_LICENSE_FILE)
#   ASAP7_DRC_DECK_DETECTED / ASAP7_LVS_DECK_DETECTED   the official decks (env, ASAP7_PDK_DIR, or a bounded search)
#   SH_IS_DASH                1 when /bin/sh is dash (r2g then starts Calibre's #!/bin/sh launcher through bash)
#   HAVE_LIBNUMA              1/0: libnuma.so.1 is loadable (Calibre 2025 does not start without it)
# Search roots for an install or the decks: R2G_ASAP7_SEARCH_ROOTS (space-separated) or a short default list of
# conventional EDA roots; each search is depth-bounded and time-bounded so detection stays fast.
set -uo pipefail
emit() { printf '%s=%s\n' "$1" "${2:-}"; }
ROOTS=${R2G_ASAP7_SEARCH_ROOTS:-"/opt /eda /tools /proj/eda_tools /usr/local /cad"}
TMO=${R2G_ASAP7_SEARCH_TIMEOUT:-8}

cal=""; from=""
for c in "${CALIBRE_EXE:-}" "${MGC_HOME:+$MGC_HOME/bin/calibre}" "${CALIBRE_HOME:+$CALIBRE_HOME/bin/calibre}"; do
  [[ -n "$c" && -x "$c" && -f "$c" ]] && { cal="$c"; from="env"; break; }
done
if [[ -z "$cal" ]] && command -v calibre >/dev/null 2>&1; then cal="$(command -v calibre)"; from="path"; fi
if [[ -z "$cal" ]]; then
  for r in $ROOTS; do
    [[ -d "$r" ]] || continue
    hit=$(timeout "$TMO" find -L "$r" -maxdepth 6 -path '*calibre*/bin/calibre' -type f -perm -u+x 2>/dev/null | sort -r | head -1)
    [[ -n "$hit" ]] && { cal="$hit"; from="search"; break; }
  done
fi
vco=""
case "$cal" in */aok_cal_*/bin/calibre) vco="aok" ;; esac

lic=""
for v in MGLS_LICENSE_FILE SALT_LICENSE_SERVER LM_LICENSE_FILE; do
  [[ -n "${!v:-}" ]] && { lic="$v"; break; }
done

deck() {   # $1 = env var, $2 = file name, $3 = sub dir under ASAP7_PDK_DIR
  local v="${!1:-}"
  [[ -n "$v" && -f "$v" ]] && { echo "$v"; return; }
  local p="${ASAP7_PDK_DIR:-}/calibre/ruledirs/$3/$2"
  [[ -n "${ASAP7_PDK_DIR:-}" && -f "$p" ]] && { echo "$p"; return; }
  local r follow
  for r in $ROOTS "$HOME"; do
    [[ -d "$r" ]] || continue
    # follow symlinks in site roots (deck releases are symlink trees), never in $HOME; prune the heavy trees
    follow="-L"; [[ "$r" == "$HOME" ]] && follow=""
    # the decks are large encrypted files; the ~400-byte placeholder of the public PDK is not one
    p=$(timeout "$TMO" find $follow "$r" -maxdepth 8 \( -name .git -o -name .cache -o -name node_modules -o \
          -name 'miniconda*' -o -name '.conda' -o -name 'envs' -o -name 'pkgs' -o -name design_cases \) -prune -o \
          -name "$2" -type f -size +2k -print 2>/dev/null | head -1)
    [[ -n "$p" ]] && { echo "$p"; return; }
  done
}
drc=""; lvs=""
# decks are of no use without Calibre: only search for them where a Calibre was found (keeps a plain install fast)
if [[ -n "$cal" || -n "${ASAP7_CALIBRE_DRC_DECK:-}${ASAP7_CALIBRE_LVS_DECK:-}${ASAP7_PDK_DIR:-}" ]]; then
  drc=$(deck ASAP7_CALIBRE_DRC_DECK drcRules_calibre_asap7.rul drc)
  lvs=$(deck ASAP7_CALIBRE_LVS_DECK lvsRules_calibre_asap7.rul lvs)
fi

dash=0; [[ "$(basename "$(readlink -f /bin/sh 2>/dev/null)")" == dash* ]] && dash=1
numa=0
# capture first: under pipefail, `grep -q` closing the pipe early makes ldconfig die of SIGPIPE and the test fail
_ldc="$( (command -v ldconfig >/dev/null 2>&1 && ldconfig -p 2>/dev/null) || /sbin/ldconfig -p 2>/dev/null || true)"
if [[ "$_ldc" == *"libnuma.so.1"* ]]; then numa=1
elif ls /usr/lib*/libnuma.so.1 /usr/lib/*/libnuma.so.1 /lib/*/libnuma.so.1 >/dev/null 2>&1; then numa=1; fi

emit CALIBRE_DETECTED "$cal"
emit CALIBRE_DETECTED_FROM "$from"
emit CALIBRE_VCO_HINT "$vco"
emit CALIBRE_LICENCE_VAR "$lic"
emit ASAP7_DRC_DECK_DETECTED "$drc"
emit ASAP7_LVS_DECK_DETECTED "$lvs"
emit SH_IS_DASH "$dash"
emit HAVE_LIBNUMA "$numa"
