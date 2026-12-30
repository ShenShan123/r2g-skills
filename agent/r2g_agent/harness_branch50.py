"""One paid, reversible, physically verified setup trial for Pipeline.

The caller owns the design slot. No shared environment is modified. A validation
win (accepted=True) is restored unless the caller requested an active use
(kept=True). Failure to restore is fatal, even for a shadow trial.
"""
from __future__ import annotations

from decimal import Decimal
import os
from pathlib import Path
import re
import time
import uuid

from . import (harness_forge as forge, harness_physical as ph,
               harness_pipeline33 as native, harness_policy35 as policy,
               harness_probe36 as probe, harness_reuse33 as cache,
               harness_timing36 as timing, rsi_evidence as ev)
from .rsi_evidence import check

HOOK = "rsi50.tcl"
DRC = "1929e51ea03ae87296483fce6aa5755ab54049dbca159927d916dc4373924765"
LVS = "3b5a5a3b07de5c46798ae4c820816742591001d96f0ab85e58a5a3d06476ad4b"

# Reuse the audited CTS checkpoint even when ORFS sees a freshly copied
# config.mk. The two -o targets are fixed and rechecked before every make.
_ANCHOR = r"""#!/bin/bash
set -euo pipefail
[[ "$PWD" == "$ORFS_ROOT/flow" && " $* " == *" FLOW_VARIANT=$RSI50_VARIANT "* ]]
case "${!#}" in clean_route|route|finish) ;; *) exit 24 ;; esac
cts="./results/asap7/$RSI50_TOP/$RSI50_VARIANT/4_cts"
printf '%s  %s\n' "$RSI50_ODB" "$cts.odb" "$RSI50_SDC" "$cts.sdc" | sha256sum --quiet -c -
exec /usr/bin/make -o "$cts.odb" -o "$cts.sdc" "$@"
"""


def _install(path, parent, program):
    steps = forge.validate(program)["steps"]
    check(len(steps) == 3 and steps[0][0] == "setup", "expected one bounded setup action")
    text = forge.tcl(program)
    hook = path/"constraints"/HOOK
    cfg = hook.parent/"config.mk"
    check(path.resolve() == path and hook.resolve() == hook and not os.path.lexists(hook)
          and re.fullmatch(r"/[A-Za-z0-9_./-]+", str(hook)), "unsafe or occupied hook")
    before = ph._read(cfg).decode()
    check("PRE_GLOBAL_ROUTE_TCL" not in before and "POST_GLOBAL_ROUTE_TCL" not in before
          and not os.environ.get("POST_GLOBAL_ROUTE_TCL"), "existing route edit")
    policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL", HOOK, hook=text)
    env = native._resume(path, parent, "light")
    check(env == {"FROM_STAGE": "route"}, "missing signed checkpoint")
    top = ph._json(ph._read(path/"metadata.json"))["top"]
    check(re.fullmatch("[A-Za-z0-9_]+", top) and re.fullmatch("[A-Za-z0-9_-]+", path.name),
          "unsupported project or top")
    results = path/"backend"/parent["run"]/"results"
    anchor = path/".rsi33"/("make50-"+uuid.uuid4().hex)
    with anchor.open("x") as f:
        f.write(_ANCHOR)
    anchor.chmod(0o700)
    env.update(R2G_ORFS_AUDIT_FILE=os.environ.get("R2G_ORFS_AUDIT_FILE") or
               str(path/"agent_logs/rsi50-orfs.jsonl"), R2G_ORFS_REAL_MAKE=str(anchor),
               RSI50_TOP=top, RSI50_VARIANT=path.name,
               RSI50_ODB=cache.file_digest(results/"4_cts.odb"),
               RSI50_SDC=cache.file_digest(results/"4_cts.sdc"))
    with hook.open("x") as f:
        f.write(text)
    installed = before + f"\nexport PRE_GLOBAL_ROUTE_TCL = {hook}\n"
    cfg.write_text(installed)
    return text, installed, env


