"""Bounded ASAP7 structural repair, shared by the worker and the development lab.

One attempt per invocation. A proposal selects a name. It cannot supply a
command, change constraints, waive a rule, authorize its own budget or keep a
shadow result. Only the owner can enable writeback.
"""
from __future__ import annotations
import os
from pathlib import Path
import re
import sys
import time

from . import (harness_audit52 as audit, harness_clock62 as clock62, harness_equivalence56 as lec,
               harness_portfolio52 as port, harness_probe36 as probe,
               pipeline, rsi_evidence as ev)
from .rsi_evidence import check

# These are *candidates*, not evidence of transfer. No retiming or clock multipliers.
SEEDS = ("ks_none0_map9_b1_c", "fa_none2_map9_b1_c", "ks_none2_map9_b1_c",
         "ks_none0_nf_b1_none")
LEARNED = ("ksB_dc22_nf_b1_c", "ksB_dc22_map9_b1_c", "fa_none2_nf_b1_c",
           "bk_dc21_map_b0_c")
STATIC = ("sk_speed", "sk_area", "hc_area", "ks_speed")
ACTIONS = STATIC + SEEDS + LEARNED
FATAL = (pipeline.StopUnconfirmed, pipeline.ShuttingDown, pipeline.DesignBudgetExpired, pipeline.Cancelled)
SYNTH = "786bd2222d9468eb4d696cb0a81236098a2c718a585de43fe6f7b169331d41dd"
BOUND = ("ABC_CLOCK_PERIOD_IN_PS", "SYNTH_SCRIPT", "ADDER_MAP_FILE", "SYNTH_OPERATIONS_ARGS",
         "SYNTH_ARGS", "ABC_SCRIPT", "R2G_ABC_SCRIPT", "R2G_ABC_INLINE", "ABC_DRIVER_CELL",
         "SYNTH_ADDITIONAL_ARGS", "SYNTH_ADDER_TYPE", "SYNTH_HIERARCHICAL")


def _allowed(key, lab65):
    if lab65 is True:
        from .harness_proposal65 import NOVEL
        return key in NOVEL
    return lab65 is False and key in ACTIONS


def program(key, *, lab65=False):
    check(_allowed(key, lab65), "unknown structural operation")
    adder = key.split("_")[0]
    opts = {"ABC_AREA": "1" if key.endswith("_area") else "0"}
    if adder != "fa":
        opts["ADDER_MAP_FILE"] = ""
    if adder in ("hc", "sk", "bk"):
        path = {"hc":"choices/han-carlson.v","sk":"choices/sklansky.v","bk":"techmap.v"}[adder]
        opts["SYNTH_OPERATIONS_ARGS"] = "-extra-map +/" + path
    if adder.endswith("B"):
        opts["SYNTH_ARGS"] = "-booth"
    if key in STATIC:
        return opts, None
    _, pre, mapper, buf, size = key.split("_")
    cmd = ["strash", "ifraig", "scorr"]
    if pre.startswith("dc2"):
        cmd += ["dc2", "dc2"]
    cmd.extend(["dch", "if -g -K 6 -C 8", "strash"] * int(pre[-1]))
    cmd += {"map":["dch","map"], "map9":["dch","map -B 0.9"],
            "nf":["&get -n","&dch -f","&nf","&put"]}[mapper]
    cmd += ["topo"]
    if buf == "b1":
        cmd += ["buffer -c"]
    if size == "c":
        cmd += ["upsize -c", "dnsize -c"]
    return opts, "+" + ";".join(x.replace(" ",",") for x in cmd + ["stime -p"])


