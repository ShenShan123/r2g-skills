"""Small fixed family of post-CTS experiments. No generated Tcl or arbitrary knobs.

Importable on isolated experiment workers and from the main package. The
late variants use the routed RC estimate, then re-legalize and refresh guides.
They must not silently displace the GATE correction in a physical recipe.
"""
from __future__ import annotations

import re

from r2g_agent import harness_probe36 as probe, harness_forge as forge
from r2g_agent.rsi_evidence import check

VERSION = "R53.1"
EARLY = ("anchor", "tns", "local", "global", "joint")
LATE = ("late", "finalsize")
EXTENSION = ("bridge", "restore")
SIZE_HOLD = ("sizeguard","sizebuffer")
PAIRED = ("tandem",) + SIZE_HOLD
MODES = EARLY + LATE + EXTENSION + ("buffer",) + PAIRED
HOOK = "rsi53.tcl"
# OpenROAD optimizer defaults to LEGACY. Restrict clock, phase and TNS options.
TNS = "repair_timing -setup -phases TNS -repair_tns 30 -max_passes 2 -skip_crit_vt_swap -verbose"
LOCAL = "repair_timing -setup -sequence {sizeup swap} -skip_last_gasp -repair_tns 10 -max_passes 3 -verbose"
GLOBAL = ["set_global_sizing_config -presize_mode disabled -include_clock_network false -max_iterations 5",
          "repair_timing -setup -phases GLOBAL_SIZING -verbose"]
HOLD = "repair_timing -hold -hold_margin 0 -max_iterations 1 -max_buffer_percent 2 -verbose"
# R53.5 diagnostics only. Allow a *temporary* setup loss during one
# hold-buffer pass, without altering constraints or the final dual veto.
BRIDGE = HOLD.replace(" -hold_margin", " -allow_setup_violations -hold_margin")
POST = ["detailed_placement", "check_placement -verbose"]


def steps(name):
    check(type(name) is str and name in MODES, "unknown R53 action")
    if name in ("global", "finalsize"):
        return [list(GLOBAL)]
    if name in ("tns", "late"):
        return [[TNS]]
    if name == "buffer":
        return [[BRIDGE]]
    if name in SIZE_HOLD:
        return [list(GLOBAL), [HOLD if name=="sizeguard" else BRIDGE]]
    if name == "tandem":
        return [*steps("anchor"), [BRIDGE]]
    if name == "bridge":
        return [[LOCAL], [BRIDGE]]
    if name == "restore":
        return [[BRIDGE], [LOCAL]]
    if name == "anchor":
        return [[forge.ACTIONS["setup"].format(1, 1)]]
    return [[LOCAL], [HOLD]] if name == "joint" else [[LOCAL]]


def hook(name):
    check(type(name) is str and name in MODES, "unknown R53 hook")
    late = name in LATE
    est = "estimate_parasitics -global_routing" if late else "estimate_parasitics -placement"
    body = ['puts "R2G_ECO_BEGIN"', 'puts "R53_PHASE '+name+'"', est]
    body += ['puts "R53_BEFORE"', *probe.QUERY]
    endpoints='puts "R53_ENDPOINTS [sta::endpoint_violation_count max] [sta::endpoint_violation_count min]"'
    if name == "buffer" or name in PAIRED:
        body.append(endpoints)
    for i,commands in enumerate(steps(name)):
        if late:
            body.append("global_route -start_incremental")
        body.extend(commands)
        body.extend(POST)
        if late:
            body.append("global_route -end_incremental")
        body.append(est)
        if name in PAIRED and i==0:
            body.extend(['puts "R53_MIDDLE"',*probe.QUERY,endpoints,'puts "R53_RESUME"'])
    if late:
        body.append("write_guides $::env(RESULTS_DIR)/route.guide")
    if name == "buffer" or name in PAIRED:
        body.append(endpoints)
    body += ['puts "R53_AFTER"', *probe.QUERY, 'puts "R2G_ECO_END"', '']
    return "\n".join(body)


def rc_snapshot(name):
    check(name in MODES, "unknown snapshot")
    return "5_1_grt" if name in LATE else "4_cts"


