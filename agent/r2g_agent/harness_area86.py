"""Two physical area readings can stop a shadow trial, never approve a repair."""
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import re
import time

from . import harness_audit52 as audit, harness_capacity85 as ancestry
from . import harness_stage83 as guards, rsi_evidence as ev
from .rsi_evidence import check

RULE = dict(key="ks_none0_map9_b1_c", threshold="1.05", comparison="both strictly greater",
            ifp="2_1_floorplan IFP-0103 Total instances area (um^2)",
            cts="4_1_cts Design area (um^2)", parent_flow_index=1, initial_flow_index=0,
            enforce=False)
NUMBER = rb"([0-9]{1,12}(?:\.[0-9]{1,9})?)"
IFP = re.compile(rb"\[INFO IFP-0103\] Total instances area: +" + NUMBER + rb" um\^2")
CTS = re.compile(rb"Design area " + NUMBER + rb" um\^2 \d+(?:\.\d+)?% utilization\.")
TIME = re.compile(rb"Elapsed time: \d+:(?:\d\d:)?\d\d\.\d+\[h:\]min:sec\. CPU time: user "
                  + NUMBER + rb" sys " + NUMBER + rb" \(\d+%\)\. Peak memory: \d+KB\.")
MARKER = b"R2G_STRUCTURAL " + RULE["key"].encode()
# This replay supports one specific ORFS log grammar. Each stage has one
# timer. Two synthesis timers precede it, a final conversion timer follows.
PREFIX = (
    b"synth_odb.tcl, stage 1_synth", b"floorplan.tcl, stage 2_1_floorplan",
    b"macro_place.tcl, stage 2_2_floorplan_macro", b"tapcell.tcl, stage 2_3_floorplan_tapcell",
    b"pdn.tcl, stage 2_4_floorplan_pdn", b"global_place_skip_io.tcl, stage 3_1_place_gp_skip_io",
    b"io_placement.tcl, stage 3_2_place_iop", b"global_place.tcl, stage 3_3_place_gp",
    b"resize.tcl, stage 3_4_place_resized", b"detail_place.tcl, stage 3_5_place_dp",
    b"cts.tcl, stage 4_1_cts")
SUFFIX = (
    b"global_route.tcl, stage 5_1_grt", b"detail_route.tcl, stage 5_2_route",
    b"fillcell.tcl, stage 5_3_fillcell", b"density_fill.tcl, stage 6_1_fill",
    b"final_report.tcl, stage 6_report")


def _grammar(stages):
    return tuple(event for stage in stages for event in (b"Running "+stage, b"time"))


def _events(stream):
    for raw in stream:
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"Elapsed time:"):
            yield b"time" if TIME.fullmatch(line) else b"invalid"
        elif line.startswith(b"Running ") and b".tcl, stage " in line:
            yield line
        elif line.startswith((b"[INFO IFP-0103]", b"Design area", b"R2G_STRUCTURAL")):
            yield line


def _prefix(stream, *, initial):
    """Stop at the CTS timer. No final metrics, later timer, or verdict is read."""
    synth = (b"time", MARKER, b"time") if initial else (b"time", b"time")
    expected = iter(synth + _grammar(PREFIX))
    stage = None
    values = {}
    for line in _events(stream):
        if line == MARKER:
            if line != next(expected, None):
                return None
        elif line.startswith((b"Running ", b"time")):
            if line != next(expected, None):
                return None
            if line == b"time":
                if stage == PREFIX[-1]:
                    return values if len(values) == 2 else None
                stage = None
            else:
                stage = line[len(b"Running "):]
        elif line.startswith(b"[INFO IFP-0103]"):
            match = IFP.fullmatch(line)
            if stage != PREFIX[1] or "ifp" in values or not match:
                return None
            values["ifp"] = match[1].decode()
        elif line.startswith(b"Design area "):
            if stage != PREFIX[-1]:
                continue
            match = CTS.fullmatch(line)
            if "cts" in values or not match:
                return None
            values["cts"] = match[1].decode()
        else:
            return None
    return None


def forecast(parent, initial):
    """Both denominators come from the full parent run, never the scout."""
    p = _prefix(BytesIO(parent), initial=False)
    a = _prefix(BytesIO(initial), initial=True)
    result = dict(parent_um2=p, initial_um2=a, ratios=None, warn=None, enforce=False)
    if not p or not a or any(Decimal(x) <= 0 for x in (*p.values(), *a.values())):
        return result
    ratios = {k:float(Decimal(a[k])/Decimal(p[k])) for k in p}
    warn = all(Decimal(a[k]) > Decimal(p[k])*Decimal(RULE["threshold"]) for k in p)
    return dict(result, ratios=ratios, warn=warn)



