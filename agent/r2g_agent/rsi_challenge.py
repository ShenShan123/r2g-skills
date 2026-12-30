"""Challenge a locked second-branch proposal without refitting it on the targets.

Read-only. An evaluation can reject or defer a proposal, never release it.
Unknown comparisons stay in the enrollment and cost ledger.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from math import ceil, comb, fsum
from pathlib import Path
from statistics import mean

from . import rsi_patches
from .rsi_acquisition import _identities
from .rsi_evidence import (Origin, check, closed, digest, grade, load_archives, number, regressions,
                           reserved_families, source_flags)
from .rsi_policy import Rule, _diff, group, outcome, support_check, support_ranges

POLICIES = ("default", "frozen", "guarded", "always_candidate", "stop", "candidate_or_stop")


def _read(path):
    return json.loads(Path(path).read_bytes())


def _verified(path):
    obj = _read(path)
    check(digest({k: v for k, v in obj.items() if k != "digest"}) == obj["digest"], "digest mismatch")
    return obj


def _file_id(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def _family(slug):
    return sha256(slug.encode()).hexdigest()


def freeze(source, candidate, archives, cohort, protocol, split):
    """Pin the development report, run identities, rule ancestry and enrollment."""
    source = Path(source)
    report = _verified(source / "report.json")
    check(not report["promotion_authorized"] and report["validation"]["independent_promotion_votes"] == 0,
          "expected development report")
    entry, = [c for c in report["candidates"] if c["versions"][-1]["digest"] == candidate]
    verified = rsi_patches.verify_candidate(source/"candidates", candidate)
    policy = verified["policy"]
    version = entry["versions"][-1]
    rule = version["rule"]
    check(policy["action"] and policy["action"] == rule["action"] and policy["gate"] == rule["gate"]
          and entry["scope"] == policy["context"] and version["parent"] == policy["parent"],
          "candidate/report mismatch")
    train, ledger = load_archives(archives)
    check(ledger["manifests"] == report["ledger"]["manifests"] and not ledger["excluded"]
          and not ledger["unknown_cost_runs"], "wrong training archives")
    ids = {s.prefix.case: s for s in train}
    members = [ids[name] for name in entry["training_cases"]]
    check(set(policy["evidence"]) == {s.prefix.family for s in members}
          and all(s.prefix.context + "/" + digest(group(s.prefix)) == entry["scope"] for s in members),
          "incorrect training scope")
    held = reserved_families(split)
    # The optional historical report may be absent. The original training
    # split is still not a source of fresh evaluation families.
    known = reserved_families(split, include_train=True) | {
        s.prefix.family for s in train}
    known.update(report.get("history", {}).get("known_families", []))
    veto = report["ledger"].get("veto_only", {})
    check(not report["ledger"].get("reserved") and not held.intersection(veto.get("families", ()))
          and not any(s.prefix.family in held or not s.prefix.origin.folders.isdisjoint(held)
                      for s in train), "reserved observations in training or veto archive")
    known.update(veto.get("families", ()))
    cases = {}
    for cells, case, family, _, _ in _read(cohort):
        check(isinstance(case, str) and case and case not in ids
              and case not in cases and case not in veto.get("cases", ())
              and isinstance(family, str) and family and family.strip() == family
              and family.isprintable() and _identities(family).isdisjoint(known)
              and type(cells) is int and cells > 0, "seen or repeated target")
        known.update(_identities(family))
        cases[case] = dict(cells=cells, family=_family(family))
    check(cases and not (held & set(policy["evidence"])), "invalid evaluation split")
    price = report["price_per_second"]
    check(number(price) and price >= 0, "bad price")
    plan = dict(schema="r2g-frozen-comparison-1", candidate=candidate, scope=entry["scope"],
                development=report["digest"], training_archives=ledger["manifests"],
                training_cases={k: v.prefix.family for k, v in ids.items()},
                training_identities=sorted({key for s in train for key in s.identities}
                                           | set(veto.get("identities", ()))),
                training_receipts=sorted({s.receipt for s in train} | set(veto.get("receipts", ()))),
                cases=cases, cohort=_file_id(cohort), protocol=_file_id(protocol), split=_file_id(split),
                price_per_second=price, rule=rule, support=support_ranges(members, Rule(**rule)),
                approved_for_development=bool(entry["audit"]["allow_development"]
                                              and entry["review_digest"] == candidate),
                promotion_authorized=False)
    # Legacy receipts lack inline source evidence. When it exists, bind
    # those fingerprints before opening the held-out source manifest.
    sources = {s.prefix.case: s.prefix.origin.as_record() for s in train if s.prefix.origin != Origin()}
    if sources:
        plan["training_origins"] = sources
    plan["digest"] = digest(plan)
    return plan


def origin_flags(origins, plan, samples=()):
    """Additional sensitivity check. Repository name alone may miss vendored IP."""
    old, fresh = origins["old"], origins["fresh"]
    check(len(old) == len(plan["training_cases"]) and
          {r["case"]: _family(r["family"]) for r in old} == plan["training_cases"],
          "incorrect training source list")
    check(len(fresh) == len(plan["cases"]) and
          {r["case"]: _family(r["family"]) for r in fresh}
          == {k: v["family"] for k, v in plan["cases"].items()}, "incorrect challenge source list")
    known = {tag: Origin.read(src) for tag, src in plan.get("training_origins", {}).items()}
    known.update({s.prefix.case: s.prefix.origin for s in samples if s.prefix.origin != Origin()})
    for row in old + fresh:
        if row["case"] in known:
            actual = Origin.from_case(dict(top=row["top"], source_sha256=row["files"]))
            expected = known[row["case"]]
            check((not expected.top or expected.top == actual.top)
                  and (not expected.files or expected.files == actual.files)
                  and (not expected.folders or expected.folders == actual.folders),
                  "inconsistent source fingerprints")
    return source_flags(old, fresh)


def selections(p, plan, candidates):
    """Only the pre-decision prefix, never the price or result of an untried arm."""
    scope = p.context + "/" + digest(group(p))
    if plan["scope"] != scope or not p.default or plan["rule"]["action"] not in p.offers:
        return None
    candidate = rsi_patches.propose(candidates, plan["candidate"], "asap7", scope, p.offers, p.features)
    proposed = candidate or p.default
    guarded = proposed if (plan["approved_for_development"] and not support_check(p, plan["support"])["veto"] and
                           p.remaining_s >= 1.5 * plan["rule"]["estimated_seconds"]) else p.default
    return dict(default=p.default, frozen=proposed, guarded=guarded,
                always_candidate=plan["rule"]["action"], stop="", candidate_or_stop=candidate)


def _case(sample, plan, candidates):
    p = sample.prefix
    choices = selections(p, plan, candidates)
    active = bool(choices)
    reason = "eligible"
    if not active:
        # A failed or fully closed first branch can preclude a policy decision.
        # In that case retain what the common controller actually did.
        second = next((a.action for a in sample.arms.values() if a.run == "RUN_003"), "")
        reason = "closed_after_first" if closed(p.m) else "outside_scope"
        if closed(p.m):
            second = ""  # The controller stops here even when the archive contains later probes.
        if not second and not closed(p.m):
            return dict(case=p.case, status="missing_control")
        choices = dict.fromkeys(POLICIES, second)
    reported = dict(case=p.case, family=p.family, cells=p.features["cells"],
                    extrapolation=support_check(p, plan["support"])["veto"],
                    endpoints=p.features["endpoints"], first=p.m, active=active, reason=reason,
                    choices=choices, status="matched")
    outcomes = {k: outcome(sample, action) for k, action in choices.items()}
    if not all(outcomes.values()):
        return dict(reported, status="missing_control")
    for k, result in outcomes.items():
        result["physical"] = sample.best(choices[k]).physical
    compare_delivery(outcomes)
    if active:
        reported["opportunity"] = opportunity(sample, choices, outcomes)
    return dict(reported, outcomes=outcomes)


def opportunity(sample, choices, outcomes):
    """Post-decision diagnosis only. Separate selector errors from action gaps.

    Compare the two paid second actions in hindsight, keeping the same first
    attempt. For a timing improvement lost to DRC, ask whether zero markers
    at *unchanged* timing could beat default. This cannot establish that an
    additional recipe is compatible or would produce that physical result.
    """
    p = sample.prefix
    new = sample.arms[choices["always_candidate"]]
    base = outcomes["default"]["score"]
    alternate = outcomes["always_candidate"]["score"]
    best = max(base, alternate)
    ideal = grade(sample.arms[""].m, dict(new.m, drc_rules={}, drc_violations=0))
    lost_to_drc = (alternate <= base and new.m["drc_violations"] > 0
                   and ideal is not None and ideal > base)
    result = dict(best_observed=best, available_gain=round(best - base, 8),
                  missed_by_frozen=round(best - outcomes["frozen"]["score"], 8),
                  zero_drc_at_same_sta=ideal, blocked_by_drc=lost_to_drc,
                  candidate_reopens_drc=not p.m["drc_violations"] and new.m["drc_violations"] > 0,
                  candidate_improves_setup=new.m["setup_tns"] > p.m["setup_tns"])
    if lost_to_drc:
        common = set(p.default.split("+"))
        first, alternate_ids = set(p.first.split("+")), set(new.action.split("+"))
        if first & alternate_ids == common and common < first and common < alternate_ids:
            union = first | alternate_ids
            result["missing_comparison"] = dict(
                background=sorted(common), recipe_set=sorted(union),
                offered=any(set(a.split("+")) == union for a in p.offers),
                observed=any(set(a.split("+")) == union for a in sample.arms),
                effect=None, execution_authorized=False)
    return result


def compare_delivery(outcomes):
    """Keep predeclared delivery endpoints separate from added diagnostic checks."""
    ref = outcomes["default"]
    for result in outcomes.values():
        result["delivery_harm"] = regressions(ref["metrics"], result["metrics"])
        result["lost_closure"] = ref["closed"] and not result["closed"]
        result["safety_flags"] = _diff(ref, result, 0.)["regressions"]
        result["added_raw_risk"] = sorted(set(result["raw_harm"]) - set(ref["raw_harm"]))


def summarize(rows, price, *, policies=POLICIES):
    """Paired family results. A tie with no changed decision gives no support."""
    if not rows:
        return {}
    summary = {}
    for name in policies:
        col = [r["outcomes"][name] for r in rows]
        ref = [r["outcomes"]["default"] for r in rows]
        wins = losses = harms = changes = 0
        score, seconds = [], []
        for row, old, new in zip(rows, ref, col):
            changes += row["choices"][name] != row["choices"]["default"]
            delta = new["score"] - old["score"]
            wins += delta > 0
            losses += delta < 0
            harms += bool(new["delivery_harm"] or new["lost_closure"] or delta < 0)
            score.append(delta)
            seconds.append(new["seconds"] - old["seconds"])
        values = [s - price*t for s, t in zip(score, seconds)]
        net = fsum(values)
        n = wins + losses
        sign_p = sum(comb(n, i) for i in range(wins, n+1)) / 2**n if n else None
        # Descriptive bound, conditional on independent exchangeable interventions.
        bound = 1 - .05**(1/changes) if changes and not harms else None
        cost = fsum(v["seconds"] for v in col)
        summary[name] = dict(cases=len(rows), changes=changes, wins=wins, losses=losses,
                             ties=len(rows)-n, harmed=harms, mean_score=round(mean(v["score"] for v in col), 8),
                             safety_flags=sum(bool(v["safety_flags"]) for v in col),
                             added_raw_risk=sum(bool(v["added_raw_risk"]) for v in col),
                             seconds=round(cost, 6), delta_seconds=round(fsum(seconds), 6),
                             closures=sum(v["closed"] for v in col),
                             drc_clean=sum(v["metrics"]["drc_violations"] == 0 for v in col),
                             scores_per_hour=round(3600*fsum(v["score"] for v in col)/cost, 6),
                             net=round(net, 8), without_best=round(net-max([0., *values]), 8),
                             sensitivity={str(q): round(fsum(score)-q*fsum(seconds), 8)
                                          for q in sorted({0., price, .004})},
                             sign_p_one_sided=sign_p, zero_harm_upper95=bound)
    return summary


def evaluate(plan, archive, candidates, *, origins=None):
    """Compare every enrolled family, including abstentions and quarantined cases."""
    check(digest({k: v for k, v in plan.items() if k != "digest"}) == plan["digest"]
          and plan["schema"] == "r2g-frozen-comparison-1" and not plan["promotion_authorized"],
          "changed evaluation plan")
    archive = Path(archive)
    check(plan["cohort"] == _file_id(archive/"data/fresh.json")
          and plan["protocol"] == _file_id(archive/"data/protocol.md"), "cohort or protocol changed")
    policy = rsi_patches.verify_candidate(candidates, plan["candidate"])["policy"]
    check(policy["context"] == plan["scope"] and policy["action"] == plan["rule"]["action"]
          and policy["gate"] == plan["rule"]["gate"], "changed policy scope")
    samples, ledger = load_archives([archive], enrollment=True)
    if origins and (archive/"origins.json").exists():
        check(_file_id(origins) == _file_id(archive/"origins.json"), "inconsistent origin inputs")
    allowed = set(plan["cases"])
    seen = {f.parent.name for f in (archive/"artifacts").glob("*/readings.json")}
    check(seen <= allowed, "unplanned cases")
    historical = set(plan["training_identities"])
    found = {}
    for s in samples:
        p = s.prefix
        check(not (s.identities & historical) and s.receipt not in plan["training_receipts"],
              "training evidence reused")
        check(p.family == plan["cases"][p.case]["family"] and p.features["cells"] == plan["cases"][p.case]["cells"],
              "case metadata mismatch")
        found[p.case] = _case(s, plan, candidates)
    rows = [found.get(k, dict(case=k, status="excluded" if k in seen else "missing"))
            for k in plan["cases"]]
    matched = [r for r in rows if r["status"] == "matched"]
    active = [r for r in matched if r["active"]]
    opportunities = [r["opportunity"] for r in active]
    opportunity_summary = dict(
        eligible=len(active),
        better_choice_available=sum(v["available_gain"] > 0 for v in opportunities),
        total_available_gain=round(fsum(v["available_gain"] for v in opportunities), 8),
        missed_by_frozen=sum(v["missed_by_frozen"] > 0 for v in opportunities),
        reopens_drc=sum(v["candidate_reopens_drc"] for v in opportunities),
        improves_setup=sum(v["candidate_improves_setup"] for v in opportunities),
        blocked_by_drc=[r["case"] for r in active if r["opportunity"]["blocked_by_drc"]])
    flags = origin_flags(_read(origins), plan, samples) if origins else None
    strict = [r for r in matched if r["case"] not in flags] if flags is not None else []
    price = plan["price_per_second"]
    full = summarize(matched, price)
    decision = summarize(active, price)
    unique = summarize(strict, price)
    veto = []
    if len(rows) != len(matched) or ledger["unknown_cost_runs"] or ledger["excluded"]:
        veto.append("incomplete")
    if flags is None:
        veto.append("origins_unchecked")
    if not decision:
        veto.append("no_decision_opportunities")
    for name, panel in (("primary", decision), ("source_sensitivity", unique)):
        if not panel:
            continue
        stat = panel["frozen"]
        if stat["harmed"]:
            veto.append(name + "/delivery_loss")
        if stat["safety_flags"] or stat["added_raw_risk"]:
            veto.append(name + "/risk_detected")
        if stat["wins"] < 6:
            veto.append(name + "/fewer_than_six_wins")
        if stat["without_best"] <= 0:
            veto.append(name + "/fragile_net")
    if not unique:
        veto.append("no_clean_source_panel")
    # Independent of simulated substitution cost. Count what was actually paid
    # to learn the alternatives, including alternatives no policy would select.
    after_closure = fsum(a.seconds for s in samples if closed(s.prefix.m)
                         for a in s.arms.values() if a.run == "RUN_003")
    audit = round(ledger["beyond_second_seconds"] + after_closure, 6)
    expense = audit + ledger["supplemental_signoff_seconds"]
    value = full["frozen"]["net"] / len(matched) if full else 0.
    complete = len(rows) == len(matched) and not ledger["excluded"] and not ledger["unknown_cost_runs"]
    report = dict(schema="r2g-challenge-report-1", plan=plan["digest"], candidate=plan["candidate"],
                  enrolled=len(rows), matched=len(matched), active=len(active),
                  reasons=dict(Counter(r.get("reason", r["status"]) for r in rows)),
                  rows=rows, origin_flags=flags, source_sensitivity=unique, summary=full, eligible=decision,
                  posthoc_opportunity=opportunity_summary,
                  ledger=ledger, additional_measured_probe_seconds=audit,
                  break_even_future_designs_if_repeated=(ceil(expense*price/value)
                      if value > 0 and complete and not veto else None),
                  veto=veto, disposition="retain_default" if veto else "independent_review_required",
                  promotion_authorized=False, votes=0)
    report["digest"] = digest(report)
    return report


def _run(args):
    if args.operation_name == "freeze":
        obj = freeze(args.source, args.candidate, args.training, args.cohort, args.protocol, args.split)
    else:
        obj = evaluate(_verified(args.plan), args.archive, args.candidates, origins=args.origins)
    write_report(obj, args.output)
    return 0


def write_report(obj, output):
    with output.open("x", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    print(json.dumps(dict(digest=obj["digest"], path=str(output), veto=obj.get("veto")), indent=2))


def add_cli(cmds, run):
    a = cmds.add_parser("freeze", help="固定开发候选、训练来源和未见家族名单")
    for key in ("source", "cohort", "protocol", "split", "output"):
        a.add_argument("--" + key, type=Path, required=True)
    a.add_argument("--candidate", required=True, help="候选目录的 SHA-256")
    a.add_argument("--training", type=Path, required=True, action="append")
    b = cmds.add_parser("challenge", help="对固定候选做跨家族复核，不重拟合")
    for key in ("plan", "archive", "candidates", "output"):
        b.add_argument("--" + key, type=Path, required=True)
    b.add_argument("--origins", type=Path, help="可选，训练和新设计的源码元数据")
    for parser in (a, b):
        parser.set_defaults(fn=run, operation=_run)
    from . import rsi_timeline
    c = cmds.add_parser("timeline", help="先决策再揭示本例结果，比较增量学习和冻结策略")
    c.add_argument("--training", type=Path, required=True, action="append")
    c.add_argument("--panel", type=Path, required=True, action="append")
    c.add_argument("--candidates", type=Path, required=True)
    c.add_argument("--rounds", type=int, default=4)
    c.add_argument("--output", type=Path, required=True)
    c.set_defaults(fn=run, operation=rsi_timeline.run_cli)
