"""Propose one missing sibling comparison from verified development archives.

Inputs are ev.load_archives samples. A proposal describes an experiment. It
cannot provide configuration edits, start a flow, or change a recipe ranking.
"""
from __future__ import annotations

from dataclasses import replace
from math import fsum

from . import rsi_evidence as ev


# Restrict discovery to one routing/placement edit and two distinct timing
# edits. Pad2 needs inherited padding. V1/XOR can replace the LEF pair needed
# by the VT swap. Do not infer these combinations solely from branch names.
_TIMING = {"asap7_vt_swap_lvt", "backend_aware_synth_retune", "drop_adder_map"}
_DRC = {"asap7_upper_metal_skip", "asap7_gate_gap_close", "asap7_gate_pad1_um"}
_MIN_FAMILIES = 2  # qualifying for a question only


def _missing(sample):
    """Infer X+B+Y only if B, X+B and B+Y force that unique order."""
    for pair in ev.interactions(sample):
        base = pair["base"]
        if base not in _TIMING or pair["controls"] != dict(left="observed", right="observed", joint="missing"):
            continue
        edits = set(pair["pair"])
        if len(edits & _DRC) != 1 or len(edits & _TIMING) != 1:
            continue
        x, = edits & _DRC
        y, = edits & _TIMING
        left, right = ev.action([x, base]), ev.action([base, y])
        if left in sample.arms and right in sample.arms:
            yield (sample.prefix.scope, sample.prefix.context, base, left, right, ev.action([x, base, y]))


def _observed(s, key, measured):
    _, _, base, left, right, _ = key
    row = dict(case=s.prefix.case, family=s.prefix.family, receipt=s.receipt,
               seconds={k: round(s.arms[k].seconds, 6) for k in (base, left, right) if k in s.arms})
    if not measured:
        return dict(row, status="missing_or_ambiguous_controls")
    b, d, t = (s.arms[k] for k in (base, left, right))
    # Compare both one-edit changes against the shared control AND each
    # other. A timing arm that already clears DRC does not need composition.
    gains = dict(drc=b.m["drc_violations"] - d.m["drc_violations"],
                 timing_residual_drc=t.m["drc_violations"],
                 setup_vs_base_ps=round(t.m["setup_tns"] - b.m["setup_tns"], 7),
                 setup_vs_drc_ps=round(t.m["setup_tns"] - d.m["setup_tns"], 7))
    if (any(a.score is None or a.m["hold_tns"] for a in (b, d, t))
            or s.arms[""].m["hold_tns"]):
        status = "unsafe_control"
    elif (min(gains["setup_vs_base_ps"], gains["setup_vs_drc_ps"]) <= 0
          or t.m["setup_wns"] < max(d.m["setup_wns"], b.m["setup_wns"])):
        status = "timing_counterexample"
    elif d.m["drc_violations"] or gains["drc"] <= 0 or not gains["timing_residual_drc"]:
        status = "no_complement"
    else:
        status = "complementary"
    return dict(row, status=status, **gains)


def discover(samples):
    """Read measured siblings only, before opening any supplemental control."""
    rows = sorted(samples, key=lambda s: s.prefix.case)
    receipts, identities = set(), set()
    cases, sources = set(), {}
    families = {s.prefix.family for s in rows}
    for s in rows:
        p = s.prefix
        ev.check(p.case not in cases and s.receipt not in receipts and s.identities.isdisjoint(identities)
                 and not ((families & p.origin.folders) - {p.family}), "repeated or aliased observations")
        receipts.add(s.receipt)
        identities.update(s.identities)
        for signal in p.origin.files | ({p.origin.top} if p.origin.top else set()):
            ev.check(sources.setdefault(signal, p.family) == p.family, "aliased observations")
        cases.add(p.case)
    return summarize([sketch(s) for s in rows])


def sketch(sample):
    """Store only measured contrasts, never arbitrary goal text, scripts or tool arguments."""
    p = sample.prefix
    return dict(known=sorted(filter(None, {*sample.arms, *p.offers})),
                paid={k:round(a.seconds,6) for k,a in sample.arms.items() if k},
                contrasts=[dict(actions=list(k[2:]), observation=_observed(sample,k,True))
                           for k in sorted(_missing(sample))],
                case=p.case,family=p.family,scope=p.scope,context=p.context,receipt=sample.receipt)


