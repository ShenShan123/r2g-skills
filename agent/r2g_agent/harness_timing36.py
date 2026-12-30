"""Bounded setup exploration on a previously signed ASAP7 RVT parent.

The CTS estimate can only decide whether to route. It never counts as a
repair. A routed selection must independently pass all physical checks.
"""
from __future__ import annotations

import hashlib
import json
import re
from . import harness_forge as forge, rsi_evidence as ev

FLOOR = 0.005
GLOBAL = """puts "R2G_ECO_BEGIN"
estimate_parasitics -placement
set_global_sizing_config -max_iterations 3 -include_clock_network false
repair_timing -setup -phases GLOBAL_SIZING
detailed_placement
check_placement -verbose
estimate_parasitics -placement
puts "R2G_ECO_END"
"""


def programs(metrics):
    ev.metrics(metrics)
    ev.check(metrics["setup_tns"] < 0 and metrics["hold_tns"] == 0
             and metrics["drc_violations"] == 0, "need a physically clean setup case")
    light = forge.tcl(forge.build([["setup", 1, 50]]))
    dynamic = forge.tcl(forge.synthesize(metrics))
    result = {"light": light, "sizing": GLOBAL}
    # Available only for the R37 probe. Reorder equivalent inputs before
    # sizing or removing buffers. No clock edits and no extra Vt libraries.
    if metrics["setup_wns"] >= -20 and metrics["setup_violating_endpoints"] <= 16:
        result["pin_first"] = """puts "R2G_ECO_BEGIN"
estimate_parasitics -placement
repair_timing -setup -sequence "swap sizeup unbuffer buffer" -repair_tns 100 -setup_margin 1
detailed_placement
check_placement -verbose
estimate_parasitics -placement
puts "R2G_ECO_END"
"""
    if dynamic != light:
        result["adaptive"] = dynamic
    return result


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def measure(log):
    markers = ("BEFORE", "R2G_ECO_BEGIN", "R2G_ECO_END", "AFTER", "FINISH")
    lines = log.splitlines()
    ev.check(tuple(x for x in lines if x in markers) == markers and "[ERROR" not in log,
             "incomplete CTS measurement")
    before = "\n".join(lines[lines.index("BEFORE")+1:lines.index("R2G_ECO_BEGIN")])
    after = "\n".join(lines[lines.index("AFTER")+1:lines.index("FINISH")])
    def extract(text):
        fields = {}
        for which, phase in (("max", "setup"), ("min", "hold")):
            for cmd, key in (("tns", "tns"), ("worst slack", "wns")):
                hits = re.findall(r"^" + cmd + " " + which + r" (\S+)$", text, re.M)
                ev.check(len(hits) == 1, "missing or duplicate timing value")
                val = float(hits[0])
                ev.check(ev.number(val) and (key != "tns" or val <= 0), "invalid estimate")
                fields[phase + "_" + key] = val
        return fields
    return {"before": extract(before), "after": extract(after)}


def choose(metrics, rows, *, incumbent=None, targets=None):
    """Only compare trials from the same checkpoint. Re-play an installed hook as control."""
    options = programs(metrics)
    if targets:
        from . import harness_closure37 as closure
        options.update(targets)
        ev.check(all(closure.hold_rescue(k, rows) for k in rows if k in targets),
                 "unjustified hold rescue")
    ev.check(incumbent is None or incumbent in rows, "missing installed control")
    baseline = None
    for name, record in rows.items():
        ev.check(name in options and record["program"] == digest(options[name]), "unexpected program")
        ev.check(record["rc"] == 0 and record["source"] == next(iter(rows.values()))["source"],
                 "wrong status or checkpoint")
        if baseline is None:
            baseline = record["before"]
        ev.check(record["before"] == baseline, "different starting STA")
        for snap in (record["before"], record["after"]):
            ev.check(all(ev.number(snap[k]) for k in ("setup_tns", "setup_wns", "hold_wns", "hold_tns"))
                     and snap["setup_tns"] <= 0 and snap["hold_tns"] <= 0, "invalid estimate")
    ref = rows[incumbent]["after"] if incumbent else baseline
    if not ref:
        return {"selection": None, "reason": "no_valid_measurement"}
    if ref["setup_tns"] >= 0:
        return {"selection": None, "reason": "no_estimated_deficit"}
    eligible = {}
    for name, record in rows.items():
        m = record["after"]
        gain = 1 - m["setup_tns"] / ref["setup_tns"]
        if (m["setup_tns"] - ref["setup_tns"] >= FLOOR * abs(ref["setup_tns"])
                and m["setup_wns"] >= ref["setup_wns"]
                and m["hold_tns"] >= ref["hold_tns"] and m["hold_wns"] >= min(0, ref["hold_wns"])):
            eligible[name] = gain
    # An extra hold pass is a rescue, not a reason to displace a safe
    # standalone repair. Apply this on recheck as well as during probing.
    direct = [key for key in eligible if not key.endswith("_hold")]
    choice = max(direct or eligible, key=lambda n: (
        eligible[n], not n.startswith("path_"), n != "pin_first", n == "light",
        not n.startswith("path_v38_"), n), default=None)
    return {"selection": choice, "gain": eligible.get(choice), "eligible": eligible,
            "reason": "best_cts_estimate" if choice else "no_safe_estimated_gain"}


