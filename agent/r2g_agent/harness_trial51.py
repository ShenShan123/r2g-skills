"""Costed, reversible learning trial using Pipeline command and recovery paths."""
from __future__ import annotations
import json
from pathlib import Path
import tempfile
import time
from . import (harness_branch50 as branch, harness_forge as forge,
               harness_learning51 as learn, harness_physical as ph,
               harness_pipeline33 as native, harness_policy35 as policy,
               harness_probe36 as probe, harness_reuse33 as cache,
               harness_timing36 as timing)
from .rsi_evidence import check


def script(kit,prefix,program):
    return "\n".join(["cd [file dirname [file normalize [info script]]]", *prefix,
        "read_db db/4_cts.odb", "read_sdc db/4_cts.sdc", "source "+str(kit/"setRC.tcl"),
        "estimate_parasitics -placement", 'puts "BEFORE"', *probe.QUERY,
        forge.tcl(program), 'puts "AFTER"', *probe.QUERY, 'puts "FINISH"', "exit", ""])


def checkpoint(parent, top, files):
    return cache.context(top=top,stage="4_cts",sources=parent["rtl"],sdc=files["4_cts.sdc"],
            tools={"openroad":ph.TOOLS["binary"],"kit":timing.digest(probe.KIT)},
            options={"platform":"asap7","run":parent["run"]})


def measure(pipe,jid,name,path,parent,arm,deadline,*,probe_limit=90,extend_second=False):
    """Fresh database for every probe. All inputs and the bounded Tcl are sealed."""
    check(type(probe_limit) is int and 1<=probe_limit<=300, "unsafe individual probe cap")
    if extend_second:
        check(probe_limit==90 and list(arm['proposal']['programs'])[:2]==['m1_p1','m1_p50'],
              "wrong setup anchors for budget transfer")
    kit,binary,prefix=probe.toolchain()
    source=path/"backend"/parent["run"]/"results"
    probe.verify_corner(path,source.parent)
    top=json.loads((path/"metadata.json").read_bytes())["top"]
    ctx=checkpoint(parent,top,{"4_cts.sdc":cache.file_digest(source/"4_cts.sdc")})
    manifest=arm["manifest"]=cache.seal(source,ctx)
    identity=cache.digest(manifest)
    log=path/"agent_logs/repair.log"
    for key,prog in arm["proposal"]["programs"].items():
        if extend_second and 'm1_p50' in arm['probes'] and arm['probes']['m1_p50']['seconds']>=90:
            break
        text=forge.tcl(prog)
        policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL",branch.HOOK,hook=text)
        with tempfile.TemporaryDirectory(prefix="r2g-probe51-") as tmp:
            folder=Path(tmp)
            check(cache.restore(source,folder/"db",ctx,manifest,expected=identity)["hit"],
                  "cannot restore original CTS")
            payload=script(kit,prefix,prog)
            target=folder/"probe.tcl"
            target.write_text(payload)
            offset=log.stat().st_size if log.exists() else 0
            start=time.monotonic()
            limit=180. if extend_second and key=='m1_p50' else float(probe_limit)
            left=min(limit,deadline-start)
            check(left>1, "out of time for a fair probe")
            rc=pipe._sh(jid,name,"repair",[str(binary),"-threads","2","-no_init",
                           "-no_splash",str(target)],path,timeout=left)
            entry=dict(source=identity,program=timing.digest(text),rc=rc,
                       seconds=time.monotonic()-start,script=payload,
                       command_id=arm["commands"][-1]["key"])
            arm["probes"][key]=entry
            if rc==0:
                with log.open("rb") as f:
                    f.seek(offset)
                    block=f.read(8*1024**2+1)
                check(len(block)<=8*1024**2,"oversized probe log")
                full=block.decode(errors="replace")
                entry.update(timing.measure(full))
                entry["raw"]="\n".join(x for x in full.splitlines()
                    if x in ("BEFORE","AFTER","FINISH","R2G_ECO_BEGIN","R2G_ECO_END")
                    or x.startswith(("tns max ","tns min ","worst slack max ","worst slack min ")))+"\n"
                check(timing.measure(entry["raw"])==timing.measure(full),"invalid probe extraction")


def run(pipe, jid, name, path, parent, arm, *, family, wave, history, deadline):
    """Research-only. Worker owns the project exclusively."""
    native.site()
    native.check_environment()
    check(arm["name"] in ("ON","OFF") and (arm["name"]=="ON" or not history),
          "control history")
    check(native.observe(path)==parent and native._resume(path,parent,"light")=={"FROM_STAGE":"route"},
          "unavailable checkpoint")
    branch._signed(path,parent,125)
    ctx=arm["context"]=learn.context(family,wave,parent,history)
    arm["proposal"]=learn.propose(ctx)
    measure(pipe,jid,name,path,parent,arm,min(deadline,time.monotonic()+270))
    plan=arm["plan"]=learn.choose(ctx,arm["proposal"],arm["probes"])
    if not plan["selected"]:
        arm["skip"]=plan["reason"]
        return
    left=deadline-time.monotonic()
    check(left>1, "no route budget left")
    arm["program"]=arm["proposal"]["programs"][plan["selected"]]
    arm["branch_limit_s"]=left
    arm["result"]=branch.run(pipe,jid,name,path,parent,arm["program"],
        limit_s=left,keep=False,period_ps=125,screen=True)
