"""Cross-family lifecycle for the R38 development worker.

The host freezes the cohorts and captures both branches; the proposer never
gets to set constraints, choose a grade, or advance its own version. All
decisions below are for a private development workspace only.
"""
from __future__ import annotations

import math
from pathlib import Path
from hashlib import sha256
from statistics import median

from . import (harness_joint as joint, harness_pipeline33 as native,
               harness_physical as ph, harness_promotion as hp, harness_rsi38 as rsi, rsi_evidence as ev)

OVERHEAD = 0.05
SPLITS = ("selection", "holdout")


def rules_id():
    """Evaluator updates invalidate past decisions, not the raw measurements."""
    return sha256(Path(__file__).read_bytes()).hexdigest()


def _snapshot(s):
    hp._proof(s["metrics"])
    ev.check(s["metrics"]["time_unit"] == "ps" and type(s["strict"]) is bool
             and all(rsi._hash(s[k]) for k in ("applied", "sdc", "sta", "path_report", "spef"))
             and s["rtl"] and all(rsi._hash(x) for x in s["rtl"].values())
             and all(ev.number(s["geometry"][k]) and s["geometry"][k] > 0 for k in ("core", "die")),
             "incomplete signed evidence")


def selected(record):
    """Recompute acceptance; never use a best score from a discarded candidate."""
    root, physical = record["original"], record["physical"]
    _snapshot(root)
    _snapshot(physical)
    protected = root
    if physical != root and native.decide(root, root, physical)["accepted"]:
        protected = physical
    outcome = record["timing_outcome"]
    ev.check(outcome in ("accepted", "screened", "not_attempted", "rejected")
             and not record.get("error") and record["promotion_authorized"] is False,
             "failed, incomplete or out-of-scope run")
    if outcome in ("accepted", "rejected"):
        candidate = record["candidate"]
        _snapshot(candidate)
        decision = native.decide(root, protected, candidate)
        ev.check(decision == record["decision"] and decision["accepted"] == (outcome == "accepted"),
                 "invalid physical comparison")
        if decision["accepted"]:
            protected = candidate
    elif outcome == "screened":
        ev.check(record["timing_screen"]["skipped_signoff"] and record["decision"]["risks"]
                 and not record.get("candidate"), "unverified screen")
    ev.check(record["accepted"] is (outcome == "accepted") and record["selected"] == protected["run"]
             and record["closed"] is (ev.closed(protected["metrics"]) and protected["strict"])
             and record["improved"] is (protected != root), "unverified selection")
    return protected