def routed_risks(base, protected, obs, *, min_gain=FLOOR):
    """Reject even under the optimistic assumption of a clean deck. Never sign a proxy."""
    ev.check(ev.number(min_gain) and 0 <= min_gain < 1, "invalid fractional floor")
    projected = dict(protected, **obs)
    projected.update(drc_violations=0, drc_rules={}, lvs="clean")
    ev.metrics(projected)
    score = ev.grade(base, projected)
    parent = ev.grade(base, protected)
    if score is None or parent is None or score <= parent:
        return ["no_score_gain"]
    old, new = protected["setup_tns"], projected["setup_tns"]
    if (old < 0 and new < 0 and not protected["drc_violations"]
            and (new - old) < min_gain * abs(old)):
        return ["small_timing_gain"]
    return []


def signoff_value(protected, observed, seconds, minimum):
    """Price only the remaining A+B+LVS work. A complete fix bypasses the rate floor."""
    before, after = protected["setup_tns"], observed["setup_tns"]
    ev.check(ev.number(seconds) and seconds > 0 and ev.number(minimum) and minimum >= 0
             and ev.number(before) and ev.number(after) and before < after <= 0,
             "invalid routed gain or signoff estimate")
    gain = 100 * (1 - after/before)
    rate = gain * 3600 / seconds
    ev.check(ev.number(rate), "invalid estimated gain per hour")
    return dict(estimated_signoff_s=seconds, setup_gain_pct=gain,
                pct_per_signoff_hour=rate, minimum=minimum,
                worthwhile=after == 0 or rate >= minimum)


def incumbent(project):
    """Only the previously audited light hook can serve as a control."""
    from . import harness_policy35 as policy
    text = (project/"constraints/config.mk").read_text()
    if "PRE_GLOBAL_ROUTE_TCL" not in text:
        return None
    old = project / "constraints/rsi33.tcl"
    ev.check(not old.is_symlink() and old.is_file() and old.read_text() == policy.light_program()
             and f"\nexport PRE_GLOBAL_ROUTE_TCL = {old}\n" in text
             and text.count("PRE_GLOBAL_ROUTE_TCL") == 1, "unknown existing hook")
    return "light"


def _program(project, metrics, name, parent):
    if name.startswith("path_"):
        from . import harness_closure37 as closure
        ev.check(parent and metrics == parent["metrics"], "missing path evidence")
        options = closure.targeted(project, parent)
        if name.startswith("path_v47_"):
            from . import harness_rescue47 as rescue
            options.update(rescue.options(project,parent))
        if name.startswith("path_v42_"):
            from . import harness_mechanism42 as cross
            options.update(cross.options(parent))
        if name.startswith("path_v38_"):
            from . import harness_variants38
            options.update(harness_variants38.targeted(project, parent))
    else:
        options = programs(metrics)
    ev.check(name in options, "unknown timing refinement")
    return options[name]


def install(project, metrics, name, *, parent=None):
    """Install an approved static or bounded numeric action on a scratch copy."""
    from . import harness_policy35 as policy
    text = _program(project, metrics, name, parent)
    cfg = project / "constraints/config.mk"
    hook = project / "constraints/rsi36.tcl"
    ev.check(not cfg.is_symlink() and not hook.is_symlink() and not hook.exists(), "occupied hook")
    contents = cfg.read_text()
    if incumbent(project):
        old = project / "constraints/rsi33.tcl"
        line = f"export PRE_GLOBAL_ROUTE_TCL = {old}\n"
        ev.check(name != "light", "repeated route hook")
        contents = contents.replace(line, "")
    policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL", hook.name, hook=text)
    with hook.open("x") as f:
        f.write(text)
    cfg.write_text(contents + f"\nexport PRE_GLOBAL_ROUTE_TCL = {hook}\n")


def route_evidence(project, run, current, name):
    """A candidate must actually descend from the chosen, fully signed checkpoint."""
    verify_route(project, run, current, "rsi36.tcl", _program(project, current["metrics"], name, current))


