"""Opt-in successor trials for the R50/R51 cycle.

All functions operate inside the caller's serialized journal transaction.
Only the worker runs EDA. A challenger can affect the next generation, never
the layout currently being delivered. Local hashes detect damage, not forgery.
"""
from __future__ import annotations

import sqlite3

from . import harness_pipeline33 as native, harness_release50 as release, rsi_evidence as ev
from .rsi_evidence import check

HOOKS = {"candidate.tcl", "critical.tcl"}
INVALID = (ValueError, TypeError, OSError, KeyError, AttributeError, ArithmeticError)
SAVE_FAILED = INVALID + (sqlite3.IntegrityError,)


def bind(cycle, s):
    """Forbid mixing ordinary and challenge workers in the same store."""
    if s["transitions"]:
        check(cycle.challenge == ("challenge59" in s), "different challenge policy")
    if cycle.challenge:
        state = s.setdefault("challenge59", dict(shadow=None, fallback=[], residuals=[],
                             tried=[], rejected=[], billed_s=0., settled=0, initial_s=0.,
                             settled_wall_s=0., budget_s=cycle.limit,
                             targeted=cycle.targeted))
        check(cycle.limit == state["budget_s"] and cycle.targeted == state["targeted"],
              "different challenge budget or proposer")


def reserve(t):
    return t["limit_s"] + t.get("shadow59", {}).get("limit_s", 0)


def _reject(s, event, reason):
    state = s["challenge59"]
    shadow = state["shadow"]
    if shadow:
        rejection = dict(version=shadow["version"], incumbent=shadow["incumbent"], reason=reason)
        state["rejected"].append(rejection)
        event["rejection59"] = rejection
    state.update(shadow=None, residuals=[])


def withdraw(s, event):
    if "challenge59" in s:
        _reject(s, event, "manual_withdrawal")
        s["challenge59"]["fallback"] = []


def _approved(wins):
    return {w["hook"] for w in wins} == HOOKS and len({w["family"] for w in wins}) == 2


def restore(cycle, db, s, event):
    """Caller already revoked the generation. Re-verify a prior champion."""
    _reject(s, event, "incumbent_withdrawn")
    stack = s["challenge59"]["fallback"]
    while stack:
        old = stack.pop()
        version = old["version"]
        try:
            check(version in s["issued"] and _approved(old["wins"])
                  and all(r["version"] != version for r in s["blocked"]), "invalid fallback")
            cycle.load(db, version)
        except INVALID:
            s["blocked"].append(dict(version=version, reason="invalid_fallback"))
            continue
        s.update(active=version, wins=old["wins"])
        event["restored59"] = version
        return True
    return False


def _programs(card):
    return ev.digest([card["files"][k] for k in sorted(HOOKS)])


def register_trial(s, card):
    """A new evidence hash cannot reissue an already tried program pair."""
    tried = s["challenge59"]["tried"]
    key = _programs(card)
    if key in tried:
        return False
    tried.append(key)
    return True


def _different(card, incumbent):
    return (card.get("challenge_of") == release.controls(incumbent)
            and all(card["files"][k] != incumbent["files"][k] for k in HOOKS))


def _propose(cycle, db, s, event, incumbent):
    state = s["challenge59"]
    rows = state["residuals"]
    if len(rows) < 2:
        return
    controls = release.controls(incumbent)
    available = cycle.limit - s["spent"] - sum(map(reserve, s["pending"].values()))
    event["admission59"] = dict(available_s=available, required_s=4*controls["limit_s"],
                                support=[r["receipt"] for r in rows])
    if available < 4*controls["limit_s"]:
        event["challenge59"] = "budget_deferred"
        return
    # Prefer narrower coverage inferred from the residual timing distribution.
    # Every program pair gets one independent challenge per scope.
    for iteration in (1, 2, 0):
        card = release.propose(rows, iteration=iteration, challenge_of=controls)
        key = _programs(card)
        if key in state["tried"] or not _different(card, incumbent):
            continue
        db.execute("SAVEPOINT challenger")
        try:
            cycle._save(db, card)
        except SAVE_FAILED:
            db.execute("ROLLBACK TO challenger")
            event["challenge59"] = "proposal_not_saved"
            return
        finally:
            db.execute("RELEASE challenger")
        state["tried"].append(key)
        s["issued"].append(card["version"])
        state.update(shadow=dict(version=card["version"], incumbent=incumbent["version"],
                                 wins=[]), residuals=[])
        event.update(challenge59="proposed", challenger59=card["version"])
        return
    event["challenge59"] = "no_new_programs"


