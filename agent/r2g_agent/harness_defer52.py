"""Read-only shadow of one scheduling change to the R52 two-stage planner.

Input contains no signoff of the intermediate layout. A positive answer is
only an opportunity to *reject* at that point. It never certifies a layout.
This module has no authority to launch tools, write experience or skip work.
"""
from . import (harness_decision52 as planner, harness_gate52 as gate,
               harness_trial51 as trials, rsi_evidence as ev)
from .rsi_evidence import check


def _possible(parent, obs, family, wave, layout, history):
    """The unknown mechanism affects distance only via equality with a peer.
    A hard veto rules out 'refine'. The only possible route roles are the
    two below, regardless of the values of the individual DRC counts.
    """
    n = int(obs["setup_violating_endpoints"])
    worst = obs["setup_wns"]
    check(n > 0 and worst < 0 and obs["setup_tns"] < 0, "inconsistent setup")
    shape = dict(endpoints=n, severity=max(.001, -worst), hold=obs["hold_wns"],
                 concentration=min(1., obs["setup_tns"]/(n*worst)))
    seen = {h["ticket"]["shape"]["mechanism"] for h in history}
    check(all(isinstance(s, str) for s in seen), "bad mechanism")
    for role in ("rescue", "residual"):
        for cause in [None, *sorted(seen)]:
            # None represents everything unequal to the historical mechanisms.
            yield dict(family=family.casefold(), wave=wave, mode="route", role=role, kept=False,
                       original=parent["metrics"]["gds"], layout=layout, rtl=sorted(parent["rtl"].values()),
                       shape=dict(shape, mechanism=cause), setup=True, closed=False)


def shadow(parent, screen, *, family, wave, layout, history, top, manifest, probes, setup_only):
    """Read audited pre-signoff data only. Caller must bind history and manifest.
    Every missing result or unsupported branch needs the original signoff.
    """
    def keep(why):
        return dict(opportunity=False, reason=why, variants=0)

    if setup_only is not True or planner.VERSION != "asap7-125ps-rvt52.1":
        return keep("other_follow_up")
    edits = planner.port.targets(parent["metrics"])["edits"]
    if not edits or "POST_GLOBAL_ROUTE_TCL" in edits:
        return keep("different_placement_possible")
    if not gate._veto(parent, screen):
        return keep("no_veto")
    obs = screen["observed"]
    if not obs["setup_violating_endpoints"]:
        return keep("no_setup_search")
    check(type(wave) is int and wave >= 0 and family.strip() and ev.HEX.fullmatch(layout)
          and layout != parent["metrics"]["gds"], "invalid shadow source")
    files = manifest["files"]
    ctx = trials.checkpoint(dict(run=screen["run"], rtl=parent["rtl"]), top, files)
    check(manifest["schema"] == "r2g-checkpoint-33-v1" and set(files) == {"4_cts.odb", "4_cts.sdc"}
          and all(ev.HEX.fullmatch(v) for v in files.values()) and ctx == manifest["context"],
          "unexpected shadow CTS")
    if len(probes) != 3 or any(q.get("rc") != 0 for q in probes.values()):
        return keep("incomplete_probes")
    check(all(q["source"] == trials.cache.digest(manifest) for q in probes.values()),
          "wrong probe identity")
    count = 0
    for case in _possible(parent, obs, family, wave, layout, history):
        offer = planner.proposal(case, history)
        if set(offer["programs"]) != set(probes):
            return keep("history_needs_other_probes")
        choice = planner.plan(case, history, offer, probes)
        if choice["reason"] != "no_safe_estimate" or choice["selected"] is not None:
            return keep("preserve_recovery")
        count += 1
    check(count >= 2, "unknown continuation")
    return dict(opportunity=True, reason="all_abstain", variants=count)
