"""A one-way impossibility bound for R74, with no authority to stop a job.

The caller supplies the current, already audited rows returned by Study._audit.
Do not use an exit code alone, a forecast, or a candidate's own assertion.
Unknown slots are allowed to choose the most favourable mechanism and win.
This is deliberately silent on costs, quality, or whether a proposal is good.
"""
from collections import defaultdict
import re

from . import harness_assets74 as rule, harness_audit52 as audit, rsi_evidence as ev
from .rsi_evidence import check

SCHEMA = "r74-futility-111.1"
POOLABLE = ("setup", "setup_gate", "setup_hold", "setup_pin", "setup_upper")


def _blocker(row):
    """One sealed, settled arm can already make strict victory impossible."""
    a,b = row["fixed"],row["candidate"]
    arms = row["arms"]
    for key in sorted(arms):
        info = arms[key]
        check(info["status"] in (*rule.policy.STATUSES,"late","unbound")
              and type(info["closed"]) in (bool,type(None)),"unsupported arm")
        if info["status"] not in rule.policy.SIGNED:
            return "fixed_unsigned" if key==a else "candidate_unsigned"
    if b in arms and arms[b]["status"]!="accepted":
        return "candidate_rejected"
    # R74 requires a strict improvement over an accepted A. With every
    # violation already cleared, no score component can be improved further.
    if a in arms and arms[a]["status"]=="accepted" and arms[a]["closed"] is True:
        return "fixed_closed"
    return None


def assess(phase,rows,*,fixed=rule.KEYS[0],proposal=None):
    """Return a certificate for a frozen prefix or raise on inconsistent input.

    An undecided result never authorizes a promotion. A certificate concerns
    future optional comparison arms only. It cannot skip a required baseline,
    rescind a running job, or omit a mandatory monitoring measurement.
    """
    check(rule.SCHEMA=="r2g-assets-74.1" and phase in ("discover","validate")
          and fixed in rule.KEYS,"unsupported rule or phase")
    if phase=="discover":
        check(proposal is None,"proposal before discovery")
        targets,minimum = POOLABLE,rule.MIN_SUPPORT
    else:
        check(proposal and proposal["fixed"]==fixed and proposal["mechanism"] in POOLABLE
              and all(ev.HEX.fullmatch(x) for x in proposal["support"]),
              "validation needs a frozen proposal")
        rule.actions(proposal["mechanism"],phase,fixed,proposal)
        targets,minimum = (proposal["mechanism"],),rule.MIN_WINS
    assigned = set()
    families,proofs = set(),set()
    evidence = {}
    groups = defaultdict(list)
    for row in rows:
        audit.sealed(row)
        i,m = row["order"],row["mechanism"]
        family = re.sub("[^a-z0-9]","",row["family"].lower())
        check(type(i) is int and i in rule.SPLITS[phase] and i not in assigned
              and row["phase"]==phase and m in (None,"setup_other",*POOLABLE)
              and row["fixed"]==row["selected"]==fixed and row["changed"] is False
              and family and family not in families,"different or duplicate observation")
        assigned.add(i)
        families.add(family)
        evidence[i] = row["proof"]
        expected = rule.actions(m,phase,fixed,proposal)
        arms = row["arms"]
        complete = set(arms)==set(expected["keys"])
        check(row["candidate"]==expected["candidate"] and row["version"]==expected["version"]
              and set(arms)<=set(expected["keys"]) and row["complete"] is complete,
              "changed plan or incomplete arm")
        for part in arms.values():
            proof = part["proof"]
            check(ev.HEX.fullmatch(proof) and proof not in proofs,"repeated observation")
            proofs.add(proof)
        if not complete:
            check(row["verdict"]=="pending","premature verdict")
        if not row["candidate"]:
            check(not complete or row["verdict"]==("fixed" if m else "skipped"),"unexpected verdict")
            continue
        reason = _blocker(row)
        if complete:
            check(row["verdict"] in ("unconfirmed","blocked","regression","win")
                  and (not reason or row["verdict"]!="win"),"invalid comparison")
            if row["verdict"]!="win":
                reason = reason or row["verdict"]
        groups[m].append((i,reason))

    # A single non-win permanently disqualifies its pool. Otherwise count every
    # known still-pending comparison and *all* yet-unassigned slots as wins in
    # that pool. Per-pool maxima are mutually exclusive and must never be added.
    remaining = len(rule.SPLITS[phase])-len(assigned)
    capacities = {}
    for m in targets:
        blocked = [{"order":i,"reason":why} for i,why in sorted(groups[m]) if why]
        capacities[m] = dict(assigned=len(groups[m]),blocked=blocked,
                             upper_bound=0 if blocked else len(groups[m])+remaining)
    upper = max(x["upper_bound"] for x in capacities.values())
    return rule.seal(schema=SCHEMA,phase=phase,fixed=fixed,assigned=len(assigned),
                     proposal=proposal["proof"] if proposal else None,
                     evidence=[evidence[i] for i in sorted(evidence)],
                     remaining=remaining,capacities=capacities,minimum=minimum,upper_bound=upper,
                     impossible=upper<minimum)
