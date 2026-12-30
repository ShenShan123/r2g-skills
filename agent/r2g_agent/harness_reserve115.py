"""ASAP7 wall-budget diagnostic, deliberately disconnected from dispatch.

A signed 333-check layout has outstanding violations and omits ACTIVE.AUX.3.
A 334-check layout completed the full partition. The extra time across two
different layouts is a proxy, not the runtime of one rule. Only paired,
finished and independent sources contribute. No estimate authorizes a veto.
"""
from statistics import median

from .rsi_evidence import check, number


def _positive(x):
    return number(x) and 0<x<1e12


def _identity(row):
    check(type(row["ordinal"]) is int and row["ordinal"]>0 and _positive(row["end"]) and
          type(row["family"]) is str and row["family"] and
          type(row["rtl"]) is list and row["rtl"] and
          all(type(k) is str and k for k in row["rtl"]),"invalid family identity")


def estimate(history,subject,*,at,available_s,area_um2,a_s,other_s):
    """Return paired scenarios using original area or a known pre-DRC area.

    Inputs are wall seconds. Values labelled low/median/high are empirical
    scenarios, not confidence bounds. A negative balance means that even
    reserving the scenario alone would exceed the input budget.
    """
    _identity(subject)
    check(all(_positive(x) for x in (at,available_s,area_um2,a_s,other_s))
          and subject["end"]<=at,"unknown cost basis or future subject")
    candidates = []
    for row in history:
        _identity(row)
        if row["ordinal"]>=subject["ordinal"] or row["end"]>at:
            continue
        if row["status"]!="paired":
            continue
        check(row["parent_rules"]==333 and row["candidate_rules"]==334
              and row["parent_drc"]>0 and row["candidate_drc"]==0 and
              all(_positive(row[k]) for k in ("parent_s","candidate_s","area_um2")),
              "not a comparable timed pair")
        candidates.append(row)
    candidates.sort(key=lambda x:x["ordinal"])
    check(len({r["ordinal"] for r in candidates})==len(candidates),"duplicate paired design")
    families,rtl = {subject["family"]},set(subject["rtl"])
    pairs = []
    for row in candidates:
        if row["family"] in families or not rtl.isdisjoint(row["rtl"]):
            continue
        families.add(row["family"])
        rtl.update(row["rtl"])
        density = (row["candidate_s"]-row["parent_s"])/row["area_um2"]
        check(number(density),"invalid measured difference")
        pairs.append(dict(ordinal=row["ordinal"],area_um2=row["area_um2"],extra_s_per_um2=density))
    report = dict(ordinal=subject["ordinal"],asof=at,available_s=available_s,area_um2=area_um2,
                  a_s=a_s,other_s=other_s,pairs=pairs,scenario_s=None,balance_s=None,
                  outside_area_support=None,advisory_only=True,block=False,saved_cpu_s=0.)
    if len(pairs)<4:
        return dict(report,warning="insufficient_support")
    areas = [r["area_um2"] for r in pairs]
    values = [a_s+other_s+area_um2*r["extra_s_per_um2"] for r in pairs]
    # Preserve negative differences in the replay instead of discarding slow
    # parents. Suppress nonsensical projections rather than clipping costs.
    if not all(_positive(x) for x in values):
        return dict(report,warning="unstable_scaling")
    scenarios = dict(low=min(values),median=median(values),high=max(values))
    balance = {k:available_s-v for k,v in scenarios.items()}
    warning = ("all_scenarios_over" if balance["low"]<0 else
               "median_over" if balance["median"]<0 else
               "high_over" if balance["high"]<0 else "fits_scenarios")
    report.update(warning=warning,scenario_s=scenarios,balance_s=balance,
                  outside_area_support=not min(areas)<=area_um2<=max(areas))
    return report
