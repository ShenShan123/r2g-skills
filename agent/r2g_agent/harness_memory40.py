"""Development memory and admission of a proposal, never of a repair.

A stage diagnostic joins one R39 evidence id. The bill includes each job once,
including technical failures. Keep revisits separate from independent evidence.
"""
from __future__ import annotations

from collections import defaultdict
from math import fsum

from . import harness_joint as joint, harness_review38 as review, rsi_evidence as ev


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _duration(value):
    ev.check(ev.number(value) and value >= 0, "invalid cost")
    return value


def _size(cells):
    if cells is None:
        return "unknown"
    ev.check(type(cells) is int and cells >= 0, "invalid cells")
    return "small" if cells < 5000 else "medium" if cells <= 20000 else "large"


def _aliases(tasks):
    """Collapse shared files or families, including transitive overlap."""
    owner = {}

    def find(i):
        while owner[i] != i:
            owner[i] = owner[owner[i]]
            i = owner[i]
        return i

    for task in tasks:
        cohort = task["family"].casefold().strip()
        sources = task.get("hashes") or []
        ev.check(isinstance(sources, list) and all(
            _name(h) and ev.HEX.fullmatch(h) for h in sources), "unknown RTL identity")
        owner.setdefault(cohort, cohort)
        for source in sources:
            key = ("rtl", source)
            owner.setdefault(key, cohort)
            left, right = find(cohort), find(key)
            owner[max(left, right)] = min(left, right)
    return {t["evidence_id"]: find(t["family"].casefold().strip()) for t in tasks}


def _identity(row):
    return tuple(row[k] for k in ("namespace", "job", "case", "attempt"))


def organize(events, details=None, *, changes=()):
    """Build design, mechanism and optimizer views of R39 development receipts.

    details[evidence_id] comes from an audited stage adapter. Missing diagnoses,
    versions, sources and unknown outcomes stay local. Do not pass protected
    or still-blinded results.
    """
    details = details or {}
    index, jobs = {}, {}
    for r in events:
        if r["kind"] not in ("result", "arm"):
            continue
        key = r["evidence_id"]
        ev.check(_name(key) and ev.HEX.fullmatch(key) and _name(r["case"])
                 and _name(r["family"]), "missing ledger identity")
        identity = (*_identity(r), r["kind"], r["key"])
        ev.check(ev.digest(identity) == key and
                 ev.digest(index.setdefault(key, r)) == ev.digest(r), "conflicting duplicate evidence")
        if r["kind"] == "result":
            ev.check(r["billable"] is True and jobs.setdefault(_identity(r), key) == key,
                     "ambiguous job charge")
        else:
            ev.check(r["billable"] is False, "arm already included in job")
        _duration(r["seconds"])
        if r.get("cpu") is not None:
            _duration(r["cpu"])
    ev.check(set(details) <= set(index), "unlinked diagnostic")
    tasks = [index[k] for k in sorted(jobs.values())]
    groups = _aliases(tasks)
    local, engineering, infrastructure = defaultdict(list), {}, []
    for key, row in sorted(index.items()):
        jid = jobs.get(_identity(row))
        ev.check(jid is not None and index[jid]["family"] == row["family"], "unlinked arm")
        job = index[jid]
        ev.check(all(k not in row or row[k] == job.get(k) for k in ("hashes", "cells"))
                 and row["seconds"] <= job["seconds"] + .02, "incompatible job and arm")
        diag = details.get(key, {})
        item = dict(evidence=key, job_evidence=jid, case=row["case"], job=row["job"],
                    version=row.get("arm_version") or row.get("version"), family=groups[jid],
                    stage=diag.get("stage"), mechanism=diag.get("mechanism"),
                    symptom=diag.get("symptom"), scope=diag.get("scope"),
                    size=_size(job.get("cells")), verdict=diag.get("verdict", "unknown"),
                    action=row.get("action"), seconds=row["seconds"], cpu=row.get("cpu"),
                    avoidable_ceiling_s=_duration(diag.get("avoidable_ceiling_s", 0)))
        ev.check(item["avoidable_ceiling_s"] <= row["seconds"] + .02 and
                 item["verdict"] in ("positive", "negative", "unknown"), "bad diagnosis")
        local[row["case"]].append(item)
        failure = job.get("failure_kind")
        if job.get("technical") or diag.get("infrastructure") or failure in (
                "license", "timeout", "missing_input", "environment"):
            infrastructure.append(dict(evidence=key, reason=diag.get("infrastructure")
                                       or failure or job.get("reason")))
            continue
        if (item["verdict"] == "unknown" or not job.get("hashes") or item["size"] == "unknown"
                or item["mechanism"] == "unknown"
                or not all(_name(item[k]) for k in ("scope", "version", "stage", "mechanism", "symptom"))):
            continue
        context = {k:item[k] for k in ("scope", "stage", "mechanism", "symptom", "size")}
        group = engineering.setdefault(ev.digest(context), dict(context, voters={}))
        vote = group["voters"].setdefault(groups[jid], dict(positive=[], negative=[], ceiling_s=0))
        vote[item["verdict"]].append(key)
        if item["verdict"] == "negative":
            vote["ceiling_s"] = max(vote["ceiling_s"], item["avoidable_ceiling_s"])
    for group in engineering.values():
        votes = group["voters"]
        group.update(families=len(votes),
                     failures=sum(bool(v["negative"]) for v in votes.values()),
                     conflicts=sorted(k for k,v in votes.items() if v["positive"] and v["negative"]),
                     ceiling_s=fsum(v["ceiling_s"] for v in votes.values()))
    history = {}
    for change in changes:
        ev.check(change["receipt"] not in history or history[change["receipt"]] == change,
                 "conflicting edit history")
        history[change["receipt"]] = change
    return dict(designs=dict(local), engineering=engineering, optimizer=history,
                infrastructure=infrastructure, bill=dict(jobs=len(jobs), families=len(set(groups.values())),
                    seconds=fsum(j["seconds"] for j in tasks), cpu=fsum(j["cpu"] for j in tasks)
                    if all(j.get("cpu") is not None for j in tasks) else None))


