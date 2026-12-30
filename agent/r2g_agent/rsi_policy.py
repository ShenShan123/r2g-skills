"""Development only. Inner holds select editors, outer holds test their products."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from itertools import groupby
from math import fsum, log1p
from statistics import mean

from .rsi_evidence import Prefix, Sample, check, closed, digest, interactions, number, regressions, related

MIN_WINS = 2  # development hypotheses only
MIN_STOP = 6
FEATURES = ("endpoints", "endpoint_fraction", "cell_delay_share", "path_sharing",
            "overlap", "congestion", "wns_period", "setup_remaining", "utilization",
            "area_ratio", "cells", "drc_before", "drc_after", "hold_endpoints")


def group(p):
    return (p.scope, p.context, p.first, p.default, closed(p.m),
            p.m["drc_violations"] == 0, p.m["hold_tns"] == 0)


def comparable(samples, p):
    return [s for s in samples if group(s.prefix) == group(p)
            and not related(p, s.prefix) and p.layout not in s.identities]


def distance(p, q):
    penalties = []
    for k in sorted(set(p.features) | set(q.features)):
        if k not in p.features or k not in q.features:
            penalties.append(1.)
        else:
            a, b = p.features[k], q.features[k]
            if k in ("cells", "endpoints", "hold_endpoints", "drc_before", "drc_after"):
                a, b = log1p(a), log1p(b)
            penalties.append(min(1., abs(a - b)))
    return fsum(penalties) / max(1, len(penalties))


def _risks(before, after):
    """Additional RSI vetoes only. Keep v3.4 utility and signoff unchanged."""
    risks = regressions(before, after)
    risks.extend(k for k in ("setup_wns", "hold_wns") if after[k] < min(before[k], 0))
    return risks


def lesson(s, name):
    a, old = s.arms[name], s.best()
    gain = (a.score - old.score) if a.score is not None else None
    harm = _risks(old.m, a.m)
    outcome = "positive" if gain is not None and gain > 0 and not harm else "negative"
    return dict(case=s.prefix.case, family=s.prefix.family, platform="asap7",
                action=name, outcome=outcome, gain=round(gain, 7) if gain is not None else 0.,
                detail=f"DRC {a.m['drc_violations']}, setup {a.m['setup_tns']} ps, "
                       f"hold {a.m['hold_tns']} ps, {a.seconds:.2f} s, "
                       + ("ineligible" if gain is None else ", ".join(harm) or "no regression"))


def retrieve(samples, p, *, prefer="", limit=4):
    hits = [(a != prefer, distance(p, s.prefix), s.prefix.case, a, lesson(s, a))
            for s in comparable(samples, p) for a in sorted(set(s.arms) & set(p.offers))]
    ordered = [r[-1] for r in sorted(hits, key=lambda t: t[:4])]
    if ordered:
        head = ordered[0]
        counter = next((e for e in ordered if e["family"] != head["family"]
                        and e["action"] == head["action"] and e["outcome"] != head["outcome"]), None)
        if counter:
            ordered.remove(counter)
            ordered.insert(1, counter)
    return ordered[:limit]


@dataclass(frozen=True)
class Rule:
    action: str = ""     # empty means original plan
    gate: dict | None = None
    support: int = 0
    estimated_seconds: float = 0.
    expected_gain: float = 0.

    def matches(self, p):
        if self.action not in p.offers:
            return False
        if self.gate is None:
            return True
        x = p.features.get(self.gate["feature"])
        return number(x) and (x <= self.gate["threshold"]) == (self.gate["op"] == "le")


def _stop_peers(samples, p):
    """Find observed gains from legal actions independently of archive menu size."""
    for s in samples:
        q = s.prefix
        if (related(p, q) or p.layout in s.identities
                or (q.scope, q.context, q.first) != (p.scope, p.context, p.first)):
            continue
        incumbent = s.best()
        gain = next((a for a in p.offers if a in s.arms and s.best(a) != incumbent), None)
        yield s, gain


def can_retire(samples, p):
    """Menu-less observations can veto but never provide positive support."""
    support = set()
    for s, gain in _stop_peers(samples, p):
        q = s.prefix
        if gain:
            return False
        if (q.remaining_s > 0 and p.default in s.arms and group(q) == group(p)
                and set(q.offers) == set(p.offers)):
            support.add(q.family)
    return len(support) >= MIN_STOP


def choose(p: Prefix, rule: Rule, history, *, stop=True):
    """Choose without target outcomes. Caller provides a fresh legal root menu."""
    if closed(p.m):
        return "", "closed"
    if p.remaining_s <= 0:
        return "", "budget"
    if not p.default:
        return "", "no_menu"
    if p.m["hold_tns"] < 0 or p.m["drc_violations"]:
        return p.default, "preserve_unresolved"
    if rule.action and not rule.matches(p):
        # A failed applicability or compatibility check never authorizes
        # dropping the incumbent. A missing menu item is not a negative trial.
        return p.default, "outside_rule"
    if rule.matches(p) and rule.support >= MIN_WINS:
        if p.remaining_s >= 1.5 * rule.estimated_seconds:
            return rule.action, "substitute"
        return p.default, "insufficient_headroom"
    if stop and can_retire(history, p):
        return "", "retire_optional"
    return p.default, "original"


def outcome(s, selection):
    """Read only after scheduling. Missing counterfactuals are not zero gains."""
    if selection not in s.arms:
        return None
    best = s.best(selection)
    raw = s.arms[selection] if selection else s.best()
    return dict(score=best.score, closed=closed(best.m), delivered=best.run,
                raw_harm=_risks(s.best().m, raw.m), metrics=best.m,
                incumbent_harm=_risks(s.best().m, best.m),
                seconds=round(s.prefix.first_s + s.arms[selection].seconds, 6))


def _diff(a, b, price):
    delta = b["score"] - a["score"]
    bad = _risks(a["metrics"], b["metrics"])
    # Even when the original fallback has the same flaw, do not learn to
    # undo a repair already delivered by the signed incumbent.
    if a["delivered"] != b["delivered"] and b["incumbent_harm"]:
        bad.append("incumbent_loss")
    if delta < 0 or (a["closed"] and not b["closed"]):
        bad.append("delivery")
    seconds = b["seconds"] - a["seconds"]
    return dict(delta=round(delta, 8), extra_seconds=round(seconds, 6),
                net=round(delta - price * seconds, 8), regressions=bad)


def _families(rows):
    return groupby(sorted(rows, key=lambda s: s.prefix.family), key=lambda s: s.prefix.family)


def _folds(rows):
    # Exact leave-one-family-out on small cohorts. For larger training pools
    # bound inner fitting cost, never split a family across train and test.
    families = sorted({s.prefix.family for s in rows})
    count = len(families) if len(families) <= 12 else 5
    for i in range(count):
        hold = set(families[i::count])
        yield ([s for s in rows if s.prefix.family not in hold],
               [s for s in rows if s.prefix.family in hold])


def _gates(samples, feature):
    if not feature:
        yield None
        return
    levels = sorted(set(s.prefix.features[feature] for s in samples if feature in s.prefix.features))
    pairs = list(zip(levels, levels[1:]))
    if len(pairs) > 12:
        pairs = [pairs[round(j*(len(pairs)-1)/11)] for j in range(12)]
    for x, y in pairs:
        for op in ("le", "gt"):
            yield dict(feature=feature, threshold=x / 2 + y / 2, op=op)


def _effect(s, name, price):
    a, b = outcome(s, s.prefix.default), outcome(s, name)
    if not a or not b:
        return None
    diff = _diff(a, b, price)
    if diff["regressions"]:
        return None
    # Negative interaction alone does not imply the combination is bad.
    # Require an absolute loss vs BOTH constituent actions on the same metric.
    conflicts = set()
    if "+" in name:
        for pair in interactions(s):
            if pair.get("joint_action") == name:
                for k in pair["joint_losses"]:
                    if pair["delta"][k] < 0:
                        conflicts.add((pair["base"], tuple(pair["pair"]), k))
    return diff, s.arms[name].seconds, bool(b["raw_harm"]), conflicts


def _estimate(active, effects):
    votes, gains, costs, risk, values = 0, [], [], 0, []
    harm = set()
    for _, family_rows in _families(active):
        trials = []
        for s in family_rows:
            trial = effects[s.prefix.case]
            if trial is None:
                return None
            trials.append(trial)
        family_conflicts = set().union(*(w[3] for w in trials))
        if harm.intersection(family_conflicts):
            return None
        harm.update(family_conflicts)
        votes += int(min(w[0]["delta"] for w in trials) > 0)
        gains.append(fsum(w[0]["delta"] for w in trials)/len(trials))
        values.append(fsum(w[0]["net"] for w in trials)/len(trials))
        costs.append(max(w[1] for w in trials))
        risk += int(any(w[2] for w in trials))
    value = fsum(values)
    if votes >= MIN_WINS and value > 0:
        return (value / fsum(costs), -risk, value), votes, max(costs), mean(gains)
    return None


def fit(rows: list[Sample], feature="", price=0.):
    """Fit one action and optional predicate on training prefixes only."""
    check(number(price) and price >= 0 and (not feature or feature in FEATURES), "invalid editor")
    if not rows:
        return Rule()
    check(len({group(s.prefix) for s in rows}) == 1, "mixed training context")
    best, best_key = Rule(), (0., 0, 0.)
    actions = sorted({a for s in rows for a in s.arms if a in s.prefix.offers and a != s.prefix.default})
    for name in actions:
        effects = {s.prefix.case: _effect(s, name, price) for s in rows}
        for gate in _gates(rows, feature):
            proposed = Rule(name, gate)
            active = [s for s in rows if proposed.matches(s.prefix)]
            estimate = _estimate(active, effects)
            if estimate and estimate[0] > best_key:
                best_key, votes, cost, gain = estimate
                best = Rule(name, gate, votes, cost, gain)
    return best


def _next_feature(rows, current, tried):
    """Choose a discriminator using missed improvements and unnecessary trials."""
    ranks = {}
    for f in FEATURES:
        if f in tried:
            continue
        good, bad = [], []
        mistakes = False
        for s in rows:
            selected, _ = current[s.prefix.case]
            if f not in s.prefix.features:
                continue
            for a in s.arms:
                if a not in s.prefix.offers or a == s.prefix.default:
                    continue
                before, after = s.best(s.prefix.default), s.best(a)
                win = (after.score > before.score and not _risks(before.m, after.m)
                       and not _risks(s.best().m, after.m))
                error = (selected == a) != win
                mistakes |= error
                (good if win else bad).extend([s.prefix.features[f]] * (1 + error))
        if mistakes and good and bad:
            n = sum((x > y) - (x < y) for x in good for y in bad)
            ranks[f] = abs(n) / (len(good) * len(bad))
    return max(ranks, key=ranks.get, default=None)


def compare_editors(rows, price, *, rounds=4):
    """Each challenger revises the generator of the next policy.

    Same per-editor fold budget: output one rule, <=1 extra flow per case.
    Retain incumbent on missing evidence or any loss of delivered quality.
    """
    check(type(rounds) is int and 0 <= rounds <= len(FEATURES), "invalid rounds")
    check(number(price) and price >= 0, "invalid price")
    line = []

    def replay(feature):
        trace = {}
        for train, targets in _folds(rows):
            rule = fit(train, feature, price)
            for s in targets:
                name, _ = choose(s.prefix, rule, train, stop=False)
                trace[s.prefix.case] = (name, outcome(s, name))
        return trace

    if not rounds:
        return "", []
    chosen, current, tried = "", replay(""), set()
    for _ in range(rounds):
        f = _next_feature(rows, current, tried)
        if f is None:
            break
        tried.add(f)
        trial = replay(f)
        diffs, reasons, saved = {}, set(), 0
        for s in rows:
            cid = s.prefix.case
            a, b = current[cid][1], trial[cid][1]
            if not a or not b:
                reasons.add("unknown_counterfactual")
                continue
            diff = _diff(a, b, price)
            if diff["regressions"]:
                reasons.add("regression")
            if set(b["raw_harm"]) - set(a["raw_harm"]):
                reasons.add("added_risk")
            diffs.setdefault(s.prefix.family, []).append(diff["net"])
            saved += int(bool(a["raw_harm"])) - int(bool(b["raw_harm"]))
        net = fsum(mean(v) for v in diffs.values())
        if net < 0 or (not net and saved <= 0):
            reasons.add("no_advantage")
        if saved < 0:
            reasons.add("more_harmful_branches")
        line.append(dict(previous=chosen, proposal=f, accepted=not reasons, veto=sorted(reasons),
                         net=round(net, 8), fewer_adverse_attempts=saved, matched_families=len(diffs),
                         cases=[s.prefix.case for s in rows],
                         incumbent=[current[s.prefix.case][0] for s in rows],
                         challenger=[trial[s.prefix.case][0] for s in rows]))
        if not reasons:
            chosen, current = f, trial
    return chosen, line


def support_ranges(donors, rule, *, stop_menu=()):
    """Do not extrapolate from cases on which this rule would never act."""
    measured = []
    for s in donors:
        p = s.prefix
        if not p.default or p.default not in s.arms or rule.action not in s.arms:
            continue
        if rule.action:
            if choose(p, rule, (), stop=False)[1] != "substitute":
                continue
        elif not stop_menu or p.remaining_s <= 0 or set(p.offers) != set(stop_menu):
            continue
        measured.append(s)
    ranges = {}
    for k in ("cells", "wns_period"):
        observed = [s.prefix.features[k] for s in measured if k in s.prefix.features]
        if observed:
            ranges[k] = [min(observed), max(observed)]
    return ranges


def support_check(p, ranges):
    """Flag extrapolation using only the original synthesized size and STA.

    Counts after placement include inserted cells and cannot fill in missing
    synthesis data. Scope is restricted to donors who measured this action.
    """
    veto = []
    for k in ("cells", "wns_period"):
        if k not in ranges and k not in p.features:
            continue  # Both sides from a legacy archive without this field.
        if k not in ranges or k not in p.features:
            veto.append("missing_" + k)
            continue
        lo, hi = ranges[k]
        if not lo <= p.features[k] <= hi:
            veto.append("outside_" + k)
    return dict(ranges=ranges, veto=veto)


def replay_veto(audit, p, rule, panel):
    """Replay a proposed action on earlier failures, even under a new digest.

    This archive can only remove permission. It cannot supply wins, suggest
    new parameters, influence search, or be treated as an independent test.
    """
    conflicts = []
    # An old paid improvement blocks an early stop even if another offered
    # action has since changed. Keep the same veto as in can_retire(). A
    # substitution still requires its exact comparison and matching context.
    peers = (((s, s.prefix.default) for s in comparable(panel, p)) if rule.action
             else _stop_peers(panel, p))
    for s, reference in peers:
        q = s.prefix
        action = rule.action
        if not reference:
            continue
        if action:
            if (q.m["drc_violations"] or q.m["hold_tns"] or not rule.matches(q)
                    or q.remaining_s < 1.5 * rule.estimated_seconds):
                continue
        old, new = outcome(s, reference), outcome(s, action)
        if not old or not new:
            continue
        harm = _diff(old, new, 0.)["regressions"]
        extra = sorted(set(new["raw_harm"]) - set(old["raw_harm"]))
        if harm or extra:
            conflicts.append(dict(case=q.case, action=action, delivery=harm, added_risk=extra))
    if conflicts:
        audit = dict(audit, allow_development=False, veto=[*audit["veto"], "prior_counterexample"],
                     counterexamples=sorted(conflicts, key=lambda x: x["case"]))
    return audit


def decide(p, samples, *, price=0., rounds=4, stop=True, veto=()):
    donors = comparable(samples, p)
    editor, lineage = compare_editors(donors, price, rounds=rounds)
    rule = fit(donors, editor, price)
    selected, why = choose(p, rule, samples, stop=stop)
    evidence = sorted({s.prefix.family for s in donors})
    result = guard(donors, editor, price, allow_stop=stop, rule=rule, stop_menu=p.offers)
    if why in ("substitute", "retire_optional"):
        result = replay_veto(result, p, rule, veto)
        support = support_check(p, support_ranges(donors, rule, stop_menu=p.offers))
        result["support"] = support
        if support["veto"]:
            result["allow_development"] = False
            result["veto"].extend(support["veto"])
    adjusted = selected if result["allow_development"] or why in ("closed", "budget", "no_menu") else p.default
    return dict(action=selected, reason=why, guarded=adjusted, guard=result,
                rule=asdict(rule), editor=editor, lineage=lineage,
                evidence=evidence, examples=retrieve(samples, p, prefer=rule.action or selected),
                policy_id=digest([editor, asdict(rule), evidence, group(p), price]),
                promotion_authorized=False)


def _summarize(cols):
    return dict(mean_score=round(mean(v["score"] for v in cols), 7),
                seconds=round(fsum(v["seconds"] for v in cols), 5),
                closures=sum(v["closed"] for v in cols),
                harmful_branches=sum(bool(v["raw_harm"]) for v in cols))


def _uniform_controls(samples, price):
    """Descriptive only. Report common support, never cherry-pick available cases."""
    panel = [s for s in samples if s.prefix.default and not closed(s.prefix.m)]
    if not panel:
        return []
    shared = set.intersection(*(set(s.prefix.offers) for s in panel))
    reported = []
    for name in ["", *sorted(shared)]:
        pairs = [(outcome(s, s.prefix.default), outcome(s, name)) for s in panel]
        if not all(a and b for a, b in pairs):
            continue
        diffs = [_diff(a, b, price) for a, b in pairs]
        reported.append(dict(action=name, cases=len(panel), wins=sum(d["delta"] > 0 for d in diffs),
                             regressions=sum(bool(d["regressions"]) for d in diffs),
                             net=round(fsum(d["net"] for d in diffs), 8),
                             **_summarize([b for _, b in pairs])))
    return reported


def evaluate(samples, *, price, rounds, veto=()):
    """Outer leave-family-out comparison under one common branch and time cap."""
    results = []
    for s in samples:
        p = s.prefix
        if not p.default or closed(p.m):
            continue
        donors = [other for other in samples if other.prefix.family != p.family]
        advice = decide(p, donors, price=price, rounds=rounds, veto=veto)
        old = decide(p, donors, price=price, rounds=0)
        plans = {"control": p.default, "fixed_editor": old["action"], "evolved_editor": advice["action"],
                 "guarded": advice["guarded"]}
        paid = {k: outcome(s, a) for k, a in plans.items()}
        if not all(paid.values()):
            results.append(dict(case=p.case, family=p.family, plans=plans, status="unknown"))
            continue
        results.append(dict(case=p.case, family=p.family, plans=plans, status="matched", outcomes=paid,
                            vs_control=_diff(paid["control"], paid["evolved_editor"], price),
                            vs_guarded=_diff(paid["control"], paid["guarded"], price),
                            guard=advice["guard"], vs_fixed=_diff(paid["fixed_editor"], paid["evolved_editor"], price),
                            editor=advice["editor"], reason=advice["reason"], policy_id=advice["policy_id"]))
    matched = [r for r in results if r["status"] == "matched"]
    summary = {}
    if matched:
        for name in matched[0]["plans"]:
            cols = [r["outcomes"][name] for r in matched]
            summary[name] = _summarize(cols)
    return dict(rows=results, summary=summary, descriptive_controls=_uniform_controls(samples, price),
                matched=len(matched), unknown=len(results)-len(matched),
                unavailable=len(samples)-len(results), independent_promotion_votes=0)


def guard(rows, editor, price, *, allow_stop=True, rule=None, stop_menu=None):
    """Veto in-development scheduling changes. Never awards independent votes.

    Refit on each training fold. Require stable net utility even after removing
    the largest contribution. Only changes reproduced by the final rule can
    support it. All changes remain subject to loss and new-risk vetoes.
    """
    reasons, per_family, changes = set(), {}, 0
    final = rule if rule is not None else fit(rows, editor, price)
    matched = 0
    if not final.action and stop_menu is None:
        menus = {frozenset(s.prefix.offers) for s in rows}
        stop_menu = next(iter(menus)) if len(menus) == 1 else ()

    def inspect(s, action):
        old, new = outcome(s, s.prefix.default), outcome(s, action)
        if not old or not new:
            reasons.add("unknown")
            return None
        diff = _diff(old, new, price)
        if diff["regressions"]:
            reasons.add("delivery_loss")
        if set(new["raw_harm"]) - set(old["raw_harm"]):
            reasons.add("added_risk")
        return diff

    for train, targets in _folds(rows):
        fitted = fit(train, editor, price)
        for s in targets:
            p = s.prefix
            name, why = choose(p, fitted, train, stop=allow_stop)
            deployed, _ = choose(p, final, rows, stop=allow_stop)
            if deployed not in (name, p.default):
                # A wider predicate after refitting may reach a known bad
                # case that was never switched in its own held-out fold.
                inspect(s, deployed)
            if name == p.default or why not in ("retire_optional", "substitute"):
                # Budget expiry, lack of a menu and an already closed design
                # cannot count as evidence in favour of an optional stop.
                continue
            changes += 1
            diff = inspect(s, name)
            if diff is None or name != final.action or deployed != name:
                continue
            if not name and set(p.offers) != set(stop_menu):
                continue
            matched += 1
            per_family.setdefault(p.family, []).append(diff["net"])
    values = [mean(nets) for nets in per_family.values()]
    wins = sum(min(nets) > 0 for nets in per_family.values())
    net = fsum(values)
    robust = net - max([0., *values])
    if wins < MIN_WINS:
        reasons.add("too_few_families")
    if robust <= 0:
        reasons.add("fragile_net")
    return dict(allow_development=not reasons, veto=sorted(reasons), changes=changes,
                target_action=final.action, matched_changes=matched,
                wins=wins, net=round(net, 8), without_best=round(robust, 8))
