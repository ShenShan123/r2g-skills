"""Staged developer purchases from an authenticated metal-only checkpoint.

Run a low-cost branch first. Only a rejected physical measurement, a remaining
EDA reservation and a bounded budget can trigger additional work. The site
owns timeouts and verifies the full exports before handing receipts to run().
No provider, specialist or caller-supplied routing decision can lower the
original score and safety floor. This module never promotes a policy.
"""
from __future__ import annotations

from copy import deepcopy
from math import fsum

from . import (harness_conditions30 as conditions, harness_forge as forge,
               harness_joint as joint, harness_lab as lab, harness_promotion as hp,
               harness_proposal30 as proposal, harness_specialists29 as roles,
               rsi_evidence as ev)


def _focus(comparison):
    risks = set(comparison["risks"])
    if "unchanged_proof" in risks:
        return None
    if any(k.startswith(("drc", "hold_")) for k in risks):
        return "physical"
    if risks.intersection(hp.PPA):
        return "ppa"
    if any(k.startswith("setup_") for k in risks):
        return "timing"
    return None


def _diagnose(control, prefix, role, excluded):
    """Use only paid metrics and programs in deterministic local specialists."""
    attempts = [dict(program=r["program"], metrics=r["metrics"]) for r in prefix]
    options = roles.specialists(control["metrics"], attempts)
    selected = next((o for o in options if o["role"] == role
                     and ev.digest(o["program"]) not in excluded), None)
    return dict(trigger=prefix[-1]["receipt"], focus=role,
                candidates=len(options), selected=selected)


def _model(provider, model, original, control, inference_limit, excluded):
    # A previously generated proposal may be replayed only for its actual
    # inputs. The decision to pay for it uses the failed prefix; the R30
    # provider itself receives exactly the original anonymized metric pair.
    payload = proposal.task(original, control["metrics"])
    answer = deepcopy(provider(deepcopy(payload)))
    program = proposal.accept(payload, answer, model=model)
    bill = {k:answer[k] for k in ("request","model","tokens","seconds","code","prompt")}
    if bill["seconds"] > inference_limit:
        bill["decision"] = "timeout"
    elif ev.digest(program) in excluded:
        bill["decision"] = "excluded"
    else:
        bill["decision"] = "dispatched"
        return bill, dict(action="model", program=program, support="generated")
    return bill, None


def _buy(project, control, kept, job, execute, limit, taken):
    program = forge.validate(job["program"])
    row = deepcopy(execute(job["action"], deepcopy(program), limit))
    ev.check(row["program"] == program and row["id"] not in ("control", "original")
             and row["id"] not in taken, "wrong or repeated intervention")
    reason, gain = conditions.decision(project, control, row, limit=limit)
    comparison = None
    if row["ok"] and row["seconds"] <= limit:
        comparison = joint.compare(lab.baseline(project), kept["metrics"], row["metrics"])
    if gain:
        ev.check(comparison and comparison["accepted"] and gain == comparison["gain"],
                 "protected result drift")
    event = dict(job, receipt=row["receipt"], id=row["id"], seconds=row["seconds"],
                 reason=reason, gain=gain, comparison=comparison)
    return row, event


