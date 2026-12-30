"""Exploratory test-then-update replay on sealed, fully paid branch panels.

Replay order is predeclared enrollment order or a sensitivity permutation.
All methods see the very same history after a decision, including the audit
arm. This estimates the value *conditional* on those measurements, not the
savings of a free online learner. No executable generated code or promotion.
"""
from __future__ import annotations

from math import fsum
from pathlib import Path

from . import rsi_challenge as ch
from .rsi_evidence import check, digest, load_archives, related
from .rsi_policy import Rule, decide, outcome, replay_veto


def _recommend(p, history, previous, plan, store, *, rounds):
    choices = ch.selections(p, plan, store)
    if not choices:
        return None
    # The static rule with a veto can only stop replacing the incumbent,
    # never add an action on a prefix the original rule did not target.
    conflict = replay_veto(dict(veto=[]), p, Rule(**plan["rule"]), previous)
    checked = p.default if conflict["veto"] else choices["frozen"]
    learned = decide(p, history, price=plan["price_per_second"], rounds=rounds)
    return dict(plans=dict(default=p.default, frozen=choices["frozen"], veto_only=checked,
                           refit=learned["action"], protected_refit=learned["guarded"]),
                policy_id=learned["policy_id"], rule=learned["rule"], editor=learned["editor"],
                veto=learned["guard"]["veto"], earlier_conflicts=conflict.get("counterexamples", []),
                history_cases=[s.prefix.case for s in history])


def _walk(train, sequence, plan, store, rounds):
    history, previous, rows = list(train), [], []
    for current in sequence:
        p = current.prefix
        advice = _recommend(p, history, previous, plan, store, rounds=rounds)
        if advice:
            outcomes = {k: outcome(current, a) for k, a in advice["plans"].items()}
            row = dict(advice, case=p.case, family=p.family, status="missing_control")
            if all(outcomes.values()):
                ch.compare_delivery(outcomes)
                row.update(status="matched", outcomes=outcomes, choices=row.pop("plans"))
            rows.append(row)
        else:
            rows.append(dict(case=p.case, family=p.family, status="outside_scope"))
        history.append(current)
        previous.append(current)
    matched = [r for r in rows if r["status"] == "matched"]
    result = {}
    if matched:
        result = ch.summarize(matched, plan["price_per_second"], policies=tuple(matched[0]["choices"]))
        # The observations are now dependent across time. Do not present
        # independent-trial confidence estimates for adaptive comparisons.
        for stat in result.values():
            stat.pop("sign_p_one_sided")
            stat.pop("zero_harm_upper95")
    return dict(rows=rows, opportunities=len(matched), summary=result,
                unavailable=sum(r["status"] == "missing_control" for r in rows))


def timeline(training, panels, store, *, rounds=4):
    """Compare learning, failure replay and frozen rules. Keep panels disjoint."""
    train, ledger = load_archives(training)
    check(train and not ledger["excluded"] and not ledger["unknown_cost_runs"], "bad training input")
    rows, panels_cost = [], []
    origin_rows, enrolled, original = [], {}, None
    previous, template = list(train), None
    for folder in panels:
        folder = Path(folder)
        plan = ch._verified(folder/"plan.json")
        # The same candidate ID does not bind the controller's cost estimate,
        # support limits or prior exclusions. Only enrollment may differ.
        schema = {k: v for k, v in plan.items() if k not in ("digest", "cases", "cohort", "protocol")}
        if template is None:
            template, active = schema, plan
        check(schema == template and plan["training_archives"] == ledger["manifests"],
              "inconsistent training sources")
        result = ch.evaluate(plan, folder, store, origins=folder/"origins.json")
        check(result["matched"] == result["enrolled"] and not result["ledger"]["excluded"]
              and not result["ledger"]["unknown_cost_runs"], "incomplete panel")
        samples, _ = load_archives([folder], enrollment=True)
        by_case = {s.prefix.case: s for s in samples}
        source = ch._read(folder/"origins.json")
        if original is None:
            original = source["old"]
        check(source["old"] == original, "training origin sidecars disagree")
        origin_rows.extend(source["fresh"])
        enrolled.update(plan["cases"])
        for _, case, *_ in ch._read(folder/"data/fresh.json"):
            s = by_case[case]
            check(all(not related(s.prefix, t.prefix) and s.identities.isdisjoint(t.identities)
                      and s.receipt != t.receipt for t in previous), "duplicate across enrollment panels")
            rows.append(s)
            previous.append(s)
        panels_cost.append(result["ledger"])
    check(rows, "missing panels")
    flags = ch.origin_flags(dict(old=original, fresh=origin_rows),
                            dict(training_cases=active["training_cases"], cases=enrolled))
    clean = [s for s in rows if s.prefix.case not in flags]
    result = dict(exploratory=True, votes=0, promotion_authorized=False, origin_flags=flags,
                  training=ledger, observations=panels_cost,
                  measured_seconds=round(fsum(v["measured_branch_seconds"] for v in panels_cost), 6),
                  supplemental_signoff_seconds=round(fsum(v["supplemental_signoff_seconds"]
                                                          for v in panels_cost), 6),
                  ordered=_walk(train, rows, active, store, rounds),
                  reversed=_walk(train, list(reversed(rows)), active, store, rounds),
                  source_sensitivity=_walk(train, clean, active, store, rounds))
    result["digest"] = digest(result)
    return result


def run_cli(a):
    obj = timeline(a.training, a.panel, a.candidates, rounds=a.rounds)
    ch.write_report(obj, a.output)
    return 0