def _audit(trial, version):
    ev.check(trial["version"] == version and rsi._hash(trial["family"])
             and all(ev.number(trial[k]) and trial[k] > 0 for k in ("seconds", "cpu", "limit"))
             and trial["seconds"] <= trial["limit"], "unpaid or expired comparison")
    r = trial["record"]
    receipt = r.get("cts_trials")
    ev.check("cts_trials" not in r or type(receipt) is dict, "null measurements")
    ev.check(receipt or (not r.get("refinement") and r["timing_outcome"] == "not_attempted"),
             "missing measurement")
    if receipt is not None:
        from . import harness_reuse33 as cache, harness_timing36 as timing, harness_probe36 as probe
        ids = receipt["manifest"]
        trials = receipt["trials"]
        ev.check(ids["schema"] == "r2g-checkpoint-33-v1" and ids["context"]["stage"] == "4_cts"
                 and ids["context"]["sdc"] == ids["files"]["4_cts.sdc"] == r["physical"]["applied"]
                 and rsi._hash(ids["files"]["4_cts.odb"])
                 and ids["context"]["tools"] == dict(openroad=ph.TOOLS["binary"], kit=timing.digest(probe.KIT))
                 and ids["context"]["options"]["run"] == r["physical"]["run"]
                 and ids["context"]["sources"] == r["physical"]["rtl"]
                 and ids["context"]["options"]["platform"] == "asap7"
                 and not receipt["denied"] and trials and "light" in trials and all(
                     t["rc"] == 0 and ev.number(t["seconds"]) and t["seconds"] > 0
                     and t["source"] == cache.digest(ids) for t in trials.values())
                 and sum(t["seconds"] for t in trials.values()) <= trial["seconds"] + .02,
                 "invalid or unpaid probe")
        reference = trials["light"]["before"]
        ev.check(all(t["before"] == reference and
                     all(ev.number(t["after"][k]) and ev.number(reference[k]) for k in
                         ("setup_tns","setup_wns","hold_tns","hold_wns"))
                     for t in trials.values()), "inconsistent starting timing")
        generic = timing.programs(r["physical"]["metrics"])
        mandatory = set(generic) - {"sizing"}
        if version == rsi.BASE:
            ev.check("evolution" not in receipt and not set(trials).intersection(rsi.EXTRA),
                     "changed control")
        else:
            a = receipt["evolution"]
            ev.check(a["version"] == version and a["scope"] == rsi.scope()
                     and set(a["omitted"]) <= set(rsi.OPTIONAL)
                     and all(a["options"][k] == t["program"] for k,t in trials.items()),
                     "wrong revision or hook")
            mandatory -= set(a["omitted"])
        ev.check(mandatory <= set(trials) and all(
            t["program"] == timing.digest(generic[k]) if k in generic else
            k.startswith("path_") and rsi._hash(t["program"]) for k,t in trials.items()),
            "missing generic control or unrecognized hook")
        # The native worker verified actual hook contents against the signed path.
        plan = receipt["plan"]
        ev.check((plan["selection"] == r.get("refinement") or
                 (plan["selection"] is None and r.get("refinement") == "residual"
                  and r.get("route_feedback", {}).get("margin_ps"))) and
                 bool(r.get("refinement")) == (r["timing_outcome"] != "not_attempted"),
                 "wrong selected action")
        ev.check(set(plan.get("eligible",{})) <= set(trials), "unmeasured options")
        ev.check((plan["selection"] is None and not plan.get("eligible")) or
                 (plan["selection"] in trials and plan["selection"] in plan["eligible"]),
                 "unmeasured winner")
    return selected(r)


def compare(old, new, *, version, shared=True):
    """Two warm or two cold runs. Only exact shared parents can count for adoption."""
    ev.check(version != rsi.BASE and rsi._hash(version) and old["limit"] == new["limit"]
             and new["family"] == old["family"], "unpaired policy")
    a, b = _audit(old, rsi.BASE), _audit(new, version)
    first, second = old["record"]["original"], new["record"]["original"]
    if shared:
        ev.check(first == second, "different signed parent")
    else:
        # Separate builds can have different timestamped manifests. Discovery only.
        ev.check(all(first[k] == second[k] for k in ("rtl", "sdc", "applied", "geometry"))
                 and all(v == second["metrics"][k] for k, v in first["metrics"].items()
                         if k not in ("gds", "report")), "not comparable even for discovery")
    br = old["record"].get("cts_trials")
    nr = new["record"].get("cts_trials")
    if shared:
        ev.check(bool(br) == bool(nr), "one arm omitted its probes")
        if br:
            ev.check(br["manifest"] == nr["manifest"], "different checkpoint contents")
            ev.check(br["trials"]["light"]["before"] == nr["trials"]["light"]["before"],
                     "different starting timing")
    ref, m = a["metrics"], b["metrics"]
    risks = joint._violations(ref, m)
    if a["strict"] and not b["strict"]:
        risks.append("lost_strict")
    before, after = [ev.grade(first["metrics"], x) for x in (ref, m)]
    ev.check(before is not None and after is not None, "missing grade")
    same = all(m[k] == ref[k] for k in ref if k not in ("gds", "report")) and a["strict"] == b["strict"]
    return dict(family=old["family"], version=version, paired=shared,
                sources=sorted(set(first["rtl"].values())), receipt=ev.digest([old, new]),
                risks=sorted(set(risks)), loss=after < before, improved=after > before and not risks,
                control=before, score=after, identical=same, choice=new["record"].get("refinement"),
                active=bool(br and nr and set(br["trials"]) != set(nr["trials"])), seconds=[old["seconds"], new["seconds"]],
                cpu=[old["cpu"], new["cpu"]], delta=after - before)