def _alarm(p,a):
    if not p or not a:
        return None
    for record in (p,a):
        check(set(record)=={"ifp","cts"} and all(
            type(x) is str and re.fullmatch(NUMBER.decode(),x) and Decimal(x)>0
            for x in record.values()),"ambiguous area")
    return all(Decimal(a[k])>Decimal(p[k])*Decimal(RULE["threshold"]) for k in p)


def learn(history,expected):
    """A counterexample disables the candidate. The history pin belongs to the operator."""
    audit.sealed(history)
    check(history["proof"]==expected and history["rule"]==RULE
          and history["discovery"]==["historical","discover"],"wrong learning history")
    cases=[]
    eligible=True
    counts={}
    for row in history["rows"]:
        if row["group"] not in history["discovery"]:continue
        if row.get("warn") is True:
            signal=row["prediction"]
            check(_alarm(signal["parent_um2"],signal["initial_um2"]) is True and signal["warn"] is True,
                  "unsupported prior warning")
            if (row.get("accepted") is not False or row.get("ppa") is not True
                    or row.get("status")!="screened" or not row.get("upper_cpu_s",0)>0):
                eligible=False
                continue
            name=re.sub(r"[^a-z0-9]","",row["family"].casefold())
            receipt=row["action_receipt"]
            check(name and ev.HEX.fullmatch(receipt)
                  and not any(name==r[0] or receipt==r[1] for r in cases),"repeated support")
            cases.append((name,receipt))
            group=row["group"]
            counts[group]=counts.get(group,0)+1
    enabled=eligible and all(counts.get(k,0)>=2 for k in history["discovery"])
    return guards.seal(schema="early-area-86",key=RULE["key"],rule=ev.digest(RULE),source=expected,
                       support=[list(v) for v in sorted(cases)],enabled=enabled,allow_delivery=False)


@dataclass(frozen=True)
class Trial:
    version: dict
    expected: str
    parent: str
    source: str
    log: bytes
    family: str

    def validate(self,snap):
        v=self.version
        audit.sealed(v)
        check(v["schema"]=="early-area-86" and v["proof"]==self.expected
              and v["key"]==RULE["key"] and v["rule"]==ev.digest(RULE) and v["allow_delivery"] is False
              and v["enabled"] is True and len(v["support"])>=4 and self.family
              and re.sub(r"[^a-z0-9]","",self.family.casefold()) not in {x[0] for x in v["support"]}
              and ev.digest(snap)==self.parent and sha256(self.log).hexdigest()==self.source,
              "unverified early stop context")


def stage_files(path,parent,record):
    check(set(record["files"])=={"config.mk","rsi55.tcl","rsi55.lef"},"unexpected stage inputs")
    for name,pin in dict(record["files"],**{"constraint.sdc":parent["sdc"]}).items():
        actual=path/"constraints"/name
        check(actual.resolve()==actual and actual.is_file() and sha256(actual.read_bytes()).hexdigest()==pin,
              "changed stage inputs")


class Predicted(Exception):
    """The observer vetoed further expense in shadow mode."""


def _checkpoint(run,top,variant):
    check(run.resolve()==run and run.is_dir(),"unbound checkpoint")
    meta=json.loads((run/"run-meta.json").read_bytes())
    steps=[json.loads(s) for s in (run/"stage_log.jsonl").read_bytes().splitlines()]
    entries=[json.loads(s) for s in (run/"stage_artifact_manifest.jsonl").read_bytes().splitlines()]
    expected=ARTIFACTS
    check(meta["make_status"]==0 and meta["finish_completed"] is False
          and meta["run_tag"]==run.name and meta["flow_variant"]==variant
          and meta["platform"]=="asap7" and meta["design_name"]==top and
          [(x["stage"],x["status"]) for x in steps]==[(k,0) for k in expected]
          and [x["stage"] for x in entries]==list(expected),"not an isolated CTS")
    sources={}
    for item in entries:
        stage=item["stage"]
        name=expected[stage]
        f=run/"results"/name
        check(item["run_tag"]==run.name and item["artifact"]==name and item["platform"]=="asap7"
              and item["design"]==top and item["flow_variant"]==variant and item["status"]==0
              and f.resolve()==f and item["sha256"]==sha256(f.read_bytes()).hexdigest(),
              "changed checkpoint")
        sources[stage]=dict(run_tag=run.name,artifact=name,sha256=item["sha256"])
    return sources


ARTIFACTS={"synth":"1_synth.odb","floorplan":"2_floorplan.odb","place":"3_place.odb","cts":"4_cts.odb"}