def mirror(text):
    """Reclassify only the tip of pin B as an obstruction in the router view."""
    found = list(re.finditer(r"^MACRO XNOR2x1_ASAP7_75t_R\n.*?^END XNOR2x1_ASAP7_75t_R$",text,re.M|re.S))
    check(len(found)==1, "XNOR master mismatch")
    m = found[0]
    old = "RECT 0.018 0.027 0.036 0.236 ;"
    obs = "  OBS\n    LAYER M1 ;\n"
    check(m[0].count(old)==m[0].count(obs)==1, "XNOR geometry mismatch")
    new = m[0].replace(old,"RECT 0.018 0.027 0.036 0.198 ;").replace(
        obs, obs+"      RECT 0.018 0.198 0.036 0.236 ;\n")
    return text[:m.start()]+new+text[m.end():]


def build(path, parent, key, pins, *, lab65=False):
    check(path.resolve()==path and re.fullmatch(r"/[a-zA-Z0-9_/.-]+",str(path)), "workspace")
    opts, script = program(key, lab65=lab65)
    check(pins in (("both",) if lab65 else ("auto","xor","both")), "unknown pin mode")
    cfg = path/"constraints/config.mk"
    raw = port.ph._read(cfg).decode()
    check(not any(k in os.environ or re.search(r"\b"+k+r"\b",raw) for k in BOUND)
          and not os.getenv("ABC_AREA") and len(re.findall(r"\bABC_AREA\b",raw))==1
          and re.search(r"(?m)^export ABC_AREA = 1[ \t]*$", raw), "nonstandard synthesis baseline")
    assets = port.signoff_scripts().parent/"assets/platforms/asap7"
    for k,asset,sha in (("TECH_LEF","asap7_tech_asym.lef","c1cc22f0895272b4c0ffd914aec670f4916b38bffcaa9fbcf96155ca3b611e64"),
                        ("SC_LEF","asap7sc7p5t_R_side_safe_pin_window.lef","0a8f0f1e39717ffe97e8e64fe3f63a81b68bacf9d19acdfd342ab9416c490b0e")):
        f=assets/asset
        check(f.resolve()==f and port.cache.file_digest(f)==sha and
              re.findall(r"(?m)^(?:override )?export "+k+r"[ \t]*=[ \t]*(\S+)[ \t]*$",raw)==[str(f)]
              and len(re.findall(r"\b"+k+r"\b",raw))==1, "unverified baseline "+k)
    check(not re.search(r"\bSCRIPTS_DIR\b", raw), "scripts override")
    synth=Path(os.environ["ORFS_ROOT"])/"flow/scripts/synth.tcl"
    check(lec.sha(synth)==SYNTH and re.fullmatch(r"/[a-zA-Z0-9_./-]+",str(synth)),"untrusted synthesis")
    plan = port.targets(parent["metrics"])
    if plan["edits"]:
        text = port.materialize(raw, parent["metrics"])
    else:
        check(not any(os.getenv(k) or k in raw for k in ("PRE_GLOBAL_ROUTE_TCL","POST_GLOBAL_ROUTE_TCL",
              "CELL_PAD_IN_SITES_DETAIL_PLACEMENT","ASAP7_USE_VT","ADDITIONAL_LEFS")) and
              not any(os.getenv(k) for k in ("TECH_LEF","SC_LEF","R2G_REPAIR_ACTION_POLICY_FILE")),
              "unexpected physical override")
        text = raw
    files = {}
    if pins != "auto":
        src = port.signoff_scripts().parent/"assets/platforms/asap7/recipes"/port.XOR
        lef = port.ph._read(src,port.PIN[port.XOR]).decode()
        origin = str(port.signoff_scripts().parent/"assets/platforms/asap7/asap7sc7p5t_R_side_safe_pin_window.lef")
        check(re.findall(r"(?m)^export SC_LEF\s*=\s*(\S+)[ \t]*$",raw)==[origin]
              and len(re.findall(r"\bSC_LEF\b",raw))==1, "nonstandard router input")
        dst = src
        if pins == "both":
            dst = cfg.parent/"rsi55.lef"
            files[dst] = mirror(lef)
        # Remove the previous selection. A single final writer owns SC_LEF.
        text = re.sub(r"(?m)^export SC_LEF\s*=.*$", "", text)
        opts["SC_LEF"] = str(dst)
    hook = cfg.parent/"rsi55.tcl"
    opts["SYNTH_SCRIPT"] = str(hook)
    body = [f'if {{![info exists ::env({k})] || $::env({k}) ne {{{v}}}}} {{error "wrong {k}"}}'
            for k,v in opts.items() if k not in ("SYNTH_SCRIPT","SC_LEF")]
    if script:
        body.extend(["trace add variable ::abc_script write [list apply {{a b op} {",
                     "  set ::abc_script {"+script+"}", "}}]"])
    body += ["puts {R2G_STRUCTURAL "+key+"}", "source {"+str(synth)+"}"]
    files[hook] = "\n".join(body)+"\n"
    for f, content in files.items():
        with f.open("x") as fp:
            fp.write(content)
    text += "\n" + "".join(f"override export {k} := {v}\n" for k,v in opts.items())
    cfg.write_text(text)
    files[cfg] = text
    return {f:port.ph._sha(t.encode()) for f,t in files.items()}


