"""Development-only, bounded evolution of the ASAP7 repair portfolio.

A draft cannot provide Python/Tcl, alter a grade or weaken the signed-route
contract. Disabling an action here never deletes engineering knowledge.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from . import (harness_physical as ph, harness_probe36 as probe,
               harness_timing36 as timing, rsi_evidence as ev)

SCHEMA = "r2g-development-38.1"
BASE = ev.digest({"worker": "rsi-timing-37"})
OPTIONAL = ("adaptive", "pin_first")
EXTRA = ("path_v38_arc", "path_v38_pair", "path_v38_skew", "path_v38_load")


def scope():
    """Retest even a nominally identical portfolio when its implementation changes."""
    tools = ("harness_variants38", "harness_rsi38", "harness_probe36", "harness_policy35",
             "harness_forge", "harness_timing36", "harness_diagnosis33", "harness_closure37",
             "harness_pipeline33", "harness_joint", "rsi_evidence", "harness_promotion")
    return ev.digest([SCHEMA, "asap7-rvt-ff-no-macros", ph.TOOLS["binary"], timing.digest(probe.KIT),
                      {s: sha256(Path(__file__).with_name(s+".py").read_bytes()).hexdigest()
                       for s in tools}])


def _hash(value):
    return type(value) is str and ev.HEX.fullmatch(value)


def verify(card, expected):
    ev.check(type(card) is dict and set(card) == {
        "schema", "scope", "parent", "training", "retire", "scripts", "schedule",
        "rejections", "evidence", "version"}, "invalid R38 fields")
    ev.check(card["schema"] == SCHEMA and card["scope"] == scope() and _hash(card["parent"])
             and card["version"] == expected == ev.digest({k: v for k, v in card.items() if k != "version"}),
             "changed R38 version, code or scope")
    for key, allowed in (("scripts", EXTRA), ("retire", OPTIONAL)):
        x = card[key]
        ev.check(type(x) is list and x == sorted(set(x)) and set(x) <= set(allowed),
                 "unauthorized evolution action")
    ev.check(card["schedule"] in ("off", "explore", "on_miss")
             and bool(card["scripts"]) == (card["schedule"] != "off"), "invalid schedule")
    ev.check(type(card["training"]) is list and len(card["training"]) >= 2 and
             all(_hash(v) for v in card["training"]) and
             len(set(card["training"])) == len(card["training"]) and _hash(card["evidence"])
             and type(card["rejections"]) is list and all(_hash(x) for x in card["rejections"]),
             "unbound training sources")
    return deepcopy(card)


def load(path, expected):
    return verify(ph._json(ph._read(Path(path))), expected)


def prepare(project, parent, card):
    """Generate the recipe portfolio from the current path, never from stored Tcl text."""
    from . import harness_closure37 as old, harness_variants38 as new
    verify(card, card["version"])
    generic = timing.programs(parent["metrics"])
    incumbent = timing.incumbent(project)
    targets = old.targeted(project, parent)
    options = {k: t for k, t in generic.items()
               if k != "sizing" and (k not in card["retire"] or k == incumbent)}
    options.update(targets)
    if card["scripts"]:
        extra = new.targeted(project, parent)
        for name, program in extra.items():
            if name in card["scripts"] and program not in options.values():
                options[name] = targets[name] = program
    audit = dict(version=card["version"], scope=card["scope"], schedule=card["schedule"],
                 omitted=sorted(set(generic).intersection(card["retire"]) - set(options)),
                 options={k: timing.digest(t) for k, t in options.items()})
    return options, targets, audit


def stop_exploring(parent, trials, targets, card, incumbent):
    """Only the first candidate round buys full coverage. Never use a failed probe as evidence."""
    if card["schedule"] == "explore":
        return False
    prior = {k: v for k, v in trials.items() if k not in EXTRA}
    if not prior or any(v["rc"] for v in prior.values()):
        return True
    plan = timing.choose(parent["metrics"], prior, incumbent=incumbent, targets=targets)
    return plan["selection"] is not None


def recheck(project, parent, receipt, card):
    options, targets, audit = prepare(project, parent, card)
    rows = receipt["trials"]
    ev.check(receipt.get("evolution") == audit and set(rows) <= set(options)
             and all(v["program"] == audit["options"][k] for k, v in rows.items()),
             "changed R38 probe evidence")
    if set(rows).intersection(EXTRA):
        ev.check(not stop_exploring(parent, rows, targets, card, timing.incumbent(project)),
                 "unexpected extra probe")
    return targets


def _ablations(traces):
    """Replay actual competing scores, including their tie breaks. Never claim final gains."""
    credit = {k: dict(families=[], changed=[], seconds=0.) for k in OPTIONAL}
    unresolved = []
    for t in traces:
        r = t["record"]
        parent = r.get("physical")
        receipt = r.get("cts_trials")
        if (not receipt or not parent or receipt["denied"] or r.get("error") or
                not receipt["trials"] or any(row["rc"] for row in receipt["trials"].values())):
            continue
        rows = receipt["trials"]
        plan = receipt["plan"]
        ev.check("light" in rows and all(ev.number(v["seconds"]) and v["seconds"] > 0
                                         for v in rows.values()), "missing probe cost or control")
        if not r["timing_closed"]:
            unresolved.append(t["family"])
        # Re-evaluate the comparator over subsets. Crucially, if a removed
        # action was the only safe choice, never count it as redundant.
        eligible = plan.get("eligible", {})
        ev.check(set(eligible) <= set(rows) and (plan["selection"] is None or
                 plan["selection"] in eligible), "invalid measured winner")
        for k in OPTIONAL:
            if k not in rows:
                continue
            item = credit[k]
            item["families"].append(t["family"])
            if plan["selection"] == k:
                item["changed"].append(t["family"])
            else:
                item["seconds"] += rows[k]["seconds"]
    return dict(marginal=credit, residual=sorted(unresolved))


def describe(card):
    """Export human-readable instructions alongside the machine-consumed policy."""
    verify(card, card["version"])
    return ("Fixed-period ASAP7 setup repair. Keep the source and effective clock constraints. "
            "Require routed STA and independent DRC/LVS. Preserve hold and endpoint counts.\n"
            "Keep light as the control. Omit these probes in this trial only: "
            + ", ".join(card["retire"] or ["none"]) + ".\n"
            + {"off": "Use the reference script set.", "on_miss": "Only explore additional arcs if the reference finds no safe CTS choice.",
               "explore": "Measure bounded additional actions on a copy of the same CTS checkpoint."}[card["schedule"]] + "\n")


def propose(training, *, remaining, budget_s, previous=None, feedback=()):
    """Learn a reversible edit from baseline families and counterexamples to an earlier draft."""
    ev.check(type(remaining) is int and remaining >= 0 and ev.number(budget_s) and budget_s >= 0,
             "invalid future demand")
    ids = [r["family"] for r in training]
    ev.check(len(set(ids)) == len(ids) >= 2 and all(_hash(f) for f in ids)
             and all(r["version"] == BASE for r in training), "duplicated or unpinned training family")
    audit = _ablations(training)
    retire = {k for k, m in audit["marginal"].items()
              if len(m["families"]) >= 3 and not m["changed"] and m["seconds"] > 0}
    scripts = set(EXTRA) if len(audit["residual"]) >= 2 else set()
    parent = BASE
    rejected = []
    if previous is not None:
        old = verify(previous, previous["version"])
        parent = old["version"]
        ev.check(set(old["training"]) <= set(ids) and feedback and
                 len({p["family"] for p in feedback}) == len(feedback)
                 and all(p["version"] == parent and p["family"] in ids for p in feedback),
                 "feedback must be from the measured parent and becomes development data")
        rejected = old["rejections"][:]
        for p in feedback:
            if p["risks"] or p["loss"]:
                # Keep a negative example, restore removed actions and quarantine
                # the implicated extension rather than retrying unchanged.
                rejected.append(ev.digest(p))
                retire.difference_update(old["retire"])
                if p["choice"] in EXTRA:
                    scripts.discard(p["choice"])
        scripts.intersection_update(old["scripts"])
    ev.check(previous is not None or not feedback, "orphan feedback")
    if remaining < 2 or budget_s < 60:
        return None, dict(audit, reason="insufficient_budget_or_demand")
    schedule = ("on_miss" if previous else "explore") if scripts else "off"
    body = dict(schema=SCHEMA, scope=scope(), parent=parent, training=sorted(ids),
                retire=sorted(retire), scripts=sorted(scripts), schedule=schedule,
                rejections=sorted(set(rejected)), evidence=ev.digest([training, list(feedback)]))
    if not scripts and not retire:
        return None, dict(audit, reason="no_supported_change")
    if previous and all(body[k] == previous[k] for k in ("scripts", "schedule", "retire")):
        return None, dict(audit, reason="unchanged_proposal")
    body["version"] = ev.digest(body)
    return verify(body, body["version"]), audit