def summarize(sketches):
    """Accumulate missing-control questions separately from queue-policy learning."""
    rows = sorted(sketches, key=lambda r:r["case"])
    known, keys = set(), {}
    for r in rows:
        for label in r["known"]:
            ev.action(label.split("+"))
            known.add((r["scope"],frozenset(label.split("+"))))
        for item in r["contrasts"]:
            actions = item["actions"]
            for label in actions:
                ev.action(label.split("+"))
            keys.setdefault((r["scope"],r["context"],*actions), {})[r["case"]] = item["observation"]
    result = dict(schema="r2g-discovery-1", development_only=True, votes=0,
                  promotion_authorized=False, execution_authorized=False,
                  min_supporting_families=_MIN_FAMILIES,
                  status="abstain", refusal=["insufficient_independent_controls"],
                  cases=[r["case"] for r in rows], proposal=None)
    candidates = []
    for key, observed in sorted(keys.items()):
        scope, context, base, left, right, joint = key
        if (scope,frozenset(joint.split("+"))) in known:
            continue
        evidence = []
        for r in rows:
            if (r["scope"],r["context"]) != (scope,context):
                continue
            entry = observed.get(r["case"])
            if entry is None:
                entry = dict(case=r["case"],family=r["family"],receipt=r["receipt"],
                             seconds={k:r["paid"][k] for k in (base,left,right) if k in r["paid"]},
                             status="missing_or_ambiguous_controls")
            evidence.append(entry)
        supporting = [r for r in evidence if r["status"] == "complementary"]
        count = len({r["family"] for r in supporting})
        if count < _MIN_FAMILIES:
            continue
        proposal = dict(platform="asap7", scope=scope, context=context, base=base, drc_arm=left,
                        timing_arm=right, missing_action=joint, supporting_families=count,
                        support=[r["case"] for r in supporting], evidence=evidence,
                        guide_question=f"保留 {left} 的布线修复，再加入 {right.split('+')[-1]}，"
                                       "能否改善 Setup，同时避免 DRC 复发、Hold 恶化或功耗上升？",
                        required_checks=["same_signed_root", "fresh_compatible_distinct_configuration",
                                         "unchanged_rtl_sdc", "full_drc_lvs_sta", "power_area_leakage"],
                        fallback="retain_signed_incumbent")
        candidates.append(proposal)
    if candidates:
        pick = max(candidates, key=lambda p: p["supporting_families"])
        result.update(status="missing_control", proposal=pick, proposal_id=ev.digest(pick),
                      refusal=["joint_unmeasured", "no_independent_validation"])
    return result


def _comparison(sample, proposal, original, extra):
    """Recheck the full signed parent and the one additional execution."""
    joint = proposal["missing_action"]
    old, probe = ev.parse(original), ev.parse(extra)
    common = ("case", "family", "intervention", "harness_build", "cores", "applied_period")
    ev.check(old.receipt == sample.receipt and old.arms == sample.arms
             and old.identities == sample.identities and old.prefix.scope == proposal["scope"]
             and old.prefix.context == proposal["context"] and old.prefix.family == sample.prefix.family
             and all(original[k] == extra[k] for k in common) and ev.HEX.fullmatch(extra["intervention"])
             and original["ledger"][ev.ROOT] == extra["ledger"][ev.ROOT]
             and old.arms[""].physical == probe.arms[""].physical, "unmatched signed root")
    branch = extra["branches"][ev.FIRST]
    ev.check(extra.get("exploratory") is True and probe.receipt != old.receipt
             and extra["caps"]["run_flow"] == extra["caps"]["run_signoff"] == 1
             and set(probe.arms) == {"", joint} and not extra.get("rechecks")
             and branch["key"] not in {p["key"] for p in original.get("offers", [])}
             and all(branch[k] != b[k] for b in original["branches"].values() for k in ("key", "config_hash"))
             and extra["ledger"][ev.FIRST]["report"] not in old.identities,
             "missing independent measurement")
    # Parsing each receipt alone cannot detect an STA report reused with
    # different timings across the original and supplemental executions.
    physical = dict(original["physical"], probe=extra["physical"][ev.FIRST]) if extra.get("physical") else {}
    ev._check_proofs(dict(original["ledger"], probe=extra["ledger"][ev.FIRST]),
                     physical, original.get("rechecks", {}))
    combined = replace(old, arms={**old.arms, joint: probe.arms[joint]})
    comparison = [r for r in ev.interactions(combined) if r.get("joint_action") == joint
                  and r["base"] == proposal["base"]]
    ev.check(len(comparison) == 1, "missing or incompatible controls")
    incumbent = max((a for a in old.arms.values() if a.score is not None), key=lambda a: a.score)
    new = probe.arms[joint]
    risks = ev.regressions(incumbent.m, new.m)
    if new.score is None or new.score <= incumbent.score:
        risks.append("no_score_gain")
    if new.m["drc_violations"] or new.m["hold_tns"]:
        risks.append("residual_drc_or_hold")
    if new.m["setup_wns"] < incumbent.m["setup_wns"]:
        risks.append("setup_wns")
    tradeoffs, changes = [], {}
    if new.physical and incumbent.physical:
        for k in ("area", "power", "leakage"):
            changes[k] = round(100 * (new.physical[k]/incumbent.physical[k] - 1), 5)
            ev.check(ev.number(changes[k]), "nonfinite PPA ratio")
            if new.physical[k] > incumbent.physical[k]:
                tradeoffs.append(k)
    else:
        tradeoffs.append("unverified_ppa")
    if new.m["setup_violating_endpoints"] > incumbent.m["setup_violating_endpoints"]:
        tradeoffs.append("setup_violating_endpoints")
    return dict(case=old.prefix.case, receipt=probe.receipt, incumbent=incumbent.action,
                previous=incumbent.m, measured=new.m, previous_score=incumbent.score,
                raw_score=new.score, score_change=None if new.score is None else round(new.score-incumbent.score, 8),
                full_closure=ev.closed(new.m), comparison=comparison[0],
                extra_seconds=round(new.seconds, 6), ppa_change_pct=changes, tradeoffs=tradeoffs, risks=risks)