def freeze(card, selection, holdout, *, paid_seconds, future, sources):
    """Pin planned families *before* measuring, including those that may fail."""
    rsi.verify(card, card["version"])
    ids = selection + holdout
    ev.check(len(set(ids)) == len(ids) and all(rsi._hash(x) for x in ids)
             and not set(ids).intersection(card["training"]) and len(selection) >= 3 and len(holdout) >= 3
             and ev.number(paid_seconds) and paid_seconds >= 0 and type(future) is int and future >= 0,
             "overlap, undersized split or invalid cost")
    source_files = set()
    ev.check(set(sources) == set(ids + card["training"]), "missing source inventory")
    for values in sources.values():
        ev.check(type(values) is list and values and sorted(set(values)) == values
                 and all(rsi._hash(x) for x in values) and not source_files.intersection(values),
                 "training overlap or duplicate files")
        source_files.update(values)
    plan = dict(sources=sources, version=card["version"], reference=rsi.BASE, selection=sorted(selection),
                holdout=sorted(holdout), development_s=paid_seconds, future=future)
    return dict(plan, digest=ev.digest(plan))


def _split(rows):
    if not rows:
        return dict(passes=False, reason="no_valid_pairs")
    active = [p for p in rows if p["active"]]
    ratios = [p["seconds"][1]/p["seconds"][0] for p in active]
    saved = sum(p["seconds"][0] - p["seconds"][1] for p in rows)
    old, new = (sum(p["cpu"][i] for p in rows) for i in range(2))
    bad = [p["family"] for p in rows if p["risks"] or p["loss"]]
    up = sum(p["improved"] for p in active)
    # Keep all costs and vetoes. Never extrapolate favorable jitter on an
    # untouched design as savings that can repay the cost of learning.
    credited = min(saved, sum(p["seconds"][0]-p["seconds"][1] for p in active))
    cpu0, cpu1 = (sum(p["cpu"][i] for p in active) for i in range(2))
    # A tie in task grades alone is never a win. Require repeatable cost gains.
    ratio = median(ratios) if active else None
    cost = (bool(active) and all(p["identical"] for p in rows) and ratio <= 1-OVERHEAD
            and credited > 0 and cpu1 <= cpu0*(1-OVERHEAD) and new <= old*(1-OVERHEAD))
    safe = not bad and len(active) >= 3
    quality = (up >= 2 and new <= old*(1+OVERHEAD)
               and sum(p["seconds"][1] for p in rows) <= (1+OVERHEAD)*sum(p["seconds"][0] for p in rows))
    return dict(passes=safe and (quality or cost), quality=quality, repeatable_cost=cost,
                wins=up, unsafe=bad, saved=saved, credited=credited, acted=len(active),
                median_ratio=ratio, cpu_saved=old-new)


