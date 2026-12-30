"""One experimental continuation from a failed, independently checked composition."""
import re
from math import ceil
from . import harness_portfolio52 as port, harness_stage83 as guard
from .rsi_evidence import check


def propose(reference, challenger):
    for r in reference,challenger:
        guard.audit.sealed(r)
        guard.audit.signed(r["snapshot"],r["signed"],r["audit"],period_ps=r["clock"])
    a,b=reference["snapshot"],challenger["snapshot"]
    check(reference["status"]=="verified" and challenger["parent"]==reference["proof"]
          and challenger["clock"]==reference["clock"] and challenger["status"]=="rejected"
          and challenger["applied"] is reference["applied"] is False
          and reference["tag"]==challenger["tag"] and challenger["group"]=="transfer125"
          and reference["group"]=="recover124holdcells"
          and challenger["decision"]==port.compare(a,a,b),"different branch")
    return trial(a["metrics"],b["metrics"],challenger["signed"]["rules"],challenger["decision"])


def trial(a,b,rules,decision):
    risks={"hold_tns","hold_wns","hold_violating_endpoints","no_gain"}
    if not (a["lvs"]==b["lvs"]=="clean" and a["drc_violations"]>0 and
            a["hold_tns"]==a["hold_violating_endpoints"]==0 and a["hold_wns"]>=0 and
            b["drc_violations"]==0 and not b["drc_rules"] and rules==334
            and b["hold_violating_endpoints"]==1 and -1<b["hold_wns"]<0
            and b["hold_wns"]==b["hold_tns"] and b["time_unit"]==a["time_unit"]=="ps"
            and not decision["accepted"] and set(decision["risks"])==risks):
        return None
    return dict(stage="route",hold_margin_ps=ceil(-b["hold_wns"]),limit=1,applied=False)


def consumed(raw):
    g="Running global_route.tcl, stage 5_1_grt"
    d="Running detail_route.tcl, stage 5_2_route"
    check(raw.splitlines().count(g)==raw.splitlines().count(d)==1 and raw.index(g)<raw.index(d)
          and "Running cts.tcl," not in raw and "[ERROR " not in raw,"unverified route restart")
    log=raw[raw.index(g):raw.index(d)]
    flags=re.findall(r"^[ \t]*repair_timing\b.*$",raw,re.M)
    prefix="repair_timing -setup_margin 0 -hold_margin 1 -repair_tns 100 "
    expected=[prefix+"-"+k+" -max_buffer_percent 40 -verbose" for k in ("setup","hold")]
    follow='repair_timing -setup -sequence "vt_swap reroute" -skip_last_gasp -repair_tns 0 -verbose'
    check(flags in (expected,expected+[follow]) and all(x in log.splitlines() for x in flags)
          and log.count("R2G_HB_HOLD split:")==1 and
          re.search(r"^R2G_HB_HOLD split: setup pass, then hold pass with [1-9]\d* HB cells allowed$",log,re.M),
          "different commands")
    return [int(n) for n in re.findall(r"^\[INFO RSZ-0032\] Inserted (\d+) hold buffers\.$",log,re.M)]
