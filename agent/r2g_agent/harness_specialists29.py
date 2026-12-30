"""Independent diagnostic rules for development-only post-CTS ECO proposals.

The caller owns receipt verification, attempt order, budgets and final signoff.
Every proposal restarts from the same control. Evidence from prior attempts
only changes the parameters or ordering of the operations in a new program.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil

from . import harness_forge as forge, harness_promotion as hp, rsi_evidence as ev


@dataclass(frozen=True)
class _Timing:
    margin: int
    coverage: int
    endpoints: int
    added: int
    worse_wns: bool
    worse_tns: bool
    hold: bool


@dataclass(frozen=True)
class _Physical:
    margin: int
    coverage: int
    drc: bool
    hold: bool
    buffered: bool


@dataclass(frozen=True)
class _PPA:
    margin: int
    coverage: int
    pressure: float
    metric: str


def _timing(s):
    # A TNS win can mask more failing endpoints. Reduce the guardband while
    # visiting all violating endpoints. Focus on fewer paths for a WNS loss.
    light = max(1, s.margin // 2)
    narrow = max(1, s.coverage // 2)
    if s.hold:
        return "hold_risk", [[("setup", 1, narrow)], [("setup", 1, 1)]]
    if s.added:
        margin = max(1, light * s.endpoints // (s.endpoints + s.added))
        return "new_endpoints", [[("setup", margin, 100)], [("setup", 1, 100)],
                                 [("setup", 1, narrow)]]
    if s.worse_wns:
        # For a simultaneous aggregate regression, also reduce the margin.
        margin = light if s.worse_tns else s.margin
        return "worst_path", [[("setup", margin, narrow)], [("setup", light, 1)],
                              [("setup", 1, narrow)]]
    # A shortfall in aggregate slack with stable WNS suggests trying a
    # broader sweep. Don't charge an extrapolated gain for doing so.
    return "total_slack", [[("setup", light, 100)], [("setup", s.margin, 100)],
                           [("setup", 1, 100)]]


def _physical(s):
    # Slew is a hypothesis, not an observed signoff metric here. Avoid broad
    # buffer insertion when the prior branch introduced DRC or hold failures.
    narrow = ("setup", max(1, s.margin // 2), max(1, s.coverage // 2))
    if s.drc or s.hold:
        return "limit_edits", [[narrow, ("buffer", 1)], [("buffer", 1), narrow]]
    slew = ("buffer", min(forge.LIMITS["buffer"][0], max(1, s.margin)))
    broad = ("setup", max(1, s.margin // 2), 100)
    if s.buffered:
        return "post_setup_slew", [[broad, slew], [narrow, slew, ("setup", 1, 1)]]
    return "pre_setup_slew", [[slew, broad], [slew, narrow], [broad, slew]]


def _ppa(s):
    # A recovery pass targets paths with slack. Percentages are exploration
    # parameters, not predictions of the final change in area or power.
    light = ("setup", max(1, s.margin // 2), max(1, s.coverage // 2))
    critical = ("setup", 1, 1)
    if s.pressure > 1.05:
        pct = round(100 * (min(s.pressure, 2.) - 1), 9)
        fraction = min(forge.LIMITS["power"][0], ceil(pct))
        recover = ("power", fraction)
        return s.metric + "_risk", [[light, recover], [light, recover, critical], [recover, light]]
    recover = ("power", 5)
    return "recover_slack", [[recover, light], [light, recover], [light, recover, critical]]


def _validate(m):
    ev.check(isinstance(m, dict), "missing specialist metrics")
    try:
        ev.metrics(m)
        ev.check(all(ev.number(m[k]) and m[k] > 0 for k in hp.PPA), "invalid specialist PPA")
        ev.check(m["setup_violating_endpoints"] < 2**63, "invalid endpoint count")
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError("incomplete specialist metrics") from error


def specialists(metrics, attempts):
    """Return at most one untried program each, in timing/physical/PPA order.

    Only the last completed measurement enters the bounded role summaries.
    Failed jobs still consume their program identity. Never mistake missing
    metrics for a regression or expose case metadata or free text to a role.
    """
    _validate(metrics)
    if metrics["drc_violations"] or metrics["hold_tns"] or not metrics["setup_tns"]:
        return []
    ev.check(isinstance(attempts, (list, tuple)), "expected an ordered attempt prefix")
    seen = set()
    last = metrics
    buffered = False
    for item in attempts:
        ev.check(isinstance(item, dict) and "metrics" in item, "missing attempt outcome")
        prog = forge.validate(item.get("program"))
        seen.add(ev.digest(prog))
        if item["metrics"] is not None:
            last = item["metrics"]
            _validate(last)
            buffered = any(step[0] == "buffer" for step in prog["steps"][::3])

    count = metrics["setup_violating_endpoints"]
    margin = min(forge.LIMITS["setup"][0], max(1, ceil(-metrics["setup_wns"] / 2)))
    concentration = metrics["setup_tns"] / metrics["setup_wns"] / count
    coverage = max(10, ceil(100 * min(1., concentration)))
    hold = last["hold_tns"] < 0
    timing = _Timing(margin, coverage, count,
                     max(0, last["setup_violating_endpoints"] - count),
                     last["setup_wns"] < metrics["setup_wns"],
                     last["setup_tns"] < metrics["setup_tns"], hold)
    physical = _Physical(margin, coverage, bool(last["drc_violations"]), hold, buffered)
    key = max(hp.PPA, key=lambda k: last[k] / metrics[k])
    ppa = _PPA(margin, coverage, last[key] / metrics[key], key)

    result = []
    for role, (reason, choices) in (("timing", _timing(timing)),
                                    ("physical", _physical(physical)),
                                    ("ppa", _ppa(ppa))):
        for actions in choices:
            program = forge.build(actions)
            identity = ev.digest(program)
            if identity not in seen:
                result.append(dict(role=role, reason=reason, program=program))
                seen.add(identity)
                break
    return result
