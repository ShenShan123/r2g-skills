"""Choose a presentation, executable rule or host fallback for one decision.

Compare the SAME paid floorplan opportunities and the same starting state.
The host may abstain from an optional probe. No early prediction certifies GDS.
"""
from __future__ import annotations

from math import fsum
from hashlib import sha256

from . import harness_model38 as model, harness_timing32 as timing, rsi_evidence as ev


def _winner(options):
    # If physically indistinguishable prefer the cheaper execution method.
    candidates = [k for k, score in options.items()
                  if score["eligible"] and not score["missed"] and score["net_saved_vs_all_s"] > 0]
    return max(candidates, key=lambda k: (options[k]["net_saved_vs_all_s"], k=="recipe"),
               default="always_try")


def tournament(train, training, splits, tests, records, *, profile, pinned=False, historical=True):
    """Proposal sees discovery only. Freeze selection before opening verification."""
    guides = model.learn(train, training)
    data = model.archive.pairs(train, training)
    rule = timing.fit([(r,data[r["item"]["id"]]) for r in train])
    evidence = model.reassess(splits, tests, records, profile=profile, guides=guides,
                              historical=historical, pinned=pinned)
    outcomes = evidence["results"]
    reasons = [r for r in evidence["reasons"] if r not in (
        "not_amortized","no_safe_savings","no_behavior_change","failed_validation",
        "inconclusive_validation","no_safe_selection","inconclusive_selection")]
    # A learned rule can stand on its own evidence even when the prompt
    # comparison is tied. Missing or corrupt model records are still blockers.
    chosen = None
    for split in model.SPLITS:
        rows = splits[split]
        scores = outcomes[split]
        if rule:
            scores["recipe"] = timing.compare(rows, tests, [not timing.skip(r,rule) for r in rows])
        if split == "selection":
            chosen = _winner(scores)
        elif (chosen not in scores or scores[chosen]["missed"]
              or scores[chosen]["net_saved_vs_all_s"] <= 0):
            reasons.append("no_verified_savings")
    if chosen == "always_try":
        reasons.append("no_safe_challenger")
    if chosen in model.ARMS and evidence["advisory"] != chosen:
        reasons.append("adviser_not_approved")
    comparison = evidence["costs"]
    gross = fsum(a["always_try"]["speed_s"]-a[chosen]["speed_s"]
                 for a in outcomes.values() if chosen in a)
    net = gross - comparison["seconds"] - comparison["training_speed_s"]
    if net <= 0:
        reasons.append("not_amortized")
    # A lost opportunity in either split retires this representation for this
    # model and scope. Keep the evidence so an upgrade can challenge it again.
    choices = (*model.ARMS, "recipe") if rule else model.ARMS
    lost = {k:[case for scores in outcomes.values() if k in scores for case in scores[k]["missed"]]
            for k in choices}
    active = "always_try" if reasons else chosen
    return dict(version=ev.digest([profile,rule,records,tests,guides]), profile=profile, guides=guides,
                selected=chosen, active=active, reasons=sorted(set(reasons)), missed=lost,
                retired=[k for k,cases in lost.items() if cases], rule=rule, assessment=evidence,
                net_after_search_s=net, production_authorized=False)


def active(policy, expected, profile):
    """Validate the entire downstream policy, not an adviser that lost selection."""
    try:
        if not policy or policy["profile"] != profile or ev.digest(policy) != expected:
            return None
        a, choice = policy["assessment"], policy["active"]
        if (a["profile"] != profile or a["schema"] != model.SCHEMA
                or a["historical"] is not False or a["pinned"] is not True or policy["reasons"]
                or a["guides"] != ev.digest(policy["guides"]) or a["template"] != ev.digest(model.prompts.keyed([]))
                or choice in policy["retired"] or choice != policy["selected"]):
            return None
        if choice == "recipe" and policy["rule"]:
            return choice
        if choice in model.ARMS and a["advisory"] == choice and not a["reasons"]:
            md = model.instruction(policy["guides"],choice)
            if sha256(md.encode()).hexdigest() == a["instruction_sha256"][choice]:
                return choice
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        pass
    return None


def route(rows, options, *, policy, expected, profile, inference_budget_s, invoke):
    """Ignore stale or retired suggestions. Never dispatch a new physical action."""
    ev.check(len(rows) == len(options), "unmatched requests")
    base = [timing.propose(row, **opt) for row,opt in zip(rows,options)]
    def keep(reason):
        return dict(plans=base, reason=reason, charged_s=0., record=None, advised=[])
    if not policy or not isinstance(policy,dict) or policy.get("profile") != profile:
        return keep("reassess_model")
    choice = active(policy,expected,profile)
    if not choice:
        return keep("keep_existing")
    assessment = policy["assessment"]
    if (policy["reasons"] or choice == "always_try" or choice in policy["retired"]
            or assessment["profile"] != profile or assessment["historical"] is not False
            or assessment["pinned"] is not True):
        return keep("keep_existing")
    if choice in model.ARMS:
        return model.route(rows,options,inference_budget_s=inference_budget_s,profile=profile,
                           assessment=assessment,expected=ev.digest(assessment),
                           guides=policy["guides"],invoke=invoke)
    if choice != "recipe" or not policy["rule"]:
        return keep("invalid_policy")
    eligible = [i for i,p in enumerate(base) if p["reason"]=="needs_paired_check"]
    if not eligible:
        return keep("no_authorized_batch")
    try:
        model.history._independent(policy["guides"]["sources"] + assessment["checked"]
                                   + model._validate([rows[i] for i in eligible]))
        skipped = [i for i in eligible if timing.skip(rows[i],policy["rule"])]
    except (ValueError, KeyError, TypeError, IndexError):
        return keep("unusable_evidence")
    for i in skipped:
        base[i] = dict(base[i], action=None, recipe=None, retain_upper_metal=False, reserve_s=0,
                       reason="scoped_recipe_abstention")
    return dict(plans=base, reason="recipe", charged_s=0., record=None, advised=skipped)


