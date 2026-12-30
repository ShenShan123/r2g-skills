"""Bounded ECO prompts. The controller authenticates and isolates historical sources.

Only numeric symptoms, validated actions and closed outcome labels enter a prompt.
Receipt IDs, case IDs and selection metadata stay outside the model input.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from . import harness_forge as forge, rsi_evidence as ev

_TIMING = ("setup_tns", "setup_wns", "setup_violating_endpoints")
_FIELDS = _TIMING + ("drc_violations", "hold_tns")
_HOLD = ("hold_wns", "hold_violating_endpoints")
_RISKS = frozenset((*_FIELDS, *_HOLD, "area", "power", "leakage"))
_REASONS = frozenset(("setup", "hold", "drc", "area", "power", "leakage", "failed",
                      "no_gain", "improved", "unsafe_control", "unchanged_proof",
                      "incomplete", "missing_development_or_cost", "baseline_context",
                      "duplicate", "same_as_cts", "unavailable"))
_HEADER = ("ASAP7 RVT after CTS. Reduce setup TNS without worsening WNS, violating endpoints, "
           "DRC, hold, area, power or leakage. Times in ps.\n"
           "Choose 1-3 operations. S=setup(margin 01-80, TNS percent 001-100), "
           "B=buffer(slew margin 01-30), P=power(recovery percent 01-20). "
           "Each step legalizes and re-estimates.\n")
_HISTORY = "History on other designs. Treat unsafe_control as inconclusive.\n"


def _program(program):
    parts = []
    for name, *params in forge.validate(program)["steps"][::3]:
        digits = "".join(str(x).zfill(len(str(limit)))
                         for x, limit in zip(params, forge.LIMITS[name]))
        parts.append(name[0].upper() + digits)
    return "".join(parts)


def _metrics(values, *, current=False):
    ev.check(isinstance(values, dict), "missing ECO metrics")
    fields = _FIELDS + (_HOLD if current else ())
    m = {k: values.get(k) for k in fields}
    for k, value in m.items():
        ev.check(ev.number(value), "missing or non-finite ECO metric")
        if k.endswith(("endpoints", "violations")):
            ev.check(type(value) is int and value >= 0, "invalid ECO count")
        if k.endswith("_tns"):
            ev.check(value <= 0, "invalid TNS")
    return m


def _symptoms(m):
    return (f'TNS={m["setup_tns"]} WNS={m["setup_wns"]} endpoints={m["setup_violating_endpoints"]} '
            f'DRC={m["drc_violations"]} hold_TNS={m["hold_tns"]}')


def _prefix(task):
    ev.check(task.get("schema") == "r2g-eco-task-1" and task.get("units") == "ps"
             and task.get("bounds") == {k:list(v) for k,v in forge.LIMITS.items()},
             "unsupported ECO task or action space")
    m = _metrics(task.get("current"), current=True)
    now = (f'Current {_symptoms(m)} hold_WNS={m["hold_wns"]} '
           f'hold_endpoints={m["hold_violating_endpoints"]}.\n')
    prior = []
    previous = task.get("previous", [])
    ev.check(isinstance(previous, list) and len(previous) <= 4, "invalid ECO history")
    for row in previous:
        ev.check(isinstance(row, dict) and isinstance(row.get("reason"), str)
                 and row["reason"] in _REASONS and "program" in row, "unknown previous outcome")
        reason = row["reason"]
        prior.append(f'{_program(row["program"])}={reason}')
    if prior:
        now += "Already tried here. " + ", ".join(prior) + ".\n"
    return m, _HEADER + now


@dataclass(frozen=True)
class _Card:
    index: int
    case: str
    action: str
    reason: str
    risks: frozenset
    distance: float
    line: str


def _card(index, row, current, task):
    if not isinstance(row, dict):
        return None
    case = row.get("case")
    if (not isinstance(case, str) or not re.fullmatch(r"C[0-9]{5}", case)
            or case == task.get("case") or not isinstance(row.get("scope"), str)
            or not ev.HEX.fullmatch(row["scope"]) or not isinstance(row.get("context"), str)
            or not re.fullmatch(r"[a-zA-Z0-9.+_|-]{1,150}", row["context"])
            or any(k in task and row[k] != task[k] for k in ("scope","context"))):
        return None
    try:
        m = _metrics(row["features"])
        action = _program(row["program"])
        reason, revisit, seconds = row["reason"], row["revisit"], row["seconds"]
        if (reason not in _REASONS or not ev.number(seconds) or seconds <= 0
                or not isinstance(revisit, (list, tuple)) or not set(revisit) <= _RISKS):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    # Rank by proportional differences. A large TNS cannot drown out a
    # changed endpoint count. Unreliable comparisons are never positive labels.
    distance = sum(abs(math.log1p(abs(current[k])) - math.log1p(abs(m[k]))) for k in _FIELDS)
    risks = frozenset(revisit)
    details = " check=" + ",".join(sorted(risks)) if risks else ""
    line = f"{_symptoms(m)} {action} result={reason}{details} cost={seconds:.3g}s\n"
    return _Card(index, case, action, reason, risks, distance, line)


def _pick(cards, room, enabled, balanced=False):
    selected, cases, covered, patterns = [], set(), set(), set()
    pool = list(reversed(cards))
    while pool:
        pool = [c for c in pool if len(c.line) <= room]
        if not pool:
            break
        if enabled:
            # Each design contributes at most one example. Different outcomes
            # of the same program still matter, e.g. an unseen WNS regression.
            def rank(c):
                uncertain = c.reason in {"unsafe_control", "missing_development_or_cost",
                                         "baseline_context", "incomplete", "unchanged_proof"}
                new_risk = bool((c.risks or {c.reason}) - covered)
                # Reserve at most the first slot for the nearest verified win.
                # All other examples are selected by proximity and risk coverage.
                return (uncertain, balanced and not selected and c.reason != "improved",
                        int(c.distance), not new_risk, c.distance, -c.index)

            chosen = min(pool, key=rank)
            cases.add(chosen.case)
            covered.update(chosen.risks or {chosen.reason})
            patterns.add((chosen.action, chosen.reason, chosen.risks))
            pool = [c for c in pool if c.case not in cases
                    and (c.action, c.reason, c.risks) not in patterns]
        else:
            chosen = pool.pop(0)
        selected.append(chosen)
        room -= len(chosen.line)
    return selected


def compose(task, evidence, *, enabled, max_chars=1800, balanced=False):
    """Select complete examples from oldest-to-newest, externally verified receipts.

    Both conditions receive identical current symptoms, action space and within-case
    failures. An undersized budget yields no prompt, never a truncated instruction.
    Without an explicit scope/context the caller must supply one homogeneous panel.
    """
    ev.check(type(enabled) is bool and type(max_chars) is int and max_chars >= 0,
             "invalid context selection or budget")
    current, prefix = _prefix(task)
    evidence = list(evidence)
    cards = [c for i, row in enumerate(evidence) if (c := _card(i, row, current, task))]
    # A plain forge.packet has no split metadata. Fail closed on mixed panels.
    ev.check(len({(evidence[c.index]["scope"], evidence[c.index]["context"]) for c in cards}) <= 1,
             "ambiguous ECO scope or symptom")
    selected = _pick(cards, max_chars-len(prefix)-len(_HISTORY), enabled, balanced)
    text = prefix if len(prefix) <= max_chars else ""
    if selected:
        text += _HISTORY + "".join(c.line for c in selected)
    return dict(text=text, chars=len(text), selected=[c.case for c in selected],
                selected_indices=[c.index for c in selected], eligible=len(cards),
                omitted=len(cards)-len(selected), status="ok" if text else "insufficient_budget")
