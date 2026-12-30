"""Synthesize bounded post-CTS interventions. No model-supplied executable text.

The functions up to tcl() are also used standalone on the private worker.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re

SCHEMA = "r2g-eco-1"
LIMITS = {"setup": (80, 100), "buffer": (30,), "power": (20,)}
ACTIONS = {"setup": "repair_timing -setup -setup_margin {} -repair_tns {}",
           "buffer": "repair_design -slew_margin {}",
           "power": "repair_timing -recover_power {}"}
POST = [["legalize"], ["estimate"]]


def validate(program):
    """No arbitrary Tcl, file paths, variable names, floating point or booleans."""
    if (type(program) is not dict or set(program) != {"schema", "steps"}
            or program["schema"] != SCHEMA or type(program["steps"]) is not list
            or len(program["steps"]) not in (3, 6, 9)):
        raise ValueError("invalid ECO envelope")
    steps = program["steps"]
    for i in range(0, len(steps), 3):
        action = steps[i]
        if (type(action) is not list or not action or type(action[0]) is not str
                or action[0] not in LIMITS or len(action)-1 != len(LIMITS[action[0]])
                or any(type(n) is not int or not 1 <= n <= cap
                       for n, cap in zip(action[1:], LIMITS[action[0]]))
                or steps[i+1:i+3] != POST):
            raise ValueError("invalid ECO step or missing legalization and re-estimation")
    return program


def build(actions):
    return validate(dict(schema=SCHEMA, steps=[x for a in actions for x in
                                              (list(a), ["legalize"], ["estimate"])]))


def tcl(program):
    lines = ['puts "R2G_ECO_BEGIN"', 'estimate_parasitics -placement']
    for step in validate(program)["steps"][::3]:
        lines.extend([ACTIONS[step[0]].format(*step[1:]), "detailed_placement",
                      "check_placement -verbose", "estimate_parasitics -placement"])
    return "\n".join(lines+['puts "R2G_ECO_END"', ""])


def docs(text):
    """Retrieve signatures only from the installed OpenROAD help, strip free text."""
    ops = {}
    specs = {"repair_timing": ["-setup", "-setup_margin", "-repair_tns", "-recover_power"],
             "repair_design": ["-slew_margin"], "estimate_parasitics": ["-placement"],
             "detailed_placement": [], "check_placement": ["-verbose"]}
    for cmd, flags in specs.items():
        found = re.search(r"^"+cmd+r"\b.*(?:\n[ \t]+.*)*", text, re.M)
        if not found or any(not re.search(re.escape(f)+r"\b",found[0]) for f in flags):
            raise ValueError("installed tool does not document "+cmd)
        ops[cmd] = flags
    return dict(sha256=sha256(text.encode()).hexdigest(), commands=ops)


def trigger(metrics, *, support, budget, limit, remaining, novelty=True):
    """The caller supplies remaining seconds after sunk jobs. Never borrow a future vote."""
    from . import rsi_evidence as ev
    ev.metrics(metrics)
    ev.check(all(type(n) is int and n >= 0 for n in (support, remaining, limit, budget))
             and 0 < limit <= 600, "invalid ECO budget")
    mode, reason = "light", "closed_or_out_of_scope"
    if metrics["setup_tns"] < 0 and metrics["hold_tns"] == 0 and not metrics["drc_violations"]:
        if budget < limit or not remaining:
            reason = "insufficient_budget_or_demand"
        elif support >= 2 and remaining >= 4 and budget >= 4*limit and novelty:
            mode, reason = "deep", "recurring_unresolved_failure"
        else:
            mode, reason = "local", "limited_support_or_payback"
    attempts = min(budget//limit,remaining, {"light":0, "local":1, "deep":6}[mode])
    return dict(mode=mode, reason=reason, attempts=attempts, reserve_s=attempts*limit,
                limit_s=limit, calls={"light":0,"local":1,"deep":2}[mode])


def synthesize(metrics, previous=()):
    """Induce a margin and coverage from residual slack and the affected endpoints.

    Increase the fraction of targeted paths on a tie, try a different repair
    mechanism after a regression. Values are in the installed ASAP7 ps units.
    """
    from . import rsi_evidence as ev
    ev.metrics(metrics)
    ev.check(metrics["setup_tns"] < 0 and metrics["setup_wns"] < 0 and
             not metrics["drc_violations"] and not metrics["hold_tns"],"not a setup-only residual")
    slack = -metrics["setup_wns"]
    density = -metrics["setup_tns"]/slack
    margin = min(80,max(1,math.ceil(slack/2)))
    coverage = min(100,max(10,math.ceil(100*density/metrics["setup_violating_endpoints"])))
    setup = ["setup",margin,coverage]
    buf = ["buffer",min(30,math.ceil(margin/2))]
    full = ["setup",min(80,margin*2),100]
    options = [[setup], [full], [buf,setup], [buf,full], [setup,["power",10]], [full,buf,setup]]
    endpoints = any("setup_violating_endpoints" in r.get("revisit", ()) for r in previous)
    if endpoints:
        # A better aggregate can hide new failures. Back off the positive
        # guardband and cover all endpoints, then isolate the critical path.
        options[:0] = [[["setup", 1, 100]], [["setup", 1, 1]]]
    seen = {ev.digest(validate(row["program"])) for row in previous}
    if previous and previous[-1]["reason"] not in ("no_gain","improved") and not endpoints:
        options[1:4] = options[2:4]+options[1:2]
    return next((build(o) for o in options if ev.digest(build(o)) not in seen), None)


def packet(metrics, diagnostic, installed, prior=()):
    """Compact provider-neutral task, without report text, paths or design identity."""
    from . import rsi_evidence as ev
    ev.metrics(metrics)
    fields = ["drc_violations", "setup_wns", "setup_tns", "setup_violating_endpoints",
              "hold_tns", "hold_wns", "hold_violating_endpoints"]
    data = dict(schema="r2g-eco-task-1", stage="ASAP7 RVT post CTS, before global route",
                objective="Reduce setup TNS without new DRC, hold or PPA regression.",
                units="ps", current={k:metrics[k] for k in fields},
                diagnostic=diagnostic["context"], help=docs(installed),
                previous=[dict(program=validate(x["program"]), reason=x["reason"])
                          for x in list(prior)[-4:]], bounds=LIMITS,
                output="Compose 1-3 actions. setup(margin_ps,tns_percent), buffer(slew_margin), "
                       "power(recover_percent). Each action is legalized and re-estimated.")
    return json.loads(json.dumps(dict(data, request=ev.digest(data)), allow_nan=False))


def accept(task, answer):
    """Accept an adapter's data, never Python, shell or raw model-generated Tcl."""
    from . import rsi_evidence as ev
    ev.check(task["request"] == ev.digest({k:v for k,v in task.items() if k != "request"})
             and set(answer) == {"request","model","tokens","program"}
             and answer["request"] == task["request"]
             and type(answer["model"]) is str and re.fullmatch(r"[a-zA-Z0-9@._/-]{1,128}",answer["model"])
             and type(answer["tokens"]) is int and 0 < answer["tokens"] <= 4096,
             "invalid adapter response, budget or task digest")
    return validate(answer["program"])