def attach(cycle, db, s, event, t, action, incumbent, metrics, remaining_s):
    """Reserve both equal caps or run just the healthy incumbent."""
    challenger = s["challenge59"]["shadow"]
    if t["role"] != "active" or t["repeat"] or not challenger:
        return action
    version = challenger["version"]
    if (any(w["hook"] == t["hook"] for w in challenger["wins"])
            or any(p.get("shadow59", {}).get("version") == version and p["hook"] == t["hook"]
                   for p in s["pending"].values())):
        return action
    available = cycle.limit - s["spent"] - sum(map(reserve, s["pending"].values()))
    if 2*t["limit_s"] > min(remaining_s, available):
        event["challenge59"] = "budget_deferred"
        return action
    try:
        card = cycle.load(db, version)
        shadow = release.resolve(card, metrics, remaining_s=490)
        check(challenger["incumbent"] == t["version"] and _different(card, incumbent)
              and shadow and shadow["hook"] == t["hook"] and shadow["limit_s"] >= t["limit_s"],
              "different incumbent or branch")
    except INVALID:
        _reject(s, event, "invalid_challenger")
        return action
    shadow["limit_s"] = t["limit_s"]
    t["shadow59"] = dict(version=version, limit_s=t["limit_s"], script=shadow["files"][t["hook"]])
    event["challenge59"] = "reserved"
    return dict(action, shadow59=shadow)


def _bill(arm, limit):
    """A missing or unbound timer costs the full reservation, overrun included."""
    seconds = arm.get("seconds") if isinstance(arm, dict) else None
    if not ev.number(seconds) or seconds <= 0:
        return limit
    if ev.digest({k:v for k,v in arm.items() if k != "proof"}) != arm.get("proof"):
        return max(limit, seconds)
    if arm.get("verified") and not _timed(arm):
        return max(limit, seconds)
    return seconds


def _timed(arm):
    try:
        stages = arm["stages"]
        return ([r["command"] for r in stages] == ["run_orfs.sh", "run_signoff.sh"]
                and all(type(r["rc"]) is int and r["rc"] == 0 and ev.number(r["seconds"])
                        and r["seconds"] > 0 for r in stages)
                and sum(r["seconds"] for r in stages) <= arm["seconds"])
    except INVALID:
        return False


def _signed(proof, snap, *, allow_dirty=False):
    m = snap["metrics"]
    dirty = allow_dirty and m["drc_violations"] > 0
    check(proof["run"] == snap["run"] and proof["report"] == m["report"]
          and proof["gds"] == m["gds"] and proof["rules"] in ((333,334) if dirty else (334,))
          and proof["drc"] == m["drc_violations"] and (dirty or proof["drc"] == 0)
          and proof["lvs"] == "CORRECT"
          and m["lvs"] == "clean" and any(x > 0 for x in proof["edges_ps"])
          and all(ev.number(proof[k]) and proof[k] >= 0 for k in ("drc_s", "lvs_s")),
          "unbound signoff")


def _proof(arm, parent, original, *, accepted=True):
    check(ev.digest({k:v for k,v in arm.items() if k != "proof"}) == arm["proof"]
          and arm["parent"] == ev.digest(parent) and arm["verified"] is True and _timed(arm)
          and ev.digest(arm["original"]) == original
          and arm["superseded"] is False and not arm.get("error")
          and ev.number(arm["seconds"]) and arm["seconds"] > 0
          and all(ev.HEX.fullmatch(arm[k]) for k in ("checkpoint", "checkpoint_sdc")),
          "wrong release or unverified branch")
    _signed(arm["original"], parent)
    _signed(arm["signoff"], arm["candidate"], allow_dirty=not accepted)
    decision = native.decide(parent, parent, arm["candidate"])
    check(arm["original"]["edges_ps"] == arm["signoff"]["edges_ps"]
          and decision["accepted"] is accepted and (not accepted or decision["gain"] > 0)
          and all(arm[k] == v for k,v in decision.items()), "unconfirmed decision")


def physical_comparison(parent, original, primary, shadow):
    """Physical and branch cost checks only. This cannot authorize a release."""
    for arm in (primary, shadow):
        _proof(arm, parent, original)
    check(all(shadow[k] == primary[k] for k in ("checkpoint", "checkpoint_sdc", "original")),
          "different checkpoint")
    decision = native.decide(parent, primary["candidate"], shadow["candidate"])
    return dict(decision, lower_or_equal_s=shadow["seconds"] <= primary["seconds"])


def _verify(arm, parent, t, card, *, keep, accepted=True):
    action = release.resolve(card, parent["metrics"], remaining_s=490)
    check(arm["parent"] == t["parent"] and arm["kept"] is keep
          and action["hook"] == t["hook"] and action["files"][t["hook"]] == arm["hook"]
          and ev.number(arm["seconds"]) and arm["seconds"] <= t["limit_s"] <= action["limit_s"],
          "wrong release or budget")
    _proof(arm, parent, t["original59"], accepted=accepted)


