"""Shadow analysis of incremental ASAP7 route decisions.

predict() receives the signed starting state and CTS packet only. It has
no capabilities for changing the worker. assess() is the separate post-run
scorer. Abstention is not a failed repair or an observed saving.
"""
from __future__ import annotations

from collections import Counter
from math import fsum, isclose

from . import (harness_joint as joint, harness_review38 as review,
               harness_rsi38 as rsi, harness_timing36 as timing, rsi_evidence as ev)

POLICY = "r2g-route-shadow-41.1"
LABELS = ("helpful", "neutral", "regression")


def _features(parent, packet):
    if not packet or packet["plan"].get("selection") is None:
        return None
    plan = packet["plan"]
    action = plan["selection"]
    trial = packet["trials"][action]
    manifest = packet["manifest"]
    context = manifest["context"]
    m = parent["metrics"]
    ev.metrics(m)
    ev.check(context["options"]["platform"] == "asap7" and context["stage"] == "4_cts"
             and parent["applied"] == context["sdc"] == manifest["files"]["4_cts.sdc"]
             and context["options"]["run"] == parent["run"] and parent["rtl"] == context["sources"]
             and trial["source"] == ev.digest(manifest) and trial["rc"] == 0
             and m["setup_tns"] < 0 and not m["hold_tns"] and not m["drc_violations"],
             "incompatible checkpoint")
    before, after = trial["before"], trial["after"]
    ev.check(all(ev.number(s[k]) for s in (before, after)
                 for k in ("setup_tns", "setup_wns", "hold_tns", "hold_wns"))
             and before["setup_tns"] < after["setup_tns"] <= 0
             and after["setup_tns"]-before["setup_tns"] >= timing.FLOOR*abs(before["setup_tns"])
             and after["setup_wns"] >= before["setup_wns"]
             and after["hold_tns"] >= before["hold_tns"] and after["hold_wns"] >= min(0, before["hold_wns"])
             and ev.number(plan["gain"]) and plan["gain"] == plan["eligible"][action]
             and isclose(plan["gain"], 1-after["setup_tns"]/before["setup_tns"]), "inconsistent estimate")
    gap = abs(before["setup_tns"]-m["setup_tns"])/abs(before["setup_tns"])
    weak = dict(smaller_than_gap=plan["gain"] < gap, weak_wns=after["setup_wns"] <= m["setup_wns"])
    # No design identity, route timing, candidate choice or final score in the bucket.
    bucket = ev.digest([POLICY, context["tools"], action, trial["program"], weak])
    return dict(action=action, bucket=bucket, gain=plan["gain"], gap=gap, flags=weak,
                cts_before_ps=before["setup_tns"], cts_after_ps=after["setup_tns"])


def fit(rows):
    """Caller supplies distinct R37-policy arms from a released training set."""
    families, sources, bins = set(), set(), {}
    for r in rows:
        ev.check(r["version"] == rsi.BASE and r["family"] not in families
                 and r["sources"] and not sources.intersection(r["sources"]), "repeated or non-baseline data")
        families.add(r["family"])
        sources.update(r["sources"])
        if r["actual"] not in LABELS or not r["verdict"]["features"]:
            continue
        bucket = r["verdict"]["features"]["bucket"]
        counts = bins.setdefault(bucket, {k:0 for k in LABELS})
        counts[r["actual"]] += 1
    model = dict(policy=POLICY, families=sorted(families), sources=sorted(sources), bins=bins)
    return dict(model, digest=ev.digest(model))


def seen(parent, family, model):
    return (family in model["families"] or family and ev.digest(family.casefold()) in model["families"]
            or bool(set(parent["rtl"].values()).intersection(model["sources"])))


