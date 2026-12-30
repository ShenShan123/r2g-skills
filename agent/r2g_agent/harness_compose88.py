"""Validate two specific disjoint actions on a previously restored hold problem."""
import re
from pathlib import Path
from . import harness_portfolio52 as port, harness_capacity85 as hold, harness_audit52 as audit
from .rsi_evidence import check


def intent(metrics):
    plan=port.targets(metrics)
    check(plan==dict(edits={"TECH_LEF":port.UM},uncovered=[],from_stage="synth") and
          metrics["drc_violations"]>0 and all(re.fullmatch(r"M[567]\.S\.[0-9]+",name)
          for name,n in metrics["drc_rules"].items() if n) and
          metrics["lvs"]=="clean" and metrics["hold_tns"]==0 and metrics["hold_wns"]>=0,
          "not an isolated upper-metal spacing repair")
    return plan


def combine(base,protected,router,hook):
    """Only the operator's attested base, hold hook and router overlay may be passed."""
    check(protected==hold.configure(base,hold.HOLD,hook) and router.startswith(base)
          and protected.startswith(base) and not re.search(
              r"\b(?:R2G_GAP_MODE|POST_GLOBAL_ROUTE_TCL|R2G_REPAIR_ACTION_POLICY_FILE)\b",base),
          "an unknown action already owns a stage")
    suffix=router[len(base):]
    check(re.fullmatch(r"\noverride export TECH_LEF = /[a-zA-Z0-9_/.-]+/"+
                       re.escape(port.UM)+r"\n",suffix) and ".." not in suffix,
          "unexpected overlay")
    left=hold.configure(router,hold.HOLD,hook)
    right=base+suffix+protected[len(base):]
    check(left==right,"conflicting writes")
    return left


def compose(base,protected,metrics,hook):
    intent(metrics)
    check(hook.resolve()==hook and hook.is_file() and hook.name==hold.PINS[hold.HOLD][0]
          and port.cache.file_digest(hook)==hold.PINS[hold.HOLD][1],"untrusted hold repair")
    return combine(base,protected,port.materialize(base,metrics),str(hook))


def consumption(text):
    cts="Running cts.tcl, stage 4_1_cts"
    grt="Running global_route.tcl, stage 5_1_grt"
    drt="Running detail_route.tcl, stage 5_2_route"
    lines=text.splitlines()
    check(all(text.count(k)==1 and lines.count(k)==1 for k in (cts,grt,drt)) and text.index(cts)<text.index(grt)<text.index(drt)
          and text.count("R2G_HB_HOLD split:")==2 and "[ERROR " not in text,"unexpected stage sequence")
    c=text[text.index(cts):text.index(grt)]
    g=text[text.index(grt):text.index(drt)]
    # A separate post-GRT optimization starts after both prescribed passes.
    follow='repair_timing -setup -sequence "vt_swap reroute" -skip_last_gasp -repair_tns 0 -verbose'
    check(all(line.startswith("repair_timing ") for line in (c+g).splitlines()
              if re.match(r"^\s*repair_timing\b",line)), "ambiguous timing command")
    if follow in g:
        check(g.count(follow)==1 and follow in g.splitlines()
              and not re.search(r"^\s*repair_timing\b",g.split(follow,1)[1],re.M),
              "unexpected global-route edit")
    return dict(cts=hold.consumed(hold.HOLD,c),route=hold.consumed(hold.HOLD,g.split(follow,1)[0]))

