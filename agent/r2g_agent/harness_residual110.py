"""Bounded margin diagnostic for verified, recovered, upper-metal layouts."""
from math import ceil
import re
from . import harness_portfolio52 as port, rsi_evidence as ev

ARMS=("route_only", "setup_reserve")


def alternatives(metrics):
    ev.metrics(metrics)
    if not (metrics["time_unit"]=="ps" and metrics["lvs"]=="clean" and
            metrics["setup_tns"]<0 and -6<=metrics["setup_wns"]<0 and
            0<metrics["setup_violating_endpoints"]<=5 and metrics["hold_wns"]>=8 and
            metrics["hold_violating_endpoints"]==metrics["hold_tns"]==0 and
            metrics["drc_violations"]>0 and all(
                re.fullmatch(r"M[567]\.S\.[0-9]+",k) for k,v in metrics["drc_rules"].items() if v)):
        return {}
    plan=port.targets(metrics)
    if plan["edits"]!={"TECH_LEF":port.UM} or plan["uncovered"]:
        return {}
    return {name:dict(version="residual-110",setup_margin_ps=margin,hold_margin_ps=0,
                      route=plan,keep_mapper=True,apply=False)
            for name,margin in zip(ARMS,(0,ceil(-metrics["setup_wns"])+2))}