def _clock_edges(folder, snap, report, period_ps):
    """Retain rise-edge receipts verbatim. For falling-only paths require the
    pinned single-clock write_sdc subset, not a period inferred from two times.
    """
    rise = sorted(set(map(float, re.findall(
        r"(?m)^\s*[-+0-9.]+\s+([-+0-9.]+)\s+clock core_clk \(rise edge\)", report))))
    if rise:
        return dict(edges_ps=rise)

    check(ev.number(period_ps) and 0 < period_ps <= 100000 and
          ev.HEX.fullmatch(snap["applied"]), "missing pinned falling clock")
    applied = ph._read(folder/"results/6_final.sdc", snap["applied"]).decode("ascii")
    # Do not source arbitrary Tcl to determine the clock. Only accept the
    # canonical flat file, including a single physical port and default waveform.
    check("\\" not in applied and "\r" not in applied, "unsupported SDC continuation")
    lines = [line for line in applied.split("\n") if line and not line.startswith("#")]
    check(len(lines) >= 3 and re.fullmatch(r"current_design [a-zA-Z_]\w*", lines[0]),
          "unsupported applied design")
    clock = re.fullmatch(r"create_clock -name core_clk -period ([0-9]+[.][0-9]{4}) "
                         r"\[get_ports \{([a-zA-Z_]\w*)\}\]", lines[1])
    check(clock and Decimal(clock[1]) == Decimal(str(period_ps)), "wrong applied clock")
    prop = "set_propagated_clock [get_clocks {core_clk}]"
    check(lines.count(prop) == 1 and all(line == prop or re.fullmatch(
        r"set_clock_uncertainty -(?:setup|hold) [0-9]+[.][0-9]{4} core_clk|"
        r"set_(?:input|output)_delay [0-9]+[.][0-9]{4} -clock \[get_clocks \{core_clk\}\] "
        r"-add_delay \[get_ports \{[a-zA-Z_]\w*(?:\[[0-9]+\])*\}\]", line)
        for line in lines[2:]), "unsupported or multiple clocks in applied SDC")

    half = Decimal(clock[1])/2
    actual = set()
    paths = []
    # Match within each path. Two unrelated hold paths are not a setup witness.
    for raw in report.splitlines():
        line = raw.strip()
        if line.startswith("Path Group:"):
            check(line == "Path Group: core_clk", "foreign clock group")
            paths.append([None, []])
        elif line.startswith("Path Type:"):
            check(paths and not paths[-1][0] and line in ("Path Type: min", "Path Type: max"),
                  "ambiguous path type")
            paths[-1][0] = line[-3:]
        elif re.search(r"\bclock\s+.*\b(?:rise|fall) edge\)", line):
            edge = re.fullmatch(r"([0-9]+[.][0-9]{2})\s+\1\s+clock core_clk \(fall edge\)", line)
            check(paths and paths[-1][0] and edge, "ambiguous falling edge")
            value = Decimal(edge[1])
            actual.add(float(value))
            paths[-1][1].append(value)
    check(any(kind == "max" for kind, _ in paths) and all(
        kind and len(times) == 2 and times[0] > 0 and
        abs(times[0]-half) <= Decimal(".005") and
        abs(times[1]-(3*half if kind == "max" else half)) <= Decimal(".005")
        for kind, times in paths), "falling paths disagree with applied clock")
    # edges_ps always refers to the core clock's rise grid. Preserve the
    # actual printed times separately for audit.
    return dict(edges_ps=[0., float(clock[1])], fall_edges_ps=sorted(actual),
                clock_port=clock[2], applied=snap["applied"])


def _signed(path, snap, period_ps):
    """Cross-check the live manifest, path report and raw individual decks."""
    check(native.observe(path) == snap, "stale physical snapshot")
    m = snap["metrics"]
    folder = path/"backend"/snap["run"]
    probe.verify_corner(path, folder)
    reports = path/"reports"
    manifest = ph._json(ph._read(reports/"signoff_manifest.json", m["report"]))
    link, clock = manifest["confirming_run"], manifest["constraint"]
    report_text = ph._read(folder/"reports_orfs/6_finish.rpt", snap["path_report"]).decode(errors="replace")
    evidence = _clock_edges(folder, snap, report_text, period_ps)
    edges = evidence["edges_ps"]
    check(edges and any(v > 0 for v in edges) and (period_ps is None or
          ev.number(period_ps) and period_ps > 0 and period_ps in edges)
          and not clock["relaxations"] and clock["sdc_sha256"] == snap["sdc"]
          and clock["final_timing_tier"] not in (None, "unconstrained")
          and clock["final_timing_wns"] == m["setup_wns"]
          and abs(m["setup_wns"]) < 1e30, "wrong or unconstrained clock")
    check(link["consensus"] is True and link["run_tag"] == snap["run"]
          and link["gds_sha256"] == m["gds"] and
          link["def_sha256"] == cache.file_digest(folder/"results/6_final.def"),
          "wrong confirming layout")

    def report(name, deck):
        bound = manifest["reports"][name]
        raw = ph._json(ph._read(reports/name, bound["sha256"]))
        check(raw["deck_sha256"] == deck and bound["run_tag"] == raw["run_tag"] == snap["run"]
              and raw["gds_sha256"] == m["gds"] and
              all(raw["provenance"][k] == link[k] for k in ("run_tag", "gds_sha256", "def_sha256"))
              and ev.number(raw["wall_s"]) and raw["wall_s"] >= 0, "wrong or unpriced deck")
        return raw

    drc = report("drc.json", DRC)
    lvs = report("lvs.json", LVS)
    check(lvs["tool"] == drc["engine"] == "calibre" and lvs["verdict"] == "CORRECT"
          and lvs["status"] == m["lvs"] == "clean" and lvs["mismatch_count"] == 0
          and drc["drc_mode"] == "full_signoff_flat" and drc["rules_expected"] == 334
          and drc["total_violations"] == m["drc_violations"]
          and {k:v["count"] for k,v in drc["categories"].items()} == m["drc_rules"],
          "invalid DRC/LVS evidence")
    skip = drc["slow_check_skipped_after_violations"]
    groups = {"A":333} if skip else {"A":333, "B":1}
    check(type(skip) is bool and (not skip or m["drc_violations"] > 0)
          and type(drc["rules_executed"]) is int and type(drc["rules_expected"]) is int
          and drc["rules_executed"] == sum(groups.values()) and set(drc["groups"]) == set(groups)
          and all(g["complete"] is True and type(g["exit"]) is int and g["exit"] == 0
                  and type(g["rules_executed"]) is int and g["rules_executed"] == groups[key]
                  and ev.number(g["wall_s"]) and g["wall_s"] >= 0
                  for key,g in drc["groups"].items()), "incomplete Calibre checks")
    return dict(run=snap["run"], report=m["report"], gds=m["gds"], rules=drc["rules_executed"],
                drc=m["drc_violations"], lvs=lvs["verdict"], **evidence,
                drc_s=drc["wall_s"], lvs_s=lvs["wall_s"])


