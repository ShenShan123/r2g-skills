"""Propose, estimate and rank setup repairs on a copy of an ASAP7 CTS pair.

Only used by the explicit development worker. The real branch always goes
through TimingRepair.refine_signed and a fresh, full official signoff.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import time

from . import (harness_physical as ph, harness_policy35 as policy,
               harness_reuse33 as cache, harness_timing36 as timing,
               rsi_evidence as ev)

# The calibrated ASAP7 FF liberty set used by the development probes.
KIT = """9e3848d247f9bbc8d405ee55617af98797b6d5be9a1af02988ec5d59ca9dad99  lib/NLDM/asap7sc7p5t_AO_RVT_FF_nldm_211120.lib.gz
e0c65688e6067ee485b0693651298636ae9ef5a0512154bcd4b7c4914d1a0ac6  lib/NLDM/asap7sc7p5t_INVBUF_RVT_FF_nldm_220122.lib.gz
cc9651e9235bcd29bba0737b7ba7a8afddde7462df3ff48d3870c22d05c86fb3  lib/NLDM/asap7sc7p5t_OA_RVT_FF_nldm_211120.lib.gz
0c93d44fcc6a30182d71031997771ea3fc0d09235201e9252f71daf48a1c7a38  lib/NLDM/asap7sc7p5t_SIMPLE_RVT_FF_nldm_211120.lib.gz
d9b6e75c8720cdd450cff15178528502cc8df34c5ab6b0ffb53fc99d664b5302  lib/NLDM/asap7sc7p5t_SEQ_RVT_FF_nldm_220123.lib
57201ff6b8de69b78656845d4c1ab303ba32613900496bc319e8b3bdb419b7fb  setRC.tcl
689cdf3c4b11e59b1c476f24fbca1a766e46fefc5175494e6e7d9389e8584786  liberty_suppressions.tcl
"""
QUERY = ["report_tns -max -digits 5", "report_worst_slack -max -digits 5",
         "report_tns -min -digits 5", "report_worst_slack -min -digits 5"]


def toolchain():
    root = Path(os.environ["ORFS_ROOT"]).resolve(strict=True)
    kit = (root/"flow/platforms/asap7").resolve(strict=True)
    binary = (root/"tools/install/OpenROAD/bin/openroad").resolve(strict=True)
    ev.check(cache.file_digest(binary) == ph.TOOLS["binary"], "unverified OpenROAD")
    ev.check(re.fullmatch(r"/[A-Za-z0-9_/.-]+",str(kit)), "unsupported kit path")
    prefix = ["source " + str(kit/"liberty_suppressions.tcl")]
    for row in KIT.splitlines():
        sha, name = row.split("  ")
        ev.check(cache.file_digest(kit/name) == sha, "changed ASAP7 probe dependency")
        if name.startswith("lib/"):
            prefix.append("read_liberty " + str(kit/name))
    return kit, binary, prefix


def verify_corner(project, run):
    """Refuse to model a different library set with the calibrated FF probes."""
    expected = [line.split("  ")[1] for line in KIT.splitlines() if "  lib/" in line]
    for stage in ("4_1_cts", "6_report"):
        lines = ph._read(run / "logs" / (stage + ".log")).decode(errors="replace").splitlines()
        files = [line.strip().split() for line in lines if line.strip().startswith("read_liberty ")]
        ev.check(len(files) == len(expected) and all(
            len(cmd) == 2 and cmd[1].endswith("/asap7/" + name)
            for cmd, name in zip(files, expected)), "requires ASAP7 RVT FF NLDM")
    config = (project / "constraints/config.mk").read_text()
    for key in ("ASAP7_USE_VT", "LIB_FILES", "CORNER", "CORNERS", "LIB_MODEL"):
        ev.check(not os.environ.get(key) and not re.search(r"\b" + key + r"\s*[:+?]?=", config),
                 "external corner or library override")


def probe(worker, jid, name, project, parent, *, cutoff, include_sizing=False, include_pin_first=False,
          evolution=None, crossed=False):
    """Use the worker's cancellation, timeout and process-tree accounting."""
    from .harness_pipeline33 import site, check_environment
    site()
    check_environment()
    kit, binary, prefix = toolchain()
    source = project/"backend"/parent["run"]/"results"
    verify_corner(project, source.parent)
    top = json.loads((project/"metadata.json").read_bytes())["top"]
    context = cache.context(top=top, stage="4_cts", sources=parent["rtl"],
                            sdc=cache.file_digest(source/"4_cts.sdc"),
                            tools={"openroad":ph.TOOLS["binary"],"kit":timing.digest(KIT)},
                            options={"platform":"asap7","run":parent["run"]})
    manifest = cache.seal(source, context)
    identity = cache.digest(manifest)
    options = timing.programs(parent["metrics"])
    targets = {}
    if include_pin_first:
        from . import harness_closure37 as closure
        targets = closure.targeted(project, parent)
        options.update(targets)
    if crossed:
        from . import harness_mechanism42 as cross
        ev.check(include_pin_first and not include_sizing and evolution is None, "incompatible R42 probe")
        extra = cross.options(parent)
        if crossed == "fallback":
            extra = {k:v for k,v in extra.items() if k==cross.PREFIX+"A"}
        targets.update(extra)
        options.update(extra)
    incumbent = timing.incumbent(project)
    audit = {}
    if evolution is not None:
        from . import harness_rsi38 as rsi
        ev.check(include_pin_first and not include_sizing, "R38 requires the R37 probe controls")
        options, targets, audit = rsi.prepare(project, parent, evolution)
    trials, denied = {}, []
    logfile = project/"agent_logs/repair.log"
    for key, program in options.items():
        if crossed == "fallback" and key.startswith(cross.PREFIX):
            from .harness_revision42 import allow_fallback
            ordinary = timing.choose(parent["metrics"], {k:v for k,v in trials.items() if v["rc"]==0},
                                     incumbent=incumbent, targets=targets)
            if not allow_fallback(project, parent, dict(plan=ordinary,trials=trials,denied=denied),
                                  incumbent=incumbent):
                break
        if evolution is not None and key.startswith("path_v38_"):
            if rsi.stop_exploring(parent, trials, targets, evolution, incumbent):
                break
        if key in targets and key.endswith("_hold"):
            if (denied or not closure.hold_rescue(key, trials)
                    or any(t["rc"] != 0 for t in trials.values())):
                continue
            standalone = timing.choose(parent["metrics"], trials, incumbent=incumbent, targets=targets)
            if standalone["selection"] is not None:
                continue
        if key == "pin_first" and not include_pin_first:
            continue
        if key == "sizing" and not include_sizing:
            continue
        try:
            policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL", "rsi36.tcl", hook=program)
        except ValueError:
            denied.append(key)
            ev.check(key != incumbent, "policy does not authorize the installed control")
            continue
        if cutoff - time.time() < 5:
            break
        with tempfile.TemporaryDirectory(prefix="r2g-probe-") as folder:
            path = Path(folder)
            restored = cache.restore(source,path/"db",context,manifest,expected=identity)
            ev.check(restored["hit"], "cannot restore signed CTS checkpoint")
            script = path/"probe.tcl"
            text = "\n".join(["cd [file dirname [file normalize [info script]]]", *prefix,
                              "read_db db/4_cts.odb", "read_sdc db/4_cts.sdc",
                              "source "+str(kit/"setRC.tcl"), "estimate_parasitics -placement",
                              'puts "BEFORE"', *QUERY, program, 'puts "AFTER"', *QUERY,
                              'puts "FINISH"', "exit", ""])
            script.write_text(text)
            pos = logfile.stat().st_size if logfile.exists() else 0
            start = time.time()
            timeout = min(180, cutoff-start)
            if timeout < 1:
                break
            rc = worker._sh(jid,name,"repair",[str(binary),"-threads","2","-no_init",
                                                "-no_splash",str(script)], project, timeout=timeout)
            trial = dict(source=identity,program=timing.digest(program),rc=rc,seconds=time.time()-start)
            trials[key] = trial
            if rc == 0:
                with logfile.open("rb") as f:
                    f.seek(pos)
                    log = f.read(8*1024**2 + 1)
                ev.check(len(log) <= 8*1024**2, "oversized probe log")
                trial.update(timing.measure(log.decode(errors="replace")))
    ev.check(trials or not denied, "no authorized R36 timing programs")
    plan = timing.choose(parent["metrics"], {k:r for k,r in trials.items() if r["rc"] == 0},
                         incumbent=incumbent, targets=targets)
    receipt = dict(trials=trials,manifest=manifest,plan=plan,denied=denied)
    if evolution is not None:
        receipt["evolution"] = audit
    if crossed:
        receipt["cross42"] = cross.VERSION
        receipt["interaction42"] = cross.interaction(parent, receipt)
        if crossed=="fallback":
            receipt["fallback42"]=True
    return receipt
