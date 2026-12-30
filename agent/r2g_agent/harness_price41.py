"""Supplement to R41: explain blocked probes and estimate pre-route payoff.

Timing at CTS is a proxy. We compare within-stage deltas only. A signed
parent can have clean hold despite negative hold in the un-routed estimate.
No branch, scoring rule, approval or budget is changed here.
"""
from __future__ import annotations

from math import fsum
from statistics import median

from . import (harness_shadow41 as primary, harness_timing36 as timing,
               rsi_evidence as ev)

VERSION = "r2g-route-shadow-41.2"


def _explain(trial):
    """The R36 floor is relative to the fresh unmodified CTS checkpoint."""
    b, a = trial["before"], trial["after"]
    for x in (b, a):
        ev.check(all(ev.number(x[k]) for k in ("setup_tns", "setup_wns", "hold_tns", "hold_wns"))
                 and x["setup_tns"] <= 0 and x["hold_tns"] <= 0, "invalid probe values")
    gain = a["setup_tns"]-b["setup_tns"]
    setup_ok = (b["setup_tns"] < 0 and gain >= timing.FLOOR*abs(b["setup_tns"])
                and a["setup_wns"] >= b["setup_wns"])
    hold_loss = b["hold_tns"]-a["hold_tns"]
    hold_risk = hold_loss > 0 or a["hold_wns"] < min(0, b["hold_wns"])
    cause = "inherited" if b["hold_tns"] < 0 or b["hold_wns"] < 0 else "introduced"
    return dict(setup_gain_ps=gain, setup_wns_delta_ps=a["setup_wns"]-b["setup_wns"],
                hold_tns_before_ps=b["hold_tns"], hold_tns_after_ps=a["hold_tns"],
                hold_wns_delta_ps=a["hold_wns"]-b["hold_wns"],
                hold_conflict=cause if hold_risk and setup_ok else None, setup_ok=setup_ok,
                hold_loss_exceeds_setup_gain=bool(hold_risk and setup_ok and hold_loss > gain))


def inspect(parent, packet):
    """Identify setup-improving trials blocked specifically on hold."""
    if not packet:
        return {}
    ctx = packet["manifest"]["context"]
    ev.check(ctx["options"]["run"] == parent["run"] and ctx["sdc"] == parent["applied"]
             and ctx["sources"] == parent["rtl"] and ctx["stage"] == "4_cts"
             and ctx["options"]["platform"] == "asap7", "mismatched checkpoint")
    result = {}
    baseline = packet["trials"]["light"]["before"]
    identity = ev.digest(packet["manifest"])
    for name, trial in packet["trials"].items():
        if trial["rc"] != 0:
            continue
        ev.check(trial["source"] == identity and trial["before"] == baseline,
                 "different starting estimates")
        result[name] = _explain(trial)
    return result


def _context(packet, action):
    context = packet["manifest"]["context"]
    return ev.digest([VERSION, context["tools"], context["options"]["platform"], action,
                      packet["trials"][action]["program"]])


def calibrate(rows):
    """Per-script error samples. Unknown outcomes never contribute a zero."""
    rows = list(rows)
    prior = primary.fit(rows)   # common provenance / duplicate-family checks
    errors = {}
    for row in rows:
        if row["actual"] in primary.LABELS:
            key = row["estimate"]["context"]
            correction = row["observed_retained_gain"] - row["verdict"]["features"]["gain"]
            ev.check(key and ev.number(correction), "uncalibrated observation")
            errors.setdefault(key, []).append(correction)
    payload = dict(version=VERSION, families=prior["families"], sources=prior["sources"], errors=errors)
    return dict(payload, digest=ev.digest(payload))


def estimate(parent, packet, *, route_estimate_s, family, model=None, remaining_s=None):
    """No hindsight. The host records its own cost estimate before any probes."""
    result = dict(context=None, gain=None, pct_per_estimated_hour=None, trials={}, reason="no_cts_action",
                  signed_hold_tns_ps=None, skip_authorized=False, support=0, residual_range=None)
    try:
        result["signed_hold_tns_ps"] = parent["metrics"]["hold_tns"]
        result["trials"] = inspect(parent, packet)
        x = primary._features(parent, packet)
        if not x:
            if any(t["hold_conflict"] for t in result["trials"].values()):
                result["reason"] = "setup_blocked_by_hold_proxy"
            return result
        ev.check(not result["trials"][x["action"]]["hold_conflict"], "action fails hold gate")
        key = _context(packet, x["action"])
        result["context"] = key
        if not ev.number(route_estimate_s) or route_estimate_s <= 0:
            return dict(result, reason="unknown_cost")
        if remaining_s is not None and (not ev.number(remaining_s) or remaining_s < 1.1*route_estimate_s+30):
            return dict(result, reason="over_budget")
        if model is None:
            return dict(result, reason="uncalibrated")
        ev.check(model["version"] == VERSION and model["digest"] == ev.digest(
            {k:v for k,v in model.items() if k != "digest"}), "invalid calibration")
        if primary.seen(parent, family, model):
            return dict(result, reason="already_seen")
        prior = model["errors"].get(key, [])
        result["support"] = len(prior)
        if len(prior) < 2:
            return dict(result, reason="sparse")
        gain = max(0., min(1., x["gain"] + median(prior)))
        return dict(result, reason="estimate_only", gain=gain, residual_range=[min(prior), max(prior)],
                    pct_per_estimated_hour=360000*gain/route_estimate_s)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return dict(result, reason="invalid_prefix")


def annotate(row, arm, *, model=None):
    ev.check(row["receipt"] == ev.digest(arm), "unrelated trace")
    rec = arm["record"]
    seconds = rec.get("estimated_route_and_drc_s")
    decision = estimate(rec["physical"], rec.get("cts_trials"), route_estimate_s=seconds,
                        family=arm["family"], model=model)
    # Ignore parent improvements from an earlier stage and unpaid branches.
    retained = None
    if row["actual"] in primary.LABELS:
        retained = row["routed_gain"] if row["actual"] == "helpful" else 0.
    return dict(row, estimate=decision, estimated_route_and_drc_s=seconds, observed_retained_gain=retained)


def summarize(rows):
    support = [r for r in rows if r["observed_retained_gain"] is not None and r["estimate"]["gain"] is not None]
    raw, revised = [], []
    for row in support:
        realized = row["observed_retained_gain"]
        raw.append(abs(row["verdict"]["features"]["gain"] - realized))
        revised.append(abs(row["estimate"]["gain"] - realized))
    conflicts = {r["case"]:[n for n,t in r["estimate"]["trials"].items() if t["hold_conflict"]]
                 for r in rows}
    return dict(common_cases=[r["case"] for r in support], unknown=len(rows)-len(support),
                raw_mae_pp=100*fsum(raw)/len(support) if support else None,
                calibrated_mae_pp=100*fsum(revised)/len(support) if support else None,
                hold_conflicts={k:v for k,v in conflicts.items() if v},
                model_actions_changed=0, skip_authorized=False)
