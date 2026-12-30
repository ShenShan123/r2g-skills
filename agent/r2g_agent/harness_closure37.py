"""One route-only attempt for residual setup error on qualified ASAP7 RVT designs."""
from __future__ import annotations

import json
import math
import re
from . import harness_physical as ph, harness_timing36 as timing, rsi_evidence as ev

ARM = "residual"
HOOK = "rsi37.tcl"


def feedback(metrics, grt_wns):
    """Estimate optimism in global-route STA in ps. Never alter the SDC."""
    ev.metrics(metrics)
    ev.check(ev.number(grt_wns), "invalid GRT slack")
    signed = metrics["setup_wns"]
    bias = grt_wns - signed
    margin = math.ceil(bias) + 1
    decision = dict(grt_ps=grt_wns, final_ps=signed, bias_ps=bias, margin_ps=None)
    if (not metrics["drc_violations"] and metrics["hold_tns"] == 0 and
            -20 <= signed < 0 and metrics["setup_violating_endpoints"] <= 16
            and 2 <= margin <= 25):
        decision["margin_ps"] = margin
    return decision


def measure(project, parent):
    folder = project / "backend" / parent["run"] / "logs"
    raw = ph._read(folder / "5_1_grt.json")
    # OpenROAD emits one JSON entry per routing iteration for some counters.
    # Only the two terminal measurements are consumed. Neither can be ambiguous.
    errors = "globalroute__flow__errors__count"
    slack = "globalroute__timing__setup__ws"
    def terminal(pairs):
        fields = {}
        for key, value in pairs:
            if key in (errors, slack):
                ev.check(key not in fields and ev.number(value), "invalid terminal GRT metric")
                fields[key] = value
        return fields
    sta = json.loads(raw, object_pairs_hook=terminal)
    ev.check(isinstance(sta, dict) and sta.get(errors) == 0 and slack in sta, "invalid GRT report")
    result = feedback(parent["metrics"], sta[slack])
    result["grt_sha256"] = ph._sha(raw)
    return result


def select(project, parent, receipt, record):
    """Only fill an R36 blind spot following a successful, inconclusive CTS screen."""
    plan = receipt["plan"]
    trials = receipt["trials"]
    if (plan["selection"] is not None or
            plan["reason"] not in ("no_estimated_deficit", "no_safe_estimated_gain")
            or not trials or receipt.get("denied") or any(t["rc"] != 0 for t in trials.values())
            or timing.incumbent(project) is not None):
        return None
    result = measure(project, parent)
    record["route_feedback"] = result
    return ARM if result["margin_ps"] is not None else None


def program(margin):
    ev.check(type(margin) is int and 2 <= margin <= 25, "out of range setup margin")
    return ('puts "R2G_ECO_BEGIN"\n'
            f'set ::env(SETUP_SLACK_MARGIN) {margin}\n'
            'puts "R2G_ECO_END"\n')


def install(project, parent, approved):
    from . import harness_policy35 as policy
    actual = measure(project, parent)
    ev.check(approved == actual, "changed residual estimate")
    text = program(actual["margin_ps"])
    cfg = project / "constraints/config.mk"
    hook = project / "constraints" / HOOK
    ev.check(not cfg.is_symlink() and not hook.is_symlink() and not hook.exists(), "occupied hook")
    contents = cfg.read_text()
    ev.check("PRE_GLOBAL_ROUTE_TCL" not in contents and "SETUP_SLACK_MARGIN" not in contents,
             "cannot override an existing timing hook or margin")
    policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL", HOOK, hook=text)
    with hook.open("x") as f:
        f.write(text)
    cfg.write_text(contents + f"\nexport PRE_GLOBAL_ROUTE_TCL = {hook}\n")


def verify(project, run, parent, approved):
    ev.check(approved == measure(project, parent), "changed residual estimate")
    margin = approved["margin_ps"]
    script = program(margin)
    timing.verify_route(project, run, parent, HOOK, script)
    log = ph._read(run / "logs/5_1_grt.log").decode(errors="replace")
    ev.check(log.count("R2G_ECO_END") == 1 and re.search(
        r"(?m)^repair_timing .*?-setup_margin " + str(margin) + r"(?:\s|$)",
        log.split("R2G_ECO_END")[1]), "GRT did not use the selected setup margin")