def drive(trial,pipe,jid,name,path,deadline,before,parent,ps,r):
    from . import harness_structural55 as h
    from .harness_shadow92 import completed
    trial.validate(parent)
    check(not pipe.row["calls"] and r["key"]==RULE["key"] and r["pins"]=="both",
          "unexpected area experiment")
    r["split86"]=trial.expected
    stage_files(path,parent,r)
    h.port.invoke(pipe,jid,name,path,deadline,"flow",{"ORFS_STAGES":"synth floorplan place cts"})
    stage_files(path,parent,r)
    step,=set((path/"backend").glob("RUN_*"))-before
    prior=_checkpoint(step,name,path.name)
    first,=pipe.row["calls"]
    check(completed(first,r.get("host92"),step.name),"unsettled CTS")
    raw=h.port.ph._read(Path(first["log"]),first["sha256"])
    obs=forecast(trial.log,raw)
    cut=obs["warn"] is True
    report=guards.seal(version=trial.expected,rule=ev.digest(RULE),parent=ev.digest(parent),
                 parent_log=trial.source,charge=ev.digest(first),child_log=first["sha256"],run=step.name,
                 stages=prior,mapped=h.abc(step,ps,RULE["key"]),top=name,variant=path.name,
                 measured=obs,stop=cut,decision_time=time.time())
    r["area86"]=report
    check(not (pipe.out/"preview86.json").exists(),"stale preview")
    with (pipe.out/"preview86.json").open("x") as log:
        json.dump(report,log,sort_keys=True,allow_nan=False)
    if cut:
        raise Predicted()
    stage_files(path,parent,r)
    h.port.invoke(pipe,jid,name,path,deadline,"flow",{"FROM_STAGE":"route",
                  "R2G_RESUME_LINEAGE_ENFORCE":"1","R2G_RERUN_REASON":"paid CTS preview"})
    stage_files(path,parent,r)
    run,=set((path/"backend").glob("RUN_*"))-before-{step}
    check(len(pipe.row["calls"])==2 and completed(pipe.row["calls"][1],r.get("host92"),run.name),
          "unsettled route")
    meta=json.loads((run/"resume_meta.json").read_bytes())
    ancestry.lineage(meta,"route",name,path.name,prior)
    steps=[json.loads(s) for s in (run/"stage_log.jsonl").read_bytes().splitlines()]
    check([(s["stage"],s["status"]) for s in steps]==[("route",0),("finish",0)]
          and h.abc(run,ps,RULE["key"])==report["mapped"] and
          _checkpoint(step,name,path.name)==prior,"route differs from forecast subject")
    r["route86"]=guards.seal(run=run.name,lineage=meta,preview=report["proof"])
    return run


def contract(parent,record,calls,apply):
    """Check an early stop or full restart. Prices always include both commands."""
    from .harness_shadow92 import completed
    check(calls and apply is False and record["applied"] is False and record["key"]==RULE["key"]
          and ev.HEX.fullmatch(record["split86"]) and calls[0]["stage"]=="flow",
          "shadow receipt only")
    r=record.get("area86")
    failed=record["status"]=="failed"
    if not r:
        check(failed and len(calls)==1,"missing measurement")
        return 0
    audit.sealed(r)
    check(set(r["stages"])==set(ARTIFACTS) and all(
          s["run_tag"]==r["run"] and s["artifact"]==ARTIFACTS[k] and ev.HEX.fullmatch(s["sha256"])
          for k,s in r["stages"].items()),"foreign stage")
    obs=r["measured"]
    p,a=obs["parent_um2"],obs["initial_um2"]
    signal=_alarm(p,a) if p and a and all(Decimal(v)>0 for v in (*p.values(),*a.values())) else None
    ratios={k:float(Decimal(a[k])/Decimal(p[k])) for k in p} if signal is not None else None
    check(obs["enforce"] is False and obs["ratios"]==ratios,"inconsistent area ratios")
    check(r["parent"]==ev.digest(parent) and r["run"]!=parent["run"]
          and r["version"]==record["split86"] and r["rule"]==ev.digest(RULE)
          and r["charge"]==ev.digest(calls[0]) and r["child_log"]==calls[0]["sha256"]
          and completed(calls[0],record.get("host92"),r["run"]) and r["decision_time"]>=calls[0]["end"]
          and r["stop"] is (signal is True) and obs["warn"] is signal,
          "different preview")
    if r["stop"] or len(calls)==1:
        check(len(calls)==1 and "route86" not in record and "candidate" not in record
              and ((failed and not r["stop"]) or
                   (r["stop"] and record["status"]=="forecast_stop" and not record.get("error"))),
              "unpaid or inconsistent cutoff")
        return 0
    check(calls[1]["stage"]=="flow" and r["decision_time"]<=calls[1]["begin"]
          and record["status"]!="forecast_stop" and not r["stop"],"unbound continuation")
    if not failed:
        cont=record["route86"]
        check(completed(calls[1],record.get("host92"),cont["run"]),"unverified route")
        audit.sealed(cont)
        ancestry.lineage(cont["lineage"],"route",r["top"],r["variant"],r["stages"])
        check(cont["preview"]==r["proof"] and cont["run"]==record["screen"]["run"]
              and cont["run"] not in (r["run"],parent["run"]) and record["mapped"][1]==r["mapped"],
              "different mapping or checkpoint")
    return 1

