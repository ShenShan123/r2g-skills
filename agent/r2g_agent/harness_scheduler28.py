"""Cost-aware admission for the development ECO laboratory.

Only hand this selector *ready* jobs with signed prefix measurements. History
contains paid execution costs. Neither a candidate's future cost nor its outcome
is an input. A probe can drop a speculative attempt, never certify a repair.
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from math import fsum, sqrt
from statistics import median

from . import harness_forge as forge, rsi_evidence as ev

PROBE_LIMIT = 45


def _limits(enabled, remaining, limit):
    ev.check(type(enabled) is bool and ev.number(remaining) and remaining >= 0
             and ev.number(limit) and 0 < limit <= 600, "bad branch budget")


def _job(job):
    ev.check(isinstance(job, dict) and all(isinstance(job.get(k), str) and job[k]
             for k in ("case", "id")) and isinstance(job.get("features"), dict)
             and type(job.get("cells")) is int and 0 < job["cells"] <= 2**63-1,
             "expected identified ready job with size and prefix")
    forge.validate(job.get("program"))
    m = job["features"]
    w, t, n = (m.get(k) for k in ("setup_wns", "setup_tns", "setup_violating_endpoints"))
    ev.check(ev.number(w) and ev.number(t) and w < 0 and t < 0
             and type(n) is int and 0 < n <= 2**63-1, "expected residual setup issue")
    for field in ("control_seconds", "probe_seconds"):
        if field in job:
            ev.check(ev.number(job[field]) and job[field] > 0, "invalid observed time")
    for field in ("alternatives", "prior_probes"):
        count = job.get(field,0)
        ev.check(type(count) is int and count >= 0, "invalid probe count")


def _observations(history):
    times = defaultdict(list)
    for row in history:
        ev.check(isinstance(row, dict) and isinstance(row.get("case"), str)
                 and row["case"] and ev.number(row.get("seconds")) and row["seconds"] > 0,
                 "invalid paid observation")
        times[row["case"]].append(row["seconds"])
    return times


def _seconds(job, times, limit):
    # Initial heuristics only. Half a from-scratch flow for a CTS restart;
    # without a paid control, use a size prior. No optimism in admission:
    # the full hard timeout must still fit. Same-design measurements supersede
    # the prior as soon as one attempt, even a failed one, has been paid for.
    if times:
        return min(limit, median(times))
    if "control_seconds" in job:
        return min(limit, job["control_seconds"]/2)
    return min(limit, 30 + .025*job["cells"])


def choose(jobs, *, enabled, remaining, limit, history=()):
    """Choose the next id, breaking ties by arrival. Disabled is strict FIFO.

    First offer each design an attempt. At equal depth, prefer designs where
    the worst paths account for a larger share of the timing deficit per unit
    of forecast cost. The concentration proxy is deliberately sublinear.
    """
    _limits(enabled,remaining,limit)
    ready = list(jobs)
    if not ready or remaining < limit:
        return None
    for job in ready:
        _job(job)
    ev.check(len({j["id"] for j in ready}) == len(ready), "duplicate job id")
    if not enabled:
        return ready[0]["id"]
    paid = _observations(history)

    def rank(job):
        times = paid[job["case"]]
        m = job["features"]
        spread = min(m["setup_violating_endpoints"], max(1., m["setup_tns"]/m["setup_wns"]))
        actions = job["program"]["steps"][::3]
        # Prefer a direct setup operation over an indirect edit on a tie.
        return (len(times), _seconds(job,times,limit)*sqrt(spread),
                not any(a[0] == "setup" for a in actions), len(actions))

    return min(ready,key=rank)["id"]


def probe_decision(job, *, enabled, remaining, limit, history=()):
    """Buy a comparison only when there could be two related probes.

    Two observations must plausibly cost less than one avoided branch at a
    provisional 1-in-4 duplicate rate. Reserve the full fallback even if the
    probe fails. Never prune a challenge or a monitoring observation.
    """
    _limits(enabled,remaining,limit)
    if not enabled or remaining < limit+PROBE_LIMIT:
        return False
    _job(job)
    if job.get("phase","discovery") != "discovery":
        return False
    times = _observations(history)[job["case"]]
    prior = job.get("prior_probes",len(times))
    if not prior and not job.get("alternatives"):
        return False
    probe = job.get("probe_seconds", 4.)
    return (1 if prior else 2)*probe < .25*_seconds(job,times,limit)


def probe_skip(result, prior, *, enabled):
    """A paid duplicate can be skipped, a lone unchanged export cannot.

    The operator verifies the binding to the request and owns the paid prefix.
    The comparator also requires the same control, CTS, site, input and output
    bytes for both DEF and netlist. Equality still is not signoff equivalence.
    If the optional development tools are absent, keep the full execution.
    """
    ev.check(type(enabled) is bool,"invalid scheduler switch")
    if not enabled:
        return False
    try:
        from tools.rsi_eco_probe import hint
    except ImportError:
        return False

    def valid(row):
        return (isinstance(row,dict) and row.get("phase","discovery") == "discovery"
                and isinstance(row.get("case"),str) and isinstance(row.get("id"),str)
                and ev.number(row.get("seconds")) and row["seconds"] > 0
                and all(isinstance(row.get(k),str) and ev.HEX.fullmatch(row[k])
                        for k in ("compiler","eco","log","request","script")))

    if not valid(result):
        return False
    other = [r for r in prior if valid(r) and r["compiler"] == result["compiler"]
             and r["request"] != result["request"]]
    return bool(hint(result,other)["matches"])


def _checked(row, job, program):
    ev.check(isinstance(row,dict) and row.get("case") == job["case"]
             and row.get("program") == program and type(row.get("ok")) is bool
             and ev.number(row.get("seconds")) and row["seconds"] > 0
             and row.get("receipt") == ev.digest({k:v for k,v in row.items() if k!="receipt"}),
             "missing or inconsistent execution receipt")


def _gain(job, row):
    """Descriptive paired utility only. No vote, even for a verified gain."""
    from . import harness_promotion as hp
    if not row["ok"]:
        return 0.
    base, ct = job["baseline"], job["control"]
    _checked(ct,job,None)
    ev.check(ct["ok"] and row["control"] == ct["receipt"] and row["binding"] == ct["binding"]
             and ct["metrics"] == job["features"],"inconsistent control")
    control, m = ct["metrics"],row["metrics"]
    for metrics in (base,control,m):
        hp._proof(metrics)
    old, new = ev.grade(base,control), ev.grade(base,m)
    if (ev.closed(base) or hp._risk(base,control) or hp._risk(base,m) or hp._risk(control,m)
            or new is None or old is None or new <= old
            or any(m[k] == prev[k] for k in ("gds","report") for prev in (base,control))):
        return 0.
    return round(new-old,6)


def replay(jobs, *, enabled, budget, limit, outcomes, probes, ordered=False, preflight=True, fit_tail=False, stop_on_gain=False):
    """Conditional trace replay over frozen candidate programs with sunk controls.

    outcomes maps job ids to authenticated R27 physical receipts. Only query an
    outcome after choosing and paying for that attempt. Missing probe coverage
    is listed and never billed as an observation or treated as a prune. For
    measured gains also provide job['baseline'] and job['control'] (full receipt).
    A child's optional 'requires' list names earlier observations it needs.
    """
    _limits(enabled,budget,limit)
    ev.check(type(ordered) is type(preflight) is type(fit_tail) is type(stop_on_gain) is bool,"invalid scheduler mode")
    jobs = list(jobs)
    known = set()
    for job in jobs:
        _job(job)
        ev.check(job["id"] not in known and set(job.get("requires",())) <= known,
                 "duplicate job or invalid dependencies")
        known.add(job["id"])
    scored = bool(jobs) and all("baseline" in j and "control" in j for j in jobs)
    winners = dict.fromkeys((j["case"] for j in jobs),0.) if scored else None
    history, events, skipped, missing, stopped = [],[],[],[],[]
    done, observed = set(),defaultdict(list)
    pending = {j["id"]:j for j in jobs}
    spent = 0.
    while pending and spent < budget:
        ready = [j for j in pending.values() if set(j.get("requires",())) <= done]
        if ordered:
            # The model and memory own within-design order. The scheduler
            # sees just the first remaining intervention on each design.
            heads = {}
            for j in ready:
                heads.setdefault(j["case"],j)
            ready = list(heads.values())
        # A long watchdog is not a cost estimate. For a short final window,
        # cap the actual worker timeout, preserving headroom over the estimate.
        cap = limit
        if fit_tail and budget-spent < limit:
            cap = int(budget-spent)
            if cap <= 0:
                break
            times = _observations(history)
            ready = [j for j in ready if cap >= 1.35*_seconds(j,times[j["case"]],limit)]
        key = choose(ready,enabled=enabled,remaining=budget-spent,limit=cap,history=history)
        if key is None:
            break
        job = pending.pop(key)
        case = job["case"]
        prior = observed[case]
        options = sum(j["case"] == case for j in pending.values())
        view = dict(job,alternatives=options,prior_probes=len(prior))
        if prior:
            view["probe_seconds"] = median(p["seconds"] for p in prior)
        probe = None
        if preflight and probe_decision(view,enabled=enabled,remaining=budget-spent,limit=limit,history=history):
            probe = probes.get(key)
            if probe is None:
                missing.append(key)
            else:
                ev.check(probe.get("case")==case and probe.get("cached") is False
                         and ev.number(probe.get("seconds")) and 0 < probe["seconds"] <= PROBE_LIMIT
                         and probe.get("signoff") is False and type(probe.get("ok")) is bool,
                         "unmeasured probe")
                spent += probe["seconds"]
                if probe["ok"]:
                    ev.check(probe.get("eco")==sha256(forge.tcl(job["program"]).encode()).hexdigest()
                             and (not scored or probe.get("checkpoint")==job["control"]["binding"]["checkpoint"]),
                             "probe does not match the selected operation")
                omit = probe_skip(probe,prior,enabled=enabled)
                events.append(dict(id=key,case=case,kind="probe",skip=omit,
                                   ok=probe["ok"],seconds=probe["seconds"]))
                if omit:
                    skipped.append(key)
                    continue

        ev.check(budget-spent >= cap,"insufficient execution reserve")
        row = outcomes(key,cap) if callable(outcomes) else outcomes[key]
        _checked(row,job,job["program"])
        timeout = row["seconds"] > cap
        # Worker cleanup can finish after a live timeout. Never recycle that
        # real cost as spare capacity. A tighter simulated deadline is censored.
        seconds = row["seconds"] if callable(outcomes) else min(row["seconds"],cap)
        spent += seconds
        gain = None
        if scored:
            gain = 0. if timeout else _gain(job,row)
            winners[case] = max(winners[case],gain)
        history.append(dict(case=case,seconds=seconds))
        events.append(dict(id=key,case=case,kind="branch",seconds=seconds,
                           ok=not timeout and row["ok"],timeout=timeout,cap=cap,gain=gain))
        if not timeout and row["ok"]:
            if probe is not None and probe["ok"]:
                prior.append(probe)
            done.add(key)
            if stop_on_gain and enabled and gain and job.get("phase","discovery")=="discovery":
                # Stop exploration only. Never remove a monitoring or challenge arm.
                unused = [k for k,j in pending.items() if j["case"]==case
                          and j.get("phase","discovery")=="discovery"
                          and not any(k in v.get("requires",()) for v in pending.values())]
                for k in unused:
                    stopped.append(k)
                    del pending[k]
    return dict(events=events, skipped=skipped,stopped=stopped,unreached=list(pending),missing_probes=missing,
                branch_seconds=fsum(r["seconds"] for r in history),
                probe_seconds=fsum(e["seconds"] for e in events if e["kind"]=="probe"),
                spent=spent,remaining=max(0.,budget-spent),overrun=max(0.,spent-budget),case_gains=winners,
                gain=fsum(winners.values()) if scored else None,promotion_authorized=False)