def python_source(program):
    """Compile a standalone, reviewable, read-only interpreter of the ECO outcome."""
    actions = validate(program)["steps"][::3]
    keys = ["setup_wns","setup_tns","setup_violating_endpoints","hold_tns","drc_violations"]
    if any(a[0] == "buffer" for a in actions):
        keys.append("area")
    if any(a[0] == "power" for a in actions):
        keys.extend(["leakage","power"])
    return f'''"""Generated for post-CTS diagnosis. No scoring or promotion authority."""
ACTIONS = {actions!r}
FIELDS = {keys!r}


def diagnose(before, after):
    if after is None:
        return {{"result": "missing"}}
    delta = {{k: after[k] - before[k] for k in FIELDS}}
    return {{"delta": delta, "revisit": [k for k, v in delta.items()
            if (v < 0 if k.endswith(("_wns", "_tns")) else v > 0)]}}


if __name__ == "__main__":
    import json, sys
    receipt = json.load(sys.stdin)
    print(json.dumps(diagnose(receipt["control"], receipt["candidate"]), sort_keys=True))
'''


def materialize(path, program, task, source):
    """Render a reproducible, non-installed recipe. Never source files from this folder."""
    from . import rsi_evidence as ev
    text = tcl(program)
    analysis = python_source(program)
    recipe = dict(platform="asap7", vt="RVT", requires=["asap7_upper_metal_skip"],
                  hook="PRE_GLOBAL_ROUTE_TCL", stages=["route", "finish", "signoff"],
                  program=program, task=task["request"], source=source,
                  sha256={k:sha256(s.encode()).hexdigest() for k,s in
                          (("eco.tcl",text), ("diagnose.py",analysis))},
                  promotion_authorized=False)
    target = Path(path)/ev.digest(recipe)
    target.mkdir(parents=True,exist_ok=False,mode=0o700)
    for name, data in (("eco.tcl",text), ("diagnose.py",analysis),
                       ("Recipe.json",json.dumps(recipe,sort_keys=True,indent=2)+"\n")):
        (target/name).write_text(data)
    return target