def metric_block(log):
    """Return only the rows required to reproduce the before/after values."""
    labels = ("BEFORE", "R2G_ECO_BEGIN", "R2G_ECO_END", "AFTER", "FINISH")
    lines = log.splitlines()
    check(tuple(v for v in lines if v in labels) == labels and "[ERROR" not in log, "bad probe")
    b, start, end, a, stop = map(lines.index, labels)
    return "\n".join(x for i,x in enumerate(lines)
                     if x in labels or ((b < i < start or
                                         a < i < stop)
                                        and x.startswith(("tns max ","tns min ",
                                                          "worst slack max ","worst slack min "))))+"\n"


def via_proposal(q, trial, cutoff):
    """Recover a hold repair blocked only by a new V1 spacing violation.

    Routers must restart from synthesis if the cell abstract changes. This
    can propose a trial using the existing validated asset, never a release.
    """
    if __package__:
        from . import harness_experience53 as xp
    else:
        import harness_experience53 as xp

    check(xp.settled(q,trial,cutoff)==["flow","signoff","recheck52"] and
          trial["action"] in EXTENSION and trial["status"]=="rejected" and
          not trial["force_signoff"] and not trial["screen"]["risks"] and
          trial["initial"]==xp.ev.digest(q["original"]) and trial["incumbent"]==xp.ev.digest(xp.incumbent(q)),
          "only a verified rejected hold trial")
    snap=trial["candidate"]
    xp.audit.signed(snap,trial["signed"],trial["audit"],period_ps=q["ps"])
    best=xp.incumbent(q)
    m=snap["metrics"]
    check(trial["signed"]["edges_ps"]==q["before"]["edges_ps"] and trial["binding"]["gds"]==m["gds"]
          and snap["run"]==trial["screen"]["run"] and trial["decision"]==xp.port.compare(q["original"],best,snap)
          and sorted(trial["decision"]["risks"])==["drc","drc_rule","no_gain"]
          and not any(xp.joint.timing_risks(ref["metrics"],m) for ref in (q["original"],best)),
          "unrelated rejection")
    first=xp.port.targets(q["original"]["metrics"])
    correction=xp.port.targets(m)
    if ("SC_LEF" in first["edits"] or q["gap"] or correction["uncovered"] or
            correction["edits"]!={"SC_LEF":xp.port.OBS} or not all(k.startswith("V1.S.") for k in m["drc_rules"])
            or m["hold_tns"]!=0 or best["metrics"]["hold_tns"]>=0
            or m["setup_tns"]<=best["metrics"]["setup_tns"]):
        return None
    return xp.seal(dict(tag=q["tag"],parent=trial["proof"],seed=trial["seed"],stage="synth",
          cap=trial["begin"]+trial["limit"],repair=trial["action"],previous=first["edits"],
          observed=m["drc_rules"],addition=correction["edits"],asset=xp.port.PIN[xp.port.OBS]))

def endpoints(text, count=2):
    counts=re.findall(r"^R53_ENDPOINTS ([0-9]+) ([0-9]+)$",text,re.M)
    check(len(counts)==count,"missing endpoint estimates")
    return [list(map(int,x)) for x in counts]


def midpoint(text):
    from r2g_agent import harness_timing36 as timing
    lines=text.splitlines()
    labels=("R53_BEFORE","R53_MIDDLE","R53_RESUME","R53_AFTER")
    check(tuple(x for x in lines if x in labels)==labels,"invalid checkpoint markers")
    b,m,r,a=map(lines.index,labels)
    indices=[i for i,x in enumerate(lines) if x.startswith("R53_ENDPOINTS ")]
    check(len(indices)==3 and b<indices[0]<m<indices[1]<r<indices[2]<a,"out of order endpoints")
    metrics="\n".join(["BEFORE",*lines[b+1:m],"R2G_ECO_BEGIN","R2G_ECO_END",
                       "AFTER",*lines[m+1:r],"FINISH"])
    return timing.measure(metrics)["after"],"\n".join(lines[:m]+lines[r+1:])+"\n"


def hold_only(q):
    """Physical improvement prevented solely by hold, at the current clock."""
    from r2g_agent import harness_portfolio52 as port
    a=q["original"]
    b=q["physical"]
    d=port.compare(a,a,b)
    risks=set(d["risks"])-{"no_gain"}
    return (not d["accepted"] and bool(risks) and b["metrics"]["drc_violations"]==0
            and b["metrics"]["hold_tns"]<0 and all(k.startswith("hold_") for k in risks))