def predict(parent, cts_trials, *, model=None, family=None):
    """Passive, non-throwing host hook. Never divert a physical action."""
    out = dict(prediction="unknown", suggestion="baseline", skip_authorized=False,
               features=None, risk=None, support=0, reason="no_cts_action")
    try:
        features = _features(parent, cts_trials)
        if not features:
            return out
        out["features"] = features
        if model is None:
            return dict(out, reason="uncalibrated")
        ev.check(model["policy"] == POLICY and model["digest"] == ev.digest(
            {k:v for k,v in model.items() if k != "digest"}), "changed model")
        if seen(parent, family, model):
            return dict(out, reason="already_seen")
        counts = model["bins"].get(features["bucket"], {k:0 for k in LABELS})
        ev.check(set(counts) == set(LABELS) and all(type(v) is int and v >= 0 for v in counts.values()),
                 "invalid prior")
        n = sum(counts.values())
        out.update(support=n, risk=(n-counts["helpful"]+1)/(n+2), model=model["digest"])
        if n < 2:
            return dict(out, reason="sparse")
        if max(counts.values()) != n:
            return dict(out, reason="conflict")
        label = max(counts, key=counts.get)
        suggestion = "continue" if label == "helpful" else "audit_skip"
        return dict(out, prediction=label, suggestion=suggestion, reason="consistent_history")
    except (TypeError, KeyError, AttributeError, ValueError, OverflowError):
        return dict(out, reason="invalid_prefix")


def assess(arm, *, case, family, route_s=None, model=None):
    """Label the pre-route prediction with *observed* downstream evidence only."""
    record = arm["record"]
    parent, packet = record["physical"], record.get("cts_trials")
    if family != arm["family"]:
        ev.check(ev.digest(family.casefold()) == arm["family"], "wrong family")
    forecast = predict(parent, packet, model=model, family=arm["family"])
    final = review._audit(arm, rsi.BASE)
    outcome = record["timing_outcome"]
    actual = "unknown"
    observed = record.get("timing_screen", {}).get("observed")
    signed = (record["candidate"]["metrics"] if outcome in ("accepted", "rejected") else None)
    m = parent["metrics"]
    action = forecast["features"] and forecast["features"]["action"]
    ev.check(route_s is None or ev.number(route_s) and 0 <= route_s <= arm["seconds"]+.02,
             "route cost unavailable or impossible")
    if signed and observed:
        ev.check(record["timing_screen"]["sta"] == record["candidate"]["sta"] and
                 all(signed[k] == v for k,v in observed.items()), "STA mismatch across stages")
    if observed:
        ev.metrics(dict(m, **observed))
        ev.check(rsi._hash(record["timing_screen"].get("sta")) and
                 all(ev.number(observed[k]) for k in
                     ("setup_tns", "hold_tns", "setup_wns", "hold_wns", "area", "power", "leakage")),
                 "invalid routed metrics")
    if action and action == record.get("refinement") and observed:
        ev.check(route_s is None or route_s > 0, "unpaid route")
        risks = joint.timing_risks(m, observed)
        if outcome == "accepted":
            ev.check(not risks and signed and final == record["candidate"], "unsafe accepted measurement")
            actual = "helpful"
        elif outcome in ("screened", "rejected"):
            reasons = set(record["decision"]["risks"])
            if risks or (signed and joint._violations(m, signed)):
                actual = "regression"
            elif signed or reasons.intersection({"no_score_gain", "small_timing_gain"}):
                actual = "neutral"
            # Expired signoff budgets or price ceilings leave final quality unknown.
    routed = observed["setup_tns"] if observed else None
    gain = 1-routed/m["setup_tns"] if routed is not None and m["setup_tns"] < 0 else None
    return dict(case=case, family=arm["family"], version=arm["version"], receipt=ev.digest(arm),
                sources=sorted(set(parent["rtl"].values())), parent=ev.digest(parent),
                verdict=forecast, actual=actual, selected=record.get("refinement"),
                mechanism=parent.get("diagnosis",{}).get("mechanism"), outcome=outcome,
                risks=record.get("decision",{}).get("risks",[]),
                initial_tns_ps=m["setup_tns"], routed_tns_ps=routed, routed_gain=gain,
                signed_candidate_tns_ps=signed["setup_tns"] if signed else None,
                retained_tns_ps=final["metrics"]["setup_tns"], improved=record["improved"],
                closed=record["closed"], wall_s=arm["seconds"], cpu_s=arm["cpu"], route_s=route_s)