def abc(run, ps, key=None, *, lab65=False):
    check(lab65 is False or (lab65 is True and key), "missing lab action")
    raw = port.ph._read(run/"logs/1_2_yosys.log").decode(errors="replace")
    cmd, = re.findall(r"^abc (.+)$",raw,re.M)
    clock, = re.findall(r"(?:^| )-D (\S+)",cmd)
    check(float(clock)==ps, "incorrect ABC target")
    if key:
        _, script = program(key, lab65=lab65)
        check(re.findall(r"(?m)^R2G_STRUCTURAL (\S+)$",raw)==[key], "synthesis marker mismatch")
        arg, = re.findall(r"(?:^| )-script (\S+)",cmd)
        if not script:
            check(arg.endswith("/abc_"+key.split("_")[-1]+".script"), "wrong ABC mode")
        else:
            check(arg==script, "wrong ABC program")
    return port.cache.file_digest(run/"results/1_2_yosys.v")


def prove(pipe, jid, name, path, runs, mapped, deadline):
    a, b = (f/"results/1_2_yosys.v" for f in runs)
    dest = runs[1]/"rsi56-proof.json"
    left = min(180., deadline-time.monotonic())
    check(left > 2 and not os.path.lexists(dest), "no proof budget or stale proof")
    rc = pipe._sh(jid,name,"equivalence56",[sys.executable,"-B",str(Path(lec.__file__).resolve()),
                  str(a),str(b),name,str(dest),str(left-1)],path,timeout=left)
    check(rc==0 and time.monotonic()<=deadline,"mapped proof unavailable")
    obj = port.ph._json(port.ph._read(dest))
    check(obj["method"]=="yosys-dff-cut-sat56" and obj["top"]==name and obj["yosys"]==lec.YOSYS
          and obj["status"]=="equivalent" and obj["kit"]==probe.timing.digest(probe.KIT)
          and obj["mapped"]==mapped==[lec.sha(a),lec.sha(b)], "unbound proof")
    return obj


def checked_signoff(pipe, jid, name, path, end, retries=0):
    """Optional instrumented lab retry. No retry on an unknown or unmetered failure."""
    for i in range(retries+1):
        start = time.monotonic()
        try:
            port.invoke(pipe,jid,name,path,end,"signoff")
            return
        except ValueError:
            if i>=retries or time.monotonic()>=end or not pipe.retry_auxiliary(start):
                raise
            port.native.isolate_signoff(path)


