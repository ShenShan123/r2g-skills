#!/usr/bin/env python3
"""Calibre DRC / LVS for ASAP7 with the official r1p7 decks (the only ASAP7 signoff).

  calibre_signoff.py drc --gds 6_final.gds --top TOP --work DIR --result drc_result.json
  calibre_signoff.py lvs --gds 6_final.gds --odb 6_final.odb --top TOP --work DIR --result calibre_lvs_result.json

Called by run_calibre_drc.sh / run_calibre_lvs.sh (which run_drc.sh / run_lvs.sh hand
ASAP7 to). Everything is configured through the environment — see
references/calibre-signoff.md — and nothing licensed lives in this repository:

  CALIBRE_EXE | MGC_HOME            the Calibre executable
  MGLS_LICENSE_FILE | SALT_LICENSE_SERVER | LM_LICENSE_FILE   the licence
  ASAP7_CALIBRE_DRC_DECK            drcRules_calibre_asap7.rul  (official, encrypted)
  ASAP7_CALIBRE_LVS_DECK            lvsRules_calibre_asap7.rul
  ASAP7_PDK_DIR                     optional; exported to the decks as $pdk_path
  KLAYOUT_CMD                       prepares the layout (rename / label copy only)
  R2G_ASAP7_OPENROAD_EXE | OPENROAD_EXE   writes the source netlist for LVS

HONESTY. A verdict is `clean` only when Calibre ran the whole deck and reported zero
results. Missing apparatus -> `skipped` (with the list); a licence that cannot be
checked out -> `skipped`; a budget expiry -> `timeout`; anything else -> `failed`.
None of those is ever a pass.

DRC procedure (the one the ASAP7 qualification accepted, ported unchanged):
  * layout = the final GDS with its top cell renamed TOPCELL (the deck hard-codes the
    name and the layout file `test.gds`); geometry untouched;
  * the unchanged official deck, FLAT, ALL results, the four metal offsets = 0;
  * two groups, A = every rule check but ACTIVE.AUX.3, then B = ACTIVE.AUX.3 (one
    encrypted operation that grows super-linearly with design size). A + B is the
    whole deck: `clean` needs both complete with zero results AND the expected number
    of rule checks executed (334 for r1p7), so a deck that silently ran nothing cannot
    read clean. B is not run when A already has results (R2G_CALIBRE_DRC_KEEP_GOING=1
    runs it anyway).

LVS procedure:
  * layout = the final GDS with the top-level pin labels copied to the LVS text
    datatype (metal datatype 2 -> 251);
  * source = OpenROAD `write_cdl` of 6_final.odb against the transistor-level cell
    library (assets/platforms/asap7/asap7sc7p5t_R_lvs_cells.cdl), zero-device tap and
    filler instances omitted;
  * the official deck, -hier, tolerances unchanged. `clean` only on
    "LVS completed. CORRECT."

The caller schedules parallel jobs. Set R2G_CALIBRE_MAX_JOBS to a positive
integer to share a local concurrency limit across participating workers.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import platform_capability as pc  # noqa: E402

SLOW_CHECK = "ACTIVE.AUX.3"
# zero-device cells: present in the layout, absent from a transistor netlist
PHYSICAL_CELLS = {"TAPCELL_ASAP7_75t_R", "FILLER_ASAP7_75t_R", "FILLERxp5_ASAP7_75t_R"}
LICENCE_ERROR = re.compile(r"licens(e|ing).{0,80}(could not|cannot|unable|fail|denied|not available|no .*available)"
                           r"|(could not|cannot|unable to|failed to) (check ?out|get|acquire|obtain).{0,40}licens"
                           r"|\bMGLS\b.{0,60}(error|fail)", re.I)

PREP_GDS = r'''
import json, os, pya, re
src, out, top_name, mode = os.environ["SRC"], os.environ["OUT"], os.environ["TOP"], os.environ["MODE"]
layout = pya.Layout(); layout.read(src)
top = layout.cell(top_name)
assert top is not None and top.is_top(), "missing layout top " + top_name
for cell_index in top.called_cells():
    child = layout.cell(cell_index)
    if re.fullmatch(r"(?:fakeram7?|fakeregfile)_\d+x\d+", child.name):
        raise ValueError("ASAP7 abstract macro has no signoff geometry: " + child.name)
info = {}
if mode == "drc":
    top.name = "TOPCELL"; layout.write(out + "/drc.gds")
else:
    labels = 0
    for metal in (19, 20, 30, 40, 50, 60, 70, 80, 90):
        index = layout.find_layer(metal, 2)
        if index is None:
            continue
        for shape in list(top.shapes(index).each()):
            if shape.is_text():
                top.shapes(layout.layer(metal, 251)).insert(shape.text); labels += 1
    layout.write(out + "/lvs.gds")
    info["top_level_pin_labels_copied"] = labels
json.dump(info, open(out + "/gds_prep_" + mode + ".json", "w"))
'''

_CHILD: subprocess.Popen | None = None


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def sha(p) -> str | None:
    try:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _kill_child(*_):
    p = _CHILD
    if p is not None and p.poll() is None:
        for sig, wait in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
            try:
                os.killpg(p.pid, sig)
                p.wait(timeout=wait)
                break
            except ProcessLookupError:
                break
            except subprocess.TimeoutExpired:
                continue


def _on_signal(signum, _frame):
    _kill_child()
    raise SystemExit(128 + signum)


def run(cmd: list, cwd: Path, log: Path, timeout: int, env: dict) -> int:
    """Run in its own process group; TERM then KILL the whole group at the budget.
    Returns the exit code, 124 on timeout."""
    global _CHILD
    with open(log, "w") as fh:
        _CHILD = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                  start_new_session=True)
        try:
            return _CHILD.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_child()
            return 124
        finally:
            _CHILD = None


class Seat:
    """Optional host-local limit shared by workers using the same lock directory."""

    def __init__(self):
        self.fd = None

    def __enter__(self):
        value = os.environ.get("R2G_CALIBRE_MAX_JOBS", "").strip() or "0"
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError("R2G_CALIBRE_MAX_JOBS must be a non-negative integer")
        n = int(value)
        if n == 0:
            return self
        d = Path(os.environ.get("R2G_CALIBRE_LOCK_DIR")
                 or Path(tempfile.gettempdir()) / ("r2g_calibre_seats_%d" % os.getuid()))
        d.mkdir(parents=True, exist_ok=True)
        while True:
            for i in range(n):
                fd = os.open(d / ("seat%d" % i), os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.fd = fd
                    return self
                except OSError as exc:
                    os.close(fd)
                    if not isinstance(exc, BlockingIOError):
                        raise
            time.sleep(5)

    def __exit__(self, *_):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def calibre(args: list, cwd: Path, log: Path, timeout: int, env: dict, exe: str) -> dict:
    """One Calibre run with an optional local slot. A failed licence checkout is retried
    (R2G_CALIBRE_LICENCE_RETRIES x R2G_CALIBRE_LICENCE_WAIT_S) and then reported as such."""
    retries = int(os.environ.get("R2G_CALIBRE_LICENCE_RETRIES", "5") or 0)
    wait = int(os.environ.get("R2G_CALIBRE_LICENCE_WAIT_S", "120") or 0)
    t0 = time.monotonic()
    attempt = 0
    while True:
        attempt += 1
        with Seat():
            # A rejected checkout can leave a report. A retry must supply its own.
            if attempt > 1 and "-drc" in args:
                (cwd / "drc_report").unlink(missing_ok=True)
            t_run = time.monotonic()
            rc = run(pc.calibre_command(exe) + args, cwd, log, timeout, pc.calibre_env(exe, env))
            wall = round(time.monotonic() - t_run, 1)
        text = log.read_text(errors="replace") if log.is_file() else ""
        licence = rc not in (0, 124) and bool(LICENCE_ERROR.search(text))
        if not licence or attempt > retries:
            return {"exit": rc, "wall_s": wall, "attempts": attempt, "licence_unavailable": licence,
                    "waited_s": round(time.monotonic() - t0 - wall, 1)}
        time.sleep(wait)


def apparatus(kind: str) -> tuple[dict, list]:
    """What this run needs from the host: (resolved paths, missing item labels)."""
    env = os.environ
    drc_deck, lvs_deck = pc.asap7_deck_paths(env)
    deck = drc_deck if kind == "drc" else lvs_deck
    got = {"calibre": pc.find_calibre(env), "deck": deck,
           "klayout": pc._which("KLAYOUT_CMD", "klayout", env=env),
           "licence_var": next((k for k in pc.LICENCE_ENV_KEYS if env.get(k)), None)}
    missing = []
    if not got["calibre"]:
        missing.append("calibre_exe")
    if not got["licence_var"]:
        missing.append("calibre_licence")
    if not pc._deck(deck)["ok"]:
        missing.append("drc_deck" if kind == "drc" else "lvs_deck")
    if not got["klayout"]:
        missing.append("klayout")
    if kind == "lvs":
        got["cells"] = pc.asap7_lvs_cells(env)
        got["openroad"] = env.get("R2G_ASAP7_OPENROAD_EXE") or env.get("OPENROAD_EXE")
        if not os.path.isfile(got["cells"]):
            missing.append("lvs_cells")
        if not got["openroad"]:
            missing.append("openroad")
    return got, missing


def calibre_env() -> dict:
    env = dict(os.environ, VAR_M4_YOFFSET="0", VAR_M5_XOFFSET="0", VAR_M6_YOFFSET="0", VAR_M7_XOFFSET="0")
    if os.environ.get("ASAP7_PDK_DIR"):
        env["pdk_path"] = os.environ["ASAP7_PDK_DIR"]
    exe = pc.find_calibre(os.environ)
    if exe and not env.get("MGC_HOME"):
        # a bare CALIBRE_EXE: the launcher needs its install root (<root>/bin/calibre)
        env["MGC_HOME"] = str(Path(exe).resolve().parent.parent)
    env.setdefault("CALIBRE_HOME", env.get("MGC_HOME", ""))
    return env


def calibre_version(exe: str) -> str | None:
    try:
        out = subprocess.run(pc.calibre_command(exe) + ["-version"], capture_output=True, text=True, timeout=60, env=pc.calibre_env(exe)).stdout
        m = re.search(r"v\d{4}\.\d[\w.]*", out)
        return m.group(0) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def prep_gds(klayout: str, gds: Path, work: Path, top: str, mode: str) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    script = work / "prep_gds.py"
    script.write_text(PREP_GDS)
    env = dict(os.environ, SRC=str(gds), OUT=str(work), TOP=top, MODE=mode, QT_QPA_PLATFORM="offscreen")
    rc = run([klayout, "-b", "-r", str(script)], work, work / ("prep_%s.log" % mode), 3600, env)
    out = work / ("%s.gds" % mode)
    if rc != 0 or not out.is_file():
        raise RuntimeError("layout preparation failed (rc=%s); see %s" % (rc, work / ("prep_%s.log" % mode)))
    return json.loads((work / ("gds_prep_%s.json" % mode)).read_text())


# ---------------------------------------------------------------------------------- DRC
def drc_counts(work: Path) -> tuple[dict, int] | None:
    """({rule check: result count}, rule checks executed) from a COMPLETE drc_report."""
    rep = work / "drc_report"
    if not rep.is_file():
        return None
    txt = rep.read_text(errors="replace")
    totals = re.findall(r"^\s*TOTAL DRC RuleChecks Executed:\s*(\d+)\s*$", txt, re.M)
    if len(totals) != 1:
        return None
    # Both reports list every rule. Only executed rules have a result count.
    rows = re.findall(r"^RULECHECK[ \t]+(\S+)[ \t]+\.+[ \t]+TOTAL Result Count =[ \t]*(\d+)"
                      r"(?:[ \t]*\((\d+)\))?[ \t]*$", txt, re.M)
    executed = int(totals[0])
    if len(rows) != executed:
        return None
    counts = {}
    for key, count, unfiltered in rows:
        value = max(int(count), int(unfiltered or 0))
        if key in counts and counts[key] != value:
            return None
        counts[key] = value
    if len(counts) != executed and not any(counts.values()):
        return None  # duplicated rows cannot attest to a clean, complete group
    generated = [line.split(":", 1)[1].strip() for line in txt.splitlines()
                 if line.lstrip().startswith("TOTAL DRC Results Generated:")]
    if generated and (len(generated) != 1 or not generated[0].isdigit()
                      or (not any(counts.values()) and int(generated[0]) != 0)):
        return None
    return counts, executed


def drc_group(name: str, work: Path, gds: Path, deck: str, select: str, timeout: int, exe: str) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    for stale in ("drc_report", "run.log"):
        (work / stale).unlink(missing_ok=True)
    link = work / "test.gds"
    link.unlink(missing_ok=True)
    link.symlink_to(gds)
    (work / "run.svrf").write_text("DRC MAXIMUM RESULTS ALL\n" 'INCLUDE "%s"\n' "%s\n" % (deck, select))
    r = calibre(["-drc", "run.svrf"], work, work / "run.log", timeout, calibre_env(), exe)
    # The summary can be flushed before a fatal error or a timeout. Calibre
    # reports actual rule violations with a successful DRC process exit.
    got = drc_counts(work) if r["exit"] == 0 else None
    r.update(group=name, complete=got is not None,
             counts=got[0] if got else None, rules_executed=got[1] if got else None)
    return r


def do_drc(a) -> dict:
    res = {"engine": "calibre", "checker": "calibre_asap7_r1p7", "drc_mode": "full_signoff_flat",
           "platform": "asap7", "started_at": _now()}
    got, missing = apparatus("drc")
    if missing:
        res.update(status="skipped", reason="asap7_calibre_apparatus_missing: " + ", ".join(missing),
                   missing=missing, total_violations=None)
        return res
    gds, work = Path(a.gds).resolve(), Path(a.work).resolve()
    timeout = int(a.timeout)
    expect = int(os.environ.get("ASAP7_CALIBRE_DRC_RULECHECKS", "334") or 0)
    res.update(gds_path=str(gds), gds_sha256=sha(gds), gds_bytes=gds.stat().st_size, deck_path=got["deck"],
               deck_sha256=sha(got["deck"]), calibre_version=calibre_version(got["calibre"]),
               timeout_s=timeout, top=a.top)
    t0 = time.monotonic()
    try:
        prep_gds(got["klayout"], gds, work, a.top, "drc")
    except Exception as exc:                                    # noqa: BLE001
        res.update(status="failed", reason="prepare: %s" % exc, total_violations=None)
        return res
    layout = work / "drc.gds"
    ga = drc_group("A", work / "group_A", layout, got["deck"], "DRC UNSELECT CHECK " + SLOW_CHECK, timeout,
                   got["calibre"])
    groups = {"A": ga}
    counts = dict(ga["counts"] or {})
    # The second group contains exactly one rule. It cannot rescue an
    # incomplete or wrongly partitioned A, even in diagnostic keep-going mode.
    invalid_a = None
    if ga["complete"]:
        if not counts or SLOW_CHECK in counts:
            invalid_a = "invalid group A rule-check partition"
        elif expect and ga["rules_executed"] != expect - 1:
            invalid_a = "group A executed %d rule checks, expected %d" % (ga["rules_executed"], expect - 1)
    if invalid_a:
        ga["complete"] = False
        counts.clear()
    a_dirty = ga["complete"] and sum(counts.values()) > 0
    gb = None
    if ga["complete"] and (not a_dirty or os.environ.get("R2G_CALIBRE_DRC_KEEP_GOING") == "1"):
        gb = drc_group("B", work / "group_B", layout, got["deck"], "DRC SELECT CHECK " + SLOW_CHECK, timeout,
                       got["calibre"])
        groups["B"] = gb
        counts.update(gb["counts"] or {})
    executed = (ga["rules_executed"] or 0) + ((gb or {}).get("rules_executed") or 0)
    violating = {k: v for k, v in counts.items() if v}
    first_bad = next((g for g in groups.values() if not g["complete"]), None)
    if first_bad and first_bad["licence_unavailable"]:
        status, reason = "skipped", "calibre_licence_unavailable (group %s)" % first_bad["group"]
    elif invalid_a:
        status, reason = "failed", invalid_a
    elif not ga["complete"]:
        status = "timeout" if ga["exit"] == 124 else "failed"
        reason = "group A did not complete (exit %s); see %s" % (ga["exit"], work / "group_A/run.log")
    elif gb is not None and not gb["complete"]:
        status = "timeout" if gb["exit"] == 124 else "failed"
        reason = "%s did not complete (exit %s)" % (SLOW_CHECK, gb["exit"])
    elif gb is not None and (gb["rules_executed"] != 1 or SLOW_CHECK not in gb["counts"]
                             or any(v for k, v in gb["counts"].items() if k != SLOW_CHECK)):
        gb["complete"] = False
        status, reason = "failed", "rule-check partition did not apply (%s not isolated)" % SLOW_CHECK
    elif violating:
        status, reason = "violations", None
    elif gb is None:
        status, reason = "failed", "missing slow check"
    elif expect and executed != expect:
        status = "failed"
        reason = ("deck executed %d rule checks, the official r1p7 deck executes %d "
                  "(ASAP7_CALIBRE_DRC_RULECHECKS)" % (executed, expect))
    else:
        status, reason = "clean", None
    res.update(status=status, total_violations=sum(violating.values()) if status in ("clean", "violations") else None,
               categories={k: {"count": v, "description": ""} for k, v in sorted(violating.items())},
               rules_executed=executed, rules_expected=expect or None,
               slow_check_skipped_after_violations=bool(a_dirty and gb is None),
               groups={k: {x: g[x] for x in ("exit", "wall_s", "complete", "rules_executed", "attempts",
                                              "licence_unavailable", "waited_s")} for k, g in groups.items()},
               wall_s=round(time.monotonic() - t0, 1), work_dir=str(work))
    if reason:
        res["reason"] = reason
    return res


# ---------------------------------------------------------------------------------- LVS
# Multi-VT layouts (the A/B-gated `asap7_vt_swap_lvt` timing recipe) also place _L/_SL masters. Their
# netlists are DERIVED twins of the shipped RVT library (assets/platforms/asap7/tools/
# derive_vt_variant.py). They are used only with the shipped RVT library (an operator's
# ASAP7_LVS_CELL_CDL is taken as-is) and enter the LVS source only when the layout uses that VT, so an
# RVT-only design's source.cdl is unchanged.
_VT_CELL_LIBS = {"L": "asap7sc7p5t_L_lvs_cells.cdl", "SL": "asap7sc7p5t_SL_lvs_cells.cdl"}


def _vt_libraries(cells: Path) -> dict:
    if cells.resolve() != (pc.ASAP7_ASSETS / "asap7sc7p5t_R_lvs_cells.cdl").resolve():
        return {}
    return {vt: pc.ASAP7_ASSETS / f for vt, f in _VT_CELL_LIBS.items() if (pc.ASAP7_ASSETS / f).is_file()}


def write_source(openroad: str, odb: Path, cells: Path, work: Path) -> dict:
    raw = work / "design_with_physical.cdl"
    raw.unlink(missing_ok=True)
    vt_libs = _vt_libraries(cells)
    masters = cells
    if vt_libs:
        # write_cdl reads -masters only for each master's port order.
        masters = work / "masters_all_vt.cdl"
        masters.write_text("\n".join(p.read_text() for p in [cells, *vt_libs.values()]))
    tcl = work / "write_cdl.tcl"
    tcl.write_text("read_db {%s}\nwrite_cdl -include_fillers -masters {%s} {%s}\n" % (odb, masters, raw))
    rc = run([openroad, "-no_init", "-exit", str(tcl)], work, work / "write_cdl.log", 3600, dict(os.environ))
    if rc != 0 or not raw.is_file():
        raise RuntimeError("write_cdl failed (rc=%s); see %s" % (rc, work / "write_cdl.log"))
    removed, kept = {}, []
    for line in raw.read_text().splitlines(keepends=True):
        f = line.split()
        if f and f[0].upper().startswith("X") and f[-1] in PHYSICAL_CELLS:
            removed[f[-1]] = removed.get(f[-1], 0) + 1
        else:
            kept.append(line)
    # '$' starts an inline comment in Calibre's SPICE reader, so a yosys net such as `$3[0]` truncates its
    # line. Rename it inside the design's own netlist only; LVS matches by connectivity, so a consistent
    # rename changes nothing it compares. The cell library is untouched.
    renamed = sum(line.count("$") for line in kept)
    kept = [line.replace("$", "_DOLLAR_") for line in kept]
    body = "".join(kept)
    used = [vt for vt in vt_libs if re.search(r"_ASAP7_75t_%s\b" % vt, body)]
    libs = cells.read_text() + "".join("\n" + vt_libs[vt].read_text() for vt in used)
    (work / "source.cdl").write_text(libs + "\n" + body)
    out = {"zero_device_instances_omitted": removed, "dollar_chars_renamed": renamed,
           "source_cdl_sha256": sha(work / "source.cdl"), "cell_library_sha256": sha(cells)}
    if used:
        out["vt_cell_libraries_sha256"] = {vt: sha(vt_libs[vt]) for vt in used}
    return out


def do_lvs(a) -> dict:
    res = {"tool": "calibre", "checker": "calibre_asap7_r1p7", "platform": "asap7", "started_at": _now()}
    got, missing = apparatus("lvs")
    if missing:
        res.update(status="skipped", reason="asap7_calibre_apparatus_missing: " + ", ".join(missing),
                   missing=missing)
        return res
    gds, odb, work = Path(a.gds).resolve(), Path(a.odb).resolve(), Path(a.work).resolve()
    timeout = int(a.timeout)
    res.update(gds_path=str(gds), gds_sha256=sha(gds), odb_sha256=sha(odb), deck_path=got["deck"],
               deck_sha256=sha(got["deck"]), calibre_version=calibre_version(got["calibre"]),
               timeout_s=timeout, top=a.top)
    t0 = time.monotonic()
    work.mkdir(parents=True, exist_ok=True)
    if not odb.is_file():
        res.update(status="error", reason="no 6_final.odb for the source netlist: %s" % odb)
        return res
    try:
        res["inputs"] = {**prep_gds(got["klayout"], gds, work, a.top, "lvs"),
                         **write_source(got["openroad"], odb, Path(got["cells"]), work)}
    except Exception as exc:                                    # noqa: BLE001
        res.update(status="error", reason="prepare: %s" % exc)
        return res
    for stale in ("run.log",):
        (work / stale).unlink(missing_ok=True)
    (work / "run.svrf").write_text("\n".join([
        'LAYOUT PATH "%s"' % (work / "lvs.gds"), 'LAYOUT PRIMARY "%s"' % a.top, "LAYOUT SYSTEM GDSII",
        'SOURCE PATH "%s"' % (work / "source.cdl"), 'SOURCE PRIMARY "%s"' % a.top, "SOURCE SYSTEM SPICE",
        'INCLUDE "%s"' % got["deck"],
        'LVS POWER NAME "VDD" "VDD!" "vdd!"', 'LVS GROUND NAME "VSS" "VSS!" "vss!"',
        # write_cdl keeps hierarchical names such as u_core/_0134_; Calibre's SPICE reader treats '/' as a
        # separator by default, splitting one net into two pins. Parsing of the source only.
        "LVS SPICE SLASH IS SPACE NO",
        "LVS PROPERTY RESOLUTION MAXIMUM 65536"]) + "\n")
    turbo = os.environ.get("CALIBRE_LVS_TURBO", "4")
    r = calibre(["-lvs", "-hier", "-turbo", turbo, "run.svrf"], work, work / "run.log", timeout, calibre_env(),
                got["calibre"])
    text = (work / "run.log").read_text(errors="replace") if (work / "run.log").is_file() else ""
    m = re.search(r"LVS completed\. (CORRECT|INCORRECT)\.", text)
    if r["exit"] == 0 and m:
        status, reason = ("clean" if m.group(1) == "CORRECT" else "fail"), None
    elif r["licence_unavailable"]:
        status, reason = "skipped", "calibre_licence_unavailable"
    elif r["exit"] == 124:
        status, reason = "timeout", "lvs budget of %ds expired" % timeout
    else:
        status, reason = "error", "calibre -lvs gave no verdict (exit %s); see %s" % (r["exit"], work / "run.log")
    res.update(status=status, match=(status == "clean") if status in ("clean", "fail") else None,
               verdict=m.group(1) if (m and r["exit"] == 0) else None, exit_code=r["exit"],
               attempts=r["attempts"], waited_s=r["waited_s"], log_file=str(work / "run.log"),
               report_file=next((str(p) for p in sorted(work.glob("*.rep"))), None),
               wall_s=round(time.monotonic() - t0, 1), work_dir=str(work))
    if status == "fail":
        res["mismatch_class"] = "calibre_lvs_incorrect"
    if reason:
        res["reason"] = reason
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kind", choices=["drc", "lvs"])
    ap.add_argument("--gds", required=True)
    ap.add_argument("--odb")
    ap.add_argument("--top", required=True)
    ap.add_argument("--work", required=True, help="scratch directory for this check")
    ap.add_argument("--result", required=True, help="result JSON to write")
    ap.add_argument("--timeout", default="21600", help="seconds per Calibre run")
    ap.add_argument("--run-tag", default="")
    a = ap.parse_args(argv)
    if a.kind == "lvs" and not a.odb:
        ap.error("lvs needs --odb")
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    out = Path(a.result)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)          # a killed run must not leave the previous verdict in place
    try:
        res = do_drc(a) if a.kind == "drc" else do_lvs(a)
    except SystemExit:
        raise
    except Exception as exc:                                    # noqa: BLE001
        res = {"status": "failed" if a.kind == "drc" else "error", "reason": "runner: %s" % exc,
               "engine": "calibre", "tool": "calibre", "platform": "asap7"}
    res.update(run_tag=a.run_tag or None, ended_at=_now())
    if res.get("gds_sha256") and sha(a.gds) != res["gds_sha256"]:
        # the checker cannot rebuild anything: a changed layout means something else
        # rewrote the run mid-check and the verdict grades foreign bytes (RMD-P0-01)
        res.update(status="failed" if a.kind == "drc" else "error", reason="layout_changed_under_signoff")
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(res, indent=2) + "\n")
    os.replace(tmp, out)
    print("Calibre %s: %s%s" % (a.kind.upper(), res["status"],
                                " (%s)" % res["reason"] if res.get("reason") else ""))
    return 0 if res["status"] in ("clean", "violations", "fail", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
