"""Host opt-in for the early area experiment; production delivery stays disabled.

The ordinary Pipeline measures a waited process plus its cleanup. This receipt
is distinct from a laboratory subreaper bill. Never infer the number or exit
status of adopted descendants from a Pipeline command.
"""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import time

from . import (harness_area86 as area, harness_audit52 as audit,
               harness_physical as ph, harness_stage83 as guards,
               rsi_evidence as ev)
from .rsi_evidence import check

HISTORY = "R2G_STRUCTURAL_AREA_HISTORY"
PIN = "R2G_STRUCTURAL_AREA_DIGEST"


def load(config):
    path=Path(config["history"])
    check(path.is_absolute() and path.resolve()==path and path.is_file()
          and path.stat().st_size <= 8*2**20 and ev.HEX.fullmatch(config["digest"]),
          "unbound area history")
    history=ph._json(ph._read(path))
    v=area.learn(history,config["digest"])
    if "version" in config:
        check(v["proof"]==config["version"], "changed area history")
    return v


def options(env,strategy,baseline):
    if not (HISTORY in env or PIN in env):
        return {}
    check(env.get("R2G_STRUCTURAL_MODE")=="shadow" and strategy=="fixed"
          and baseline==area.RULE["key"], "area experiment needs fixed A in shadow mode")
    config=dict(history=env.get(HISTORY,""),digest=env.get(PIN,""))
    config["version"]=load(config)["proof"]
    return dict(area92=config)


def _supported(v,family):
    key=re.sub("[^a-z0-9]","",family.casefold())
    return v["enabled"] and key and key not in {k for k,_ in v["support"]}


def prepare(ticket,worker,path,record):
    """Missing or ambiguous parent evidence leaves the ordinary flow unchanged."""
    config=ticket.controller.opts["area92"]
    v=load(config)
    family=ticket.request["context"]["family"]
    if not _supported(v,family):
        return worker,{}
    snap=ticket.parent
    folder=snap["run"]
    check(re.fullmatch(r"RUN_[0-9a-zA-Z_-]+",folder), "unsafe area parent")
    f=path/"backend"/folder/"flow.log"
    if not f.is_file() or f.resolve()!=f or not 0<f.stat().st_size<=128*2**20:
        return worker,{}
    raw=ph._read(f)
    if not area._prefix(BytesIO(raw),initial=False):
        return worker,{}
    trial=area.Trial(v,config["version"],ev.digest(snap),sha256(raw).hexdigest(),raw,family)
    trial.validate(snap)
    check(ticket.key==area.RULE["key"] and ticket.request["choice"]["source"]==trial.parent,
          "unrelated area subject")
    bound=guards.seal(schema="pipeline-area-92",ticket=ev.digest(ticket.request),
                      version=trial.expected,source=trial.source,family=family,parent=trial.parent)
    proxy=Worker(ticket,worker,path,bound)
    record["host92"]=bound
    return proxy,dict(preview86=trial)


class Worker:
    """Route all commands through the original budget, cancel and billing hooks."""
    def __init__(self,ticket,worker,path,bound):
        self.inner=worker
        self.controller=ticket.controller
        self.ident=ticket.request["id"]
        self.path=path
        self.pin=bound["proof"]
        state=self.controller.state
        self.out=state.parent/(state.name+".area92")/self.ident
        check(self.out.resolve()==self.out and not os.path.lexists(self.out),"stale preview")
        self.out.mkdir(mode=0o700,parents=True)

    @property
    def row(self):
        return {"calls":self.controller.commands(self.inner.jid,self.inner.name,self.ident)}

    def _sh(self,jid,top,stage,cmd,path,**opts):
        check(path==self.path and self.controller._ticket.get()==self.ident,
              "unbound pipeline ticket")
        if stage!="flow":
            return self.inner._sh(jid,top,stage,cmd,path,**opts)
        before=set((path/"backend").glob("RUN_*"))
        def bind():
            run,=set((path/"backend").glob("RUN_*"))-before
            log=run/"flow.log"
            check(run.resolve()==run and run.is_dir() and log.resolve()==log and
                  log.is_file() and 0<log.stat().st_size<=128*2**20,"missing host flow log")
            return dict(log=str(log),sha256=sha256(ph._read(log)).hexdigest())
        token=self.controller._preview92.set((self.ident,self.pin,time.time(),bind))
        try:
            return self.inner._sh(jid,top,stage,cmd,path,**opts)
        finally:
            self.controller._preview92.reset(token)


def charge(data,context,ticket):
    if context is None:
        return
    ident,pin,begin,bind=context
    data.update(host92=pin,begin=begin,end=time.time(),ticket92=ident)
    if data["rc"]==0 and data["complete"]:
        try:
            check(ident==ticket and data["stage"]=="flow","foreign charge")
            data.update(bind())
        except (OSError,ValueError,TypeError,KeyError):
            # The command still has a cost even when its evidence is unusable.
            data.update(complete=False,issues=["unbound area output"])


def completed(call,host,run):
    """Check one successful CTS or route command under the correct meter."""
    if host is None:
        return guards.command(call)=="completed"
    audit.sealed(host)
    check(set(call)=={"stage","command_id","cpu","complete","issues","seconds","rc",
                     "host92","begin","end","ticket92","log","sha256"}
          and call["host92"]==host["proof"] and call["stage"]=="flow"
          and call["complete"] is True and call["issues"]==[] and type(call["rc"]) is int
          and call["rc"]==0 and all(ev.number(call[k]) for k in ("cpu","seconds","begin","end"))
          and call["cpu"]>=0 and 0<call["seconds"]<=call["end"]-call["begin"]+.01
          and ev.HEX.fullmatch(call["sha256"]) and Path(call["log"]).is_absolute()
          and Path(call["log"]).parts[-3:]==("backend",run,"flow.log"),
          "incomplete host flow")
    return True


def verify(ctl,request,record,calls,saved):
    """Ordinary preview evidence must be backed by the original Pipeline journal."""
    host=record.get("host92")
    armed="area92" in ctl.opts
    if host is None:
        check(not any("host92" in c for c in calls)
              and not (armed and "split86" in record), "orphaned host charge")
        return
    check(armed and saved and saved==calls and ctl.opts["apply"] is False,
          "preview has no ordinary command journal")
    config=ctl.opts["area92"]
    family=request["context"]["family"]
    check(_supported(load(config),family) and host==guards.seal(schema="pipeline-area-92",
          ticket=ev.digest(request),version=config["version"],source=host["source"],
          family=family,parent=request["choice"]["source"]) and ev.HEX.fullmatch(host["source"])
          and record["split86"]==config["version"]
          and all(c.get("ticket92")==request["id"] and c.get("host92")==host["proof"]
                  for c in calls if c["stage"]=="flow"),"unbound area experiment")
    if "area86" in record:
        check(record["area86"]["parent_log"]==host["source"],"different parent flow log")