def _resize(leaf, cell, size, light):
    """Generate a single, same-function, same-Vt ECO. Never execute STA text."""
    expected = {"AND4x1": (2,), "INVx1": (2,), "BUFx2": (3, 4)}
    kind = cell.removesuffix("_ASAP7_75t_R")
    pattern = r"clkbuf_[0-9]+_[0-9]+__f_[a-zA-Z0-9_]+" if kind == "BUFx2" else r"_[0-9]+_"
    ev.check(re.fullmatch(pattern, leaf) and len(leaf) <= 128 and kind in expected
             and cell == kind + "_ASAP7_75t_R" and type(size) is int and size in expected[kind],
             "unsupported critical path edit")
    target = kind.rsplit("x", 1)[0] + "x" + str(size) + "_ASAP7_75t_R"
    # Use a local scope so the ORFS hook cannot clobber the caller's variables.
    extra = f"""apply {{{{}} {{
set cell [[ord::get_db_block] findInst {leaf}]
set replacement [[ord::get_db] findMaster {target}]
if {{$cell eq "NULL" || [$cell isDoNotTouch] || [$cell isFixed] || [[$cell getMaster] getName] ne "{cell}"}} {{error "unavailable leaf"}}
if {{$replacement eq "NULL" || ![$cell swapMaster $replacement] || [[$cell getMaster] getName] ne "{target}"}} {{error "swap failed"}}
}}}}
detailed_placement
check_placement -verbose
"""
    return light.replace("estimate_parasitics", extra + "estimate_parasitics", 1)


def _targets(path, mechanism, light):
    from . import harness_diagnosis33 as diag
    launch, sep, capture = path["text"].partition("data arrival time")
    if not sep or not path["violated"]:
        return {}
    rows = diag._pins(launch)
    anchor = next((i for i, x in enumerate(rows) if x.owner == path["startpoint"]
                   and diag._CLOCK_PIN.search(x.name)), None)
    if anchor is None:
        return {}
    if mechanism == "clock_skew":
        def leaf(pins):
            return next((p for p in reversed(pins) if p.fanout is not None and
                         p.owner.startswith("clkbuf_") and p.name.endswith("/Y")), None)
        src, dst = leaf(rows[:anchor]), leaf(diag._pins(capture))
        if (not src or not dst or src.owner == dst.owner or src.cell != "BUFx2_ASAP7_75t_R"
                or not re.fullmatch(r"clkbuf_[0-9]+_[0-9]+__f_[a-zA-Z0-9_]+", src.owner)):
            return {}
        return {f"path_clock_{size}": _resize(src.owner, src.cell, size, light) for size in (3, 4)}
    if mechanism != "logic_depth":
        return {}
    # Test the two highest-fanout eligible gates. Earlier arcs break ties.
    candidates = [p for p in rows[anchor+1:] if p.cell in ("AND4x1_ASAP7_75t_R", "INVx1_ASAP7_75t_R")
                  and p.fanout and p.name.endswith("/Y") and re.fullmatch(r"_[0-9]+_", p.owner)]
    candidates.sort(key=lambda p: -p.fanout)
    return {f"path_gate_{i}": _resize(p.owner, p.cell, 2, light) for i,p in enumerate(candidates[:2])}


def targeted(project, parent):
    """Derive at most two probes from the protected post-route STA report."""
    from . import harness_diagnosis33 as diag
    metrics = parent["metrics"]
    kind = parent.get("diagnosis", {}).get("mechanism")
    if (kind not in ("logic_depth", "clock_skew") or not parent.get("path_report") or
            metrics["hold_wns"] <= 0 or "pin_first" not in timing.programs(metrics)):
        return {}
    source = project / "backend" / parent["run"] / "reports_orfs/6_finish.rpt"
    text = ph._read(source, parent["path_report"]).decode(errors="replace")
    paths, invalid = diag._paths(text)
    diagnosis = diag.diagnose(text)
    ev.check(not invalid and diagnosis == parent["diagnosis"] and paths["max"], "changed critical path")
    ev.check(abs(paths["max"]["slack"] - metrics["setup_wns"]) <= 0.011, "unmatched path slack")
    options = _targets(paths["max"], kind, timing.programs(metrics)["light"])
    if kind == "clock_skew":
        for name, text in list(options.items()):
            options[name + "_hold"] = text.replace('puts "R2G_ECO_END"',
                'repair_timing -hold\ndetailed_placement\ncheck_placement -verbose\n'
                'estimate_parasitics -placement\nputs "R2G_ECO_END"')
    return options


def hold_rescue(name, trials):
    """At most one extra probe when a clock edit wins setup but just misses hold."""
    if not name.endswith("_hold"):
        return True
    key = name.removesuffix("_hold")
    if key not in ("path_clock_3", "path_clock_4"):
        return False
    # Use a stable order even after persisting and sorting the receipt.
    for other in ("path_clock_3", "path_clock_4"):
        trial = trials.get(other, {})
        if trial.get("rc") != 0:
            continue
        post = trial["after"]
        if (post["setup_tns"] == 0 and post["setup_wns"] >= 0 and
                -1 <= post["hold_tns"] < 0 and -.5 <= post["hold_wns"] < 0):
            return key == other
    return False
