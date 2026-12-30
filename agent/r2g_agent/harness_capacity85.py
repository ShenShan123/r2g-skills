"""Read-only CTS diagnostics. No tool launch or unconditional recipe selection."""
import json
import re
from . import rsi_evidence as ev
from .rsi_evidence import check

CAP="capacity"
HOLD="holdcells"
PINS={CAP:("cts_hold_capacity.tcl","a7fa11a7f7f8703e8533ddd3905c9ca90fdca1eb6fd8e07b3fd837ac3fd27184"),
      HOLD:("hb_hold.tcl","d48f3786f5290242a8dd33052af2355694be45dad843d19708b53f8542d738e5")}
PREFIX=["synth","floorplan","place"]


def diagnosis(meta,steps,raw,run,top,variant,config):
    check(re.fullmatch(r"RUN_[A-Za-z0-9_-]+",run) and meta["platform"]=="asap7"
          and meta["run_tag"]==run and meta["design_name"]==top
          and meta["flow_variant"]==variant and meta["config_mk"]==config
          and meta["finish_completed"] is False and meta["make_status"]==2
          and [x["stage"] for x in steps]==PREFIX+["cts"]
          and [x["status"] for x in steps]==[0,0,0,2],"wrong aborted run")
    token=r"\[INFO RSZ-0032\] Inserted ([1-9]\d*) hold buffers\.\n\[ERROR RSZ-0060\] Max buffer count reached\."
    counts=re.findall(token,raw)
    check(len(counts)==1 and raw.count("[ERROR ")==1 and
          re.search(r"^Error: cts\.tcl, [0-9]+ RSZ-0060$",raw,re.M),"unconfirmed buffer ceiling")
    return int(counts[0])


def configure(text,key,path):
    check(key in PINS and re.fullmatch(r"/[a-zA-Z0-9/_.-]+",path) and ".." not in path
          and path.endswith("/"+PINS[key][0]), "foreign settings")
    blocked=r"\b(?:PRE_CTS_TCL|POST_CTS_TCL|PRE_GLOBAL_ROUTE_TCL|R2G_MAX_BUFFER_PERCENT|SKIP_CTS_REPAIR_TIMING|HOLD_SLACK_MARGIN|SETUP_SLACK_MARGIN|DONT_USE_CELLS)\b"
    check(not re.search(blocked,text) and not re.search(r"(?m)^\s*-?include\b|[\\]\n|\$\(|`",text),
          "conflicting policy")
    lines="\nexport PRE_CTS_TCL = "+path+"\n"
    if key==HOLD:
        lines+="export PRE_GLOBAL_ROUTE_TCL = "+path+"\nexport R2G_MAX_BUFFER_PERCENT = 40\n"
    return text+lines


def lineage(meta,stage,top,var,parents):
    stages=PREFIX+([] if stage=="cts" else ["cts"])
    check(stage in ("cts","route") and meta["from_stage"]==stage and meta["enforced"] is True
          and meta["platform"]=="asap7" and meta["design"]==top and meta["flow_variant"]==var
          and meta["no_clean"] is False and meta["reused_stages"]==stages
          and not meta.get("violations") and set(meta["parent_lineage"])==set(stages)==set(parents),
          "unverified restart")
    for s,expected in parents.items():
        q=meta["parent_lineage"][s]
        check(q["verified"] is True and q["sha256"]==q["parent_sha256"]==expected["sha256"]
              and q["parent_run"]==expected["run_tag"] and q["artifact"]==expected["artifact"]
              and ev.HEX.fullmatch(q["sha256"]),"different checkpoint")


def consumed(key,raw):
    flags=re.findall(r"^repair_timing (.*)$",raw,re.M)
    modes=[""] if key==CAP else ["-setup ","-hold "]
    check(key in PINS and flags==[
          "-setup_margin 0 -hold_margin 0 -repair_tns 100 "+mode+"-max_buffer_percent 40 -verbose"
          for mode in modes],"unproven action")
    if key==CAP:
        check(len(flags)==1 and "R2G_HB_HOLD" not in raw and raw.count("R2G_CTS_BUFFER_PERCENT")==1
              and re.search(r"^R2G_CTS_BUFFER_PERCENT 40$",raw,re.M)
              and all(t not in flags[0].split() for t in ("-hold","-setup")),"unexpected split")
    else:
        check("R2G_CTS_BUFFER_PERCENT" not in raw and len(flags)==2
              and "-setup" in flags[0].split() and "-hold" not in flags[0].split()
              and "-hold" in flags[1].split() and "-setup" not in flags[1].split()
              and raw.count("R2G_HB_HOLD")==1
              and re.search(r"^R2G_HB_HOLD split: setup pass, then hold pass with [1-9]\d* HB cells allowed$",raw,re.M),
              "missing hold pass")
    return [int(n) for n in re.findall(r"\[INFO RSZ-0032\] Inserted (\d+) hold buffers\.",raw)]


_DPL_COUNTERS={"cts__"+name for name in ("utilization__before__dpl",
    "design__instance__displacement__total","design__instance__displacement__mean",
    "design__instance__displacement__max","route__wirelength__estimated",
    "dpl__hpwl__delta","dpl__hpwl__delta__percent")}


def parse_metrics(raw):
    """CTS runs two placements. Ignore repeated DPL diagnostics, never outcome fields."""
    def pairs(items):
        counts={}
        out={}
        for key,value in items:
            count=counts.get(key,0)+1
            check(count==1 or (key in _DPL_COUNTERS and count==2),"ambiguous CTS metric "+key)
            counts[key]=count
            if key.startswith("cts__timing__") or key=="cts__design__instance__area":
                check(ev.number(value),"invalid CTS metric")
                out[key]=value
            elif key in _DPL_COUNTERS:
                check(ev.number(value),"unexpected DPL diagnostic")
        return out
    data=json.loads(raw,object_pairs_hook=pairs)
    check(isinstance(data,dict),"non-object metrics")
    measures(data)
    return data


def measures(data):
    got={v+"_"+k:data["cts__timing__"+v+"__"+k] for v in ("setup","hold") for k in ("tns","ws")}
    got["area"]=data["cts__design__instance__area"]
    check(all(ev.number(v) and abs(v)<1e17 for v in got.values()) and got["area"]>0,
          "bad area or timing")
    for v in ("setup","hold"):
        ws,tns=got[v+"_ws"],got[v+"_tns"]
        check(tns<=0 and tns<=ws+.001 and (tns==0)==(ws>=0),"inconsistent timing")
    return got


def propose(rows):
    """Buy at most one downstream run. A tie does not replace the existing choice."""
    check(set(rows)==set(PINS),"incomplete experiment")
    passed={}
    for k,r in rows.items():
        check(r["key"]==k and r["status"] in ("passed","capacity_failed") and r["applied"] is False
              and r["confirmed"] is True,"unknown execution")
        if r["status"]=="passed":
            passed[k]=measures(r["metrics"])
    check(rows[CAP]["parent"]==rows[HOLD]["parent"] and
          rows[CAP]["placement"]==rows[HOLD]["placement"],"different baseline")
    if len(passed)<2:
        return next(iter(passed),None)
    def dominates(a,b):
        return all(passed[a][k]>=passed[b][k] for k in ("setup_tns","setup_ws","hold_tns","hold_ws"))
    if dominates(CAP,HOLD):return CAP
    if dominates(HOLD,CAP):return HOLD
    return None
