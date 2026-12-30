"""Spend a bounded slice on same-clock synthesis and ideal-wire sizing.

Probes can select at most one full physical trial. The observed ODB is
disposable. Only a new authorized physical run can ever replace a parent.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import tempfile
import time

from . import (harness_portfolio52 as port, harness_probe36 as probe,
               harness_structural55 as route, harness_search58 as search,
               rsi_evidence as ev)
from .rsi_evidence import check

BODY = """
set_dont_use {*x1p*_ASAP7* *xp*_ASAP7* SDF* ICG*}
proc snap {tag} {
  set area 0
  set n 0
  set blk [ord::get_db_block]
  foreach i [$blk getInsts] {
    set m [$i getMaster]
    incr n
    set area [expr {$area+[$m getHeight]*[$m getWidth]}]
  }
  puts "R2G_SNAP $tag [expr {[sta::worst_slack_cmd max]*1e12}] [expr {[sta::total_negative_slack_cmd max]*1e12}] $n [expr {$area/double([$blk getDbUnitsPerMicron]**2)}]"
  report_power -digits 6
}
snap before
repair_timing -setup -repair_tns 100 -skip_last_gasp -sequence "unbuffer,sizeup,swap,vt_swap"
snap after
puts R2G_DONE
exit
"""

SIZING = BODY.replace("puts R2G_DONE",
                      "write_db [file join [file dirname [info script]] sized.odb]\nputs R2G_DONE")

# OpenROAD writes to a private per-call file; replay never reads a shared tail.
CAPTURE = """import sys,subprocess
with open(sys.argv[1], 'xb') as log:
    print('R2G sizing probe', flush=True)
    sys.exit(subprocess.call(sys.argv[2:], stdout=log, stderr=subprocess.STDOUT))
