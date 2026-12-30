"""Rebuildable R50 setup repair package for the normal task controller.

Only the host can authenticate the evidence, establish the fixed-clock ASAP7
no-macro scope, pay for a trial, promote a version or change the active pointer.
The five text files are data. No supplied Tcl is ever evaluated.
"""
from __future__ import annotations

from hashlib import sha256
import json
from math import ceil
from statistics import median

from . import (harness_forge as forge, harness_guidance43 as guidance,
               harness_promotion as promotion, rsi_evidence as ev)

SCHEMA = "r2g-release-50.1"
ITERATIONS = 3
FILES = ("SKILL.md", "recipe.json", "candidate.tcl", "critical.tcl", "schedule.json")
INTENT = dict(clock="fixed", platform="asap7", macro_count=0, output="signoff")
FIELDS = ("area", "power", "leakage", "gds", "report", "lvs", "time_unit",
          "drc_rules", "drc_violations", "hold_tns", "hold_wns", "hold_violating_endpoints",
          "setup_tns", "setup_wns", "setup_violating_endpoints")


def _encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, indent=2) + "\n"


def _sha(text):
    return sha256(text.encode()).hexdigest()


def _in_scope(m):
    try:
        if type(m) is not dict:
            return False
        promotion._proof(m)
        return (m["time_unit"] == "ps" and m.get("platform", "asap7") == "asap7"
                and type(m.get("macro_count", 0)) is int and not m.get("macro_count", 0)
                and not m.get("blackboxed_macros") and m.get("constrained", True) is True
                and m["drc_violations"] == 0 and not m["drc_rules"]
                and m["hold_tns"] == 0 and m["hold_wns"] < 1e30
                and -1e30 < m["setup_tns"] < 0 and m["setup_violating_endpoints"] < 2**63
                and ev.number(m["setup_tns"] / m["setup_wns"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _support(rows):
    ev.check(type(rows) in (tuple, list) and len(rows) >= 2, "need independent setup failures")
    records = []
    seen = {key: set() for key in ("family", "receipt", "gds", "report")}
    for row in rows:
        ev.check(type(row) is dict and _in_scope(row.get("metrics"))
                 and row.get("platform", "asap7") == "asap7"
                 and type(row.get("macro_count", 0)) is int and not row.get("macro_count", 0)
                 and type(row.get("family")) is str and row["family"].strip()
                 and type(row.get("receipt")) is str and ev.HEX.fullmatch(row["receipt"])
                 and ev.number(row.get("seconds")) and row["seconds"] > 0, "invalid setup evidence")
        m = row["metrics"]
        family = "".join(c for c in row["family"].casefold() if c.isalnum())
        ev.check(family, "blank family key")
        for key, value in (("family", family), ("receipt", row["receipt"]),
                           ("gds", m["gds"]), ("report", m["report"])):
            ev.check(value not in seen[key], "reused " + key)
            seen[key].add(value)
        records.append(dict(family=family, receipt=row["receipt"], seconds=row["seconds"],
                            metrics={k: m[k] for k in FIELDS}))
        if row.get("conflict"):
            prior = row["conflict"]
            ev.check(prior["hook"] in FILES[2:4], "unknown conflict")
            records[-1]["conflict"] = dict(hook=prior["hook"],program=forge.validate(prior["program"]),
                metrics={k:prior["metrics"][k] for k in FIELDS})
    return sorted(records, key=lambda r: r["receipt"])


def usable_conflict(row, expected_hook=None):
    """A signed physical loss is different from failed project delivery."""
    try:
        from . import harness_joint as joint
        old = row["conflict"]
        steps = forge.validate(old["program"])["steps"]
        m, trial = row["metrics"], old["metrics"]
        return (old["hook"] in FILES[2:4] and (not expected_hook or expected_hook==old["hook"])
                and len(steps)==3 and steps[0][0]=="setup" and _in_scope(m)
                and m["gds"]!=trial["gds"] and m["report"]!=trial["report"]
                and not joint.compare(m,m,trial)["accepted"])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def _revise_hooks(records):
    """Apply one paid counterexample only to the affected script."""
    from . import harness_learning51 as learning, harness_joint as joint
    changes, notes = {}, []
    for hook in FILES[2:4]:
        misses = [r for r in records if r.get("conflict", {}).get("hook") == hook]
        if not misses:
            continue
        used, options = set(), []
        for row in misses:
            old = row["conflict"]
            action = old["program"]["steps"]
            ev.check(len(action)==3 and action[0][0]=="setup", "not a setup counterexample")
            knobs = action[0][1:]
            used.add(tuple(knobs))
            m, failed = row["metrics"], old["metrics"]
            promotion._proof(failed)
            decision = joint.compare(m,m,failed)
            ev.check(not decision["accepted"] and m["gds"]!=failed["gds"] and
                     m["report"]!=failed["report"], "unconfirmed counterexample")
            ctx = dict(shape=learning.shape(dict(metrics=m,diagnosis={"mechanism":"unknown"})),
                       neighbors=[dict(knobs=knobs, risks=decision["risks"], won=False,
                                       proof=row["receipt"])])
            spec = learning.propose(ctx)
            proposed = spec["programs"][spec["proposal_key"]]["steps"][0][1:]
            ev.check(spec["reason"]!="minimum_coverage_anchor" or proposed!=knobs,
                     "no smaller safe footprint")
            options.append((proposed, spec["reason"], row["receipt"]))
        choices = [r for r in options if tuple(r[0]) not in used]
        if choices:
            # Favor independently corroborated revisions, then smaller edits.
            pair, reason, ref = min(choices, key=lambda x:(
                -sum(y[0]==x[0] for y in choices), x[0][1], x[0][0], x[2]))
        else:
            pair = next(((1,p) for p in (1,50,5,25,100,10,75) if (1,p) not in used), None)
            ev.check(pair is not None, "no untested setup treatment")
            reason, ref = "avoid_repeating_rejected_script", options[0][2]
        changes[hook] = pair
        notes.append(dict(hook=hook, cause=reason, receipt=ref, support=len(misses)))
    return changes, notes


def controls(card):
    """Freeze applicability and the hard limit across a paired comparison."""
    files = card["files"]
    route = json.loads(files["SKILL.md"].splitlines()[2].split("`")[1])
    return dict(version=card["version"], threshold=route["focus_at_endpoints"],
                hold_floor=route["min_hold_ps"], limit_s=json.loads(files["schedule.json"])["limit_s"])


def propose(rows, *, iteration=0, targeted=False, anchors=None, challenge_of=None):
    """Freeze one bounded hypothesis per independent set of observed failures."""
    ev.check(type(iteration) is int and 0 <= iteration < ITERATIONS, "setup variants exhausted")
    ev.check(type(targeted) is bool, "invalid proposer")
    records = _support(rows)
    metrics = [r["metrics"] for r in records]
    spans = [min(1.0, m["setup_tns"] / m["setup_wns"] / m["setup_violating_endpoints"])
             for m in metrics]
    threshold = max(32, min(64, ceil(median(m["setup_violating_endpoints"] for m in metrics))))
    narrow = max(3, min(40, ceil(50 * median(spans))))
    # Begin with half coverage on smaller fronts, focus on the most critical
    # paths on large ones. Further rounds explore limited or full coverage.
    coverage = (50, narrow, 100)[iteration]
    focused = (1, 2, 5)[iteration]
    margin = critical_margin = 1
    notes = []
    if targeted:
        ev.check(iteration and any(r.get("conflict") for r in records), "missing conflict")
        # Preserve the first release's routing rule as well as the unaffected
        # script. Rebuilding the same card from canonical sorted evidence must
        # give exactly the same partition.
        if anchors is None:
            anchors = sorted(r["receipt"] for r in rows[:2])
        seed = [r for r in records if r["receipt"] in anchors]
        ev.check(len(seed)==2 and sorted(r["receipt"] for r in seed)==anchors,
                 "invalid initial policy evidence")
        threshold = max(32,min(64,ceil(median(
            r["metrics"]["setup_violating_endpoints"] for r in seed))))
        changes, notes = _revise_hooks(records)
        margin, coverage = changes.get("candidate.tcl", (1,50))
        critical_margin, focused = changes.get("critical.tcl", (1,1))
    elif iteration:
        # Re-derive a new bounded program from a paid counterexample. Never
        # copy a specialist's text or install its unvalidated Tcl directly.
        used = set()
        for row in records:
            old = row.get("conflict")
            if not old or old["hook"] in used:
                continue
            advice = guidance.specialist(row["metrics"],[old],accepted=False,remaining_s=490,reserve_s=490)
            if not advice["program"]:
                continue
            steps = forge.validate(advice["program"])["steps"]
            if len(steps)!=3 or steps[0][0]!="setup":
                continue
            if old["hook"]=="candidate.tcl":
                _,margin,coverage = steps[0]
            else:
                _,critical_margin,focused = steps[0]
            used.add(old["hook"])
            notes.append(dict(hook=old["hook"],cause=advice["reason"],receipt=row["receipt"]))
    hold_floor = min(0. if targeted else float(iteration), min(m["hold_wns"] for m in metrics))
    # A fresh budget estimate follows each new set of receipts. Bound the
    # observed runtime before extrapolating to limit the influence of outliers.
    durations = [min(490, r["seconds"]) for r in records]
    limit = min(490, max(240, ceil(2 * median(durations) + 60)))
    if challenge_of is not None:
        # Only the bounded setup scripts change. A challenger cannot choose
        # easier families, narrow applicability or buy a longer deadline.
        ev.check(type(challenge_of) is dict and not targeted and not notes and
                 set(challenge_of)=={"version", "threshold", "hold_floor", "limit_s"}
                 and ev.HEX.fullmatch(challenge_of["version"]), "invalid incumbent")
        threshold = challenge_of["threshold"]
        hold_floor = challenge_of["hold_floor"]
        limit = challenge_of["limit_s"]
        ev.check(type(threshold) is int and 32 <= threshold <= 64
                 and ev.number(hold_floor) and 0 <= hold_floor <= 2
                 and type(limit) is int and 240 <= limit <= 490, "unsafe incumbent controls")
    recipe = dict(id="setup_after_cts", platform="asap7", hook="PRE_GLOBAL_ROUTE_TCL", variants={})
    scripts = {}
    for variant, name, percent in (("normal", "candidate.tcl", coverage),
                                   ("focused", "critical.tcl", focused)):
        program = forge.build([["setup", margin if variant=="normal" else critical_margin, percent]])
        scripts[name] = forge.tcl(program)
        recipe["variants"][variant] = dict(program=program, script=name, sha256=_sha(scripts[name]))
    route = dict(recipe=recipe["id"], min_hold_ps=hold_floor, focus_at_endpoints=threshold,
                 clock="fixed", macro_count=0, platform=recipe["platform"])
    paragraph = guidance.guidance(INTENT, variant="revised")["text"]
    if notes:
        recipe["revisions"] = notes
        paragraph += " Previous timing conflict: " + ", ".join(n["cause"] for n in notes) + "."
    guide = ("# Setup recovery after CTS\n\n"
             f"Applicability `{json.dumps(route, sort_keys=True, allow_nan=False)}`\n\n"
             f"{len(records)} independent families have clean DRC, LVS and hold but negative setup TNS. "
             f"Their median setup WNS is {median(m['setup_wns'] for m in metrics):.3f} ps. "
             f"Require at least {hold_floor:g} ps of hold slack. "
             f"Try one setup repair before global routing. "
             f"With at least {threshold} violating endpoints, target {focused}% of them with a {critical_margin} ps margin. "
             f"Otherwise target {coverage}% with a {margin} ps margin. Recheck setup, hold, area, power, leakage, DRC and LVS. "
             "Preserve the signed parent on regression. " + paragraph + "\n")
    schedule = dict(stage="post_cts", attempts=1, limit_s=limit, recipe=recipe["id"],
                    predicted_s=median(durations), guide_sha256=_sha(guide))
    files = {"SKILL.md": guide, "recipe.json": _encode(recipe), **scripts,
             "schedule.json": _encode(schedule)}
    body = dict(schema=SCHEMA, evidence=records, iteration=iteration, files=files)
    if targeted:
        body["proposer"] = "family51"
        body["anchors"] = anchors
    if challenge_of is not None:
        body["challenge_of"] = dict(challenge_of)
    return dict(body, version=ev.digest(body))


def verify(bundle, expected=None):
    """Recompile from canonical evidence even if an editor rewrites every hash.

    Pass the independently stored expected version when loading from storage.
    A matching digest alone does not authenticate the supplied observations.
    """
    try:
        canonical = propose(bundle["evidence"], iteration=bundle["iteration"],
                            targeted=bundle.get("proposer")=="family51", anchors=bundle.get("anchors"),
                            challenge_of=bundle.get("challenge_of"))
        ev.check(ev.digest(bundle) == ev.digest(canonical) and
                 (expected is None or expected == canonical["version"]), "changed release")
    except (TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError("invalid release") from exc
    return canonical


def resolve(bundle, metrics, *, remaining_s):
    """Consume the exact guide, recipe, script and schedule for one task."""
    card = verify(bundle)
    if not _in_scope(metrics) or not ev.number(remaining_s) or remaining_s <= 0:
        return None
    files = card["files"]
    guide = files["SKILL.md"]
    route = json.loads(guide.splitlines()[2].split("`")[1])
    if metrics["hold_wns"] < route["min_hold_ps"]:
        return None
    focused = metrics["setup_violating_endpoints"] >= route["focus_at_endpoints"]
    recipe = json.loads(files["recipe.json"])
    schedule = json.loads(files["schedule.json"])
    choice = recipe["variants"]["focused" if focused else "normal"]
    program = forge.validate(choice["program"])
    script = files[choice["script"]]
    ev.check(route["recipe"] == recipe["id"] == schedule["recipe"]
             and schedule["guide_sha256"] == _sha(guide)
             and choice["sha256"] == _sha(script) and script == forge.tcl(program),
             "unbound intervention")
    if remaining_s < schedule["limit_s"]:
        return None
    return dict(version=card["version"], program=program, limit_s=schedule["limit_s"],
                guide=guide, recipe=recipe["id"], hook=choice["script"], files={k: _sha(v) for k, v in files.items()})
