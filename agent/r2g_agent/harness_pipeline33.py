"""Opt-in development path. A physical improvement is not timing closure."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import time
import uuid

from . import (harness_diagnosis33 as diagnostic, harness_policy35 as policy,
               harness_timing36 as timing,
               harness_intake32 as intake, harness_joint as joint,
               harness_physical as ph, harness_reuse33 as cache,
               pipeline, rsi_evidence as ev)
from .paths import signoff_scripts, tools_dir

CAP = 240
RESTART = {"light":("route","4_cts"),"place":("place","2_floorplan"),"cts":("cts","3_place")}
FLAGS = {"place":"ENABLE_PLACE_REPAIR_TIMING = 1", "cts":"SETUP_SLACK_MARGIN = 1"}
EVIDENCE = "rsi33"


def site():
    ev.check(socket.gethostname().split(".",1)[0]=="memlab-gpu","physical execution requires 203")


def check_environment():
    # Stage selection belongs to the verified worker, never to its parent shell.
    ev.check(not any(os.environ.get(k) for k in ("FROM_STAGE", "ORFS_STAGES",
             "R2G_DEF", "R2G_SPEF", "R2G_ODB", "PRE_GLOBAL_ROUTE_TCL"))
             and os.environ.get("R2G_SIGNOFF_GATE", "enforce") in ("strict", "enforce"),
             "external stage or dataset overrides are not allowed")


def bound_spef(path, run):
    """The graph consumes project RCX, not the pre-signoff ORFS SPEF."""
    live = path/"rcx/6_final.spef"
    archived = path/"backend"/run/"rcx/6_final.spef"
    digest = cache.file_digest(live)
    ev.check(live.stat().st_size and cache.file_digest(archived)==digest,
             "parasitics belong to a different run")
    return digest


def observe(path):
    snap = intake._snapshot(path,"asap7")
    tag = snap["run"]
    ev.check(re.fullmatch(r"RUN_[\w.-]+",tag),"invalid run")
    folder = path/"backend"/tag
    ev.check(not folder.is_symlink() and cache.file_digest(folder/"results/6_final.gds")==snap["gds"],
             "signoff does not identify the current layout")
    pointer=ph._json(ph._read(path/"backend/.r2g_signoff_run"))
    ev.check(pointer["run_tag"]==tag and pointer["gds_sha256"]==snap["gds"]
             and Path(pointer["run_dir"]).resolve()==folder.resolve()
             and pointer["def_sha256"]==cache.file_digest(folder/"results/6_final.def"),
             "stale signoff pointer")
    man=ph._json(ph._read(path/"reports/signoff_manifest.json",snap["manifest"]))
    problems=[k for k in man["strict_missing"] if not k.startswith(("timing:", "constraint:", "drc:"))]
    ev.check(not problems,"invalid physical or task evidence")
    sta = ph._json(ph._read(folder/"logs/6_report.json"),sta=True)
    geometry = {k:sta["finish__design__"+k+"__area"] for k in ("core","die")}
    raw = snap["metrics"]
    sign = {"drc_results":raw["drc_violations"],"drc_violations":raw["drc_rules"]}
    metrics = ph._metrics(sta,sign,{"6_final.gds":snap["gds"],"proof/signoff.json":snap["manifest"]},
                          {"ppa":geometry})
    ev.check(all(metrics[k]==raw[k] for k in ("setup_tns","hold_tns")) and snap["time_unit_ns"]==.001,
             "inconsistent STA report or time unit")
    report = ph._read(folder/"reports_orfs/6_finish.rpt")
    rtl = {str(f.relative_to(path)):cache.file_digest(f) for f in (path/"rtl").rglob("*") if f.is_file()}
    ev.check(bool(rtl),"missing RTL")
    return dict(run=tag,metrics=metrics,geometry=geometry,sdc=snap["sdc"],rtl=rtl,spef=bound_spef(path,tag),
                applied=cache.file_digest(folder/"results/6_final.sdc"),diagnosis=diagnostic.diagnose(report.decode(errors="replace")),
                sta=cache.file_digest(folder/"logs/6_report.json"),path_report=ph._sha(report),
                strict=snap["strict_clean"])


def decide(base,current,candidate):
    ev.check(all(base[k]==current[k]==candidate[k] for k in ("geometry","sdc","applied","rtl")),
             "source, constraints or floorplan changed")
    ev.check(candidate["run"] not in (base["run"],current["run"]),"stale run")
    return joint.compare(base["metrics"],current["metrics"],candidate["metrics"])


def plan(snapshot,remaining):
    m = snapshot["metrics"]
    ev.check(ev.number(remaining) and remaining>=0,"invalid budget")
    if m["drc_violations"]:
        return None,"physical_first"
    if m["hold_tns"]<0:
        return None,"hold_requires_review"
    if m["setup_tns"]==0:
        return None,"clean"
    if remaining<CAP:
        return None,"budget"
    diagnosis = snapshot["diagnosis"]
    if diagnosis["mechanism"]=="hold_risk" or diagnosis["evidence"].get("invalid"):
        return None,"path_review"
    # One bounded, reversible trial. An uncertain root cause never triggers resynthesis.
    action = diagnosis["recommendation"]["action"] or "light"
    ev.check(action in (*RESTART,"speed"),"unsupported repair")
    return action,diagnosis["mechanism"]


@contextmanager
def reversible(path):
    """Keep archived parent runs immutable and quarantine new ones on rejection."""
    saved = path/".rsi33"/uuid.uuid4().hex
    saved.mkdir(parents=True,mode=0o700)
    pointer=path/"backend/.r2g_signoff_run"
    if os.path.lexists(pointer):
        (saved/"pointer").write_bytes(ph._read(pointer))
    before = {p.name for p in (path/"backend").glob("RUN_*")}
    shared = ("constraints","reports","rcx","drc","lvs")
    for name in shared:
        ev.check(not (path/name).is_symlink(),"shared directory is a symlink")
        if name in ("constraints","reports") or (path/name).exists():
            shutil.copytree(path/name,saved/name,symlinks=True)
    accepted = []
    can_restore = True
    try:
        yield accepted
    except pipeline.StopUnconfirmed:
        # Do not change any paths under a process which might still be writing.
        can_restore = False
        raise
    finally:
        if can_restore and not accepted:
            if (saved/"pointer").exists():
                (saved/"pointer").replace(pointer)
            else:
                pointer.unlink(missing_ok=True)
            for p in (path/"backend").glob("RUN_*"):
                if p.name not in before:
                    p.rename(saved/p.name)
            for name in shared:
                if os.path.lexists(path/name):
                    (path/name).rename(saved/("rejected-"+name))
                if (saved/name).exists():
                    (saved/name).rename(path/name)


def isolate_signoff(path):
    # run_signoff.sh regards any prior clean verdict as a cache hit. A new
    # physical trial must not inherit that verdict or its run selection.
    archive=path/".rsi33"/uuid.uuid4().hex
    archive.mkdir(parents=True,mode=0o700)
    (path/"reports").rename(archive/"previous-reports")
    (path/"reports").mkdir(mode=0o700)
    for name in ("drc","lvs","rcx"):
        if (path/name).exists():
            (path/name).rename(archive/("previous-"+name))
    pointer=path/"backend/.r2g_signoff_run"
    if pointer.exists():
        pointer.rename(archive/"previous-pointer")


def configure(path,action,diagnosis):
    cfg = path/"constraints/config.mk"
    text = cfg.read_text()
    if action=="speed":
        policy.require_timing_edit("ABC_AREA","0")
        ev.check(text.count("export ABC_AREA = 1\n")==1,"different synthesis configuration")
        text=text.replace("export ABC_AREA = 1\n","export ABC_AREA = 0\n")
    elif action=="light":
        # In the paired development cohort an extra repair_design pre-pass
        # edited no nets. repair_timing can still insert buffers on its own.
        program = policy.light_program()
        script = path/"constraints/rsi33.tcl"
        ev.check(not script.exists() and not script.is_symlink() and "PRE_GLOBAL_ROUTE_TCL" not in text,
                 "an existing route hook must not be replaced")
        policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL",script.name,hook=program)
        with script.open("x") as f:
            f.write(program)
        text+="\nexport PRE_GLOBAL_ROUTE_TCL = "+str(script)+"\n"
    else:
        policy.require_timing_edit(*FLAGS[action].split(" = "))
        text+="\nexport "+FLAGS[action]+"\n"
    cfg.write_text(text)


def _resume(path,cur,action):
    if action not in RESTART:
        return {}
    stage,checkpoint=RESTART[action]
    # The ORFS wrapper independently checks parent run and all reused stages
    # against its stage manifest. The SDC must also match before it can resume.
    top=json.loads((path/"metadata.json").read_bytes())["top"]
    lookup=Path(os.environ["ORFS_ROOT"])/"flow/results/asap7"/top/path.name
    parent=path/"backend"/cur["run"]/"results"
    if all((lookup/(checkpoint+ext)).is_file() and (parent/(checkpoint+ext)).is_file() and
           cache.file_digest(lookup/(checkpoint+ext))==cache.file_digest(parent/(checkpoint+ext))
           for ext in (".odb",".sdc")):
        return {"FROM_STAGE":stage}
    return {}


def _timing_cost(path, current, *, signoff_only=False):
    """Use measured parent work to avoid buying an obviously over-budget trial."""
    parent=path/"backend"/current["run"]
    try:
        drc=ph._json(ph._read(parent/"drc/drc_result.json"))
        if (drc.get("gds_sha256")!=current["metrics"]["gds"] or drc.get("rules_executed")!=334
                or drc.get("total_violations")!=0):
            return None
        times={k:v["wall_s"] for k,v in drc["groups"].items() if v["complete"]}
        for line in ph._read(parent/"stage_log.jsonl").splitlines():
            stage=json.loads(line)
            if stage["stage"] in ("route","finish") and stage["status"]==0:
                times[stage["stage"]]=stage["elapsed_s"]
        if (parent/"lvs/calibre_lvs_result.json").is_file():
            lvs=ph._json(ph._read(parent/"lvs/calibre_lvs_result.json"))
            if lvs.get("gds_sha256")==current["metrics"]["gds"] and lvs.get("verdict")=="CORRECT":
                times["lvs"]=lvs["wall_s"]
        if signoff_only:
            if not {"A", "B", "lvs"} <= times.keys():
                return None
            times = {k: times[k] for k in ("A", "B", "lvs")}
        if (signoff_only or {"A","B","route","finish"}<=times.keys()) and all(ev.number(v) and v>=0 for v in times.values()):
            return round(sum(times.values()),2)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        pass
    return None


def _screen_timing(run,original,protected):
    """A failed STA or PPA gate can reject a trial, never accept it without Calibre."""
    report=run/"logs/6_report.json"
    raw=ph._read(report)
    sta=ph._json(raw,sta=True)
    obs={"area":sta["finish__design__instance__area__stdcell"],
         "power":sta["finish__power__total"], "leakage":sta["finish__power__leakage__total"]}
    for phase in ("setup","hold"):
        obs[phase+"_tns"]=sta["finish__timing__"+phase+"__tns"]
        obs[phase+"_wns"]=sta["finish__timing__"+phase+"__ws"]
        obs[phase+"_violating_endpoints"]=sta["finish__timing__drv__"+phase+"_violation_count"]
    ev.check(all(ev.number(v) for v in obs.values()) and sta["finish__flow__errors__count"]==0
             and all(obs[k]>0 for k in ("area","power","leakage"))
             and cache.file_digest(run/"results/6_final.sdc")==original["applied"]
             and all(sta["finish__design__"+k+"__area"]==original["geometry"][k] for k in ("core","die")),
             "invalid pre-signoff timing evidence")
    risks=sorted(set(joint.timing_risks(original["metrics"],obs)+joint.timing_risks(protected["metrics"],obs)))
    return dict(run=run.name,sta=ph._sha(raw),observed=obs,risks=risks)


class TimingRepair:
    """Opt in by selecting TimingPipeline. No changes to existing job defaults."""

    worker_policy = "rsi-timing-33"
    explore_setup = False
    cross42 = False
    close_residual = False
    evolution = None
    min_gain_pct_per_hour = 0.

    def _run_design_inner(self,jid,name,src,top,pdir,platform,output="graph"):
        site()
        check_environment()
        job=self.store.job(jid)
        ev.check(platform=="asap7" and job["spec"].get("worker_policy")==self.worker_policy
                 and job["spec"].get("output")==output and job["spec"].get("platform")==platform,
                 "wrong platform or recovery mode")
        self.store.set_design(jid,name,detail={EVIDENCE:None,"delivery33":None})
        return super()._run_design_inner(jid,name,src,top,pdir,platform,output)

    def _branch(self,jid,name,path,original,current,protected,action,out,*,refinement=None,limit=None):
        clock=time.monotonic()
        cap=CAP if limit is None else limit
        ev.check(ev.number(cap) and cap>0,"invalid branch limit")
        env=_resume(path,current,action)
        if refinement is not None or out.get("reason")=="reuse_repaired_cts":
            ev.check(env.get("FROM_STAGE")=="route","checkpoint changed after planning")
        out["resume"]=env.get("FROM_STAGE")
        if refinement and refinement.startswith("path_v47_"):
            from .harness_rescue47 import authorize
            ev.check(self.close_residual and original == protected == current and
                     getattr(self,"rescue47",False), "extra branch requires the development worker")
            authorize(path,current,out,refinement)
        previous=set((path/"backend").glob("RUN_*"))
        isolate_signoff(path)
        if refinement is None:
            configure(path,action,current["diagnosis"])
        else:
            ev.check(action=="light" and protected==current,"expected signed route parent")
            if refinement == "pin_first" or refinement.startswith("path_"):
                ev.check(self.close_residual, "local setup search disabled")
            if refinement.startswith("path_v42_"):
                ev.check(self.cross42 and timing.recheck(path,current,out["cts_trials"],crossed=self.cross42)["selection"]
                         == refinement,"unbound R42 refinement")
            if refinement.startswith("path_v38_"):
                ev.check(self.evolution is not None and
                         timing.recheck(path, current, out["cts_trials"], evolution=self.evolution)["selection"]
                         == refinement, "unbound R38 refinement")
            if refinement == "residual":
                from . import harness_closure37 as closure
                ev.check(self.close_residual, "residual closure disabled")
                closure.install(path, current, out["route_feedback"])
            else:
                timing.install(path,current["metrics"],refinement,parent=current)
        left=cap-(time.monotonic()-clock)
        ev.check(left>0,"preparation timeout")
        rc=self._sh(jid,name,"repair",["bash",str(signoff_scripts()/"flow/run_orfs.sh"),str(path),"asap7"],
                    path,env=env,timeout=left)
        ev.check(rc==0,"implementation failed")
        created=set((path/"backend").glob("RUN_*"))-previous
        ev.check(len(created)==1,"no unique new implementation")
        run=created.pop()
        ev.check(not run.is_symlink(),"invalid implementation path")
        if refinement and refinement.startswith("path_v47_"):
            from .harness_rescue47 import verify_stages
            out["stages47"]=verify_stages(ph._read(run/"flow.log").decode(errors="replace"))
            # Screened trials also need valid lineage before becoming feedback.
            timing.route_evidence(path,run,current,refinement)
        if refinement is not None or (run/"logs/6_report.json").exists():
            out["timing_screen"]=_screen_timing(run,original,protected)
            screen=out["timing_screen"]
            if not screen["risks"]:
                screen["risks"]=timing.routed_risks(
                    original["metrics"],protected["metrics"],screen["observed"],
                    min_gain=timing.FLOOR if refinement is not None else 0)
            if out["timing_screen"]["risks"]:
                out["timing_screen"]["skipped_signoff"]=True
                return {"accepted":False,"risks":out["timing_screen"]["risks"],"score":None,
                        "gain":0.,"closed":False,"screened":True}
        if refinement is not None:
            from .harness_probe36 import verify_corner
            if refinement == "residual":
                closure.verify(path, run, current, out["route_feedback"])
            else:
                timing.route_evidence(path,run,current,refinement)
            verify_corner(path,run)
            cost = _timing_cost(path,current,signoff_only=True)
            out["estimated_signoff_s"] = cost
            if not cost or cap - (time.monotonic()-clock) < 1.1 * cost:
                screen["risks"] = ["insufficient_signoff_budget"]
            else:
                value = timing.signoff_value(current["metrics"],screen["observed"],
                                             cost,self.min_gain_pct_per_hour)
                out["signoff_value"] = value
                if not value["worthwhile"]:
                    screen["risks"] = ["low_gain_per_signoff_hour"]
            if screen["risks"]:
                screen["skipped_signoff"] = True
                return dict(accepted=False,risks=screen["risks"],score=None,gain=0.,
                            closed=False,screened=True)
        left=cap-(time.monotonic()-clock)
        ev.check(left>0,"implementation timeout")
        rc=self._sh(jid,name,"repair",["bash",str(tools_dir()/"run_signoff.sh"),str(path),"asap7"],
                    path,env={},timeout=left)
        ev.check(rc==0 and time.monotonic()-clock<=cap,"signoff failed or late")
        candidate=observe(path)
        ev.check(candidate["run"]==run.name,"wrong signoff run")
        if "timing_screen" in out:
            ev.check(candidate["sta"]==out["timing_screen"]["sta"],"routed timing changed before signoff")
        out["candidate"]=candidate
        run=path/"backend"/candidate["run"]
        log=ph._read(run/"flow.log").decode(errors="replace")
        if action=="speed":
            ev.check("Using ABC speed script." in log and "Using ABC area script." not in log,"wrong mapping")
            key="results/1_1_yosys_canonicalize.rtlil"
            ev.check(cache.file_digest(run/key)==cache.file_digest(path/"backend"/current["run"]/key),
                     "canonical RTL changed")
        if action=="light":
            ev.check(log.count("R2G_ECO_BEGIN")==log.count("R2G_ECO_END")==1,"route hook not applied")
        ev.check(all(candidate[k]==current[k] for k in ("geometry","rtl","sdc","applied"))
                 and candidate["run"]!=current["run"],"candidate does not match its parent")
        return decide(original,protected,candidate)

    def _refinement_plan(self, path, parent, receipt, record):
        kwargs = {} if self.evolution is None else {"evolution": self.evolution}
        if self.cross42:
            kwargs["crossed"] = self.cross42
        plan = timing.recheck(path, parent, receipt, **kwargs)
        if self.close_residual and plan["selection"] is None:
            from . import harness_closure37 as closure
            option = closure.select(path, parent, receipt, record)
            if option:
                return dict(plan, selection=option, reason="measured_route_optimism")
        return plan

    def refine_signed(self, jid, name, path, original, parent, receipt, *, macro_count):
        """Spend at most one route and signoff on a clean, isolated ASAP7 parent.

        The caller provides a measured acquisition count and a trusted CTS probe
        receipt. The original wall deadline applies even when a probe was rejected.
        """
        site()
        check_environment()
        ev.check(type(macro_count) is int and macro_count == 0, "macro timing refinement is unqualified")
        ev.check(observe(path) == parent and (parent == original or decide(original, original, parent)["accepted"]),
                 "not the protected layout")
        result = dict(selected=parent["run"], accepted=False, promotion_authorized=False)
        if self.evolution is not None or self.cross42:
            result["cts_trials"] = receipt
        from .harness_probe36 import verify_corner
        verify_corner(path,path/"backend"/parent["run"])
        plan = self._refinement_plan(path, parent, receipt, result)
        result["plan"] = plan
        if plan["selection"] is None:
            return result
        cost = _timing_cost(path, parent)
        deadline = self._check_design_budget(jid, name)
        if cost is None or deadline is None or deadline - time.time() < 1.1 * cost + 30:
            result["reason"] = "insufficient_route_and_signoff_budget"
            return result
        with reversible(path) as keep:
            decision = self._branch(jid, name, path, original, parent, parent, "light", result,
                                    refinement=plan["selection"], limit=deadline - time.time() - 30)
            result["decision"] = decision
            self._check_design_budget(jid, name)
            if decision["accepted"]:
                ev.check(observe(path) == result["candidate"], "changed candidate")
                keep.append(True)
                result.update(selected=result["candidate"]["run"], accepted=True)
        expected = result["candidate"] if result["accepted"] else parent
        ev.check(observe(path) == expected, "refinement restore mismatch")
        return result

    def _explore(self, jid, name, path, parent, record, deadline):
        from . import harness_probe36
        count = self.store.design(jid, name)["detail"].get("acquisition", {}).get("macro_count")
        if type(count) is not int or count != 0:
            return None, "unqualified_macro_context"
        cost = _timing_cost(path, parent)
        record["estimated_route_and_drc_s"] = cost
        if cost is None or deadline is None or deadline - time.time() < 1.1 * cost + 35:
            return None, "insufficient_route_and_signoff_budget"
        if not _resume(path, parent, "light"):
            return None, "checkpoint_miss"
        self._stage(jid, name, "repair", "比较时钟树上的 setup 修复候选")
        kwargs = {} if self.evolution is None else {"evolution": self.evolution}
        if self.cross42:
            kwargs["crossed"] = self.cross42
        receipt = harness_probe36.probe(self, jid, name, path, parent,
                                       cutoff=deadline - 1.1 * cost - 30,
                                       include_pin_first=self.close_residual, **kwargs)
        record["cts_trials"] = receipt
        plan = self._refinement_plan(path, parent, receipt, record)
        if deadline - time.time() < 1.1 * cost + 30:
            return None, "insufficient_route_and_signoff_budget"
        return plan["selection"], plan["reason"]

    def _repair_after_signoff(self,jid,name,pdir,platform,v):
        site()
        ev.check(platform=="asap7","R33 uses ASAP7 timing units and rule evidence")
        if v["lvs"]!="clean":
            self._fail(jid,name,"repair","LVS 不通过，无法比较时序修复前后的电路")
            return False
        base=observe(pdir)
        record=dict(original=base,promotion_authorized=False,accepted=False,seconds=0.,
                    selected=base["run"],timing_outcome="not_attempted",improved=False,closed=False)
        self.store.set_design(jid,name,detail={EVIDENCE:dict(record),"signoff":v})
        with reversible(pdir) as accepted:
            if not super()._repair_after_signoff(jid,name,pdir,platform,v,defer_verdict=True):
                record["reason"]="physical_repair_failed"
                self.store.set_design(jid,name,detail={EVIDENCE:record,"signoff":v})
                return False
            current=base if v["dual_clean"] else observe(pdir)
            record["physical"]=current
            # A DRC-first intermediate may temporarily regress timing. Compare
            # the final result with the last safe layout, not that intermediate.
            protected=base
            if current!=base and decide(base,base,current)["accepted"]:
                protected=current
            deadline=self._check_design_budget(jid,name)
            if protected!=base:
                # Commit this verified parent independently. An interrupted timing
                # trial must restore it, without turning an expired job into a pass.
                record.update(selected=protected["run"],improved=True)
                self.store.set_design(jid,name,detail={EVIDENCE:dict(record),
                                                       "signoff":pipeline.signoff_verdict(pdir)})
                accepted.append(True)
            remaining=CAP if deadline is None else max(0.,deadline-time.time())
            estimate = max(CAP,remaining) if self.explore_setup and current==protected else remaining
            action,reason=plan(current,estimate)
            refinement=None
            if self.explore_setup and current != protected:
                action,reason=None,"unprotected_physical_result"
            elif self.cross42 and action == "speed" and self._choose_stage42(current, remaining, record) == "speed":
                reason="deep_logic_recovery"
            elif self.explore_setup and action:
                try:
                    refinement,reason=self._explore(jid,name,pdir,current,record,deadline)
                except (OSError,ValueError,KeyError,TypeError) as error:
                    record["error"]=str(error)[:240]
                    reason="probe_unavailable"
                action="light" if refinement else None
                record["refinement"]=refinement
            elif action and deadline is not None and remaining < CAP + 30:
                action,reason=None,"rollback_budget"
            if action and not refinement and current!=base:
                record["estimated_route_and_drc_s"]=_timing_cost(pdir,current)
                if (record["estimated_route_and_drc_s"] or 0)>min(CAP,remaining):
                    action,reason=None,"route_signoff_budget"
                elif (pdir/"backend"/current["run"]/"results/4_cts.odb").is_file():
                    # A bad checkpoint must not displace a verified predecessor.
                    try:
                        if not _resume(pdir,current,"light"):
                            action,reason=None,"checkpoint_miss"
                        elif "PRE_GLOBAL_ROUTE_TCL" not in (pdir/"constraints/config.mk").read_text():
                            action,reason="light","reuse_repaired_cts"
                    except (OSError,ValueError,KeyError,TypeError):
                        action,reason=None,"checkpoint_error"
            record.update(action=action,reason=reason)
            chosen=protected
            if action:
                self._stage(jid,name,"repair","时序修复候选 "+(refinement or action))
                start=time.monotonic()
                with reversible(pdir) as keep:
                    try:
                        options = (dict(refinement=refinement,limit=deadline-time.time()-30)
                                   if refinement else {})
                        result=self._branch(jid,name,pdir,base,current,protected,action,record,**options)
                        record["decision"]=result
                        if result["accepted"]:
                            self._check_design_budget(jid,name)
                            record["accepted"]=True
                            chosen=record["candidate"]
                            keep.append(True)
                    except (OSError,ValueError,KeyError,TypeError) as error:
                        record["error"]=str(error)[:240]
                    finally:
                        record["seconds"]=time.monotonic()-start
                if not record["accepted"]:
                    self._check_design_budget(jid,name)
            if chosen!=base and not accepted:
                accepted.append(True)
        ev.check(observe(pdir)==chosen,"rollback failed")
        record.update(selected=chosen["run"],improved=chosen!=base,
                      timing_closed=chosen["metrics"]["setup_tns"]==chosen["metrics"]["hold_tns"]==0,
                      closed=ev.closed(chosen["metrics"]) and chosen["strict"],
                      timing_outcome=("screened" if record.get("timing_screen",{}).get("skipped_signoff")
                                      else "accepted" if record["accepted"] else "failed" if "error" in record
                                      else "rejected" if action else "not_attempted"))
        verdict=pipeline.signoff_verdict(pdir)
        self.store.set_design(jid,name,detail={EVIDENCE:record,"signoff":verdict})
        if not verdict["dual_clean"]:
            self._fail(jid,name,"repair","未找到同时满足物理与时序保护条件的候选")
            return False
        self.store.event(jid,name,"repair","ok" if record["accepted"] else "info",
                         "严格验收通过" if record["closed"] else "时序分支 "+record["timing_outcome"],
                         {"run":record["selected"],"accepted":record["accepted"],"closed":record["closed"]})
        return True

    def _ok(self,jid,name,stage,msg,data=None):
        if stage=="verify":
            p=Path(self.store.design(jid,name)["project"])
            stamp=intake._snapshot(p,"asap7")
            record=self.store.design(jid,name)["detail"][EVIDENCE]
            ev.check(stamp["run"]==record["selected"],"wrong dataset origin")
            chosen=next((record.get(k) for k in ("candidate","physical","original")
                         if record.get(k,{}).get("run")==record["selected"]), None)
            ev.check(chosen is not None and stamp["gds"]==chosen["metrics"]["gds"]
                     and stamp["manifest"]==chosen["metrics"]["report"]
                     and stamp["sdc"]==chosen["sdc"]
                     and bound_spef(p,stamp["run"])==chosen["spef"],"changed dataset evidence")
            delivery=intake._verified(p,self.store.job(jid)["spec"]["output"],stamp)
            self.store.set_design(jid,name,detail={"delivery33":delivery})
        return super()._ok(jid,name,stage,msg,data)


class TimingPipeline(TimingRepair,pipeline.Pipeline):
    def __init__(self,store):
        site()
        check_environment()
        super().__init__(store,workers=1,cores_per_design=4,ingest=False,stage_timeout=300,keep_intermediate=True)
        self.fixed_cores=True


class SetupExplorationPipeline(TimingPipeline):
    worker_policy = "rsi-timing-36"
    explore_setup = True

    def __init__(self, store, *, min_gain_pct_per_hour=0.):
        ev.check(ev.number(min_gain_pct_per_hour) and min_gain_pct_per_hour >= 0,
                 "invalid minimum setup gain per signoff hour")
        self.min_gain_pct_per_hour = float(min_gain_pct_per_hour)
        if self.min_gain_pct_per_hour:
            self.worker_policy += "-rate-" + str(self.min_gain_pct_per_hour)
        super().__init__(store)
        self.stage_timeout = 1200


class ResidualClosurePipeline(SetupExplorationPipeline):
    worker_policy = "rsi-timing-37"
    close_residual = True


class MechanismPipeline(ResidualClosurePipeline):
    """Development only, explicit policy identity for restart safety."""
    cross42 = True
    worker_policy = "rsi-stage-42.1"

    def _choose_stage42(self, parent, remaining, record):
        from .harness_mechanism42 import stage
        record["stage42"] = stage(parent, remaining_s=remaining)
        return record["stage42"]["action"]


class EvolvingTimingPipeline(ResidualClosurePipeline):
    """One pinned, reversible development policy. Never edits the live KB."""

    def __init__(self, store, *, card, expected, min_gain_pct_per_hour=0.):
        from . import harness_rsi38
        self.evolution = harness_rsi38.verify(card, expected)
        self.worker_policy = "rsi-timing-38-" + expected
        super().__init__(store, min_gain_pct_per_hour=min_gain_pct_per_hour)

    def _run_design_inner(self, *args, **kwargs):
        from . import harness_rsi38
        harness_rsi38.verify(self.evolution, self.worker_policy.split("-")[3])
        return super()._run_design_inner(*args, **kwargs)


class TimingIntake(TimingRepair,intake.DatasetPipeline):
    """Same policy for an authorized, family-targeted acquisition ticket."""
    @property
    def worker_policy(self):
        return "rsi-intake-33-"+self._ticket["receipt"]


def start_local(store,src,top,*,period_ps,filters,minutes=12,output="graph",explore_setup=False,
                min_gain_pct_per_hour=0.,close_residual=False, evolution=None, expected=None):
    """Acquire one exact local top via the existing RTL filters and bounded collection."""
    site()
    from . import rtl_search
    from .collection import fingerprint
    src=Path(src).resolve(strict=True)
    ev.check(src.is_dir() and output in ("graph","image","signoff") and ev.number(period_ps)
             and 50<=period_ps<=100000 and type(minutes) is int and 1<=minutes<=10080,
             "invalid local development request")
    ev.check(isinstance(top,str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_$]*",top),"invalid module name")
    ev.check((evolution is None) == (expected is None), "provide both policy file and version")
    explore_setup = close_residual or explore_setup or evolution is not None
    ev.check(ev.number(min_gain_pct_per_hour) and min_gain_pct_per_hour >= 0
             and (explore_setup or not min_gain_pct_per_hour),
             "a nonnegative signoff rate requires --explore-setup")
    if explore_setup:
        spec = rtl_search.filters_mod().FilterSpec.from_dict(filters)
        ev.check(spec.macros != "required", "setup exploration requires a macro-free netlist")
        # Request a synthesis census even if the caller did not provide filters.
        filters = {**(filters or {}), "macros": "none"}
    candidates=rtl_search.designs_in(src,limit=None,filters=filters,platform="asap7")
    matches=[x for x in candidates if x["selectable"] and top in x["top_candidates"]
             and Path(x["path"]).resolve()==src]
    ev.check(len(matches)==1,"expected one usable root with the requested top")
    cls = ResidualClosurePipeline if close_residual else SetupExplorationPipeline
    version = "37" if close_residual else "36" if explore_setup else "33"
    if evolution is not None:
        from . import harness_rsi38
        version = "38"
        app = EvolvingTimingPipeline(store, card=harness_rsi38.load(evolution, expected),
                                     expected=expected, min_gain_pct_per_hour=min_gain_pct_per_hour)
    else:
        app=(cls(store,min_gain_pct_per_hour=min_gain_pct_per_hour)
             if explore_setup else TimingPipeline(store))
    try:
        key=fingerprint(src,top)
        jid=app.submit([dict(name=top,path=str(src),top=top)],platform="asap7",output=output,
                       title=f"R{version} "+top,params=dict(period_ns=period_ps/1000.),filters=filters,
                       session_id=f"rsi{version}-"+key,collection=dict(target=1,max_attempts=1,
                                                             minutes_per_design=minutes,history=False))
        return app,jid
    except BaseException:
        app.shutdown()
        raise


def cli(args):
    from .jobs import JobStore
    from .paths import r2g_home
    site()
    ev.check(bool(os.environ.get("R2G_HOME")) and r2g_home().resolve()!=(Path.home()/".r2g").resolve(),
             "use a separate R2G_HOME for development")
    store=JobStore(r2g_home()/"rsi33.sqlite")
    filters=ph._json(ph._read(args.filters)) if args.filters else {}
    ev.check(type(filters) is dict,"bad filters")
    app,jid=start_local(store,args.source,args.top,period_ps=args.period_ps,filters=filters,
                        minutes=args.minutes,output=args.dataset,explore_setup=args.explore_setup,
                        min_gain_pct_per_hour=args.min_gain_pct_per_hour,close_residual=args.close_residual,
                        evolution=getattr(args, "rsi_policy", None), expected=getattr(args, "rsi_version", None))
    try:
        print(json.dumps(dict(job=jid),sort_keys=True),flush=True)
        while True:
            row=store.job(jid)
            if row["status"] in ("done","failed","cancelled"):
                print(json.dumps(row,sort_keys=True,ensure_ascii=False),flush=True)
                return 0 if row["status"]=="done" and row["result"].get("passed")==1 else 1
            time.sleep(1)
    finally:
        app.shutdown()


def add_cli(cmds,run):
    p=cmds.add_parser("repair-timing",help="在 203 独立运行一次 ASAP7 开发采集、签核及时序修复")
    p.add_argument("--source",type=Path,required=True)
    p.add_argument("--top",required=True)
    p.add_argument("--period-ps",type=float,required=True)
    p.add_argument("--filters",type=Path)
    p.add_argument("--minutes",type=int,default=12)
    p.add_argument("--explore-setup",action="store_true",
                   help="对无硬宏的已签核 ASAP7 设计预筛时序候选，最多追加一次布线和签核")
    p.add_argument("--close-residual", action="store_true",
                   help="按关键路径选择局部调整，预筛无改善时可按实测误差留出 setup 裕量，共用一次布线预算")
    p.add_argument("--rsi-policy", type=Path, help="第 38 轮独立开发试验的策略文件")
    p.add_argument("--rsi-version", help="独立冻结的策略版本摘要，须与文件、脚本及评估环境一致")
    p.add_argument("--min-gain-pct-per-hour",type=float,default=0.,
                   help="每预计签核小时至少减少的 setup TNS 百分比，默认关闭。完全修复可豁免此门槛")
    p.add_argument("--dataset",choices=("graph","image","signoff"),default="graph")
    p.set_defaults(fn=run,operation=cli)
