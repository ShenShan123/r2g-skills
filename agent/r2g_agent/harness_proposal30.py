"""Menu-free, single-pass post-CTS ECO proposals on paired physical measurements.

The host verifies receipts and issues the numeric request. The provider selects
opcodes and parameter digits. Neither side interprets model text as shell or Tcl.
"""
from __future__ import annotations

from . import harness_forge as forge, harness_promotion as hp, rsi_evidence as ev


SCHEMA = "r2g-setup-proposal-30-v1"
FIELDS = ("setup_tns", "setup_wns", "setup_violating_endpoints", "hold_tns", "hold_wns",
          "hold_violating_endpoints", "drc_violations", "area", "power", "leakage")
OPS = {"S": "setup", "B": "buffer", "P": "power"}
SYSTEM = ("You design an OpenROAD pre-route repair after a metal-rule change. "
          "Keep DRC clean. Improve setup TNS and protect WNS and failing endpoint count "
          "relative to Original. Protect hold and limit area, power and leakage increases to 5%. "
          "Generate a short ECO. S requires a two-digit setup margin (01..80 ps) and "
          "three-digit path coverage (001..100 percent). B takes a two-digit slew margin "
          "(01..30). P takes a two-digit power recovery percentage (01..20). "
          "Use S exactly once. B and P are optional and may occur once each. "
          "E ends a sequence shorter than three operations. Output only codes and digits.")


def _metrics(m):
    ev.check(type(m) is dict and set(m) == set(FIELDS)
             and all(ev.number(x) and abs(x) < 1e20 for x in m.values())
             and all(m[k] > 0 for k in hp.PPA), "invalid measurement")
    # Only aggregate counts cross the model boundary. No rule names or paths.
    n = m["drc_violations"]
    ev.metrics(dict(m, lvs="clean", time_unit="ps", drc_rules={"count": n} if n else {}))


def _body(original, control):
    _metrics(original)
    _metrics(control)
    ev.check(control["setup_tns"] < 0 and not control["hold_tns"]
             and not control["drc_violations"], "expected a setup-only metal control")
    delta = {k: control[k] - original[k] for k in FIELDS}
    regressions = [k for k in FIELDS if (
        control[k] < min(0, original[k]) if k.endswith(("_tns", "_wns"))
        else control[k] > original[k] * (1.05 if k in hp.PPA else 1))]
    return dict(schema=SCHEMA, original=original, control=control, delta=delta,
                regressions=regressions, units="ps")


def task(original_metrics, control_metrics):
    """The physical verifier owns provenance. No design or artifact IDs enter the prompt."""
    for m in (original_metrics, control_metrics):
        hp._proof(m)
    body = _body(*({k: m[k] for k in FIELDS} for m in (original_metrics, control_metrics)))
    return dict(body, request=ev.digest(body))


def prompt(payload):
    body = _body(payload["original"], payload["control"])
    ev.check(payload == dict(body, request=ev.digest(body))
             and ev.digest({k:v for k,v in payload.items() if k != "request"}) == payload["request"],
             "task or delta drift")
    rows = ["ASAP7 RVT. Values are Original, metal Control, then Control minus Original."]
    for k in FIELDS:
        values = " ".join(format(body[phase][k], ".9g") for phase in ("original","control","delta"))
        rows.append(k + " " + values)
    rows.append("Regressions " + (", ".join(body["regressions"]) or "none"))
    rows.append("Output ECO code")
    return "\n".join(rows)


def generate(pick):
    """Constrain syntax and action scope, leaving every parameter to the model."""
    code = []
    def token(allowed):
        choices = "".join(sorted(allowed))
        value = pick(choices)
        ev.check(type(value) is str and len(value) == 1 and value in choices, "invalid generated symbol")
        code.append(value)
        return value

    actions = []
    remaining = set(OPS)
    while remaining:
        choices = set(remaining)
        if "S" not in remaining:
            choices.add("E")
        op = token(choices)
        if op == "E":
            break
        remaining.remove(op)
        name = OPS[op]
        step = [name]
        for upper in forge.LIMITS[name]:
            width = len(str(upper))
            numbers = [str(n).zfill(width) for n in range(1, upper+1)]
            digits = ""
            for i in range(width):
                digits += token({v[i] for v in numbers if v.startswith(digits)})
            step.append(int(digits))
        actions.append(step)
    return "".join(code), forge.build(actions)


def accept(task, answer, *, model):
    """Recheck model and request identity, generated grammar, billing and script."""
    text = prompt(task)
    ev.check(type(answer) is dict and set(answer) == {
        "request","model","prompt","code","program","tokens","prefill","seconds"}
        and type(model) is str and model and answer["model"] == model
        and answer["request"] == task["request"]
        and answer["prompt"] == ev.digest([SYSTEM,text])
        and type(answer["code"]) is str and 1 <= len(answer["code"]) <= 12
        and type(answer["prefill"]) is int and 0 < answer["prefill"] <= 1024
        and type(answer["tokens"]) is int
        and answer["tokens"] == answer["prefill"] + len(answer["code"])
        and ev.number(answer["seconds"]) and answer["seconds"] > 0, "invalid model receipt")
    symbols = iter(answer["code"])
    code, program = generate(lambda choices: next(symbols, ""))
    ev.check(code == answer["code"] and forge.validate(answer["program"]) == program,
             "trailing symbols or different program")
    return program
