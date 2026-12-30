"""Rebuild the R28 development study from frozen prompts and physical receipts."""
from __future__ import annotations

from itertools import permutations
import json
from pathlib import Path

from . import (harness_ablation as ab, harness_lab as lab, harness_physical as ph,
               harness_promotion as hp, rsi_evidence as ev, rsi_runs)


def _read(root, name):
    return json.loads((root / (name + ".json")).read_bytes())


def _write(root, name, value):
    with (root / (name + ".json")).open("x", encoding="utf-8") as f:
        f.write(lab._json(value))


def _snapshot(root, name, policy):
    dest = root / name
    dest.mkdir()
    for filename, text in policy.render().items():
        (dest / filename).write_text(text, encoding="utf-8")


def _verify_history(root, projects, history):
    """Reconstruct every teaching observation against the earlier physical index."""
    index = _read(root, "prior")
    rows = {}
    for key, expected in sorted(index.items(), key=lambda item: item[1]["program"] is not None):
        case = expected["case"]
        ev.check(key == case + "/" + expected["id"], "historical key drift")
        control = rows.get(case + "/control") if expected["program"] is not None else None
        row = ph.verify(root / "prior" / key, projects[case], control=control, compact=True)
        ev.check(row == expected, "historical receipt drift")
        rows[key] = row
    trials = {r["receipt"]:r for r in rows.values() if r["program"] is not None}
    for rec in history:
        case = rec["case"]
        v = lab.observation(projects[case], rows[case + "/control"], trials.pop(rec["receipt"]),
                            phase="discovery", development=rec["development"])
        ev.check(v == rec, "historical observation drift")
    ev.check(not trials, "incomplete history")
    return sum(r["seconds"] for r in rows.values() if r["program"] is None)


def _facts(controls, rows, projects):
    """Retain raw metrics and safety reasons even for branches that score zero."""
    measurements = {}
    for key, row in rows.items():
        case = row["case"]
        p, ct = projects[case], controls[case]
        obs = lab.observation(p, ct, row, phase="discovery", development=[lab.source(p)])
        reason, keep, gain = hp._compare(obs)
        measurements[key] = dict(reason=reason, keep=keep, gain=gain, seconds=row["seconds"],
                                 control=ct["metrics"], candidate=row["metrics"])
    return measurements


def _single(panel, projects, controls, outcomes):
    """Cheap reference. One predeclared, rule-generated action per design, no LLM."""
    jobs, _ = ab.default_jobs(panel, projects, controls)
    results = {}
    for sec in panel["budgets"]:
        trace = ab.drive(jobs, ab.ARMS[0], budget=sec, limit=panel["limit"],
                         outcomes=outcomes, probes={}, preflight=False)
        results[str(sec)] = dict(ab.summarize_trace(jobs, trace, outcomes), tokens=0, calls=0)
    return results


def _permutations(panel, projects, controls, prepared, bank, evidence):
    """Keep every input ordering. These are sensitivity checks on the same outcomes."""
    policies, questions, _, actions = prepared
    ev.check(len(actions) <= 4, "input order sensitivity is limited to four designs")
    result = []
    for order in permutations(actions):
        rank = {c: actions[c] for c in order}
        for arm in ab.ARMS[-2:]:
            jobs, _ = ab.dispatch_jobs(projects, controls, rank, questions, policies, bank, arm)
            for sec in panel["budgets"]:
                trace = ab.drive(jobs, arm, budget=sec, limit=panel["limit"],
                                 outcomes=evidence["outcomes"], probes=evidence["probes"],
                                 preflight=False)
                result.append(dict(order=order, arm=arm.code, budget=sec, spent=trace["spent"],
                                   gain=trace["gain"], branches=len(trace["events"]),
                                   coverage=len({e["case"] for e in trace["events"]})))
    return result