def run(pipe, jid, name, path, parent, program, *, limit_s, keep=False, period_ps=None,
        keep_if_active=None, screen=False):
    """A signed win can still be superseded in flight. Check the live version
    immediately before keeping it. Never invoke that check for a shadow trial.
    """
    start = time.monotonic()
    path = Path(path)
    native.site()
    native.check_environment()
    check(ev.number(limit_s) and limit_s > 0 and type(keep) is bool and type(screen) is bool
          and (keep_if_active is None or callable(keep_if_active)), "invalid branch request")
    deadline = start + limit_s
    check(not (path/".rsi33").is_symlink() and not (path/"backend").is_symlink(),
          "unsafe recovery directory")
    m = parent["metrics"]
    ev.metrics(m)
    check(m["drc_violations"] == m["hold_tns"] == 0 and m["setup_tns"] < 0,
          "expected a physically clean setup case")
    receipt = dict(verified=False, accepted=False, kept=False, superseded=False, candidate=None,
                   gain=0., risks=[], error=None, parent=ev.digest(parent), stages=[])

    def invoke(command, env):
        left = deadline - time.monotonic()
        check(left > 0, "exhausted trial budget")
        then = time.monotonic()
        rc = pipe._sh(jid, name, "repair", ["bash", str(command), str(path), "asap7"],
                      path, env=env, timeout=left)
        receipt["stages"].append(dict(command=command.name, rc=rc, seconds=time.monotonic()-then))
        check(rc == 0 and time.monotonic() <= deadline, command.name+" failed or late")

    original = _signed(path, parent, period_ps)
    receipt["original"] = original
    before = set((path/"backend").glob("RUN_*"))
    with native.reversible(path) as accepted:
        try:
            text, config, env = _install(path, parent, program)
            receipt.update(hook=timing.digest(text), checkpoint=env["RSI50_ODB"],
                           checkpoint_sdc=env["RSI50_SDC"])
            native.isolate_signoff(path)
            invoke(native.signoff_scripts()/"flow/run_orfs.sh", env)
            new = set((path/"backend").glob("RUN_*")) - before
            check(len(new) == 1, "missing unique new route")
            folder, = new
            check(not folder.is_symlink(), "linked candidate")
            timing.verify_route(path, folder, parent, HOOK, text)
            if screen:
                # A negative proof only. Check the same constraints and unrounded
                # protection floors as the final signed decision. Still sign any
                # candidate which might win, even for a very small improvement.
                pre = native._screen_timing(folder, parent, parent)
                if not pre["risks"]:
                    pre["risks"] = timing.routed_risks(m, m, pre["observed"], min_gain=0.)
                receipt["timing_screen"] = pre
            if screen and pre["risks"]:
                pre["skipped_signoff"] = True
                receipt.update(risks=pre["risks"], screened=True)
            else:
                invoke(native.tools_dir()/"run_signoff.sh", {})
                candidate = native.observe(path)
                check(candidate["run"] == folder.name and
                      ph._read(path/"constraints/config.mk") == config.encode(), "changed trial")
                signed = _signed(path, candidate, period_ps)
                check(signed["edges_ps"] == original["edges_ps"], "clock changed")
                decision = native.decide(parent, parent, candidate)
                pipe._check_cancel(jid)
                pipe._check_design_budget(jid, name)
                check(time.monotonic() <= deadline, "trial expired")
                retain = keep and decision["accepted"]
                if retain and keep_if_active is not None:
                    receipt["superseded"] = keep_if_active() is not True
                    pipe._check_cancel(jid)
                    pipe._check_design_budget(jid, name)
                    check(time.monotonic() <= deadline, "trial expired during release check")
                receipt.update(decision, verified=True, candidate=candidate, signoff=signed,
                               kept=retain and not receipt["superseded"])
                if receipt["kept"]:
                    accepted.append(folder.name)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            receipt.update(error=repr(exc)[:300], risks=["unverified"])
    if not receipt["kept"] and native.observe(path) != parent:
        raise RuntimeError("RSI50 failed to restore the signed original")
    receipt["seconds"] = time.monotonic() - start
    return dict(receipt, proof=ev.digest(receipt))