def refresh(train, training, splits, tests, *, profile, pinned=False, historical=True,
            previous=None, expected=None, invoke=None, call_budget=0):
    """Re-evaluate an opt-in specialist on a changed host profile.

    A previous *sealed* comparison can be rescored but never votes in a
    different model's evaluation. A negative result is also cached. New
    inference is explicit and bounded. The transport owns its timeout.
    """
    ev.check(type(call_budget) is int and call_budget >= 0 and type(pinned) is bool
             and type(historical) is bool and set(splits) == set(model.SPLITS),
             "invalid reevaluation request")
    guides = model.learn(train,training)
    rows = [row for s in model.SPLITS for row in splits[s]]
    test = model.archive.pairs(rows,tests)
    model.history._independent(guides["sources"] + [
        source for s in model.SPLITS for source in model._validate(splits[s])])
    requests = [model._binding(splits[s],a,guides,profile)[1]
                for s in model.SPLITS for a in model.ARMS]
    task = ev.digest([requests,tests,historical,pinned])
    if previous is not None:
        ev.check(expected and ev.digest(previous) == expected, "unverified model history")
    records, count = {}, 0
    if previous and previous["task"] == task and previous["records"]:
        records = previous["records"]
    else:
        complete = (len(splits["selection"]) == len(splits["validation"])
                    and not any("failed_or_late" in r["risks"] for r in test.values())
                    and all(len(splits[s]) >= 4 and
                            0 < sum(test[row["item"]["id"]]["eligible"] for row in splits[s]) < len(splits[s])
                            for s in model.SPLITS))
        if not complete or invoke is None or call_budget < len(requests):
            return dict(task=task, records={}, policy=None, calls=0, active="always_try",
                        reason="insufficient_coverage" if not complete else "reassessment_required")
        for s in model.SPLITS:
            records[s] = {}
            for arm in model.ARMS:
                measurement = model.trial(splits[s],arm,guides=guides,profile=profile,invoke=invoke)
                count += 1
                records[s][arm] = measurement
                if not measurement["ok"]:
                    break
            if not measurement["ok"]:
                break
    if not records:
        return dict(task=task, records={}, policy=None, calls=0, active="always_try",
                    reason="reassessment_required")
    policy = tournament(train,training,splits,tests,records,profile=profile,
                        historical=historical,pinned=pinned)
    return dict(task=task, records=records, policy=policy, active=policy["active"], calls=count,
                reason="replayed" if not count else "reassessed")


def _reassess_cli(args):
    """Offline only. A saved comparison never grants live deployment rights."""
    import json
    from .harness_cycle38 import read
    evidence = read(args.inputs)
    ev.check(ev.digest(evidence) == args.digest, "changed model inputs")
    policy = tournament(**evidence,historical=True,pinned=False)
    print(json.dumps(policy, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))
    return 0


def add_cli(cmds,run):
    sub = cmds.add_parser("reassess", help="离线复核无示例、旧指导、新指导和可执行规则，禁止调用模型")
    sub.add_argument("--inputs",required=True)
    sub.add_argument("--digest",required=True)
    sub.set_defaults(fn=run,operation=_reassess_cli)


def effects(policy, expected):
    """Attribute per-design behavior changes without assigning them signoff credit.

    No validation row enters the proposer. Inference time is charged once per
    batch, never prorated into fictitious per-design measurements.
    """
    ev.check(ev.digest(policy) == expected, "unverified assessment")
    evidence = policy["assessment"]
    ev.check(policy["profile"] == evidence["profile"], "mixed models")
    rows, totals = [], []
    for split in model.SPLITS:
        group = evidence["results"][split]
        for a,b in (("always_try","recipe"),("always_try","bare"),
                    ("bare","current"),("current","revised"),("bare","revised")):
            if a not in group or b not in group:
                continue
            left, right = group[a],group[b]
            details = []
            ev.check(len(left["log"]) == len(right["log"]) and left["log"], "incomplete contrast")
            for x,y in zip(left["log"],right["log"]):
                ev.check(all(x[k] == y[k] for k in ("case","eligible","base_s")), "unpaired cases")
                before, after = x["buy"], y["buy"]
                change = int(after) - int(before)
                details.append(dict(split=split,case=x["case"],before=a,after=b,
                                    previous=before,current=after,eligible=x["eligible"],changed=bool(change),
                                    gained=bool(change>0 and x["eligible"]),
                                    missed=bool(change<0 and x["eligible"])))
            rows.extend(details)
            totals.append(dict(split=split,before=a,after=b,n=len(details),
                               **{k:sum(d[k] for d in details) for k in ("changed","gained","missed")},
                               speed_saved_s=left["speed_s"]-right["speed_s"],
                               inference_saved_s=left["inference_s"]-right["inference_s"],
                               net_saved_s=right["net_saved_vs_all_s"]-left["net_saved_vs_all_s"]))
    return dict(policy=expected, profile=policy["profile"], rows=rows, totals=totals,
                signoff_credit=False, production_authorized=False)