def reviewed_change(case, before, after, *, receipt, pinned_result=None):
    """Recover the changed choice and costs without inferring unmeasured effects."""
    # Historical evaluators include a hash of their own implementation.
    # For those only use the independently pinned archived decision, after
    # host verification of the bundle. Do not rewrite historical scope.
    pair = pinned_result if pinned_result is not None else review.compare(
        before, after, version=after["version"])
    ev.check(receipt == ev.digest([before, after]) == pair["receipt"] and _name(case)
             and before["record"]["original"] == after["record"]["original"]
             and before["family"] == after["family"] == pair["family"]
             and after["version"] == pair["version"] and pair["paired"] is True
             and pair["seconds"] == [before["seconds"], after["seconds"]]
             and pair["cpu"] == [before["cpu"], after["cpu"]], "unsealed pair")
    first, second = [r["record"] for r in (before, after)]
    baseline = first.get("refinement")
    trial_sets = [set((r.get("cts_trials") or {}).get("trials", {})) for r in (first, second)]
    skipped = sorted(trial_sets[0] - trial_sets[1])
    a, b = [review.selected(r) for r in (first, second)]
    old, new = a["metrics"], b["metrics"]
    control, score = [ev.grade(first["original"]["metrics"], m) for m in (old, new)]
    risks = joint._violations(old, new)
    if a["strict"] and not b["strict"]:
        risks.append("lost_strict")
    ev.check(None not in (control, score) and pair["delta"] == score-control
             and pair["loss"] == (score < control) and pair["risks"] == sorted(set(risks))
             and pair["choice"] == second.get("refinement"), "unverified decision")
    return dict(case=case, family=pair["family"], receipt=receipt, version=pair["version"],
                omitted=skipped, original_action=baseline, replacement=pair["choice"],
                lost_action=baseline if baseline in skipped and (pair["loss"] or pair["risks"]) else None,
                quarantine=bool(pair["loss"] or pair["risks"]), risks=pair["risks"],
                seconds=pair["seconds"], cpu=pair["cpu"], score_delta=pair["delta"],
                setup_tns_ps=[old["setup_tns"], new["setup_tns"]],
                setup_wns_ps=[old["setup_wns"], new["setup_wns"]])