def execute(pipe, jid, name, path, *, key, pins, deadline, apply=False, retries=0, record=None,
            lab65=False, preview86=None):
    from . import harness_area86 as area
    r = record if record is not None else {}
    if preview86 is not None:
        check(type(preview86) is area.Trial and not lab65 and key==SEEDS[0] and pins=="both"
              and apply is False and "search" not in r, "area preview is shadow-only")
    r.update(key=key, pins=pins, applied=False, status="skipped")
    # The laboratory grammar is opt-in, shadow-only and outside the live menu.
    check(_allowed(key,lab65) and (not lab65 or (pins=="both" and apply is False
          and "search" not in r)), "invalid structural request")
    if lab65:
        r["lab65"] = True
    port.native.site()
    port.native.check_environment()
    check(type(apply) is bool and type(retries) is int and 0<=retries<=2
          and ev.number(deadline) and deadline>time.monotonic()+2, "invalid structural request")
    check(path.resolve()==path and not any((path/k).is_symlink() for k in
          ("backend",".rsi33","constraints","agent_logs")), "unsafe structural workspace")
    meta = port.ph._json(port.ph._read(path/"metadata.json"))
    check(meta["top"]==name and meta["platform"]=="asap7" and not meta.get("macros"),"unsupported design")
    probe.toolchain()
    s = Path(os.environ["ORFS_ROOT"])/"flow/scripts/synth.tcl"
    check(lec.sha(s)==SYNTH, "unverified synthesizer script")
    parent = port.native.observe(path)
    if "signoff64" in r:
        from .harness_signoff64 import KEYS
        authorization=r["signoff64"]
        check(authorization["source"]==ev.digest(parent) and authorization["key"]==key
              and key in KEYS and pins=="both" and not lab65, "physical decision does not bind this parent")
    if parent["metrics"]["setup_tns"] >= 0:
        return r
    period, = re.findall(rb"^set _per ([0-9]+(?:\.[0-9]+)?)\s*$",
                         port.ph._read(path/"constraints/constraint.sdc",parent["sdc"]),re.M)
    ps = float(period)
    base = path/"backend"/parent["run"]
    old = abc(base, ps)
    lec.preflight(port.ph._read(base/"results/1_2_yosys.v", old))
    trial = r.get("search")
    if trial is not None:
        # The search can authorize only the exact parent and netlist it
        # evaluated. Rebuilding the same recipe need not reproduce its output.
        chosen = trial["measurements"][-1]
        check(trial["reason"]=="hit" and trial["selected"]==key==chosen["key"]
              and trial["parent"]==ev.digest(parent) and trial["initial"]["mapped"]==old
              and not trial.get("mutating") and all(x["sdc"]==parent["sdc"] and x["period"]==ps
                 for x in (trial["initial"],chosen["observation"])), "unbound structural purchase")
    r.update(period=ps, source=ev.digest(parent), before=port.branch._signed(path,parent,ps))
    original_clock=clock62.validate(base,parent,r["before"],ps,name)
    r.update(status="running",original_clock=original_clock)
    before = set((path/"backend").glob("RUN_*"))
    with port.native.reversible(path) as keep:
        try:
            port.native.isolate_signoff(path)
            files = build(path,parent,key,pins,lab65=lab65)
            r["files"] = {f.name:v for f,v in files.items()}
            if preview86 is None:
                port.invoke(pipe,jid,name,path,deadline,"flow")
                run, = set((path/"backend").glob("RUN_*"))-before
            else:
                run=area.drive(preview86,pipe,jid,name,path,deadline,before,parent,ps,r)
            mapped = [old,abc(run,ps,key,lab65=lab65)]
            if trial is not None:
                check(mapped[1]==chosen["observation"]["mapped"], "selected mapping changed")
            screen = port.native._screen_timing(run,parent,parent)
            r.update(screen=screen,mapped=mapped)
            if screen["risks"]:
                r.update(status="screened", reasons=screen["risks"])
            else:
                r["equivalence"] = prove(pipe,jid,name,path,[base,run],mapped,deadline)
                checked_signoff(pipe,jid,name,path,deadline,retries)
                snap = port.native.observe(path)
                proof = port.branch._signed(path,snap,ps)
                r["candidate_clock"]=clock62.validate(run,snap,proof,ps,name)
                check(r["candidate_clock"]["clock_port"]==original_clock["clock_port"],
                      "different physical clock port")
                again = port.crosscheck(pipe,jid,name,path,snap,deadline)
                r.update(signed=proof,candidate=snap,audit=again)
                audit.signed(snap,proof,again,period_ps=ps)
                check(snap["run"]==run.name and proof["edges_ps"]==r["before"]["edges_ps"]
                      and all(snap["metrics"][k]==v for k,v in screen["observed"].items())
                      and snap["sta"]==screen["sta"] and mapped==[abc(base,ps),abc(run,ps,key,lab65=lab65)]
                      and all(port.cache.file_digest(f)==h for f,h in files.items())
                      and snap==port.native.observe(path),"candidate changed")
                decision = port.compare(parent,parent,snap)
                v = pipeline.signoff_verdict(path)
                check(not decision["accepted"] or v["dual_clean"], "unclean verdict")
                r.update(status="eligible" if decision["accepted"] else "rejected",signed=proof,
                         candidate=snap,audit=again,decision=decision,verdict=v)
                check(time.monotonic()<=deadline,"expired before delivery")
                if apply and decision["accepted"]:
                    if hasattr(pipe,"_check_cancel"):
                        pipe._check_cancel(jid)
                        pipe._check_design_budget(jid,name)
                    keep.append(True)
                    r["applied"] = True
        except area.Predicted:
            check(preview86 is not None and r["area86"]["stop"] is True,"unbound stop")
            r.update(status="forecast_stop")
        except FATAL:
            raise
        except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
            r.update(status="failed", error=str(exc)[:400])
    if not r["applied"]:
        check(port.native.observe(path)==parent and abc(base,ps)==old,"parent restoration failed")
    return r