def decide(card, plan, pairs, *, expected, receipts, previously_active=False, observed=(), retry_s=0.):
    """Recompute both gates. Failed or incomplete families stay in the denominator."""
    pinned = freeze(card, plan["selection"], plan["holdout"], paid_seconds=plan["development_s"],
                    future=plan["future"], sources=plan["sources"])
    ev.check(pinned == plan and plan["digest"] == expected, "changed evaluation plan")
    groups = {s: [] for s in SPLITS}
    seen = set(plan["sources"])
    files = {v for entries in plan["sources"].values() for v in entries}
    ev.check(set(receipts) == set(pairs), "unsealed measurements")
    missing, blocked = [], []
    for split in SPLITS:
        for family in plan[split]:
            if family not in pairs:
                missing.append(family)
                continue
            row = compare(*pairs[family], version=card["version"])
            left, right = pairs[family]
            ev.check(row["receipt"] == receipts[family] and
                     {left["ordinal"], right["ordinal"]} == {0, 1} and
                     all(ev.number(x["start"]) and x["start"] > 0 for x in (left,right)),
                     "unsealed or unordered records")
            one,two = sorted((left,right), key=lambda x:x["ordinal"])
            ev.check(one["start"] + one["seconds"] <= two["start"] + .01, "concurrent trials")
            if right["record"].get("cts_trials"):
                br, nr = (x["record"]["cts_trials"] for x in (left, right))
                audit = nr["evolution"]
                allowed = set(audit["options"])
                omitted = set(card["retire"]).intersection(br["trials"])
                ev.check(audit["schedule"] == card["schedule"] and set(audit["omitted"]) == omitted
                         and not allowed.intersection(omitted)
                         and allowed.intersection(rsi.EXTRA) <= set(card["scripts"])
                         and (allowed - set(rsi.EXTRA)) == (set(br["trials"]) - omitted) |
                         {k for k in allowed if k.endswith("_hold") and k in ("path_clock_3_hold","path_clock_4_hold")}
                         and all(audit["options"][k]==br["trials"][k]["program"]
                                 for k in allowed.intersection(br["trials"])), "edited portfolio")
                needed = set(br["trials"]) - set(card["retire"])
                ev.check({k for k in needed if not k.endswith("_hold")} <= set(nr["trials"])
                         and not set(nr["trials"]).intersection(card["retire"]), "partial portfolio")
                if card["schedule"] == "explore" or not nr["plan"]["selection"] or nr["plan"]["selection"] in rsi.EXTRA:
                    ev.check(set(nr["evolution"]["options"]).intersection(rsi.EXTRA) <= set(nr["trials"]),
                             "truncated script comparison")
            ev.check(row["family"] == family and plan["sources"][family] == row["sources"],
                     "repeated family, RTL or mislabeled pair")
            files.update(row["sources"])
            groups[split].append(row)
            seen.add(family)
            if row["risks"] or row["loss"]:
                blocked.append(row["receipt"])
    ev.check(set(pairs) <= set(plan["selection"]+plan["holdout"]), "unplanned evidence")
    results = {s:_split(v) for s,v in groups.items()}
    for pair in observed:
        row = compare(*pair, version=card["version"])
        ev.check(row["family"] not in seen and not files.intersection(row["sources"]), "reused monitor")
        seen.add(row["family"])
        files.update(row["sources"])
        if row["risks"] or row["loss"]:
            blocked.append(row["receipt"])
    # Budget paid for BOTH alternatives over and above always running the reference.
    ev.check(ev.number(retry_s) and retry_s >= 0, "invalid retry cost")
    extra = plan["development_s"] + retry_s + sum(p["seconds"][1] for g in groups.values() for p in g)
    low = min((results[s].get("credited",0)/len(plan[s]) for s in SPLITS))
    payback = math.ceil(extra/low) if low > 0 else None
    good = all(v["passes"] for v in results.values())
    value = (all(v.get("quality") for v in results.values())
             or (payback is not None and payback <= plan["future"]))
    if blocked:
        state = "rollback" if previously_active else "reject"
    elif missing or not good or not value:
        state = "defer"
    else:
        state = "development_only"
    return dict(status=state, selected=card["version"] if state == "development_only" else rsi.BASE,
                scope=card["scope"], evaluator=rules_id(), version=card["version"], groups=groups, gates=results,
                plan=expected, blocked=blocked, missing=missing, extra_s=extra,
                retry_s=retry_s, minimum_payback_jobs=payback, production_authorized=False)