def prepare(cycle, db, s, event, t, outcome):
    """Validate worker evidence before the ordinary cycle can count a vote."""
    primary, shadow = outcome.get("primary59"), outcome.get("shadow59")
    charge = max(outcome["charge_s"], _bill(primary, t["limit_s"])) if t["version"] else 0.
    paid = dict(outcome, charge_s=charge)
    extra = _bill(shadow, t["limit_s"]) if "shadow59" in t else 0
    s["spent"] += extra
    state = s["challenge59"]
    state["billed_s"] += extra
    # This is additive design time. Parallel jobs overlap in elapsed time.
    # Budget and price history retain their R50 incremental-cost semantics.
    observed = outcome.get("wall_s59")
    full = max(observed if ev.number(observed) else 0., outcome["initial_s"] + charge + extra)
    state["settled"] += 1
    state["initial_s"] += outcome["initial_s"]
    state["settled_wall_s"] += full
    event.update(primary_charge_s=charge, shadow_charge_s=extra, settled_wall_s=full)
    if not t["version"] or s["generation"] != t["generation"] or not outcome["verified"]:
        return paid, None
    try:
        parent = outcome["parent59"]
        check(ev.digest(parent) == t["parent"] and ev.digest(parent["metrics"]) == t["metrics"]
              and sorted(parent["rtl"].values()) == t["hashes"], "wrong signed parent")
        active = t["role"] == "active"
        check(t["version"] == (s["active"] if active else s["trial"]), "wrong generation")
        card = cycle.load(db, t["version"])
        _verify(primary, parent, t, card, keep=active and outcome["accepted"], accepted=outcome["accepted"])
        check(primary["seconds"] == outcome["charge_s"] and primary["gain"] == outcome["gain"]
              and primary["kept"] is outcome["kept"], "wrong primary receipt")
        if "conflict" in outcome:
            action = release.resolve(card, parent["metrics"], remaining_s=490)
            check(not outcome["accepted"] and outcome["conflict"] == dict(hook=t["hook"],
                  program=action["program"], metrics=primary["candidate"]["metrics"]),
                  "unbound negative evidence")
        if active and outcome["accepted"]:
            permit = ev.digest([cycle.scope, t, ev.digest(primary["candidate"])])
            check(s["permits"].get(t["id"]) == permit, "missing layout permit")
        if not t["repeat"]:
            _remember(s, primary["candidate"])
    except INVALID as exc:
        event["invalid59"] = type(exc).__name__
        return dict(paid, accepted=False, verified=False, kept=False, gain=0., reason="invalid_evidence"), None
    return paid, card


def _remember(s, candidate):
    ids = [candidate["metrics"][k] for k in ("gds", "report")]
    check(not set(ids).intersection(s["layouts"]), "reused layout or report")
    s["layouts"].extend(ids)


def _compare(cycle, db, s, t, outcome, incumbent, challenger):
    version = t["shadow59"]["version"]
    card = cycle.load(db, version)
    primary, shadow = outcome["primary59"], outcome["shadow59"]
    check(version == challenger["version"] and challenger["incumbent"] == s["active"] == t["version"]
          and _different(card, incumbent) and t["shadow59"]["script"] == shadow["hook"],
          "different challenger")
    _verify(shadow, outcome["parent59"], t, card, keep=False)
    _remember(s, shadow["candidate"])
    decision = physical_comparison(outcome["parent59"], t["original59"], primary, shadow)
    check(decision["accepted"] and decision["gain"] > 0, "no protected gain")
    check(decision["lower_or_equal_s"], "cost regression")
    return dict(hook=t["hook"], family=t["family"], evidence=outcome["receipt"],
                gain=decision["gain"], primary_s=primary["seconds"], shadow_s=shadow["seconds"])


def advance(cycle, db, s, event, t, outcome, result, incumbent):
    state = s["challenge59"]
    if result == "rollback":
        return "restored" if restore(cycle, db, s, event) else result
    if result != "retained":
        return result
    challenger = state["shadow"]
    if "shadow59" in t:
        if not challenger or t["shadow59"]["version"] != challenger["version"]:
            event["challenge59"] = "superseded"
            return result
        try:
            win = _compare(cycle, db, s, t, outcome, incumbent, challenger)
        except INVALID as exc:
            _reject(s, event, str(exc)[:120])
            event["challenge59"] = "rejected"
            return result
        challenger["wins"].append(win)
        event.update(challenge59="validated", comparison59=win)
    if not challenger and not t["repeat"]:
        metrics = outcome["primary59"]["candidate"]["metrics"]
        if release._in_scope(metrics):
            state["residuals"].append(dict(metrics=metrics, family=t["family"],
                                    seconds=outcome["charge_s"], receipt=outcome["receipt"]))
            try:
                _propose(cycle, db, s, event, incumbent)
            except INVALID:
                event["challenge59"] = "invalid_proposal"
    elif (challenger and _approved(challenger["wins"])
          and not any(p["generation"] == s["generation"] for p in s["pending"].values())):
        try:
            card = cycle.load(db, challenger["version"])
            check(_approved(s["wins"]) and _different(card, incumbent)
                  and challenger["incumbent"] == s["active"], "invalid winner")
        except INVALID:
            _reject(s, event, "invalid_winner")
            return result
        state["fallback"].append(dict(version=s["active"], wins=s["wins"]))
        state.update(shadow=None, residuals=[])
        s.update(active=challenger["version"], wins=challenger["wins"], generation=s["generation"]+1)
        event["challenge59"] = "promoted"
        return "challenger_promoted"
    return result