def summarize(rows, *, enrolled):
    """Independent opportunity denominators. An unanswered branch is unknown.

    The fixed-light comparison is on common *observed* actions only. Abstention
    here concerns the requested follow-up route, not the earlier probe stage.
    """
    seen = [r["case"] for r in rows]
    ev.check(len(set(enrolled)) == len(enrolled) and len(set(seen)) == len(rows)
             and set(seen).issubset(enrolled), "duplicate or unplanned case")
    files = [s for r in rows for s in r["sources"]]
    ev.check(len({r["family"] for r in rows}) == len(rows) and len(files) == len(set(files)),
             "duplicate family or RTL")
    missing = sorted(set(enrolled)-set(seen))
    outcomes = Counter(r["actual"] for r in rows)
    measured = [r for r in rows if r["actual"] in LABELS]
    positives = [r for r in measured if r["actual"] == "helpful"]
    negatives = [r for r in measured if r["actual"] != "helpful"]

    def route_cost(items):
        return fsum(r["route_s"] for r in items) if all(r["route_s"] is not None for r in items) else None

    def analyze(skip):
        missed = [r["case"] for r in positives if skip(r["verdict"])]
        wasted = [r for r in negatives if skip(r["verdict"])]
        requests = sum(skip(r["verdict"]) for r in rows)
        audited = len(missed)+len(wasted)
        reasons = []
        if missing or audited < requests or any(r["actual"] == "unknown" and
                                                r["outcome"] != "not_attempted" for r in rows):
            reasons.append("incomplete")
        if not positives:
            reasons.append("no_known_win")
        if not negatives:
            reasons.append("no_known_nonwin")
        if not audited:
            reasons.append("no_audited_skip")
        state = "revoke" if missed else "defer" if reasons else "needs_paired_validation"
        return dict(requests=requests, audited=audited, missed=missed, opportunities=len(positives),
                    miss_fraction=len(missed)/len(positives) if positives else None,
                    nonwins_skipped=len(wasted), potential_route_s=route_cost(wasted),
                    status=state, reasons=reasons, skip_authorized=False)

    rank_pairs = [(p["verdict"]["risk"], n["verdict"]["risk"]) for p in positives for n in negatives
                  if p["verdict"]["risk"] is not None and n["verdict"]["risk"] is not None]
    auc = (fsum((x < y)+.5*(x == y) for x,y in rank_pairs)/len(rank_pairs) if rank_pairs else None)
    light = [r for r in measured if r["selected"] == "light"]
    baseline = dict(improved=sum(r["improved"] for r in rows), closed=sum(r["closed"] for r in rows),
                    wall_s=fsum(r["wall_s"] for r in rows), cpu_s=fsum(r["cpu_s"] for r in rows),
                    route_s=route_cost(rows), unretained_route_s=route_cost(negatives))
    return dict(enrolled=len(enrolled), observed=len(rows), missing=missing,
                labels={k:outcomes[k] for k in (*LABELS, "unknown")},
                ranked_nonwin_auc=auc, ranking_pairs=len(rank_pairs),
                predicted=Counter(r["verdict"]["prediction"] for r in rows),
                trigger_reasons=Counter(r["verdict"]["reason"] for r in rows),
                baseline=baseline, shadow_executed=dict(baseline, basis="same_physical_receipt"),
                light_only=dict(observed=len(light), unknown=len(enrolled)-len(light),
                                wins=sum(r["actual"] == "helpful" for r in light),
                                observed_route_s=route_cost(light)),
                cts_1pct=analyze(lambda v: bool(v["features"]) and v["features"]["gain"] < .01),
                shadow=analyze(lambda v: v["suggestion"] == "audit_skip"),
                extra_physical_runs=0)