def _extension(root, projects, prepare, panel, history, feedback, hashes, dest):
    src = root / "extension"
    test, ct = _read(src, "panel"), _read(src, "controls")
    ev.check(test["discovery"] == panel["discovery"] + panel["targets"]
             and test["seed"] == panel["seed"] and test["model"] == panel["model"]
             and history + feedback == _read(src, "teaching"), "feedback drift")
    prior = prepare(dict(test, discovery=panel["discovery"]), ct, history)
    updated = prepare(test, ct, history + feedback)
    balanced = prepare(test, ct, history + feedback, balanced=True)
    matrix = dict(updated[2], prompts={**prior[2]["prompts"], **updated[2]["prompts"]})
    ev.check(matrix == _read(src, "input") and hashes == _read(src, "model"), "follow-up drift")
    reply = _read(src, "answers")
    extra = dict(matrix, prompts={k:v for k,v in balanced[2]["prompts"].items()
                                  if k not in matrix["prompts"]})
    ev.check(extra == _read(src, "balanced"), "contrastive evidence drift")
    replies = [reply, _read(src, "balanced-answers")]
    bank = ab.validated_bank([matrix, extra], replies, panel["model"], hashes)
    decisions = {}
    for name, prep in (("prior", prior), ("updated", updated), ("balanced", balanced)):
        decisions[name] = {}
        for arm in ab.ARMS[::2]:
            _, plan = ab.dispatch_jobs(projects, ct, prep[3], prep[1], prep[0], bank, arm)
            decisions[name][arm.code[:2]] = plan
    _snapshot(dest, "updated", updated[0][True])

    # The original live trace predates stop, overrun and per-job deadlines.
    saved = _read(src, "follow")
    saved["trace"].setdefault("stopped", [])
    saved["trace"].setdefault("overrun", 0.)
    for event in saved["trace"]["events"]:
        event.setdefault("cap", test["limit"])
    def fetch(q, project, control):
        folder = root / "extra" / q["case"] / q["id"]
        ev.check(q == _read(folder, "request"), "different live request")
        return ph.verify(folder, project, control=control, compact=True)

    live = ab.run_online(test, projects, ct, updated, bank, ab.ARMS[-1],
                         budget=max(test["budgets"]), execute=fetch)
    ev.check(live == saved, "cannot reproduce live order or receipts")
    screen = _read(root, "screen")
    for c, row in screen.items():
        v = ph.verify(root / "extra" / c / "control", projects[c], compact=True)
        risk = hp._risk(lab.baseline(projects[c]), v["metrics"])
        ev.check(row == dict(row=v, risk=risk) and
                 (risk is not None or ct.get(c) == v), "screen drift")
    ev.check(ct.keys() <= screen.keys(), "missing control")
    _write(dest, "live", dict(plans=decisions, actual=live, screen=screen,
                              diagnosis=_facts(ct, live["receipts"], projects)))
    return replies


def study(root, dest):
    """Replay only. No network, worker, workspace or policy publication."""
    panel, controls = _read(root, "panel"), _read(root, "controls")
    history, hashes = _read(root, "teaching"), _read(root, "model")
    projects = {p["case"]: p for p in rsi_runs.load_runs(root / "R26")}
    earlier = {p["case"]: p for p in rsi_runs.load_runs(root / "R26" / "prior")}
    historical_controls = _verify_history(root, earlier, history)
    help_text = (root / "docs.txt").read_text()
    split = root / "R26/inputs/split.json"

    def prepare(p, ct, teach, **kw):
        return ab.curriculum(p, projects, ct, teach, split=split, help_text=help_text, **kw)

    original = ab.curriculum(panel, projects, controls, history, split=split, help_text=help_text,
                             revised=False)
    current = prepare(panel, controls, history)
    increment = dict(current[2], prompts={k: v for k, v in current[2]["prompts"].items()
                                        if k not in original[2]["prompts"]})
    ev.check(original[2] == _read(root, "input") and increment == _read(root, "increment"),
             "unreproducible prompt matrix")
    responses = [_read(root, k) for k in ("answers", "additional")]
    bank = ab.validated_bank([original[2], increment], responses, panel["model"], hashes)
    evidence = _read(root, "evidence")
    dest.mkdir(mode=0o700)
    for learn in (False, True):
        _snapshot(dest, "learning" if learn else "frozen", current[0][learn])
    # Always save the predeclared protocol alongside later exploratory variants.
    plans = {
        "initial": (original, dict(preflight=True)),
        "precise": (current, dict(preflight=True)),
        "revised": (current, dict(preflight=False)),
        "one-call": (current, dict(preflight=False, rotations=1)),
        "short-window": (current, dict(preflight=False, tail="all")),
        "stop": (current, dict(preflight=False, stop_on_gain=True)),
        "combined": (current, dict(preflight=False, tail="all", stop_on_gain=True)),
    }
    for name, (prep, opts) in plans.items():
        result = ab.evaluate(panel, projects, controls, prep, bank, evidence, **opts)
        result["paid"]["historical_controls"] = historical_controls
        _write(dest, name, result)
    _write(dest, "orders", _permutations(panel, projects, controls, current, bank, evidence))
    _write(dest, "diagnosis", _facts(controls, evidence["outcomes"], projects))
    _write(dest, "single", _single(panel, projects, controls, evidence["outcomes"]))
    sources = history[0]["development"] + [lab.source(projects[c]) for c in panel["targets"]]
    feedback = [lab.observation(projects[s["case"]], controls[s["case"]],
                                evidence["outcomes"][s["case"] + "/" + s["id"]],
                                phase="discovery", development=sources) for s in panel["requests"]]
    if (root / "extension").exists():
        responses.extend(_extension(root, projects, prepare, panel, history, feedback, hashes, dest))
    _write(dest, "inference", [{k: v for k, v in r.items() if k not in ("answers", "hashes")}
                               for r in responses])


def _run(args):
    study(args.study, args.output)
    print("已复核开发消融，结果保存到", args.output)
    return 0


def add_cli(cmds, run):
    p = cmds.add_parser("ablate", help="回放固定的开发消融与独立控制器记录")
    p.add_argument("--study", type=Path, required=True, help="封存的开发实验包")
    p.add_argument("--output", type=Path, required=True, help="新建的报告目录")
    p.set_defaults(fn=run, operation=_run)
