"""Read-only scheduling advice on independently verified paired signoff bills.

The caller must re-derive each bill from the original pinned enrollment, meter
receipts and native files. This module has no access to EDA or policy writes.
"""
from math import fsum
from .rsi_evidence import check, digest, number, HEX

VERSION = "asap7-segmented-signoff-105"
SIDES = ("whole", "staged")


def _summarize(report):
    rows = report["rows"]
    registered = report["registered"]
    check(not report["pending"] and report["lower_bound"] is False
          and len(rows) == report["settled"] == len(registered) == len(set(registered))
          and [r["tag"] for r in rows] == registered
          and len({r["terminal"] for r in rows}) == len(rows)
          and all(HEX.fullmatch(r["terminal"]) for r in rows), "unsettled or repeated family")
    pairs = []
    common = [report["calibration_cpu_s"]]
    check(number(common[0]) and common[0] >= 0, "missing acquisition cost")
    unpaired = []
    for row in rows:
        base = row["shared"]
        check(row["first"] in SIDES and row["mismatch"] is bool(row["differences"])
              and type(base["confirmed"]) is bool, "invalid comparison")
        for k in ("shared", *SIDES):
            item = row[k]
            if item is not None:
                check(number(item["cpu"]) and item["cpu"] > 0 and item["lower_bound"] is False
                      and type(item["confirmed"]) is bool and type(item["retries"]) is int
                      and item["retries"] >= 0, "unknown charge")
        common.append(base["cpu"])
        if not base["confirmed"]:
            check(all(row[k] is None for k in SIDES) and not row["mismatch"], "unrouted comparison")
        elif any(row[k] is None for k in SIDES):
            unpaired.append(row["tag"])
        else:
            pairs.append(row)
    def cost(side, cases):
        return fsum(r[side]["cpu"] for r in cases if r[side] is not None)
    paid = {k:cost(k, rows) for k in SIDES}
    check(number(report["actual_cpu_s"]) and
          abs(report["actual_cpu_s"]-fsum([*common,*paid.values()])) < 1e-6, "bill mismatch")
    order = {}
    for first in SIDES:
        series = [r for r in pairs if r["first"] == first]
        order[first] = dict(n=len(series), **{k:cost(k,series) for k in SIDES})
    verified = {k:sum(r[k]["confirmed"] for r in pairs) for k in SIDES}
    changed = [r["tag"] for r in pairs if r["mismatch"]]
    lost = [r["tag"] for r in pairs if r["whole"]["confirmed"] and not r["staged"]["confirmed"]]
    added = [r["tag"] for r in pairs if r["staged"]["confirmed"] and not r["whole"]["confirmed"]]
    return dict(n=len(pairs), lost=lost, gained=added, conflicts=changed, unpaired=unpaired,
                observed=verified, paid=paid, by_order=order, common=fsum(common),
                matches=verified["whole"]-len(lost)-len(changed),
                retry_families=sum(r["whole"]["retries"]>0 for r in pairs))


def propose(discovery):
    s = _summarize(discovery)
    enabled = (not s["lost"] and not s["conflicts"] and not s["unpaired"]
               and s["retry_families"] >= 2 and s["matches"] >= 1
               and s["paid"]["staged"] <= .90*s["paid"]["whole"])
    return dict(version=VERSION, profile=digest(discovery), training=s,
                advice="staged" if enabled else "whole", production=False)


def assess(frozen, discovery, validation):
    check(frozen == propose(discovery), "unbound proposal")
    check(set(discovery["registered"]).isdisjoint(validation["registered"])
          and {r["terminal"] for r in discovery["rows"]}.isdisjoint(
              r["terminal"] for r in validation["rows"]), "reused underlying evidence")
    s = _summarize(validation)
    balanced = all(v["n"]>=2 for v in s["by_order"].values())
    improves = (s["paid"]["staged"] <= .95*s["paid"]["whole"]
                and all(v["staged"] <= v["whole"] for v in s["by_order"].values()))
    if frozen["advice"]!="staged":
        state = "no_proposal"
    elif s["lost"] or s["conflicts"]:
        state = "withdraw"
    elif not balanced or s["unpaired"] or not s["matches"]:
        state = "insufficient"
    elif not improves:
        state = "keep_fixed"
    else:
        state = "further_validation"
    return dict(version=VERSION, profile=frozen["profile"], test=digest(validation),
                state=state, measurement=s, production=False, newly_closed=0)

