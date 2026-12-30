"""Shadow-only post-structural ECO for residual ASAP7 GATE.S.3.

The two edge coordinates are a *hypothesis* about one failure mechanism.
Match the observed markers exactly before spending on any continuation.
Do not edit GDS, change a deck, or deliver the intermediate layout.
"""
from __future__ import annotations
from pathlib import Path
import os
import re
import time
import uuid

from . import (harness_audit52 as audit, harness_clock62 as clock,
               harness_physical as ph, harness_portfolio52 as port,
               harness_finish72 as local, harness_structural55 as h,
               harness_timing36 as timing, pipeline, rsi_evidence as ev)
from .rsi_evidence import check

PITCH=54       # DEF units: nm. Calibre marker and end coordinates: tenths of nm.
HEIGHT=270
RULE="GATE.S.3"
HOOK="gate71.tcl"
TIES=frozenset(("TIELOx1_ASAP7_75t_R", "TIEHIx1_ASAP7_75t_R"))
LIMIT=5

def markers(raw,count):
    check(type(count) is int and 0<count<=LIMIT,"outside sparse gate scope")
    lines=raw.decode("ascii").splitlines()
    check(lines[0].split()[-1]=="10000" and lines.count(RULE)==1,"unexpected marker scale")
    k=lines.index(RULE)+1
    check(lines[k].split()[:2]==[str(count)]*2 and lines[k+1].startswith("Rule File Pathname:"),"wrong marker count")
    xs=[]
    for i in range(count):
        j=k+2+5*i
        check(lines[j].split()==["p",str(i+1),"4"],"unsupported marker")
        pts=[list(map(int,l.split())) for l in lines[j+1:j+5]]
        left,bottom=pts[0]
        right,top=pts[2]
        check(pts==[[left,bottom],[right,bottom],[right,top],[left,top]]
              and right-left==200 and top-bottom>=HEIGHT*10 and (left+100)%10==0,"non-column marker")
        xs.append((left+100)//10)
    check(len(set(xs))==count,"duplicate marker")
    return sorted(xs)

def faults(columns):
    return sorted(x for x,v in columns.items() if v not in
                  (columns.get(x-PITCH),columns.get(x+PITCH)))

def outline(def_text):
    check("UNITS DISTANCE MICRONS 1000 ;" in def_text,"unexpected DEF scale")
    rows=re.findall(r"(?m)^ROW \S+ \S+ (\d+) (\d+) \S+ DO (\d+) BY 1 STEP 54 0 ;",def_text)
    check(len(rows)>1 and len({(r[0],r[2]) for r in rows})==1,"irregular core")
    start=int(rows[0][0])
    end=start+int(rows[0][2])*PITCH
    ys=sorted(int(r[1]) for r in rows)
    check(ys==list(range(ys[0],ys[-1]+1,HEIGHT)),"irregular rows")
    edge={ys[0]:[],ys[-1]:[]}
    rx=re.compile(r"^\s*- (\S+) (\S+) .*?\+ (PLACED|FIXED) \( (\d+) (\d+) \) (\w+)\s*;")
    section=def_text.split("\nCOMPONENTS ",1)[1].split("\nEND COMPONENTS",1)[0]
    check(int(section.split()[0])==section.count("\n    - "),"unsupported component format")
    for line in section.splitlines()[1:]:
        m=rx.match(line)
        check(m is not None,"unsupported placement")
        inst,master,state,x,y,orient=m.groups()
        if int(y) in edge:
            edge[int(y)].append((int(x),master,inst,state,orient))
    for row in edge.values():
        row.sort()
        check(row and row[0][0]==start and all((x-start)%PITCH==0 and start<=x<end for x,*_ in row),
              "unfilled edge row")
    return start,end,edge

def options(columns,edge,end,marker):
    """Only move an adjacent tie cell into available filler sites."""
    for side,(y,row) in enumerate(sorted(edge.items())):
        normal=(y-5 if not side else y+HEIGHT+5)*10
        busy=set()
        spans=[]
        for j,(lo,master,inst,state,orient) in enumerate(row):
            hi=row[j+1][0] if j+1<len(row) else end
            check(hi>lo,"overlapping cells")
            sites=set(range(lo+27,hi,PITCH))
            if not master.startswith(("FILLER","DECAP")):
                busy.update(sites)
            if master in TIES and state=="PLACED" and orient in ("N","FS") and hi-lo==3*PITCH:
                spans.append((lo,master,inst,sites))
        for x,master,inst,sites in spans:
            if not re.fullmatch(r"[A-Za-z0-9_]+",inst) or min(abs(z-marker) for z in sites)>PITCH:continue
            old={columns[z][side] for z in sites}
            if len(old)!=1 or normal in old:continue
            for delta in (-1,1,-2,2,-3,3):
                dx=PITCH*delta
                target={z+dx for z in sites}
                if not target<=columns.keys() or (target-sites)&busy:continue
                if any(columns[z][side]!=normal for z in target-sites):continue
                c=dict(columns)
                for z in sites|target:
                    vv=list(columns[z]);vv[side]=next(iter(old)) if z in target else normal
                    c[z]=tuple(vv)
                yield dict(x=x,y=y,master=master,inst=inst,dx=dx,marker=marker),c

def plan(def_text, pairs, observed):
    start,end,edge=outline(def_text)
    cols={x//10:tuple(ys) for x,ys in pairs if x%10==0 and len(ys)==2}
    check(len(cols)==len(pairs) and sorted(cols)==list(range(start+27,end,PITCH)),"misaligned GDS")
    check(faults(cols)==observed,"geometry does not explain signed markers")
    moves=[]
    for x in observed:
        if x not in faults(cols):continue
        choices=[]
        for action,c in options(cols,edge,end,x):
            if any(abs(action["x"]-m["x"])<7*PITCH and action["y"]==m["y"] for m in moves):continue
            left=faults(c)
            if x not in left and set(left)<set(faults(cols)):
                choices.append((action,c))
        if not choices:return []
        a,cols=min(choices,key=lambda p:(len(faults(p[1])),abs(p[0]["dx"]),p[0]["y"],p[0]["x"]))
        moves.append(a)
    return moves if not faults(cols) else []


def program(actions,prior=None):
    check(0<len(actions)<=LIMIT and len({a["inst"] for a in actions})==len(actions),"wrong action count")
    lines=[]
    if prior is not None:
        check(re.fullmatch(r"/[A-Za-z0-9_./-]+/gap_close.tcl",prior),"unexpected route hook")
        lines.append("source {"+prior+"}")
    lines+=["puts {R2G_ECO_BEGIN gate71}","global_route -start_incremental"]
    for a in actions:
        x,y,dx=(a[k] for k in ("x","y","dx"))
        check(re.fullmatch(r"[A-Za-z0-9_]+",a["inst"]) and a["master"] in TIES and
              all(type(n) is int for n in (x,y,dx)) and 0<abs(dx)<=162 and dx%54==0 and x>0 and y>0,
              "untrusted gate edit")
        lines+=[
            "set i [[ord::get_db_block] findInst {"+a["inst"]+"}]",
            'if {$i eq "NULL" || [$i getPlacementStatus] ne "PLACED"} {error "immovable tie"}',
            'if {[[$i getMaster] getName] ne {'+a["master"]+'}} {error "wrong tie master"}',
            f'if {{[$i getLocation] ne {{{x} {y}}}}} {{error "tie location mismatch"}}',
            f"$i setLocation {x+dx} {y}",
            "puts {R71_MOVE "+a["inst"]+f" {x} {y} {dx}"+"}"]
    return "\n".join(lines+["check_placement -verbose","global_route -end_incremental",
                              "puts {R2G_ECO_END gate71}",""])

def _source(path,name,original,source):
    snap=source["candidate"]; ps=source["period"]
    check(source["status"]=="rejected" and source["decision"]==port.compare(original,original,snap)
          and source["source"]==ev.digest(original) and not source["decision"]["accepted"]
          and set(source["decision"]["risks"])<= {"drc","drc_rule"} and source["key"] in h.ACTIONS
          and source["pins"]=="both" and not source.get("lab65") and not source["screen"]["risks"]
          and set(source["files"])=={"config.mk","rsi55.tcl","rsi55.lef"},"unbound structural rejection")
    run=path/"backend"/snap["run"]
    for k,v in source["files"].items():ph._read(path/"constraints"/k,v)
    check(port.branch._signed(path,snap,ps)==source["signed"] and source["signed"]["edges_ps"]==source["before"]["edges_ps"]
          and clock.validate(run,snap,source["signed"],ps,name)==source["candidate_clock"]
          and port.native._screen_timing(run,original,original)==source["screen"],"invalid rejected evidence")
    audit.signed(snap,source["signed"],source["audit"],period_ps=ps)
    local._mapped(path,name,original,source)
    return run

def _install(path,name,snap,moves):
    cfg=path/"constraints/config.mk"
    raw=ph._read(cfg).decode()
    prior=None
    if "POST_GLOBAL_ROUTE_TCL" in raw:
        prior,=re.findall(r"(?m)^export POST_GLOBAL_ROUTE_TCL = (/\S+/gap_close\.tcl)$",raw)
        f=Path(prior)
        check(f.resolve()==f and port.cache.file_digest(f)==port.PIN[port.GAP] and
              raw.count("POST_GLOBAL_ROUTE_TCL")==1 and raw.count("export R2G_GAP_MODE = even")==1,
              "unapproved prior operation")
        raw=raw.replace("export POST_GLOBAL_ROUTE_TCL = "+prior+"\n","")
    check(not any(k in raw or os.environ.get(k) for k in ("PRE_GLOBAL_ROUTE_TCL","POST_GLOBAL_ROUTE_TCL",
          "PRE_DETAIL_ROUTE_TCL","POST_DETAIL_ROUTE_TCL","R2G_REPAIR_ACTION_POLICY_FILE")),"ambiguous routing hooks")
    text=program(moves,prior)
    hook=cfg.parent/HOOK
    check(not os.path.lexists(hook) and cfg.stat().st_nlink==1 and re.fullmatch("[A-Za-z0-9_-]+",path.name),"dirty target")
    env=port.native._resume(path,snap,"light")
    check(env=={"FROM_STAGE":"route"},"missing signed CTS")
    folder=path/"backend"/snap["run"]/"results"
    anchor=path/".rsi33"/("make71-"+uuid.uuid4().hex)
    with anchor.open("x") as f:f.write(port.branch._ANCHOR)
    anchor.chmod(0o700)
    env.update(R2G_ORFS_REAL_MAKE=str(anchor),RSI50_TOP=name,RSI50_VARIANT=path.name,
               R2G_ORFS_AUDIT_FILE=str(path/"agent_logs/finish71-orfs.jsonl"),
               RSI50_ODB=port.cache.file_digest(folder/"4_cts.odb"),
               RSI50_SDC=port.cache.file_digest(folder/"4_cts.sdc"))
    with hook.open("x") as f:f.write(text)
    installed=raw+"\nexport POST_GLOBAL_ROUTE_TCL = "+str(hook)+"\n"
    cfg.write_text(installed)
    return env,installed.encode(),text

def _execute(pipe,jid,name,path,original,source,end,retries,r):
    snap=source["candidate"]
    run=_source(path,name,original,source)
    marker=run/"drc/calibre/group_A/drc_results.db"
    xs=markers(ph._read(marker),snap["metrics"]["drc_violations"])
    target=path/"agent_logs"/("edge71-"+uuid.uuid4().hex+".json")
    layout=run/"results/6_final.gds"
    cmd=["/usr/bin/klayout","-b","-r",str(Path(__file__).with_name("harness_edges71.py").resolve())]
    left=min(120,end-time.monotonic())
    check(left>2 and not os.path.lexists(target),"late geometry")
    rc=pipe._sh(jid,name,"geom71",cmd,path,env={"R71_GDS":str(layout),"R71_EDGES":str(target)},timeout=left)
    check(rc==0 and time.monotonic()<end,"geometry extraction failed")
    edges=ph._json(ph._read(target))
    check(edges["gds"]==snap["metrics"]["gds"]==port.cache.file_digest(layout),"unbound geometry")
    moves=plan(ph._read(run/"results/6_final.def").decode(),edges["columns"],xs)
    r.update(markers=xs,marker_sha256=port.cache.file_digest(marker),edges=ev.digest(edges),plan=moves)
    if not moves:
        r.update(status="skipped",reason="unresolved columns")
        return
    before=set((path/"backend").glob("RUN_*"))
    old=port.cache.file_digest(run/"results/6_final.v")
    env,installed,hook=_install(path,name,snap,moves)
    r.update(config=ph._sha(installed),hook=ph._sha(hook.encode()))
    port.native.isolate_signoff(path)
    port.invoke(pipe,jid,name,path,end,"repair",env)
    child,=set((path/"backend").glob("RUN_*"))-before
    timing.verify_route(path,child,snap,HOOK,hook)
    log=ph._read(child/"flow.log").decode(errors="replace")
    check(re.findall(r"(?m)^R71_MOVE .*$",log)==[
          "R71_MOVE {inst} {x} {y} {dx}".format(**m) for m in moves],"physical edit mismatch")
    screen=port.native._screen_timing(child,original,original)
    r.update(screen=screen)
    if screen["risks"]:
        r.update(status="screened",reasons=screen["risks"])
        return
    check(port.cache.file_digest(child/"results/6_final.v")==old,"placement changed netlist")
    r["equivalence"]=dict(mapped=source["mapped"],proof=ev.digest(local._mapped(path,name,original,source)),
                          same_final_verilog=old)
    h.checked_signoff(pipe,jid,name,path,end,retries)
    candidate=port.native.observe(path)
    ps=source["period"]
    signed=port.branch._signed(path,candidate,ps)
    binding=clock.validate(child,candidate,signed,ps,name)
    again=port.crosscheck(pipe,jid,name,path,candidate,end)
    audit.signed(candidate,signed,again,period_ps=ps)
    check(signed["edges_ps"]==source["signed"]["edges_ps"] and
          binding["clock_port"]==source["candidate_clock"]["clock_port"] and
          screen["run"]==child.name==candidate["run"] and screen["sta"]==candidate["sta"] and
          all(candidate["metrics"][k]==v for k,v in screen["observed"].items()) and
          ph._read(path/"constraints/config.mk")==installed and
          all(ph._read(path/"constraints"/k,v) for k,v in source["files"].items() if k!="config.mk") and
          port.cache.file_digest(child/"results/6_final.v")==old==port.cache.file_digest(run/"results/6_final.v")
          and port.native.observe(path)==candidate,"unbound new layout")
    timing.verify_route(path,child,snap,HOOK,hook)
    # The residual-DRC snapshot was never eligible. Compare to the protected parent.
    decision=port.compare(original,original,candidate)
    verdict=pipeline.signoff_verdict(path)
    check(not decision["accepted"] or (verdict["dual_clean"] and signed["rules"]==334),"bad acceptance")
    r.update(status="eligible" if decision["accepted"] else "rejected",candidate=candidate,signed=signed,
             candidate_clock=binding,audit=again,decision=decision,verdict=verdict)

def finish(pipe,jid,name,path,*,original,source,deadline,retries=0,apply=False,record=None):
    """The caller restores the outer layout even when this shadow test wins."""
    port.native.site();port.native.check_environment()
    path=Path(path)
    check(apply is False and (record is None or type(record) is dict and not record)
          and type(retries) is int and 0<=retries<=2 and ev.number(deadline)
          and re.fullmatch(r"[a-zA-Z_]\w*",name) and re.fullmatch(r"/[a-zA-Z0-9_./-]+",str(path))
          and path.resolve()==path and not any((path/k).is_symlink() for k in local._FRESH),"invalid experiment")
    check(well_formed(path,name),"configuration mismatch")
    r={} if record is None else record
    start=time.monotonic()
    snap=source["candidate"]
    check(port.native.observe(path)==snap,"inactive source")
    m=snap["metrics"]
    r.update(status="skipped",applied=False,restored=False,source=ev.digest(source),original=ev.digest(original))
    if m["drc_rules"]=={RULE:m["drc_violations"]} and 0<m["drc_violations"]<=LIMIT and deadline>start+3:
        with port.native.reversible(path):
            try:
                _execute(pipe,jid,name,path,original,source,deadline,retries,r)
                check(time.monotonic()<=deadline,"over budget")
            except h.FATAL:raise
            except (OSError,ValueError,TypeError,IndexError,KeyError,RuntimeError) as exc:
                r.update(status="failed",error=repr(exc)[:400])
    check(port.native.observe(path)==snap,"failed restoration")
    r.update(restored=True,seconds=time.monotonic()-start)
    r["proof"]=ev.digest(r)
    return r

def well_formed(path,name):
    data=ph._json(ph._read(path/"metadata.json"))
    return data["top"]==name and data["platform"]=="asap7" and not data.get("macros")

