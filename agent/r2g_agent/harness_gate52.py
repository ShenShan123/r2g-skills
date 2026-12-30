"""Auditable admission for the last implementation of a single-action policy.

This can only reject. Do not apply to an intermediate layout whose eventual
benefit depends on its DRC signature or on a follow-up action.
"""
from __future__ import annotations

from . import harness_audit52 as audit, harness_joint as joint, rsi_evidence as ev
from .rsi_evidence import check

VERSION = "single-physical-audited-pre-signoff-v1"


def _veto(original, routed):
    m = original["metrics"]
    obs = routed["observed"]
    fields = {"area", "power", "leakage"}
    fields.update(f"{phase}_{k}" for phase in ("setup", "hold")
                  for k in ("tns", "wns", "violating_endpoints"))
    check(set(obs) == fields and all(ev.number(v) for v in obs.values()) and
          all(obs[k] > 0 for k in ("area", "power", "leakage")) and
          all(obs[p+"_tns"] <= 0 and obs[p+"_violating_endpoints"] >= 0 and
              int(obs[p+"_violating_endpoints"]) == obs[p+"_violating_endpoints"]
              for p in ("setup","hold")) and ev.HEX.fullmatch(routed["sta"]) and
          routed["run"] != original["run"], "invalid routing evidence")
    risks = sorted(set(joint.timing_risks(m, obs)))
    check(risks == routed["risks"], "unreproducible veto")
    return risks


def _rule(rows):
    losses=[r for r in rows if r["risks"]]
    # The threshold governs amortization, never safety.
    spend=sum(r["cpu"] for r in losses)
    return dict(version=VERSION, rows=rows, negatives=len(losses),
                avoidable_cpu=spend, enabled=len(losses)>=3 and spend>=60.)


def train(examples):
    rows=[]
    for original, r in examples:
        audit.physical(original, r)
        check(not r["reuse"], "need paid observations")
        risks=_veto(original, r["screen"])
        check(set(risks)<=set(r["decision"]["risks"]) and not (risks and r["decision"]["accepted"]),
              "counterexample to hard veto")
        rows.append(dict(family=r["family"].casefold(), rtl=sorted(original["rtl"].values()),
                         gds=original["metrics"]["gds"], post=r["checkpoint"]["metrics"]["gds"],
                         risks=risks, receipt=r["proof"], end=r["end"],
                         cpu=r["calls"][2]["cpu"], signoff_s=r["calls"][2]["seconds"]))
    return _rule(rows)


def screen(original, routed, *, rule, pinned, family, begin, terminal):
    """Caller pins the policy digest before acquiring any evaluation outcome."""
    check(terminal is True and ev.digest(rule)==pinned and rule == _rule(rule["rows"]),
          "unfrozen or nonterminal gate")
    families={family.casefold()}
    files=set(original["rtl"].values())
    layouts={original["metrics"]["gds"]}
    for row in rule["rows"]:
        check(row["family"] not in families and not files.intersection(row["rtl"]) and
              not layouts.intersection((row["gds"],row["post"])) and row["end"] < begin
              and ev.HEX.fullmatch(row["receipt"]) and ev.number(row["cpu"]) and row["cpu"]>0
              and ev.number(row["signoff_s"]) and row["signoff_s"]>0,
              "duplicate, future, or unpaid evidence")
        families.add(row["family"])
        files.update(row["rtl"])
        layouts.update((row["gds"],row["post"]))
    risks=_veto(original,routed)
    return dict(pin=pinned, stop=bool(rule["enabled"] and risks), risks=risks,
                run=routed["run"], sta=routed["sta"])