def operator(environ):
    """Never infer a spending limit from the existence of a timing violation."""
    mode = environ.get("R2G_STRUCTURAL_MODE","off")
    if mode == "off":
        return None
    limit = environ.get("R2G_STRUCTURAL_SECONDS","")
    key = environ.get("R2G_STRUCTURAL_KEY","")
    if "R2G_STRUCTURAL_AREA_HISTORY" in environ or "R2G_STRUCTURAL_AREA_DIGEST" in environ:
        check(key=="control70","area experiment requires control70")
    pins = environ.get("R2G_STRUCTURAL_PINS","auto")
    combined = environ.get("R2G_RSI_MODE","off")=="auto"
    scope = environ.get("R2G_STRUCTURAL_SCOPE","standalone")
    check(mode in ("shadow","apply") and key in (*ACTIONS,"search58","signoff64","control70") and pins in ("auto","xor","both")
          and re.fullmatch(r"[1-9][0-9]{0,4}",limit) and 5<=int(limit)<=12000
          and scope==("registered_mixed" if combined else "standalone"),
          "invalid or overlapping structural owner")
    opts = dict(key=key, pins=pins, apply=mode=="apply", seconds=int(limit))
    if combined:
        opts["scope"]=scope
    if key=="control70":
        from .harness_control70 import options
        check(pins=="both", "controller requires paired pins")
        opts.update(options(environ))
    if key=="signoff64":
        from .harness_signoff64 import inputs
        check(not combined and pins=="both", "signoff64 requires standalone paired pins")
        path=Path(environ.get("R2G_STRUCTURAL_PROFILE",""))
        expected=environ.get("R2G_STRUCTURAL_DIGEST","")
        inputs(path,expected)
        opts.update(profile=str(path),expected=expected)
    if key=="search58":
        from .harness_probe58 import inputs
        method=environ.get("R2G_STRUCTURAL_STRATEGY","global")
        seconds=environ.get("R2G_STRUCTURAL_PROBE_SECONDS","")
        check(method in ("initial","global","nearest","reserve","thrift","thrift_fixed") and
              re.fullmatch(r"[1-9][0-9]{0,4}",seconds) and int(seconds)<int(limit),
              "invalid probe authorization")
        path=Path(environ.get("R2G_STRUCTURAL_PROFILE",""))
        expected=environ.get("R2G_STRUCTURAL_DIGEST","")
        limit=environ.get("R2G_STRUCTURAL_PROBE_LIMIT","3")
        check(limit in ("1","2","3"),"invalid search length")
        opts["limit"]=int(limit)
        inputs(path,expected)
        opts.update(profile=str(path),expected=expected,method=method,probe_s=int(seconds))
    return opts


