"""Sequential R53.6 decision rule, composed of paid probes and optional power.

A controller provides two callbacks. The power callback may return None for
a measurement that did not yet exist. No downstream result is an input.
"""
from r2g_agent import harness_experience53 as xp, harness_power53 as power, harness_scout53 as scout
from r2g_agent.rsi_evidence import check

VERSION = "53.6"


def decide(q, actions, history, probe, watts, *, cutoff, budget):
    calls = {}

    def request(action, remaining):
        check(action not in calls, "duplicate request")
        calls[action] = probe(action, remaining)
        return xp.preview(q, calls[action], cutoff)

    quote = scout.schedule(q, actions, history, request, cutoff=cutoff, budget=budget, mode="rescue")
    chosen, reason = quote["action"], quote["reason"]
    expense, duration = quote["preview_cpu"], quote["preview_time"]
    assessment = None
    if chosen in xp.MAPPING:
        sample = watts(chosen)
        if sample is not None:
            assessment = power.risk(q, sample, calls[chosen], cutoff)
            expense += assessment["cpu"]
            duration += assessment["wall"]
            if assessment["warning"]:
                chosen = "anchor" if "anchor" in quote["ranking"] else None
                reason = "power_fallback" if chosen else "power_stop"
    left = max(0, int(budget - duration))
    if not left:
        chosen, reason = None, "out_of_time"
    return xp.seal(dict(version=VERSION, cutoff=cutoff, seed=quote["seed"], history=quote["history"],
                        quote=quote, power=assessment, preview_cpu=expense, preview_time=duration,
                        action=chosen, remaining=left, reason=reason))


def source(action, assignments):
    """Match against instructions only, before a result is read. Never shop among replicas."""
    if not action:
        return None
    for side in ("experience", "reference", "local"):
        if assignments[side]["action"] == action:
            return side
    return "missing"


def feedback(q, decision, first, last, cutoff):
    """Return a usable training label or None. A lost attempt still consumes its full cost."""
    xp.audit.sealed(decision)
    xp.audit.sealed(first)
    xp.audit.sealed(last)
    check(decision["version"] == VERSION and decision["seed"] == first["seed"] == last["seed"] == xp.ev.digest(q)
          and decision["action"] == first["action"] and decision["cutoff"] < cutoff
          and first["begin"] < first["end"] <= last["end"] <= cutoff
          and first["settled"] and last["settled"], "unmatched feedback")
    retry = last["proof"] != first["proof"]
    check(not retry or (last.get("replaces") == first["proof"] and last["begin"] >= first["end"]),
          "unbound recheck")
    if last["status"] == "failed" or last["end"] - first["begin"] > decision["remaining"]:
        return None
    return xp.learn(q,last,cutoff,prior=first if retry else None)