def agenda(memory, *, changed_dependencies=()):
    """Prioritize withdrawals, compatibility checks and costly recurring issues."""
    result = []
    for change in memory["optimizer"].values():
        if change["quarantine"]:
            result.append(dict(kind="quarantine", target=change["version"], cause=change["receipt"],
                               recover=change["lost_action"], requires_paid_trial=False))
    for name in sorted(set(changed_dependencies)):
        ev.check(_name(name), "unknown dependency")
        result.append(dict(kind="recheck", target=name, requires_paid_trial=False))
    for key, group in sorted(memory["engineering"].items(), key=lambda kv: (-kv[1]["ceiling_s"], kv[0])):
        if group["failures"] >= 2:
            result.append(dict(kind="investigate", target=key,
                               caution=any(v["positive"] for v in group["voters"].values()),
                               families=group["failures"],
                               ceiling_s=group["ceiling_s"]))
    return result


def propose(group, *, layer, edit, beneficiary, exceptions, expected, controls,
            stop, cap_s, new_scope=None):
    """One component and hypothesis. Ignore duplicate testimony from reruns."""
    ev.check(layer in ("guidance", "recipe", "script", "scheduler", "optimizer")
             and all(_name(k) for k in (edit, beneficiary, exceptions, expected, stop))
             and type(controls) is list and controls and all(_name(k) for k in controls),
             "incomplete experiment")
    issue = {k:group[k] for k in ("scope", "stage", "mechanism", "symptom", "size")}
    if new_scope is not None:
        ev.check(_name(new_scope), "missing target scope")
    hypothesis = dict(issue=issue, layer=layer, edit=edit, target_scope=new_scope or issue["scope"])
    support = {k:[bool(v["negative"]), bool(v["positive"])] for k,v in group["voters"].items()}
    body = dict(hypothesis=hypothesis, key=ev.digest([hypothesis, support]),
                beneficiary=beneficiary, exceptions=exceptions, expected=expected,
                controls=controls, stop=stop, cap_s=_duration(cap_s),
                evidence=sorted(e for v in group["voters"].values() for t in ("positive", "negative")
                                for e in v[t]), support=support)
    return dict(body, digest=ev.digest(body))


def admit(card, *, previous=(), remaining_s=None, future=None, savings_s=None,
          audit_s=0, quality=False):
    """Screen one proposal against a host-owned budget, in seconds.

    savings_s is a conservative estimate from independent measured savings
    per eligible job. Never use the wasted-work ceiling as savings. Quality
    efforts use a separate, explicit exploration budget.
    """
    body = {k:v for k,v in card.items() if k != "digest"}
    ev.check(ev.digest(body) == card["digest"] and card["key"] == ev.digest([
        card["hypothesis"], card["support"]]), "changed proposal")
    ev.check(future is None or type(future) is int and ev.number(future) and future >= 0, "invalid expected demand")
    ev.check(type(quality) is bool, "invalid budget class")
    cap = _duration(card["cap_s"])
    if remaining_s is not None:
        _duration(remaining_s)
    if savings_s is not None:
        ev.check(ev.number(savings_s), "invalid savings")
    audit = _duration(audit_s)
    net = None if future is None or savings_s is None else future * savings_s - cap - audit
    if net is not None:
        ev.check(ev.number(net), "unbounded payback")
    if card["key"] in previous:
        state = "duplicate"
    elif sum(v[0] for v in card["support"].values()) < 2:
        state = "local_only"
    elif not cap and not audit:
        state = "shadow_only"
    elif remaining_s is None or remaining_s < cap + audit:
        state = "no_budget"
    elif not quality and not future:
        state = "no_demand"
    elif not quality and (net is None or net <= 0):
        state = "no_payback"
    else:
        state = "trial_eligible"
    return dict(state=state, predicted_net_s=net,
                reserve_s=cap+audit if state == "trial_eligible" else 0,
                production_authorized=False)


def allocate(requests, *, remaining_s, previous=()):
    """A single host pass. Reserve approved trial ceilings before the next request.

    Requests come from the budget owner in priority order. No remote launch or
    persistent reservation occurs here. The host commits the returned key and
    reservation before dispatch.
    """
    ledger = set(previous)
    left = _duration(remaining_s)
    decisions = []
    for card, terms in requests:
        decision = admit(card, previous=ledger, remaining_s=left, **terms)
        if decision["state"] in ("trial_eligible", "shadow_only"):
            ledger.add(card["key"])
        left -= decision["reserve_s"]
        decisions.append(dict(decision, key=card["key"], card=card["digest"]))
    return dict(remaining_s=left, keys=sorted(ledger), decisions=decisions)
