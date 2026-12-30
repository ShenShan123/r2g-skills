"""Additional CTS probes derived from one signed ASAP7 RVT timing path.

No unconstrained script or model-supplied gate name is accepted. The caller
must still authorize, measure on a restored checkpoint, route and sign off.
"""
from __future__ import annotations

import re

from . import (harness_closure37 as closure, harness_diagnosis33 as diag,
               harness_forge as forge, harness_physical as ph,
               harness_timing36 as timing, rsi_evidence as ev)


# Pin-compatible, single-output RVT combinational gates only. Do not use a
# generic drive-strength substitution (e.g. Q and QN are not interchangeable).
_UP = {f"{gate}x{old}_ASAP7_75t_R": f"{gate}x{new}_ASAP7_75t_R"
       for old, new, gates in (
           (1, 2, ("INV", "AND3", "AND4", "AND5", "OR3", "OR4", "OR5",
                   "NAND2", "NAND3", "NOR2", "NOR3", "AO21", "AO22", "AO32",
                   "XOR2", "XNOR2")),
           (2, 3, ("INV",)),
           (2, 4, ("AND2", "OR2")),
       ) for gate in gates}
_LEAF = re.compile(r"_[0-9]{1,16}_")


def _swap(pin):
    """Tcl variable scope local to the ECO, with runtime master checks."""
    leaf, source = pin.owner, pin.cell
    ev.check(_LEAF.fullmatch(leaf) and source in _UP, "unsupported data arc")
    target = _UP[source]
    return f"""apply {{{{}} {{
set cell [[ord::get_db_block] findInst {leaf}]
set replacement [[ord::get_db] findMaster {target}]
if {{$cell eq "NULL" || [$cell isDoNotTouch] || [$cell isFixed] || [[$cell getMaster] getName] ne "{source}"}} {{error "unavailable leaf"}}
if {{$replacement eq "NULL" || ![$cell swapMaster $replacement] || [[$cell getMaster] getName] ne "{target}"}} {{error "swap failed"}}
}}}}
"""


def _arcs(path):
    """Rank eligible data arcs by observed delay, breaking ties by slew and load."""
    rows = diag._pins(path["text"].partition("data arrival time")[0])
    start = next(i for i, pin in enumerate(rows) if pin.fanout is not None and
                 (pin.owner == path["startpoint"] or
                  (pin.cell == "in" and pin.name == path["startpoint"])))
    candidates = []
    for i in range(start + 2, len(rows)):
        pin, load = rows[i], rows[i - 1]
        if (pin.fanout and pin.delay > 0 and pin.name.endswith("/Y")
                and pin.cell in _UP and _LEAF.fullmatch(pin.owner)
                and load.fanout is None and load.owner == pin.owner and load.cell == pin.cell
                and pin.owner not in (path["startpoint"], path["endpoint"])):
            candidates.append((i, pin))
    candidates.sort(key=lambda row: (-row[1].delay, -row[1].slew, -row[1].fanout))
    return candidates


def targeted(project, parent):
    """Derive at most two additional deterministic options from the signed report."""
    m = parent["metrics"]
    ev.metrics(m)
    if (not parent.get("path_report") or m["drc_violations"] or m["hold_wns"] <= 0
            or not -80 <= m["setup_wns"] < 0 or m["setup_violating_endpoints"] > 64):
        return {}
    ev.check(re.fullmatch(r"RUN_[a-zA-Z0-9_-]+", parent["run"]), "invalid run tag")
    source = project / "backend" / parent["run"] / "reports_orfs/6_finish.rpt"
    report = ph._read(source, parent["path_report"]).decode(errors="replace")
    diagnosis = diag.diagnose(report)
    ev.check(diagnosis == parent["diagnosis"], "changed diagnosis")
    e, kind = diagnosis["evidence"], diagnosis["mechanism"]
    if (e["invalid"] or not e["logic_depth"] or e["hold_slack"] is None
            or e["hold_slack"] <= 0 or kind in ("clean", "hold_risk")):
        return {}
    paths, invalid = diag._paths(report.replace("\r\n", "\n"))
    path = paths["max"]
    ev.check(not invalid and path["violated"]
             and abs(path["slack"] - m["setup_wns"]) <= .011
             and abs(e["hold_slack"] - m["hold_wns"]) <= .011, "unmatched path slack")
    options = {}
    if kind in ("high_fanout", "interconnect"):
        # Try fixing transition/load violations before setup. The normal
        # placement and timing queries still follow each bounded action.
        options["path_v38_load"] = forge.tcl(forge.build([["buffer", 8], ["setup", 1, 50]]))
    arcs = _arcs(path)
    if not arcs:
        return options
    defaults = timing.programs(m)
    light = defaults["light"]
    prior = (closure._targets(path, kind, light) if "pin_first" in defaults else {})
    legalize = "detailed_placement\ncheck_placement -verbose\n"
    for _, pin in arcs:
        # Skip duplicate single-gate probes already in the R37 portfolio.
        single = light.replace("estimate_parasitics", _swap(pin) + legalize + "estimate_parasitics", 1)
        if single not in prior.values():
            options["path_v38_arc"] = single
            break
    index, hot = arcs[0]
    if kind == "logic_depth":
        # Avoid adding input capacitance to the first resized gate's output.
        other = next((p for i, p in arcs[1:] if abs(i - index) > 2 and p.owner != hot.owner), None)
        if other:
            edits = _swap(hot) + _swap(other) + legalize
            options["path_v38_pair"] = light.replace("estimate_parasitics", edits + "estimate_parasitics", 1)
    elif kind == "clock_skew" and "path_clock_4" in prior:
        # The existing R37 launch-leaf checks apply. Legalize both changes
        # together. Do not bypass the hold guard or append a hold repair.
        options["path_v38_skew"] = prior["path_clock_4"].replace(legalize, _swap(hot) + legalize, 1)
    return options
