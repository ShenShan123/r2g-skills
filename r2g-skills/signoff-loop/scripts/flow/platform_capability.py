#!/usr/bin/env python3
"""Per-platform STRICT-signoff capability manifest (pilot round-2 P0-3 / GC-ENV-07).

A green check_env.sh proves the EXECUTABLES exist; it says nothing about whether
the selected ORFS platform can satisfy a strict V1 signoff. The 2026-07-21 pilot
proved the gap: ENV passed while nangate45 had no KLayout LVS rule installed and
its only diode (ANTENNA_X1) carried ANTENNADIFFAREA 0.0 — OpenROAD then emits
GRT-0246 and antenna repair is a no-op — so every strict SIGNOFF/CONSTRAINT gate
was unreachable, discovered only AFTER multi-hour flows. This probe answers, per
platform and BEFORE any flow starts:

  drc_deck   full KLayout DRC deck resolvable (KLAYOUT_DRC_FILE, drc/*.lydrc,
             or the deliberate sky130hs<-sky130hd sibling borrow, failure-patterns #32)
  lvs        a working LVS path: KLayout deck (KLAYOUT_LVS_FILE / lvs/*.lylvs)
             on non-sky130 platforms, or the Magic+Netgen+PDK triple on sky130
             (mirrors fix_signoff.sh's platform-aware engine selection)
  antenna    a usable antenna model: >=1 routing layer carrying an ANTENNA*AREARATIO
             family rule in the tech LEF AND a CLASS CORE ANTENNACELL diode whose
             ANTENNADIFFAREA is > 0 (OpenROAD rejects a 0.0-area diode;
             tools/install_nangate45_antenna.sh installs both on nangate45)
  rcx        RCX_RULES resolvable (OpenRCX extraction rules)
  timing     LIB_FILES first liberty resolvable

`strict_signoff_ready` is the AND of all five. Consumers:
  * check_env.sh — prints the per-platform capability table; set
    R2G_STRICT_PLATFORMS="nangate45 sky130hd" to make readiness REQUIRED
  * diagnose_signoff_fix.py — refuses to rank a diode-forced antenna repair
    when the antenna model is provably unusable (pilot P1-1)
  * the V1 registry GC-ENV-07 command condition (strict ENV oracle, pilot H1)

CONDITIONAL platforms (asap7, 2026-11-25): a platform whose only meaningful
signoff needs apparatus this repository can never ship (the licensed, encrypted
Calibre r1p7 decks + a Calibre licence). It is probed like any other platform,
but its DRC/LVS capability is the Calibre apparatus, item by item — see
probe_asap7_apparatus(). All items present -> strict_signoff_ready; any item
missing -> tier `conditional_unavailable`, `supported: false`, and the flow,
the agent and the UI refuse it with the list of what is missing (fail closed).

Exit codes: 0 ok / report-only; 1 with --strict when any selected platform is
not strict-ready; 2 usage/environment errors (no flow dir).
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

# Deliberate sibling deck borrows (NEVER generic): sky130hs uses the sky130hd
# deck — pure sky130A process-layer geometry, shared tech (failure-patterns #32).
SIBLING_DRC_DECK = {"sky130hs": ("sky130hd", "drc/sky130hd.lydrc")}

# Platforms whose KLayout .lyt MUST carry the modern lefdef reader options
# (RMD-P0-04, three-platform pilot 2026-07-22 / failure-patterns #33): this
# ORFS ships sky130hs.lyt with LEGACY option names, so KLayout's def2stream
# merge silently drops ALL DEF-derived geometry — routing, vias, pin rects,
# special (power) routing. Magic then extracts a portless top subckt and every
# Netgen LVS is invalid (all four pilot fixtures). Tool presence alone is NOT a
# sufficient readiness oracle: the probe must verify the postcondition of
# tools/patch_sky130hs_lyt.py. Scoped to the known-broken platform only (the
# same deliberate-pair philosophy as SIBLING_DRC_DECK).
MODERN_LYT_REQUIRED = {"sky130hs"}


def _lyt_modern(platform_dir: str, platform: str) -> bool | None:
    """True when <platform>.lyt carries the modern lefdef reader options
    (mirrors tools/patch_sky130hs_lyt.py --check); None when unreadable."""
    text = _read(os.path.join(platform_dir, f"{platform}.lyt"))
    if text is None:
        return None
    return ("<routing-datatype-string>" in text
            and "<produce-special-routing>" in text)


def find_flow_dir(explicit: str | None = None,
                  env: dict | None = None) -> str | None:
    """ORFS flow dir: explicit arg > $FLOW_DIR > $ORFS_ROOT/flow > common roots.
    `env` overrides the environment consulted (RMD3-P1-02: a resolved signoff
    env, not necessarily the ambient one)."""
    e = os.environ if env is None else env
    for cand in (explicit, e.get("FLOW_DIR"),
                 os.path.join(e.get("ORFS_ROOT", ""), "flow")
                 if e.get("ORFS_ROOT") else None,
                 os.path.expanduser("~/OpenROAD-flow-scripts/flow"),
                 "/opt/OpenROAD-flow-scripts/flow"):
        if cand and os.path.isdir(os.path.join(cand, "platforms")):
            return os.path.realpath(cand)
    return None


# The signoff-relevant environment: what the child DRC/LVS/RCX checkers actually
# resolve via _env.sh (+ references/env.local.sh). PATH rides along because the
# `_which` fallbacks consult it.
_SIGNOFF_ENV_KEYS = ("ORFS_ROOT", "FLOW_DIR", "PDK_ROOT", "MAGIC_EXE",
                     "NETGEN_EXE", "KLAYOUT_CMD", "OPENROAD_EXE", "YOSYS_EXE",
                     "TRACK_OPTION", "METAL_OPTION", "KVALUE", "POWER_OPTION", "CORNER",
                     "PATH")


# What the ASAP7 conditional platform is configured through. Resolved through the
# same _env.sh ($R2G_ENV_FILE / references/env.local.sh) as everything else, but
# NEVER part of the persisted `resolved_env` verbatim: the licence variables can
# name a licence server, so the manifest records only that they are set.
ASAP7_ENV_KEYS = ("CALIBRE_EXE", "MGC_HOME", "CALIBRE_HOME",
                  "MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER", "LM_LICENSE_FILE",
                  "ASAP7_CALIBRE_DRC_DECK", "ASAP7_CALIBRE_LVS_DECK",
                  "ASAP7_PDK_DIR", "ASAP7_LVS_CELL_CDL", "R2G_ASAP7_OPENROAD_EXE")
LICENCE_ENV_KEYS = ("MGLS_LICENSE_FILE", "SALT_LICENSE_SERVER", "LM_LICENSE_FILE")


def resolve_signoff_env(timeout: int = 90) -> dict | None:
    """Resolve the canonical signoff environment by sourcing the SAME _env.sh the
    child DRC/LVS scripts source (RMD3-P1-02, failure-patterns.md #58).

    The 2026-07-24/26 pilots produced manifests whose platform_capability said
    `missing=["lvs"]` while Netgen LVS evidence in the SAME manifest was clean:
    the parent entrypoints probed capability against the ambient environment,
    while every child check resolved tools/PDK through _env.sh. Capability
    metadata must be generated from the environment the checks executed under —
    this returns that environment ({key: value}, unset keys omitted), or None
    when resolution fails (callers fall back to ambient and record the source).
    """
    env_sh = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_env.sh")
    if not os.path.isfile(env_sh):
        return None
    keys = ",".join(_SIGNOFF_ENV_KEYS + ASAP7_ENV_KEYS)
    script = (f"source '{env_sh}' >/dev/null 2>&1 || exit 3\n"
              f"python3 -c 'import json,os; keys=\"{keys}\".split(\",\"); "
              f"print(json.dumps({{k: os.environ.get(k) for k in keys}}))'")
    try:
        out = subprocess.run(["bash", "-c", script], capture_output=True,
                             text=True, timeout=timeout)
        if out.returncode != 0 or not out.stdout.strip():
            return None
        data = json.loads(out.stdout.strip().splitlines()[-1])
        return {k: v for k, v in data.items() if v}
    except Exception:
        return None


def signoff_env_digest(env: dict) -> str:
    """Stable digest of the signoff-relevant environment (PATH excluded: it is
    session noise; the RESOLVED tool paths are what bind the verdict)."""
    material = {k: env.get(k) for k in _SIGNOFF_ENV_KEYS if k != "PATH"}
    return hashlib.sha256(
        json.dumps(material, sort_keys=True).encode()).hexdigest()


def _mk_var(text: str, key: str) -> str | None:
    """First value token of a platform config.mk variable (continuations dropped:
    for LIB_FILES-style lists the FIRST file is the representative probe)."""
    m = re.search(rf"^\s*(?:export\s+)?{re.escape(key)}\s*\??=\s*(.*)$", text, re.M)
    if not m:
        return None
    raw = m.group(1).strip().rstrip("\\").strip()
    return raw.split()[0] if raw.split() else None


def _resolve(raw: str | None, platform_dir: str, platform: str) -> str | None:
    if not raw:
        return None
    out = raw.replace("$(PLATFORM_DIR)", platform_dir).replace("$(PLATFORM)", platform)
    return out if "$(" not in out else None  # unresolvable make var (e.g. $(PRIMARY_VT_TAG))


def _gf180_path(cfg: str, key: str, platform_dir: str, env: dict) -> str | None:
    """Resolve GF180's scalar defaults and corner indirection without running make."""
    values = dict(re.findall(r"^\s*(?:export\s+)?(\w+)\s*\??=\s*([^\n]+)", cfg, re.M))
    for option in ("TRACK_OPTION", "METAL_OPTION", "KVALUE", "POWER_OPTION", "CORNER"):
        if option in env:
            values[option] = env[option]
    values["PLATFORM_DIR"] = platform_dir
    value = values.get(key, "")
    for _ in range(12):
        previous = value
        value = re.sub(r"\$\((\w+)\)", lambda m: values.get(m[1], m[0]).strip(), value)
        value = re.sub(r"\$\(abspath\s+([^()]+)\)", lambda m: os.path.abspath(m[1]), value)
        if value == previous:
            break
    # LIB_FILES appends optional libraries; inspect the actual primary corner.
    first = value.split()[0] if value.split() else ""
    return first if first and "$(" not in first else None


def find_antenna_diodes(sc_lef_text: str) -> list[tuple[str, float | None]]:
    """(cell, ANTENNADIFFAREA) for every MACRO declaring CLASS ... ANTENNACELL."""
    diodes: list[tuple[str, float | None]] = []
    cell, is_diode, area = None, False, None
    for line in sc_lef_text.split("\n"):
        m = re.match(r"^\s*MACRO\s+(\S+)", line)
        if m:
            cell, is_diode, area = m.group(1), False, None
            continue
        if cell is None:
            continue
        if re.search(r"^\s*CLASS\s+.*\bANTENNACELL\b", line):
            is_diode = True
        m = re.search(r"^\s*ANTENNADIFFAREA\s+([0-9.eE+-]+)", line)
        if m:
            try:
                area = float(m.group(1))
            except ValueError:
                area = None
        if re.match(rf"^\s*END\s+{re.escape(cell)}\b", line):
            if is_diode:
                diodes.append((cell, area))
            cell = None
    return diodes


def _which(env_key: str, *names: str, env: dict | None = None) -> str | None:
    e = os.environ if env is None else env
    exe = e.get(env_key)
    if exe and os.access(exe, os.X_OK):
        return exe
    for name in names:
        found = shutil.which(name, path=e.get("PATH", os.defpath))
        if found:
            return found
    return None


def _read(path: str | None) -> str | None:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


# CONDITIONAL platforms: supported exactly when the host has the apparatus the
# platform's only meaningful signoff needs — never by default, never by a flag.
#
# asap7 (conditional since 2026-11-25; unsupported 2026-07-25..11-24): an ASAP7 pass
# means something only under the official Calibre r1p7 DRC/LVS decks. Those are
# licensed and encrypted and are NEVER shipped here, and neither is a Calibre licence.
# The open KLayout deck has an irreducible false-violation floor (it can never read
# clean) and there is no open LVS deck. So: with the apparatus the platform is a
# first-class one (flow, Calibre DRC, Calibre LVS, the four ASAP7 repair recipes);
# without it the platform is REFUSED, and a missing/skipped checker is never a pass.
#
# The historical asap7 material in failure-patterns.md is deliberately KEPT — it records
# WHY this platform behaves the way it does, and re-deriving that cost a documented
# fabricated-clean incident (2026-06-30/07-01).
CONDITIONAL_PLATFORMS = {
    "asap7": "an ASAP7 pass is only meaningful under the official Calibre r1p7 DRC/LVS "
             "decks (licensed, encrypted, never shipped with r2g)",
}
# Platforms refused outright regardless of what is installed. Empty since asap7 became
# conditional; the name stays because tools/ and older notes refer to it.
UNSUPPORTED_PLATFORMS: dict = {}

# Escape hatch, in the same spirit as R2G_SIGNOFF_GATE: a deliberate experiment may run
# the FLOW on a platform whose apparatus is missing. It changes nothing about signoff:
# the Calibre runners still report `skipped`, the probe still reports unavailable, and a
# skipped checker is never a clean verdict.
_ALLOW_UNSUPPORTED_ENV = "R2G_ALLOW_UNSUPPORTED_PLATFORM"

ASAP7_ASSETS = Path(__file__).resolve().parents[2] / "assets" / "platforms" / "asap7"
# The frozen apparatus every ASAP7 flow runs under (assets/platforms/asap7/README.md).
# `override` where the ORFS platform config assigns the variable with `=`.
#
# The cell LEF depends on which OpenROAD routes the design (the PIN-ACCESS ROUTE):
#   stock    the pinned stock OpenROAD + the SIDE-SAFE pin-window LEF. Stock OpenROAD does
#            not enforce via-in-pin in Y at cell side boundaries; the side-safe LEF leaves
#            it no access point where that could put a via landing off the pin. This is the
#            default: nothing but the repository and the pinned toolchain is needed.
#   patched  an OpenROAD build carrying the pin-access fix, declared by
#            R2G_ASAP7_OPENROAD_EXE, + the edge pin-window LEF (the lab baseline the
#            recorded recipe statistics were measured with).
# The two are NOT interchangeable: the edge pin-window LEF on a stock OpenROAD reads
# V0.M1.AUX.3 / M1.S.6 on every design measured (docs/asap7_conditional_platform_20261125.md).
ASAP7_SC_LEF = {"stock": "asap7sc7p5t_R_side_safe_pin_window.lef",
                "patched": "asap7sc7p5t_R_edge_pin_window.lef"}
ASAP7_FROZEN_CONFIG = (
    ("TECH_LEF", "override export", "asap7_tech_asym.lef"),
    ("SC_LEF", "export", None),                       # by pin-access route, see ASAP7_SC_LEF
    ("PDN_TCL", "export", "pdn_m1m2m3.tcl"),
    ("VIA_IN_PIN_MIN_LAYER", "export", None),
    ("VIA_IN_PIN_MAX_LAYER", "export", None),
)
ASAP7_CONFIG_BLOCK = "# r2g-asap7-apparatus: frozen baseline (assets/platforms/asap7/README.md)"


def asap7_route(env: dict | None = None) -> str:
    """'patched' when an ASAP7 OpenROAD is declared (R2G_ASAP7_OPENROAD_EXE), else 'stock'."""
    e = os.environ if env is None else env
    return "patched" if e.get("R2G_ASAP7_OPENROAD_EXE") else "stock"


# (key, English, Chinese, how to configure). The order is the order users read.
ASAP7_REQUIREMENTS = (
    ("calibre_exe", "Calibre executable", "Calibre 可执行文件",
     "set CALIBRE_EXE (or MGC_HOME), or put `calibre` on PATH"),
    ("calibre_runs", "Calibre starts on this host", "Calibre 能在本机启动",
     "`calibre -version` must succeed: install the OS libraries it reports missing (on Ubuntu e.g. libnuma1), "
     "and on a site whose installation needs it set USE_CALIBRE_VCO (e.g. aok)"),
    ("calibre_licence", "Calibre licence", "Calibre 许可证",
     "set MGLS_LICENSE_FILE (or SALT_LICENSE_SERVER / LM_LICENSE_FILE) to a reachable "
     "licence server (port@host) or a readable licence file"),
    ("drc_deck", "official ASAP7 Calibre DRC deck", "官方 ASAP7 Calibre DRC 规则文件",
     "set ASAP7_CALIBRE_DRC_DECK to drcRules_calibre_asap7.rul (request it from "
     "https://asap.asu.edu; never copy it into the repository)"),
    ("lvs_deck", "official ASAP7 Calibre LVS deck", "官方 ASAP7 Calibre LVS 规则文件",
     "set ASAP7_CALIBRE_LVS_DECK to lvsRules_calibre_asap7.rul"),
    ("openroad", "OpenROAD for ASAP7", "用于 ASAP7 的 OpenROAD",
     "the pinned OpenROAD (OPENROAD_EXE) is enough; if you set R2G_ASAP7_OPENROAD_EXE it must "
     "be an executable OpenROAD build with the ASAP7 pin-access fix"),
    ("klayout", "KLayout (prepares the layout for Calibre)", "KLayout（为 Calibre 准备版图）",
     "install KLayout or set KLAYOUT_CMD"),
    ("platform_dir", "ORFS asap7 platform", "ORFS 的 asap7 平台目录",
     "use an OpenROAD-flow-scripts checkout that has flow/platforms/asap7"),
    ("lvs_cells", "ASAP7 cell netlist for LVS", "LVS 用的 ASAP7 单元网表",
     "restore assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl or set ASAP7_LVS_CELL_CDL"),
)
_ASAP7_LABELS = {k: (en, zh, how) for k, en, zh, how in ASAP7_REQUIREMENTS}


def find_calibre(env: dict | None = None) -> str | None:
    """CALIBRE_EXE > $MGC_HOME/bin/calibre > $CALIBRE_HOME/bin/calibre > PATH."""
    e = os.environ if env is None else env
    cands = [e.get("CALIBRE_EXE")]
    for home in (e.get("MGC_HOME"), e.get("CALIBRE_HOME")):
        if home:
            cands.append(os.path.join(home, "bin", "calibre"))
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("calibre", path=e.get("PATH", os.defpath))


def calibre_command(exe: str) -> list[str]:
    """How to start the Calibre launcher. It is a `#!/bin/sh` script that uses bash syntax (`<<<`, `==`); where
    /bin/sh is dash (Debian, Ubuntu, most containers) it dies with "Syntax error: redirection unexpected" before
    Calibre starts. Run such a launcher through bash; a binary or a bash-shebang script runs as is."""
    try:
        with open(exe, "rb") as f:
            head = f.read(64)
    except OSError:
        return [exe]
    if head.startswith(b"#!/bin/sh") and os.path.realpath("/bin/sh").rsplit("/", 1)[-1] != "bash":
        bash = shutil.which("bash")
        if bash:
            return [bash, exe]
    return [exe]


def calibre_env(exe: str | None, env: dict | None = None) -> dict:
    """The environment to start Calibre in. An `aok_cal_*` install tree only starts with USE_CALIBRE_VCO=aok
    ("Invalid operating system environment, VENDOR=unknown" otherwise). Measured in the Section 4.1 rerun
    (2026-12-05): every run's first ASAP7 check failed on exactly this although Calibre, licence and decks were
    all present. Set it when the tree says so and the operator did not; an explicit value always wins."""
    e = dict(os.environ if env is None else env)
    if exe and not e.get("USE_CALIBRE_VCO"):
        real = os.path.realpath(exe)
        for path in (exe, real):
            m = re.search(r"/(a[a-z]{2})_cal_[^/]+/", path)
            if m:
                e["USE_CALIBRE_VCO"] = m.group(1)
                break
    return e


_RUNS_CACHE: dict = {}


def calibre_runs(exe: str | None, env: dict | None = None, timeout: float = 60.0) -> dict:
    """Does `calibre -version` actually start? The common silent failures on a correctly licensed site: a missing
    OS library (libnuma), a dash /bin/sh, a site that needs USE_CALIBRE_VCO. Cached per (exe, env) for the process."""
    if not exe:
        return {"ok": False, "detail": "no Calibre executable"}
    e = calibre_env(exe, env)
    key = (exe, e.get("USE_CALIBRE_VCO"), e.get("MGC_HOME"), e.get("CALIBRE_HOME"))
    if key in _RUNS_CACHE:
        return _RUNS_CACHE[key]
    try:
        r = subprocess.run(calibre_command(exe) + ["-version"], capture_output=True, text=True, timeout=timeout, env=e)
        text = (r.stdout or "") + (r.stderr or "")
        ok = r.returncode == 0 and "Calibre v" in text
        line = next((l.strip() for l in text.splitlines() if "Calibre v" in l), "") if ok else \
            next((l.strip() for l in text.splitlines() if l.strip()), "exit %d" % r.returncode)
        out = {"ok": ok, "detail" if not ok else "version": line[:200]}
    except (OSError, subprocess.SubprocessError) as exc:
        out = {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc)}
    _RUNS_CACHE[key] = out
    return out