def review(samples, pairs):
    """Replay diagnostics against the frozen question, never fit on their outcomes."""
    samples = list(samples)
    result = discover(samples)
    proposal = result["proposal"]
    ev.check(proposal, "no supported proposal")
    catalog = {s.prefix.case: s for s in samples}
    seen = {s.receipt for s in samples}
    evidence = set().union(*(s.identities for s in samples))
    tests = {}
    for original, probe in pairs:
        case = original["case"]
        ev.check(case in catalog and case not in tests and probe["receipt"] not in seen,
                 "unknown or repeated probe")
        row = _comparison(catalog[case], proposal, original, probe)
        added = probe["ledger"][ev.FIRST]
        ev.check(added["report"] not in evidence and added["gds"] not in evidence,
                 "reused diagnostic evidence")
        evidence.update((added["report"], added["gds"]))
        seen.add(probe["receipt"])
        tests[case] = row
    ev.check(tests, "empty diagnostic review")
    rows = [tests[tag] for tag in sorted(tests)]
    reasons = ["selected_examples", "no_independent_validation"]
    if any(r["risks"] for r in rows):
        reasons.append("measured_counterexample")
    if any(r["tradeoffs"] for r in rows):
        reasons.append("unresolved_tradeoffs")
    if set(proposal["support"]) - tests.keys():
        reasons.append("untested_support")
    return dict(result, status="reject" if "measured_counterexample" in reasons else "review_only",
                refusal=reasons, diagnostics=rows, extra_seconds=round(fsum(r["extra_seconds"] for r in rows), 6))


def probe_feedback(p):
    """A separate, paid third measurement can challenge a hypothesis only."""
    alt = p.get("control")
    if not alt or p["abnormal"] or p["aliases"] or not alt["passed"]:
        return None
    first, second = p["slots"]
    ev.check(alt["control"] and all(o["passed"] and o["parent"] == ev.ROOT for o in (first,second,alt)),
             "not a signed sibling comparison")
    base = p["baseline"]
    winner = max((o for o in (base,first,second) if o["valid"]), key=lambda o:o["score"])
    raw = round(alt["score"]-winner["score"],6) if alt["valid"] else None
    ppa = {k:round(100*(alt["ppa"][k]/winner["ppa"][k]-1),6) for k in ("area","power","leakage")}
    return dict(scope=p["scope"], drc_arm=ev.action(first["recipes"]), base=ev.action(second["recipes"]),
                missing_action=ev.action(alt["recipes"]), paid=alt["seconds"], raw_delta=raw,
                regressions=ev.regressions(winner["metrics"],alt["metrics"]), ppa_pct=ppa,
                report=alt["report"])


def reconcile(question, rows):
    """A counterexample retires the blanket recommendation. No queue or score edits."""
    plan = question["proposal"]
    if not plan:
        return question
    evidence = []
    for r in rows:
        item = r.get("probe")
        if (item and r["context"] == plan["context"]
                and all(item[k] == plan[k] for k in ("scope","drc_arm","base","missing_action"))):
            ev.check(ev.HEX.fullmatch(item["report"]) and ev.number(item["paid"]) and item["paid"]>0,
                     "invalid probe receipt")
            evidence.append(dict(item,case=r["case"]))
    if not evidence:
        return question
    ev.check(len({r["report"] for r in evidence}) == len(evidence), "duplicate probe")
    failures = [r["case"] for r in evidence if r["raw_delta"] is None or r["raw_delta"] < 0 or r["regressions"]]
    good = [r["case"] for r in evidence if r["raw_delta"] and r["raw_delta"]>0]
    return dict(question, status="reject_general_use" if failures else "review_only",
                refusal=["development_only"]+(["measured_counterexample"] if failures else []),
                counterexamples=failures, improved=good, measurements=evidence,
                paid=round(fsum(r["paid"] for r in evidence),6))
