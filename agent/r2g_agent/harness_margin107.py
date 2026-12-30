"""One experimental alternative for a small setup miss with excessive remap area."""
from math import ceil
from . import harness_portfolio52 as port, rsi_evidence as ev
from .rsi_evidence import check


def plan(metrics, screen):
    ev.metrics(metrics)
    obs=screen["observed"]
    for phase in ("setup","hold"):
        if (type(obs.get(phase+"_violating_endpoints")) is not int or
                not all(ev.number(obs.get(phase+suffix)) for suffix in ("_wns","_tns"))):
            return None
    if not all(ev.number(row.get(k)) and row[k]>0 for row in (obs,metrics)
               for k in ("area","leakage","power")) or obs["power"]>1.05*metrics["power"]:
        return None
    if (metrics["time_unit"]!="ps" or not -6<=metrics["setup_wns"]<0
        or not 1<=metrics["setup_violating_endpoints"]<=5 or metrics["setup_tns"]>=0
        or metrics["hold_wns"]<8 or metrics["hold_tns"]!=0
        or metrics["hold_violating_endpoints"] or not metrics["drc_violations"]
        or sorted(screen["risks"])!=["area","leakage"]
        or obs["setup_tns"]!=0 or obs["setup_wns"]<0 or obs["setup_violating_endpoints"]
        or obs["hold_tns"]!=0 or obs["hold_wns"]<0 or obs["hold_violating_endpoints"]
        or not all(ev.number(obs[k]) and obs[k]>metrics[k]*1.05 for k in ("area","leakage"))):
        return None
    edits=port.targets(metrics)
    if edits["uncovered"] or not edits["edits"]:
        return None
    return dict(version="setup-107",setup_margin_ps=ceil(-metrics["setup_wns"])+2,
                hold_margin_ps=0,route=edits,keep_mapper=True,apply=False)


def amend(cfg, plan):
    s=plan["setup_margin_ps"]
    check(type(s) is int and 3<=s<=8 and plan["hold_margin_ps"]==0 and
          not any(x in cfg for x in ("SETUP_SLACK_MARGIN","HOLD_SLACK_MARGIN","R2G_STRUCTURAL")),
          "ambiguous repair margin")
    return cfg+f"\noverride export SETUP_SLACK_MARGIN = {s}\n"


def commands(raw, margin):
    """Exact commands for this version of the private OpenROAD flow."""
    check(type(margin) is int and 0<=margin<=8, "unexpected margin")
    observed=[ln for ln in raw.splitlines() if ln.startswith("repair_timing ")]
    main=f"repair_timing -setup_margin {margin} -hold_margin 0 -repair_tns 100 "
    first=main+"-setup -skip_last_gasp -sequence unbuffer,sizeup,swap,vt_swap -verbose"
    post='repair_timing -setup -sequence "vt_swap reroute" -skip_last_gasp -repair_tns 0 -verbose'
    if margin:post+=f" -setup_margin {margin}"
    check(observed==[first,main+"-verbose",main+"-verbose",post],"unexpected repair sequence")
    return observed