class _DesignWorker:
    """Tools verify the RTL top. Accounting and cancellation follow the job row."""
    def __init__(self, pipe, jid, name, top, path):
        self.pipe, self.jid, self.name, self.top, self.path = pipe, jid, name, top, path

    def _sh(self, jid, top, stage, cmd, path, **opts):
        check((jid,top,path)==(self.jid,self.top,self.path),"wrong structural task")
        return self.pipe._sh(jid,self.name,stage,cmd,path,**opts)

    def _check_cancel(self,jid):
        check(jid==self.jid,"wrong job")
        return self.pipe._check_cancel(jid)

    def _check_design_budget(self,jid,top):
        check((jid,top)==(self.jid,self.top),"wrong design budget")
        return self.pipe._check_design_budget(jid,self.name)


def after_signoff(pipe, jid, name, path, verdict, options):
    """Refuse ambiguous state. A failed optional trial can only fall back after restoration."""
    r = dict(status="skipped",applied=False)
    start = time.monotonic()
    if options.get("scope")=="registered_mixed":
        runtime=getattr(pipe,"_rsi50",None)
        if runtime is None or not runtime.claim_mixed(pipe,jid,name,path,options):
            return verdict
    cutoff = pipe._check_design_budget(jid,name)
    seconds = options["seconds"]
    if cutoff is not None:
        seconds = min(seconds,cutoff-time.time())
    if seconds<=2:
        return verdict
    if not pipe.store.claim_structural55(jid,name,pipeline.OWNER,seconds):
        return verdict
    # Waiting for a concurrent DB writer consumes the same allowance.
    if time.monotonic()+2>=start+seconds:
        return verdict
    try:
        top = port.ph._json(port.ph._read(path/"metadata.json"))["top"]
        worker = pipe
        if top != name:
            row = pipe.store.design(jid,name)
            check(re.fullmatch(r"[A-Za-z_]\w*",top,re.ASCII) and row["detail"]["top"]==top
                  and Path(row["project"])==path, "unbound design alias")
            worker = _DesignWorker(pipe,jid,name,top,path)
            r.update(design=name,top=top)
        key = options["key"]
        if key=="control70":
            from .harness_control70 import ordinary
            ordinary(pipe,worker,jid,name,top,path,options,start+seconds,r)
            key=None
        if key=="signoff64":
            from .harness_signoff64 import select
            key=select(path,options,r)
        if key=="search58":
            from .harness_probe58 import select
            key = select(worker,jid,top,path,options,start+seconds,r)
        if key:
            execute(worker,jid,top,path,deadline=start+seconds,record=r,
                    key=key, pins=options["pins"], apply=options["apply"])
    except FATAL:
        raise
    except (OSError,KeyError,ValueError,RuntimeError,TypeError) as exc:
        # Preflight errors have no side effects. A restoration error is fatal.
        if r.get("status") != "skipped":
            raise
        r.update(error=str(exc)[:400])
    r["seconds"] = time.monotonic()-start
    pipe._check_design_budget(jid,name)
    current = r["verdict"] if r.get("applied") else verdict
    pipe.store.set_design(jid,name,detail={"structural55":r,"signoff":current})
    return current
