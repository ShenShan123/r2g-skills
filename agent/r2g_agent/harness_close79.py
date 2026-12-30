"""A narrow closure tie-break for a verified R72 second ECO.

Do not change the frozen utility, the production comparator, or any prior
receipt. An optimistic post-route screen can purchase verification only.
This shadow rule is restricted to a confirmed residual setup failure.
"""
from . import harness_load72 as v, harness_promotion as hp, rsi_evidence as ev
from .rsi_evidence import check

OBS = frozenset(hp.PPA) | {phase+"_"+k for phase in ("setup","hold")
                           for k in ("tns","wns","violating_endpoints")}


def request(original, source, prior, screen):
    """Call after revalidating the parent and prior bindings with R72."""
    root = original["metrics"]
    current = source["candidate"]
    protected = prior["candidate"]
    v.audit.sealed(prior)
    for entry in (source, prior):
        snap = entry["candidate"]
        v.audit.signed(snap, entry["signed"], entry["audit"], period_ps=source["period"])
        check(entry["signed"]["edges_ps"] == source["signed"]["edges_ps"]
              and entry["candidate_clock"]["clock_port"] == source["candidate_clock"]["clock_port"]
              and entry["verdict"]["dual_clean"] is True, "unsafe prior")
    check(prior["period"] == source["period"] and prior["source"] == ev.digest(source)
          and prior["original"] == ev.digest(original) and prior["incumbent"] == ev.digest(current)
          and prior["status"] == "eligible" and prior["restored"] is True and prior["applied"] is False
          and prior["decision"] == v.port.compare(original, current, protected)
          and prior["decision"]["accepted"] and not prior["decision"]["closed"]
          and v.port.compare(original, original, current)["accepted"], "wrong source")
    before, obs = protected["metrics"], screen["observed"]
    check(screen["risks"] == [] and set(obs) == OBS and all(ev.number(z) for z in obs.values())
          and all(obs[k] > 0 for k in hp.PPA)
          and screen["run"] not in (original["run"],current["run"],protected["run"])
          and ev.HEX.fullmatch(screen["sta"]), "invalid post-route observation")
    projected = dict(before, **obs)
    ev.metrics(projected)
    score = ev.grade(root, projected)
    check(before["setup_tns"] < 0 and before["setup_wns"] < 0
          and before["drc_violations"] == before["hold_tns"] == 0
          and ev.closed(projected) and score is not None and score == ev.grade(root,before)
          and not any(hp._risk(m, projected) for m in (root,current["metrics"],before))
          and not v.timing.routed_risks(root, current["metrics"], obs, min_gain=0.)
          and v.guard_risks(original, prior, obs) == ["no_score_gain"],
          "not an isolated rounding tie")
    return dict(action="verify", protected=ev.digest(protected), screen=ev.digest(screen),
                score=score, initial_debt_ps=-before["setup_tns"])


def adjudicate(original, source, prior, screen, candidate, signed, audit, binding, verdict):
    """Must follow clock.validate, the edit proof, physical signoff and STA."""
    ticket = request(original,source,prior,screen)
    v.audit.signed(candidate, signed, audit, period_ps=source["period"])
    m = candidate["metrics"]
    check(signed["edges_ps"] == source["signed"]["edges_ps"]
          and binding["clock_port"] == source["candidate_clock"]["clock_port"]
          and binding["period_ps"] == source["period"] and binding["paths"] > 0
          and binding["run"] == screen["run"] == candidate["run"]
          and candidate["sta"] == screen["sta"]
          and all(m[k] == val for k,val in screen["observed"].items())
          and all(audit["observed"][p+"_tns"] == 0 and audit["observed"][p+"_wns"] >= 0
                  for p in ("setup","hold")), "independent evidence mismatch")
    baseline = v.port.compare(original, source["candidate"], candidate)
    decision = v.port.compare(original, prior["candidate"], candidate)
    ok = (verdict["dual_clean"] is True and signed["rules"] == 334
          and baseline["accepted"] and decision["closed"] and decision["risks"] == ["no_gain"]
          and not decision["accepted"] and decision["gain"] == 0
          and decision["score"] == decision["protected_score"] == ticket["score"]
          and not any(hp._risk(x["metrics"],m) for x in (original,source["candidate"],prior["candidate"])))
    return dict(ticket=ticket, baseline_decision=baseline, decision=decision,
                new_closure=ok, score_gain=0., applied=False, status="verified_closure" if ok else "rejected")