"""


def inputs(path, expected):
    check(path.is_absolute() and path.resolve()==path and path.stat().st_size<=4*1024*1024,
          "invalid search profile path")
    profile=port.ph._json(port.ph._read(path))
    check(ev.digest(profile)==expected, "changed profile")
    return search.validate(profile)


def parse(text, period):
    check(ev.number(period) and period>0,"invalid probe period")
    lines=text.splitlines()
    check(lines.count("R2G_DONE")==1 and "[ERROR" not in text and "[WARNING STA-" not in text,
          "incomplete or unsafe timing probe")
    markers=re.findall(r"^(R2G_SNAP before |R2G_SNAP after |Total[ \t]|R2G_DONE$)",text,re.M)
    check([m.strip() for m in markers]==["R2G_SNAP before","Total","R2G_SNAP after","Total","R2G_DONE"],
          "misplaced power or timing samples")
    a,b = re.findall(r"^R2G_SNAP (\w+) (\S+) (\S+) (\d+) (\S+)$",text,re.M)
    p,q = re.findall(r"^Total[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)[ \t]+(\S+)",text,re.M)
    check((a[0],b[0])==("before","after") and text.index("R2G_SNAP after")<text.index("R2G_DONE"),
          "unordered timing samples")
    row=dict(status="ok",period=period)
    for (tag,ws,tn,n,area),power in zip((a,b),(p,q)):
        check(all(ev.number(float(x)) and float(x)>=0 for x in power),"invalid power component")
        m=dict(wns=float(ws),tns=float(tn),cells=int(n),area=float(area),
               leak=float(power[2]),power=float(power[3]))
        check(all(ev.number(x) for x in m.values()) and m["tns"]<=0 and m["wns"]<period
              and (m["wns"]<0)==(m["tns"]<0) and m["tns"]<=min(0,m["wns"])+.0001
              and m["leak"]<=m["power"] and min(m[k] for k in ("cells","area","leak","power"))>0, "invalid timing or PPA")
        row[tag]=m
    return row


def measure(pipe,jid,name,path,run,period,until,key=None):
    mapped=route.abc(run,period,key)
    route.lec.preflight(port.ph._read(run/"results/1_2_yosys.v", mapped))
    kit,binary,prefix=probe.toolchain()
    odb=run/"results/1_synth.odb"
    steps=[port.ph._json(x) for x in port.ph._read(run/"stage_artifact_manifest.jsonl").splitlines() if x.strip()]
    rec,=[s for s in steps if s["stage"]=="synth"]
    check(rec["run_tag"]==run.name and rec["design"]==name and rec["flow_variant"]==path.name
          and rec["status"]==0 and rec["artifact"]==odb.name and
          port.cache.file_digest(odb)==rec["sha256"],"unbound synthesis")
    sdc=path/"constraints/constraint.sdc"
    constraint=port.cache.file_digest(sdc)
    check(path.resolve()==path and re.fullmatch(r"/[a-zA-Z0-9_/.-]+",str(path))
          and re.fullmatch(r"RUN_[a-zA-Z0-9_.-]+",run.name),"unsafe timing path")
    libraries=list(prefix)
    prefix += [f"read_db {{{odb}}}",f"read_sdc {{{sdc}}}",f"source {{{kit/'setRC.tcl'}}}"]
    folder=path/"agent_logs"
    check(folder.resolve()==folder,"unexpected log path")
    folder.mkdir(exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix="probe58-",dir=folder))
    sized=work/"sized.odb"

    def run_tcl(code,script,log):
        script.write_bytes(code)
        left=until-time.monotonic()
        check(left>1,"no time for sizing")
        rc=pipe._sh(jid,name,"probe58",[sys.executable,"-I","-c",CAPTURE,str(log),str(binary),"-threads","1",
                    "-no_init","-no_splash","-exit",str(script)],path,timeout=left)
        check(rc==0 and time.monotonic()<=until and log.stat().st_size<8*1024**2 and
              port.ph._read(script)==code and
              constraint==port.cache.file_digest(sdc) and port.cache.file_digest(odb)==rec["sha256"] and
              mapped==route.abc(run,period,key),"changed or incomplete probe")
        return port.ph._read(log)

    expected=("\n".join(prefix)+SIZING).encode()
    raw=run_tcl(expected,work/"measure.tcl",work/"output.log")
    text=raw.decode(errors="replace")
    info=dict(mapped=mapped,odb=rec["sha256"],sdc=constraint,log=port.ph._sha(raw),
              script=port.ph._sha(expected))
    if zero_after(text):
        # A fresh OpenROAD process never calls repair_timing again. It must
        # recover the same timing within STA tolerance and exact cell count and area.
        db=port.cache.file_digest(sized)
        code="\n".join([*libraries,f"read_db {{{sized}}}",*prefix[-2:]])
        code+=BODY.split("snap before")[0]+"snap reopened\nputs R2G_REOPENED\nexit\n"
        fresh=run_tcl(code.encode(),work/"reopen.tcl",work/"reopen.log")
        check(port.cache.file_digest(sized)==db,"sized database changed")
        text=combine(text,fresh.decode(errors="replace"))
        info.update(reopened=dict(reason="zero_after",odb=db,script=port.ph._sha(code.encode()),
                                  log=port.ph._sha(fresh)))
    # These DBs are generated by this invocation, never a signed checkpoint.
    sized.unlink(missing_ok=True)
    return dict(parse(text,period),**info)


def zero_after(text):
    totals=re.findall(r"^Total[ \t]+.*$",text,re.M)
    return len(totals)==2 and len(totals[-1].split())>=5 and all(
        float(x)==0 for x in totals[-1].split()[1:5])


def combine(text, fresh):
    check(zero_after(text) and "[WARNING STA-" not in fresh and "[ERROR" not in fresh,
          "not a verified power refresh")
    frames=re.findall(r"^(R2G_SNAP .*|Total[ \t].*|R2G_REOPENED)$",fresh,re.M)
    after,=re.findall(r"^R2G_SNAP after (.*)$",text,re.M)
    check(len(frames)==3 and frames[0].startswith("R2G_SNAP reopened ") and
          frames[1].startswith("Total") and frames[2]=="R2G_REOPENED",
          "non-reproducible sized design")
    # Use the existing sign-off noise floor only for timing. Never turn a
    # violation into a pass, and never substitute the reloaded slack in scoring.
    before=after.split()
    current=frames[0].split()[2:]
    check(len(before)==len(current)==4 and before[2:]==current[2:],
          "changed cell count or area")
    for v,w in zip(map(float,before[:2]),map(float,current[:2])):
        check(ev.number(v) and ev.number(w) and (v<0)==(w<0) and
              abs(v-w)<=max(port.sta.ABS_PS,port.sta.REL*abs(v)),"changed timing on reload")
    check(float(current[1])<=0,"invalid reopened TNS")
    last=list(re.finditer(r"^Total[ \t]+.*$",text,re.M))[-1]
    return text[:last.start()]+frames[1]+text[last.end():]


def choose(pipe,jid,name,path,*,profile,method,pins,until,r,limit=3):
    """Produce a proposal. Missing PPA or incomplete trials cannot justify a route."""
    port.native.site()
    port.native.check_environment()
    search.validate(profile)
    if method=="initial":
        # A fixed-library comparison must not consult any learned skip
        # statistic, even when the operator supplies the same full profile.
        profile=dict(schema=profile["schema"],ranking=list(search.INITIAL),history={})
    check(path.resolve()==path and not any((path/k).is_symlink() for k in
          ("backend",".rsi33","constraints","agent_logs")), "unsafe probe workspace")
    parent=port.native.observe(path)
    if parent["metrics"]["setup_tns"]>=0:
        r["reason"]="no_setup"
        return
    meta=port.ph._json(port.ph._read(path/"metadata.json"))
    check(meta["top"]==name and meta["platform"]=="asap7" and not meta.get("macros"),"out of scope")
    period,=re.findall(rb"^set _per ([0-9]+(?:\.[0-9]+)?)\s*$",
                       port.ph._read(path/"constraints/constraint.sdc",parent["sdc"]),re.M)
    ps=float(period)
    base=path/"backend"/parent["run"]
    route.clock62.validate(base,parent,port.branch._signed(path,parent,ps),ps,name)
    r.update(profile=ev.digest(profile),method=method,parent=ev.digest(parent),measurements=[],choices=[])
    initial=measure(pipe,jid,name,path,base,ps,until)
    check(initial["sdc"]==parent["sdc"],"changed parent clock")
    r["initial"]=initial
    net=port.ph._read(base/"results/1_2_yosys.v",initial["mapped"])
    features=search.features(initial,net.decode(errors="replace"))
    picks=search.order(profile,features,method)
    r.update(picks=picks,features=features)
    scores=[]
    old=set((path/"backend").glob("RUN_*"))
    while True:
        d=search.next_trial(profile,picks,scores,limit=limit)
        r["choices"].append(d)
        if "key" not in d:
            r["reason"]=d["reason"]
            break
        key=d["key"]
        check(until-time.monotonic()>1,"search budget exhausted")
        r["mutating"]=True
        try:
            with port.native.reversible(path):
                port.native.isolate_signoff(path)
                route.build(path,parent,key,pins)
                port.invoke(pipe,jid,name,path,until,"flow",{"ORFS_STAGES":"synth"})
                run,=set((path/"backend").glob("RUN_*"))-old
                obs=measure(pipe,jid,name,path,run,ps,until,key)
                check(obs["sdc"]==parent["sdc"],"changed constraints")
                score=search.value(initial,obs)
                scores.append(score)
                r["measurements"].append(dict(key=key,score=score,observation=obs))
        except route.FATAL:
            raise
        except (ValueError,TypeError,KeyError,OSError,RuntimeError) as e:
            r["reason"]="incomplete"
            r["error"]=str(e)[:300]
        check(port.native.observe(path)==parent and set((path/"backend").glob("RUN_*"))==old,
              "search did not restore parent")
        r["mutating"]=False
        if r.get("error"):
            return
    if max(scores,default=0.)>=search.THRESHOLD and time.monotonic()<=until:
        r["selected"]=picks[scores.index(max(scores))]
        return r["selected"]


def select(pipe,jid,name,path,options,deadline,r):
    probe_record=r["search"]={}
    r.update(status="skipped",applied=False)
    try:
        history=inputs(Path(options["profile"]),options["expected"])
        return choose(pipe,jid,name,path,profile=history,method=options["method"],pins=options["pins"],
                      until=min(deadline,time.monotonic()+options["probe_s"]),r=probe_record,
                      limit=options.get("limit",3))
    except route.FATAL:
        raise
    except (ValueError,KeyError,TypeError,RuntimeError,OSError) as e:
        if probe_record.get("mutating"):
            r["status"]="unrestored"
            raise
        probe_record.update(reason="invalid_measurement",error=str(e)[:300])