def verify_route(project, run, current, hook, program):
    from . import harness_physical as ph, harness_reuse33 as cache
    parent = project / "backend" / current["run"]
    ev.check(ph._read(project / "constraints" / hook) == program.encode(), "changed hook")
    meta = ph._json(ph._read(run / "run-meta.json"))
    ev.check(meta.get("make_status") == 0 and meta.get("finish_completed") is True
             and meta["run_tag"] == run.name, "incomplete route")
    info = ph._json(ph._read(run / "resume_meta.json"))
    ev.check(info["from_stage"] == "route" and info["enforced"] is True and
             info["reused_stages"] == ["synth", "floorplan", "place", "cts"], "wrong stage resume")
    for stage, artifact in zip(info["reused_stages"],
                               ("1_synth.odb", "2_floorplan.odb", "3_place.odb", "4_cts.odb")):
        row = info["parent_lineage"][stage]
        ev.check(row["verified"] is True and row["source"] == "recorded" and
                 row["artifact"] == artifact and row["parent_sha256"] == row["sha256"] ==
                 cache.file_digest(parent/"results"/artifact) == cache.file_digest(run/"results"/artifact),
                 "unverified checkpoint")
    for f in ("4_cts.sdc", "1_2_yosys.v"):
        actual = cache.file_digest(run/"results"/f)
        ev.check(actual == cache.file_digest(parent/"results"/f), "changed upstream artifact")
    log = ph._read(run/"flow.log")
    ev.check(log.count(b"R2G_ECO_BEGIN") == log.count(b"R2G_ECO_END") == 1 and
             log.index(b"R2G_ECO_BEGIN") < log.index(b"R2G_ECO_END"), "hook not executed once")
    ev.check(cache.file_digest(run/"results/6_final.gds") != current["metrics"]["gds"],
             "layout unchanged")


def recheck(project, parent, receipt, *, evolution=None, crossed=False):
    """Bind all trials to the selected parent again immediately before dispatch."""
    from . import harness_reuse33 as cache, harness_probe36 as probe, harness_physical as ph
    manifest = receipt["manifest"]
    context = manifest["context"]
    folder = project / "backend" / parent["run"] / "results"
    ev.check(context["options"]["run"] == parent["run"] and context["stage"] == "4_cts"
             and context["top"] == json.loads((project/"metadata.json").read_bytes())["top"]
             and context["tools"] == {"openroad": ph.TOOLS["binary"], "kit": digest(probe.KIT)}
             and context["options"]["platform"] == "asap7" and context["sources"] == parent["rtl"]
             and context["sdc"] == manifest["files"]["4_cts.sdc"]
             and cache.seal(folder, context) == manifest, "changed branch input")
    rows = {name: t for name, t in receipt["trials"].items() if t["rc"] == 0}
    ev.check(all(t["source"] == cache.digest(manifest) for t in rows.values()), "wrong CTS source")
    targets = None
    if any(k.startswith("path_") for k in rows):
        from . import harness_closure37 as closure
        targets = closure.targeted(project, parent)
    if crossed:
        from . import harness_mechanism42 as cross
        ev.check(evolution is None and receipt.get("cross42") == cross.VERSION, "unverified R42 receipt")
        extras=cross.options(parent)
        ev.check(receipt.get("fallback42",False) is (crossed=="fallback"), "wrong R42 mode")
        if crossed == "fallback":
            from .harness_revision42 import allow_fallback
            regular={k:v for k,v in rows.items() if not k.startswith(cross.PREFIX)}
            ordinary=choose(parent["metrics"],regular,incumbent=incumbent(project),targets=targets)
            if any(k.startswith(cross.PREFIX) for k in rows):
                enabled=allow_fallback(project, parent, dict(receipt,plan=ordinary,trials=regular),
                                       incumbent=incumbent(project))
                ev.check(enabled and set(regular)>=set(programs(parent["metrics"]))-{"sizing"},
                         "extra repair would replace or bypass an original action")
            extras={k:v for k,v in extras.items() if k==cross.PREFIX+"A"}
        targets=dict(targets or {},**extras)
    else:
        ev.check("cross42" not in receipt, "unexpected hypothesis")
    if evolution is not None:
        from . import harness_rsi38 as rsi
        targets = rsi.recheck(project, parent, receipt, evolution)
    else:
        ev.check("evolution" not in receipt, "unexpected policy")
    plan = choose(parent["metrics"], rows, incumbent=incumbent(project), targets=targets)
    ev.check(plan == receipt["plan"], "changed CTS decision")
    return plan
