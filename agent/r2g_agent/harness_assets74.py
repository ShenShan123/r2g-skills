"""R74 isolated asset experiments. No system calls, write access, or EDA grants.

R60 components are available only in the original R50 envelope. The wider
R70 development population may compare two pre-existing structural programs.
Its only mutable asset is an assignment of one key to one mechanism. Witnesses
for that assignment must be rebuilt by a trusted host, never by a proposer.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import fsum

from . import (harness_audit52 as audit, harness_components60 as components,
               harness_control70 as ctl, harness_portfolio52 as port,
               harness_signoff64 as policy, rsi_evidence as ev)
from .rsi_evidence import check

KEYS = policy.KEYS
SPLITS = {"discover": range(12), "validate": range(12, 24), "reuse": range(24, 30)}
SCHEMA = "r2g-assets-74.1"
MIN_SUPPORT, MIN_WINS = 2, 6
LIMIT = 7200


def seal(**values):
    check("proof" not in values, "cannot reseal a receipt")
    return dict(values, proof=ev.digest(values))


class Assets:
    """Single-slot R50/R60 trials with attribution and unconditional restoration.

    The host supplies a pinned R50 card. read() resolves a bounded intervention
    on new families. Proposals never authorize a worker or change the deadline.
    """
    SLOTS = {"SKILL.md": "guide", "recipe.json": "recipe",
             "critical.tcl": "script", "schedule.json": "expert"}

    def __init__(self, card, *, expected):
        self.bank = components.Bank(card, expected=expected)

    def isolate(self, filename):
        check(filename in self.SLOTS, "unknown asset")
        old = self.bank.baseline()
        slot = self.SLOTS[filename]
        new = self.bank.change(old, slot)
        check(self.bank.restore(new, slot) == old, "non-reversible edit")
        return seal(schema=SCHEMA, file=filename, prior=old["version"], candidate=new)

    def restore(self, trial):
        audit.sealed(trial)
        check(self.isolate(trial["file"]) == trial, "changed experiment")
        return self.bank.restore(trial["candidate"], self.SLOTS[trial["file"]])

    def read(self, trial, tasks, *, max_calls):
        old = self.restore(trial)
        new = trial["candidate"]
        pair = self.bank.compare(old, new, tasks, max_calls=max_calls)
        check(not pair["promotion_authorized"] and not pair["accepted"], "unmeasured release")
        return seal(asset=trial["file"], plan=trial["proof"], before=pair["before"],
                    after=pair["after"], changes=pair["changed"],
                    schedule_changed=pair["schedule_changed"], restored=old["version"],
                    state="isolated", reason="no_physical_comparison")

    def material(self, trial, tasks, *, max_calls, candidate):
        """Select one read-only plan and return exactly the permitted inputs."""
        check(type(candidate) is bool, "unbound side")
        pair = self.read(trial, tasks, max_calls=max_calls)
        version = trial["candidate"] if candidate else self.bank.baseline()
        plan = self.bank.plan(version, tasks, max_calls=max_calls)
        check(ev.digest(plan) == pair["after" if candidate else "before"]["fingerprint"],
              "changed batch or compiled plan")
        loaded = {}
        for tag in plan["scheduled"]:
            row = plan["rows"][tag]
            context = row["plan"]["context"]
            script = components.forge.tcl(components.forge.validate(row["program"]))
            check(sha256(context.encode()).hexdigest() == row["context_sha256"]
                  and sha256(script.encode()).hexdigest() == row["tcl_sha256"],
                  "unbound compiled material")
            loaded[tag] = dict(context=context, script=script, hook=row["hook"],
                               limit_s=row["limit_s"])
        return seal(plan=pair["proof"], version=plan["version"], inputs=loaded,
                    scheduled=plan["scheduled"], promotion_authorized=False)


def mechanism(m):
    """Frozen pre-action routing features. No identity or post-route labels."""
    ev.metrics(m)
    if m["setup_tns"] >= 0:
        return None
    if m["hold_tns"] < 0:
        return "setup_hold"
    rules = {k for k, n in m["drc_rules"].items() if n}
    if not rules:
        return "setup"
    if all(rule.startswith(("M5.", "M6.", "M7.")) for rule in rules):
        return "setup_upper"
    if rules == {"GATE.S.3"}:
        return "setup_gate"
    if all(rule.startswith(("V1.", "M1.")) for rule in rules):
        return "setup_pin"
    # Unknown and mixed rule sets still get a baseline but cannot be pooled
    # as corroborating evidence for a shared local mechanism.
    return "setup_other"


def _version(fixed, scope, support):
    check(fixed in KEYS, "unknown baseline")
    selected = KEYS[1 - KEYS.index(fixed)] if scope else fixed
    return seal(schema=SCHEMA, slot="structural_schedule", fixed=fixed,
                selected=selected, mechanism=scope, support=sorted(support))


def anchor(fixed):
    return _version(fixed, None, [])


def actions(scope, phase, fixed, proposal):
    """Only reuse can switch the selected key. Other purchases are research."""
    previous = anchor(fixed)
    active = candidate = None
    keys = []
    if scope:
        keys = [fixed]
        if phase == "discover":
            candidate = KEYS[1 - KEYS.index(fixed)]
        elif proposal and scope == proposal["mechanism"]:
            check(proposal == _version(fixed, scope, proposal["support"])
                  and len(set(proposal["support"])) >= MIN_SUPPORT, "invalid assignment")
            candidate = proposal["selected"]
            if phase == "reuse":
                active = proposal
        if candidate:
            keys.append(candidate)
    current = active or previous
    return dict(keys=keys, fixed=fixed, selected=current["selected"], candidate=candidate,
                version=current["proof"], trial=proposal["proof"] if proposal and candidate else None)


def _stamp(plan, key):
    audit.sealed(plan)
    check(plan["schema"] == SCHEMA and plan["phase"] in SPLITS
          and key in plan["keys"] and key in KEYS, "unregistered purchase")
    return dict(plan=plan["proof"], source=plan["source"], key=key,
                selected=key == plan["selected"], version=plan["version"],
                trial=plan["trial"] if key == plan["candidate"] else None)


def bind(plan, key, record):
    """After ticket.bind and before structural.execute. Include in ticket.finish."""
    check(record.get("status") == "skipped" and record.get("applied") is False
          and not {"assets74", "control70", "candidate", "screen", "decision"}.intersection(record)
          and record["signoff64"]["key"] == key
          and record["signoff64"]["source"] == plan["source"], "wrong or late binding")
    record["assets74"] = _stamp(plan, key)


def verify_arm(plan, key, b, arm):
    """Reproduce the verdict and its association to the frozen R70 dispatch."""
    r, calls = arm["structural"], arm["calls"]
    check(arm["reference"] == b["proof"] and arm["restored"] is True
          and arm["status"] == r["status"] and r["before"] == b["signed"]
          and r["original_clock"] == b["binding"] and r["mapped"][0] == b["mapped"],
          "changed checkpoint")
    status, gain, closed = ctl.outcome(b["parent"], b["clock"], key, r, calls,
                                       restored=True, apply=False)
    if status in policy.SIGNED:
        check(r["equivalence"]["top"] == b["top"], "wrong top")
    paid = r.get("control70")
    if not paid or "assets74" not in r:
        return None
    choice = r["signoff64"]
    check(choice["key"] == key and choice["source"] == plan["source"]
          and r["assets74"] == _stamp(plan, key)
          and paid["receipt"] == ev.digest({k: v for k, v in r.items() if k != "control70"})
          and ev.HEX.fullmatch(paid["ticket"])
          and paid["status"] == status and paid["closed"] is closed and paid["gain"] == gain
          and ev.number(paid["cpu_s"]) and 0 < paid["cpu_s"] <= arm["cpu"] + .01,
          "unbound execution receipt")
    ctl._price(paid["cpu_s"], calls)
    return paid


def compare(fixed, new, parent, results, raw):
    """Protect the old deliverable and R59 cost guard on matched R70 arms."""
    a, b = results[fixed], results[new]
    if any(x["status"] not in policy.SIGNED for x in (a, b)):
        return "unconfirmed", ["incomplete_pair"]
    if a["closed"] and not b["closed"]:
        return "regression", ["lost_closure"]
    if b["status"] != "accepted":
        return "regression" if a["status"] == "accepted" else "blocked", ["not_deliverable"]
    prior = raw[fixed]["structural"]["candidate"] if a["status"] == "accepted" else parent
    final = raw[new]["structural"]["candidate"]
    # Two runs can map to exactly the same implementation.
    if final["run"] == prior["run"] or any(
            final["metrics"][k] == prior["metrics"][k] for k in ("gds", "report")):
        return "blocked", ["no_distinct_implementation"]
    verdict = port.compare(parent, prior, final)
    if not verdict["accepted"] or verdict["gain"] <= 0:
        return ("regression" if b["gain"] < a["gain"] or
                set(verdict["risks"]) - {"no_gain"} else "blocked"), verdict["risks"] or ["tie"]
    if b["cpu_s"] > a["cpu_s"] or b["wall_s"] > a["wall_s"]:
        return "blocked", ["more_expensive"]
    return "win", []


def costs(rows):
    """Physical bills. The selected and fixed views overlap these charges."""
    base, regular, extra, selected = [], [], [], []
    study, monitor = [], []
    for row in rows:
        base.append(row["base_cpu_s"])
        for key, arm in row["arms"].items():
            cost = arm["cpu_s"]
            if key == row["fixed"]:
                regular.append(cost)
            else:
                extra.append(cost)
            if key == row["selected"]:
                selected.append(cost)
            elif row["phase"] == "reuse":
                monitor.append(cost)
            else:
                study.append(cost)
    return dict(parent_cpu_s=fsum(base), fixed_cpu_s=fsum(regular), extra_cpu_s=fsum(extra),
                selected_cpu_s=fsum(selected), study_cpu_s=fsum(study), monitor_cpu_s=fsum(monitor),
                physical_cpu_s=fsum(base + regular + extra))


def close(phase, fixed, rows, proposal):
    """One hypothesis. Insufficient evidence always leaves the fixed key."""
    check([r["order"] for r in rows] == list(SPLITS[phase])
          and all(r["complete"] and r["phase"] == phase and r["fixed"] == fixed for r in rows),
          "incomplete campaign phase")
    candidates = [r for r in rows if r["candidate"]]
    wins = [r for r in candidates if r["verdict"] == "win"]
    rejected = {r["tag"]: r["reasons"] for r in candidates if r["verdict"] != "win"}
    state, next_version = "no_proposal", None
    if phase == "discover":
        matching = {}
        for row in candidates:
            matching.setdefault(row["mechanism"], []).append(row)
        choices = [(len(items), scope, items) for scope, items in matching.items()
                   if scope != "setup_other" and len(items) >= MIN_SUPPORT
                   and all(r["verdict"] == "win" for r in items)]
        if choices:
            _, scope, support = min(choices, key=lambda t: (-t[0], t[1]))
            next_version = _version(fixed, scope, [r["proof"] for r in support])
            state = "proposed"
    elif proposal:
        if phase == "validate":
            if len(wins) >= MIN_WINS and not rejected:
                state, next_version = "activated", proposal
            else:
                state = "rejected"
        elif rejected or not wins:
            state = "rolled_back" if rejected else "unconfirmed"
        else:
            state, next_version = "replicated", proposal
    return seal(phase=phase, fixed=fixed, state=state, next_version=next_version,
                prior=proposal, witnesses=[r["proof"] for r in rows],
                costs=costs(rows), wins=[r["tag"] for r in wins], rejected=rejected,
                matched=len(candidates), complete=len(rows),
                gains_in_reuse=[r["tag"] for r in wins if r["selected"] != fixed],
                restored=anchor(fixed)["proof"] if next_version is None else None)