def _tcp_reachable(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def licence_status(env: dict | None = None, timeout: float = 3.0) -> dict:
    """Is a Calibre licence configured AND reachable?  Never returns the value.

    Each entry of the first set licence variable is either `port@host` (a TCP connect
    must succeed) or a licence file (must be readable; any `SERVER host id port` line
    in it is then connect-tested). Reachable is necessary, not sufficient: whether a
    seat can be checked out is only known at run time, and a failed checkout makes the
    Calibre runner report `licence_unavailable` — never clean.
    """
    e = os.environ if env is None else env
    var = next((k for k in LICENCE_ENV_KEYS if e.get(k)), None)
    if not var:
        return {"ok": False, "detail": "no licence variable set"}
    entries = [x for x in re.split(r"[:;]", e[var]) if x.strip()]
    # a Windows-free host: `port@host` contains no ':'; a path may, but then it is one entry
    if os.path.isfile(e[var]):
        entries = [e[var]]
    reachable = unreadable = 0
    for ent in entries:
        ent = ent.strip()
        m = re.fullmatch(r"(\d+)@([\w.\-]+)", ent)
        if m:
            reachable += _tcp_reachable(m.group(2), int(m.group(1)), timeout)
            continue
        text = _read(ent)
        if text is None:
            unreadable += 1
            continue
        servers = re.findall(r"^\s*SERVER\s+(\S+)\s+\S+\s+(\d+)", text, re.M)
        if not servers:
            reachable += 1                       # node-locked file: readable is all we can know
        else:
            reachable += any(_tcp_reachable(h, int(p), timeout) for h, p in servers)
    if reachable:
        return {"ok": True, "variable": var, "detail": f"{var} set, licence reachable"}
    why = "licence file unreadable" if unreadable == len(entries) else "licence server not reachable"
    return {"ok": False, "variable": var, "detail": f"{var} set, but {why}"}


def _deck(path: str | None) -> dict:
    if not path:
        return {"ok": False, "detail": "not configured"}
    try:
        size = os.path.getsize(path) if os.path.isfile(path) else -1
    except OSError:
        size = -1
    if size < 0:
        return {"ok": False, "path": path, "detail": "file not found"}
    if size < 1024:
        # the public PDK ships a ~400-byte README where each deck belongs
        return {"ok": False, "path": path, "detail": "too small to be the deck (placeholder?)"}
    return {"ok": True, "path": path}


def asap7_deck_paths(env: dict | None = None) -> tuple[str | None, str | None]:
    """(DRC deck, LVS deck): explicit variables, else the PDK's standard locations."""
    e = os.environ if env is None else env
    pdk = e.get("ASAP7_PDK_DIR") or ""
    drc = e.get("ASAP7_CALIBRE_DRC_DECK") or e.get("CALIBRE_DRC_RULES") or (
        os.path.join(pdk, "calibre/ruledirs/drc/drcRules_calibre_asap7.rul") if pdk else None)
    lvs = e.get("ASAP7_CALIBRE_LVS_DECK") or (
        os.path.join(pdk, "calibre/ruledirs/lvs/lvsRules_calibre_asap7.rul") if pdk else None)
    return drc, lvs


def asap7_lvs_cells(env: dict | None = None) -> str:
    e = os.environ if env is None else env
    return e.get("ASAP7_LVS_CELL_CDL") or str(ASAP7_ASSETS / "asap7sc7p5t_R_lvs_cells.cdl")


def asap7_openroad(env: dict | None = None) -> dict:
    """The OpenROAD the ASAP7 flow runs, and with it the pin-access route.

    Default (`route: stock`): the pinned stock OpenROAD (OPENROAD_EXE) with the side-safe
    cell LEF — nothing to declare. Optional (`route: patched`): R2G_ASAP7_OPENROAD_EXE names
    a build with the pin-access fix, used for ASAP7 only. That build prints the same version
    string as the stock one, so it CANNOT be recognised from the binary: the variable is the
    operator's declaration (the `<exe>.r2g-asap7.json` sidecar says when r2g's installer built
    it). A declared path that is not an executable is a misconfiguration and fails closed —
    it is never silently replaced by the stock binary.
    """
    e = os.environ if env is None else env
    exe = e.get("R2G_ASAP7_OPENROAD_EXE")
    if not exe:
        stock = _which("OPENROAD_EXE", "openroad", env=e)
        if not stock:
            return {"ok": False, "route": "stock", "detail": "no OpenROAD found (OPENROAD_EXE)"}
        return {"ok": True, "route": "stock", "path": stock, "verified": "stock",
                "detail": "stock OpenROAD + side-safe cell LEF"}
    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        return {"ok": False, "route": "patched", "path": exe,
                "detail": "R2G_ASAP7_OPENROAD_EXE is set but is not an executable file"}
    out = {"ok": True, "route": "patched", "path": exe, "verified": "declared"}
    try:
        side = json.loads(Path(exe + ".r2g-asap7.json").read_text())
        if side.get("patch_sha256") and side.get("binary_sha256") == hashlib.sha256(
                Path(exe).read_bytes()).hexdigest():
            out.update(verified="installer_built", base_commit=side.get("base_commit"),
                       patch_sha256=side.get("patch_sha256"))
        else:
            out["detail"] = "the installer sidecar does not match this binary"
    except (OSError, ValueError):
        out["detail"] = "declared by the operator; the fix cannot be detected from a binary"
    return out


def probe_asap7_apparatus(flow_dir: str | None = None, env: dict | None = None) -> dict:
    """Item-by-item verdict on what ASAP7 needs. Every item fails closed."""
    e = os.environ if env is None else env
    exe = find_calibre(e)
    drc, lvs = asap7_deck_paths(e)
    cells = asap7_lvs_cells(e)
    klayout = _which("KLAYOUT_CMD", "klayout", env=e)
    pdir = os.path.join(flow_dir, "platforms", "asap7") if flow_dir else None
    items = {
        "calibre_exe": {"ok": bool(exe), **({"path": exe} if exe else {"detail": "not found"})},
        "calibre_runs": calibre_runs(exe, e) if exe else {"ok": False, "detail": "no Calibre executable"},
        "calibre_licence": licence_status(e),
        "drc_deck": _deck(drc),
        "lvs_deck": _deck(lvs),
        "openroad": asap7_openroad(e),
        "klayout": {"ok": bool(klayout), **({"path": klayout} if klayout else {"detail": "not found"})},
        "platform_dir": {"ok": bool(pdir and os.path.isfile(os.path.join(pdir, "config.mk"))),
                         "path": pdir},
        "lvs_cells": {"ok": os.path.isfile(cells) and os.path.getsize(cells) > 1024, "path": cells},
    }
    for key, item in items.items():
        en, zh, how = _ASAP7_LABELS[key]
        item.update(label=en, label_zh=zh)
        if not item["ok"]:
            item["configure"] = how
    return items


def asap7_missing(items: dict) -> list[dict]:
    """The missing items in reading order: [{key, label, label_zh, configure, detail}]."""
    # "Calibre starts" depends on there being a Calibre: with none found, only the executable is missing
    skip = {"calibre_runs"} if not items.get("calibre_exe", {}).get("ok") else set()
    return [{"key": k, "label": items[k]["label"], "label_zh": items[k]["label_zh"],
             "configure": items[k].get("configure", ""), "detail": items[k].get("detail", "")}
            for k, *_ in ASAP7_REQUIREMENTS if k in items and not items[k]["ok"] and k not in skip]


def ensure_asap7_config(config_mk: str, route: str | None = None) -> list[str]:
    """Make an ASAP7 project config carry the frozen baseline apparatus.

    Appends, once, the variables the config does not assign itself (a repair recipe that
    swapped TECH_LEF/SC_LEF, or a user's own value, is left alone). The cell LEF is the one
    for the pin-access `route` (default: from the environment, asap7_route()). Returns the
    keys it added. The config stays the record of what ran — nothing is injected behind it.
    """
    route = route or asap7_route()
    text = Path(config_mk).read_text()
    have = set(re.findall(r"^\s*(?:override\s+)?(?:export\s+)?([A-Z0-9_]+)\s*[:?]?=", text, re.M))
    add = []
    for key, prefix, asset in ASAP7_FROZEN_CONFIG:
        if key in have:
            continue
        if key == "SC_LEF":
            asset = ASAP7_SC_LEF[route]
        value = str(ASAP7_ASSETS / asset) if asset else "M1"
        add.append((key, f"{prefix} {key} = {value}"))
    if add:
        block = [ASAP7_CONFIG_BLOCK + f" [pin-access route: {route}]"] + [line for _, line in add]
        Path(config_mk).write_text(text.rstrip("\n") + "\n" + "\n".join(block) + "\n")
    return [k for k, _ in add]


def asap7_config_route_conflict(config_mk: str, route: str | None = None) -> str | None:
    """A config whose cell LEF belongs to the OTHER pin-access route than the OpenROAD about
    to run it — e.g. a project made on a host with the patched build, re-run on a stock one.
    Returns the explanation, or None. (Only the shipped LEFs are recognised; a user's own
    SC_LEF is their call.)"""
    route = route or asap7_route()
    cfg = dict(re.findall(r"^\s*(?:override\s+)?(?:export\s+)?([A-Z0-9_]+)\s*[:?]?=\s*(\S+)",
                          Path(config_mk).read_text(), re.M))
    name = os.path.basename(cfg.get("SC_LEF", ""))
    stock_only = {"asap7sc7p5t_R_side_safe_pin_window.lef", "asap7sc7p5t_R_side_safe_obsbloat10.lef"}
    patched_only = {"asap7sc7p5t_R_edge_pin_window.lef", "asap7sc7p5t_R_pin_window_obsbloat10.lef"}
    if route == "stock" and name in patched_only:
        return (f"SC_LEF={name} needs an OpenROAD with the pin-access fix, but this flow runs the "
                "stock OpenROAD (R2G_ASAP7_OPENROAD_EXE is not set): expect V0.M1.AUX.3 / M1.S.6. "
                "Remove the SC_LEF line (the side-safe LEF is then used) or declare the patched build.")
    return None


def unsupported_reason(platform: str, env: dict | None = None,
                       flow_dir: str | None = None) -> str | None:
    """Why `platform` must be refused on this host, or None when it may run.

    A conditional platform is refused exactly when its apparatus is incomplete; the
    reason names every missing item. Honours the escape hatch: with
    R2G_ALLOW_UNSUPPORTED_PLATFORM=1 this returns None so a deliberate flow experiment
    proceeds, while `probe_platform` and the signoff runners keep reporting the truth.
    """
    if os.environ.get(_ALLOW_UNSUPPORTED_ENV) == "1":
        return None
    if platform in UNSUPPORTED_PLATFORMS:
        return UNSUPPORTED_PLATFORMS[platform]
    if platform not in CONDITIONAL_PLATFORMS:
        return None
    if env is None:
        env = resolve_signoff_env() or dict(os.environ)
    missing = asap7_missing(probe_asap7_apparatus(flow_dir or find_flow_dir(env=env), env))
    if not missing:
        return None
    return "needs: " + ", ".join(m["label"] for m in missing)


def probe_platform(flow_dir: str, platform: str,
                   env: dict | None = None) -> dict:
    """`env` (RMD3-P1-02): the environment to probe tool/PDK capability against —
    pass the resolve_signoff_env() result so the metadata describes the SAME
    environment the child checks executed under; default is ambient (legacy
    callers that already sourced _env.sh themselves)."""
    e = os.environ if env is None else env
    pdir = os.path.join(flow_dir, "platforms", platform)
    caps: dict = {"platform": platform, "platform_dir": pdir}
    if platform in UNSUPPORTED_PLATFORMS:
        caps.update(supported=False,
                    unsupported_reason=UNSUPPORTED_PLATFORMS[platform],
                    tier="unsupported", strict_signoff_ready=False,
                    missing=["unsupported_platform"])
        return caps
    apparatus = None
    if platform in CONDITIONAL_PLATFORMS:
        # Apparatus BEFORE capability, and fail closed: with any item missing the
        # platform is not probed further — there is nothing it could honestly claim.
        apparatus = probe_asap7_apparatus(flow_dir, e)
        gaps = asap7_missing(apparatus)
        caps.update(conditional=True, apparatus=apparatus)
        if gaps:
            caps.update(supported=False,
                        unsupported_reason="needs: " + ", ".join(g["label"] for g in gaps),
                        tier="conditional_unavailable", strict_signoff_ready=False,
                        missing=[g["key"] for g in gaps], missing_items=gaps)
            return caps
    caps["supported"] = True
    cfg = _read(os.path.join(pdir, "config.mk"))
    if cfg is None:
        caps.update(status="missing_platform", strict_signoff_ready=False,
                    missing=["platform_dir"])
        return caps

    # --- full DRC deck ---------------------------------------------------
    deck = _resolve(_mk_var(cfg, "KLAYOUT_DRC_FILE"), pdir, platform)
    source = "config.mk"
    if not (deck and os.path.isfile(deck)):
        found = sorted(glob.glob(os.path.join(pdir, "drc", "*.lydrc")))
        deck, source = (found[0], "platform drc/") if found else (None, None)
    if not deck and platform in SIBLING_DRC_DECK:
        sib, rel = SIBLING_DRC_DECK[platform]
        cand = os.path.join(flow_dir, "platforms", sib, rel)
        if os.path.isfile(cand):
            deck, source = cand, f"sibling:{sib} (failure-patterns #32)"
    caps["drc_deck"] = {"ok": bool(deck), "path": deck, "source": source}
    if platform == "gf180":
        from gf180_drc import reviewed_rules, NOTE
        rule_dir = Path(e.get("PDK_ROOT") or "") / "gf180mcuC/libs.tech/klayout/drc/rule_decks"
        try:
            raw, _ = reviewed_rules(rule_dir)
            caps["drc_deck"] = {"ok": True, "path": str(rule_dir),
                                "source": "reviewed GF180 baseline tables",
                                "sha256": hashlib.sha256(raw).hexdigest(), "scope": NOTE}
        except (OSError, ValueError, KeyError) as exc:
            caps["drc_deck"] = {"ok": False, "path": str(rule_dir), "hint": str(exc)}

    if apparatus is not None:
        # The Calibre deck is the ONLY DRC authority on a conditional platform — the
        # KLayout deck that config.mk names is never what a verdict is read from.
        caps["drc_deck"] = {"ok": True, "engine": "calibre",
                            "path": apparatus["drc_deck"]["path"],
                            "source": "official ASAP7 Calibre r1p7 deck (operator-supplied)"}

    # --- LVS path (mirrors fix_signoff.sh's engine selection) ------------
    if apparatus is not None:
        caps["lvs"] = {"ok": True, "engine": "calibre", "path": apparatus["lvs_deck"]["path"],
                       "source_cells": apparatus["lvs_cells"]["path"]}
    elif platform.startswith("sky130") or platform == "gf180":
        magic = _which("MAGIC_EXE", "magic", env=e)
        netgen = _which("NETGEN_EXE", "netgen", "netgen-lvs", env=e)
        pdk = e.get("PDK_ROOT") or ""
        pdk_name = "gf180mcuC" if platform == "gf180" else "sky130A"
        tech = os.path.join(pdk, pdk_name, "libs.tech", "magic", pdk_name + ".tech")
        setup = os.path.join(pdk, pdk_name, "libs.tech", "netgen", pdk_name + "_setup.tcl")
        ok = bool(magic and netgen and os.path.isfile(tech) and os.path.isfile(setup))
        caps["lvs"] = {"ok": ok, "engine": "netgen",
                       "magic": magic, "netgen": netgen,
                       "pdk_tech": tech if os.path.isfile(tech) else None,
                       "pdk_setup": setup if os.path.isfile(setup) else None}
        # GDS-import postcondition (RMD-P0-04): a legacy .lyt makes every
        # Netgen LVS verdict invalid (def2stream drops all DEF geometry ->
        # portless Magic extraction), so LVS is NOT capable regardless of the
        # tool triple. Verified here, before any flow spends hours.
        if platform in MODERN_LYT_REQUIRED:
            lyt_ok = _lyt_modern(pdir, platform)
            caps["lvs"]["lyt_modern"] = lyt_ok
            if lyt_ok is not True:
                caps["lvs"]["ok"] = False
                caps["lvs"]["hint"] = ("run tools/patch_sky130hs_lyt.py, then regenerate "
                                       "GDS from finish (failure-patterns #33 / RMD-P0-04)")
    else:
        rule = _resolve(_mk_var(cfg, "KLAYOUT_LVS_FILE"), pdir, platform)
        if not (rule and os.path.isfile(rule)):
            found = (sorted(glob.glob(os.path.join(pdir, "lvs", "*.lylvs")))
                     or sorted(glob.glob(os.path.join(pdir, "*.lylvs"))))
            rule = found[0] if found else None
        hint = None
        if not rule and platform == "nangate45":
            hint = "run tools/install_nangate45_lvs.sh (bundled FreePDK45.lylvs)"
        caps["lvs"] = {"ok": bool(rule), "engine": "klayout", "path": rule,
                       **({"hint": hint} if hint else {})}

    # --- antenna model + usable diode ------------------------------------
    tech_lef = _resolve(_mk_var(cfg, "TECH_LEF"), pdir, platform)
    sc_lef = _resolve(_mk_var(cfg, "SC_LEF"), pdir, platform)
    if platform == "gf180":
        tech_lef = _gf180_path(cfg, "TECH_LEF", pdir, e)
        sc_lef = _gf180_path(cfg, "SC_LEF", pdir, e)
    tech_text, sc_text = _read(tech_lef), _read(sc_lef)
    # Any per-layer antenna-ratio family rule counts as "model present":
    # nangate45 (patched) uses ANTENNAAREARATIO; sky130 ships
    # ANTENNADIFFAREARATIO / ANTENNADIFFSIDEAREARATIO instead.
    ratio_layers = len(re.findall(
        r"^\s*ANTENNA(?:DIFF)?(?:SIDE)?AREARATIO\s", tech_text or "", re.M))
    diodes = find_antenna_diodes(sc_text or "")
    usable = [c for c, a in diodes if a is not None and a > 0]
    hint = None
    if platform == "nangate45" and (ratio_layers == 0 or not usable):
        hint = "run tools/install_nangate45_antenna.sh (model + ANTENNADIFFAREA patch)"
    caps["antenna"] = {
        "ok": bool(ratio_layers > 0 and usable),
        "tech_lef": tech_lef, "sc_lef": sc_lef,
        "ratio_layers": ratio_layers,
        "diodes": [{"cell": c, "diff_area": a} for c, a in diodes],
        "usable_diodes": usable,
        **({"hint": hint} if hint else {}),
    }
    if apparatus is not None:
        # ASAP7's LEFs carry no antenna model and OpenROAD repairs none; the official
        # deck is the sole judge of the layout. Not applicable is said, not implied.
        caps["antenna"] = {"ok": True, "not_applicable": True,
                           "detail": "no antenna model in the ASAP7 collateral; "
                                     "the Calibre DRC deck is the authority"}
    elif tech_text is None or sc_text is None:
        # Cannot read the LEFs (unresolvable make var / missing file): honest
        # unknown, not a fabricated fail — but never strict-ready either.
        caps["antenna"]["ok"] = False
        caps["antenna"]["detail"] = "tech/SC LEF unreadable or unresolvable"

    # --- RCX rules + timing libs -----------------------------------------
    rcx = _resolve(_mk_var(cfg, "RCX_RULES"), pdir, platform)
    if platform == "gf180":
        rcx = _gf180_path(cfg, "RCX_RULES", pdir, e)
    caps["rcx"] = {"ok": bool(rcx and os.path.isfile(rcx)), "path": rcx}
    lib = _resolve(_mk_var(cfg, "LIB_FILES"), pdir, platform)
    if platform == "gf180":
        lib = _gf180_path(cfg, "LIB_FILES", pdir, e)
    if not (lib and os.path.isfile(lib)):
        found = sorted(glob.glob(os.path.join(pdir, "lib", "*.lib*")))
        if not found and apparatus is not None:
            # asap7 keeps its libraries one level down (lib/NLDM, lib/CCS)
            found = sorted(glob.glob(os.path.join(pdir, "lib", "*", "*.lib*")))
        lib = found[0] if found else None
    caps["timing"] = {"ok": bool(lib), "lib": lib}

    missing = [k for k in ("drc_deck", "lvs", "antenna", "rcx", "timing")
               if not caps[k]["ok"]]
    caps["missing"] = missing
    caps["strict_signoff_ready"] = not missing
    # Explicit capability tiers (RMD-P0-03): `installed` (the platform dir
    # exists), `research_ready` (flows + timing + a DRC deck — enough for
    # research-tier datasets), `strict_signoff_ready` (all five capabilities —
    # the ONLY tier that may enter a strict V1 campaign). Conflating these is
    # how ENV credit was awarded on platforms that could never satisfy the
    # required signoff policy.
    if not missing:
        caps["tier"] = "strict_signoff_ready"
    elif caps["drc_deck"]["ok"] and caps["timing"]["ok"]:
        caps["tier"] = "research_ready"
    else:
        caps["tier"] = "installed"
    return caps


def antenna_repair_usable(platform: str, flow_dir: str | None = None):
    """Precondition probe for diode-forced antenna repair (pilot P1-1).

    Returns (usable, reason): True when a positive-diff-area ANTENNACELL diode
    AND tech antenna ratios exist; False with a concrete reason when the model
    is PROVABLY unusable; None when the environment cannot be inspected (no
    flow dir / unreadable LEFs) — callers must FAIL OPEN on None, since blocking
    a repair on missing introspection would regress working setups.

    When no explicit flow_dir is given, the flow dir is discovered under the
    RESOLVED signoff env (RMD3-P1-02 follow-up): find_flow_dir's home/opt
    fallbacks could otherwise resolve a DIFFERENT ORFS checkout than the flow
    used, and this verdict persists into the learner via diagnose→fix_log."""
    env = resolve_signoff_env() if flow_dir is None else None
    fd = find_flow_dir(flow_dir, env=env)
    if not fd:
        return None, "ORFS flow dir not discoverable (FLOW_DIR/ORFS_ROOT unset)"
    caps = probe_platform(fd, platform, env=env)
    ant = caps.get("antenna") or {}
    if caps.get("status") == "missing_platform" or ant.get("detail"):
        return None, ant.get("detail") or "platform dir missing"
    if ant.get("ok"):
        return True, f"usable diode(s): {', '.join(ant['usable_diodes'])}"
    if ant.get("ratio_layers", 0) == 0:
        return False, ("tech LEF carries no ANTENNA*AREARATIO rule on any routing layer "
                       "(OpenROAD check_antennas finds nothing to repair)"
                       + (f"; {ant['hint']}" if ant.get("hint") else ""))
    return False, ("no CLASS CORE ANTENNACELL diode with ANTENNADIFFAREA > 0 "
                   "(GRT-0246: repair_antennas rejects a 0-area diode)"
                   + (f"; {ant['hint']}" if ant.get("hint") else ""))


def _apparatus_lines(caps: dict) -> list[str]:
    """One line per apparatus item of a conditional platform (never a licence value)."""
    out = []
    for key, *_ in ASAP7_REQUIREMENTS:
        item = caps["apparatus"][key]
        if item["ok"]:
            where = item.get("path") or item.get("detail") or ""
            if key == "openroad":
                where += "  [%s]" % {
                    "stock": "stock OpenROAD + side-safe cell LEF",
                    "installer_built": "pin-access fix, built by the r2g installer",
                    "declared": "pin-access fix as declared by the operator; not verifiable from the binary",
                }.get(item.get("verified"), "")
            tail = ": " + where if where else ""
        else:
            tail = " (%s) — %s" % (item.get("detail") or "missing", item.get("configure", ""))
        out.append("             %-4s %s%s" % ("ok" if item["ok"] else "MISS", item["label"], tail))
    return out


def _summary_line(caps: dict) -> str:
    if caps.get("conditional") and caps.get("supported") is False:
        return "\n".join([f"{caps['platform']:<12} NOT AVAILABLE on this host — "
                          f"{caps.get('unsupported_reason', '')}"] + _apparatus_lines(caps))
    if caps.get("supported") is False:
        return (f"{caps['platform']:<12} UNSUPPORTED in this version "
                f"({caps.get('unsupported_reason', '')})")
    if caps.get("status") == "missing_platform":
        return f"{caps['platform']:<12} MISSING platform dir"
    flags = " ".join(
        f"{k}={'ok' if caps[k]['ok'] else 'MISS'}"
        for k in ("drc_deck", "lvs", "antenna", "rcx", "timing"))
    state = "STRICT-READY" if caps["strict_signoff_ready"] else \
        f"{caps.get('tier', 'installed')} (" + ",".join(caps["missing"]) + ")"
    line = f"{caps['platform']:<12} {state:<28} {flags}"
    if caps.get("conditional"):
        line += "\n" + "\n".join(_apparatus_lines(caps))
    return line


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--flow-dir", help="ORFS flow dir (default: $FLOW_DIR / $ORFS_ROOT/flow)")
    ap.add_argument("--platform", action="append", default=[],
                    help="platform to probe; repeatable (default: every platforms/ dir)")
    ap.add_argument("--strict", action="store_true",
                    help="exit 1 unless every selected platform is strict_signoff_ready")
    ap.add_argument("--summary", action="store_true",
                    help="human-readable table instead of JSON")
    ap.add_argument("--out", help="also write the JSON manifest to this path")
    ap.add_argument("--ensure-asap7-config", metavar="CONFIG_MK",
                    help="append the frozen ASAP7 baseline apparatus to a project "
                         "config.mk where it does not set it; prints the keys added "
                         "(a WARNING line on stderr when its cell LEF needs the other OpenROAD)")
    ap.add_argument("--no-resolve-env", action="store_true",
                    help="probe against the AMBIENT environment instead of the "
                         "_env.sh-resolved one (tests / deliberate ambient audit)")
    args = ap.parse_args(argv)

    # RMD3-P1-02 follow-up: the CLI's JSON is PERSISTED by callers (eda-install
    # embeds it in install_manifest.json), so like the signoff manifest it must
    # be generated under the resolved signoff env and carry falsifiable env
    # provenance — 'correct because the caller sourced _env.sh first' is safety
    # by convention, not construction.
    if args.ensure_asap7_config:
        print(" ".join(ensure_asap7_config(args.ensure_asap7_config)))
        conflict = asap7_config_route_conflict(args.ensure_asap7_config)
        if conflict:
            print("WARNING: " + conflict, file=sys.stderr)
        return 0
    env = None if args.no_resolve_env else resolve_signoff_env()
    env_source = "_env.sh" if env is not None else "ambient"
    probe_env = env if env is not None else dict(os.environ)

    flow_dir = find_flow_dir(args.flow_dir, env=probe_env)
    if not flow_dir:
        print("ERROR: no ORFS flow dir (set FLOW_DIR or ORFS_ROOT, or pass --flow-dir)",
              file=sys.stderr)
        return 2
    platforms = args.platform or sorted(
        os.path.basename(p) for p in glob.glob(os.path.join(flow_dir, "platforms", "*"))
        if os.path.isfile(os.path.join(p, "config.mk")))  # skip helper dirs (common/, io libs)
    manifest = {"flow_dir": flow_dir,
                "env_source": env_source,
                "env_digest": signoff_env_digest(probe_env),
                "resolved_env": {
                    **{k: probe_env.get(k) for k in _SIGNOFF_ENV_KEYS
                       if k != "PATH" and probe_env.get(k)},
                    **{k: ("<set>" if k in LICENCE_ENV_KEYS else probe_env.get(k))
                       for k in ASAP7_ENV_KEYS if probe_env.get(k)}},
                "platforms": {p: probe_platform(flow_dir, p, env=probe_env)
                              for p in platforms}}
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=1)
    if args.summary:
        for p in platforms:
            print(_summary_line(manifest["platforms"][p]))
    else:
        print(json.dumps(manifest, indent=1))
    if args.strict:
        bad = [p for p in platforms
               if not manifest["platforms"][p].get("strict_signoff_ready")]
        if bad:
            print(f"strict platform capability: FAIL ({', '.join(bad)})", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