def run(project, control, *, split, execute, budget, limit=240, order="light",
        prior=(), prior_limit=None, memory=None, history=None, max_jobs=2,
        provider=None, model=None, token_cap=1036, inference_limit=60,
        specialists=True, skip=False, expert_trials=False):
    """Route up to two purchases. The paid control and verified priors are sunk.

    budget covers new EDA and model inference in seconds. Reserve the full
    worker limit before every purchase and the inference limit plus 1,036
    tokens before the sole optional model call. Providers and execute are
    trusted adapters that enforce those caps and return measured durations,
    including costs of late results. Missing evidence is an error, never a
    free failed branch. Deterministic in-process rules are counted separately;
    the caller may measure their host overhead outside deterministic replay.

    An external scheduler can pass its externally justified skip decision and
    primary order. Passing memory additionally enforces its R30 vetoes, even
    for specialist and generated code. Optional expert_trials permits a live
    worker to attempt a novel role program; leave off for paired R30 archives.
    """
    ev.check(ev.number(budget) and budget >= 0 and callable(execute)
             and type(limit) is int and 1 <= limit <= 600
             and (prior_limit is None or type(prior_limit) is int and 1 <= prior_limit <= 600)
             and type(max_jobs) is int and 0 <= max_jobs <= 2
             and type(token_cap) is int and token_cap >= 0
             and ev.number(inference_limit) and inference_limit >= 0
             and all(type(x) is bool for x in (specialists, skip, expert_trials))
             and (not expert_trials or specialists), "invalid route or budget")
    ev.check(provider is None or callable(provider) and type(model) is str and model,
             "missing provider or model identity")
    prior = tuple(prior)
    # A shorter new timeout must not make an already retained repair disappear.
    # The old receipt alone does not encode the original authenticated deadline.
    ev.check(prior_limit is not None or all(r["seconds"] <= limit for r in prior),
             "specify the prior deadline separately")
    plan = joint.plan(project, control, split=split, order=order, prior=prior,
                      prior_limit=prior_limit, limit=limit, memory=memory, history=history)
    original = lab.baseline(project)
    floor = kept = plan["incumbent"]
    excluded = {ev.digest(r["program"]) for r in prior}
    if memory:
        excluded.update(ev.digest(p) for p in memory.vetoes(project, control))
    taken = {r["id"] for r in prior}
    queue = [job for job in plan["jobs"] if ev.digest(job["program"]) not in excluded]
    events, prefix, diagnostics = [], [], []
    bill = None
    stop = "skip" if skip else "protected" if not plan["eligible"] else "empty"

    while not skip and len(events) < max_jobs:
        left = budget - fsum(e["seconds"] for e in events)
        if left < limit:
            stop = "budget"
            break
        job = None
        if events:
            last = events[-1]
            focus = _focus(last["comparison"])
            if not focus:
                stop = "no_diagnosis"
                break
            can_infer = (provider is not None and focus == "timing" and token_cap >= 1036
                         and inference_limit > 0 and left >= limit + inference_limit)
            if not (queue or can_infer or expert_trials):
                stop = "empty"
                break
            candidate = None
            if specialists:
                trace = _diagnose(control, prefix, focus, excluded)
                diagnostics.append(trace)
                candidate = trace["selected"]
                if candidate is None:
                    stop = "specialist_abstained"
                    break
            if can_infer:
                bill, job = _model(provider, model, original, control, inference_limit, excluded)
                if bill["decision"] == "timeout":
                    stop = "model_timeout"
                    break
            if not job and candidate and expert_trials:
                job = dict(action="expert_"+focus, program=candidate["program"], support="specialist")
            if not job and focus != "timing":
                # A timing-only retry does not address DRC, hold or PPA loss.
                stop = "different_mechanism"
                break
        if not job:
            if not queue:
                stop = "empty"
                break
            job = queue.pop(0)
        ev.check(ev.digest(job["program"]) not in excluded, "repeated or vetoed program")
        row,event = _buy(project, control, kept, job, execute, limit, taken)
        taken.add(row["id"])
        excluded.add(ev.digest(row["program"]))
        events.append(event)
        prefix.append(row)
        if event["reason"] == "improved":
            kept = dict(id=row["id"], metrics=row["metrics"], receipt=row["receipt"],
                        score=event["comparison"]["score"])
            stop = "improved"
            break
        if event["comparison"] is None:
            stop = event["reason"]
            break
        stop = "jobs"

    spent = fsum(e["seconds"] for e in events)
    inference = bill["seconds"] if bill else 0.
    total = spent + inference
    ev.check(ev.number(total), "invalid total cost")
    return dict(case=project["case"], condition=plan["condition"], events=events, bill=bill,
                previous=floor["receipt"], selected=kept["receipt"], id=kept["id"],
                protected_score=floor["score"], score=kept["score"],
                improvement=round(kept["score"]-floor["score"],6),
                closed=ev.closed(kept["metrics"]), spent=spent, inference_s=inference,
                tokens=bill["tokens"] if bill else 0, total_s=total,
                remaining=max(0.,budget-total), overrun=max(0.,total-budget),
                revision=plan["revision"], estimates=plan["estimates"],
                specialists=diagnostics, stop=stop, promotion_authorized=False)
