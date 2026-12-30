"""Price a prospective structural action, never grant a skip or a signoff.

Training units are unique paid families per action. A first failure, inaccessible
measurement and a late call all remain expenditures. Missing components in a
failed flow are assigned to 'unallocated', never imputed with a successful cost.
"""
from __future__ import annotations

import math
import re
from statistics import median

from . import harness_screen68 as screen, harness_signoff64 as policy, rsi_evidence as ev
from .rsi_evidence import check


STAGES = ("synth", "place_cts", "route", "finish", "proof", "signoff", "retry",
          "sta", "unallocated")
RUN = re.compile(r"^Running [\w.-]+\.tcl, stage ([1-6])_")
TIME = re.compile(r"^Elapsed time: [^ ]+ CPU time: user ([\d.]+) sys ([\d.]+) ")
VERSION = "r2g-shadow-pricing-73.1"


def breakdown(cpu, calls, logs):
    """Use bound ORFS CPU timers as a subdivision of wait4, not extra charges."""
    check(ev.number(cpu) and cpu > 0 and type(calls) is list and type(logs) is dict,
          "invalid CPU charge")
    stages = dict.fromkeys(STAGES, 0.)
    first = True
    seen = set()
    for c in calls:
        ident = c["command_id"]
        charge = c["cpu"]
        check(ident not in seen and c["complete"] is True and not c["issues"]
              and ev.number(charge) and charge >= 0, "incomplete or repeated cost")
        seen.add(ident)
        stage = c["stage"]
        if stage == "flow":
            if ident not in logs:
                continue
            raw = logs[ident]
            from hashlib import sha256
            check(sha256(raw).hexdigest() == c["sha256"], "unbound timing log")
            part = None
            data = []
            for line in raw.decode(errors="replace").splitlines():
                change = RUN.match(line)
                if change:
                    part = int(change[1])
                match = TIME.match(line)
                if match:
                    data.append((part, float(match[1]) + float(match[2])))
            # Two Yosys invocations precede synth_odb. Decline unsupported logs.
            if [n for n, _ in data[:3]] != [None, None, 1]:
                continue
            if any(a > b for a, b in zip([n or 1 for n, _ in data], [n or 1 for n, _ in data[1:]])):
                continue
            if math.fsum(s for _, s in data) > charge:
                continue
            for n, seconds in data:
                bucket = ("synth", "synth", "place_cts", "place_cts", "place_cts",
                          "route", "finish")[n or 0]
                stages[bucket] += seconds
        elif stage == "signoff":
            stages["signoff" if first else "retry"] += charge
            first = False
        elif stage in ("equivalence56", "recheck52"):
            stages["proof" if stage == "equivalence56" else "sta"] += charge
    check(math.fsum(c["cpu"] + c.get("meter_cpu", 0) for c in calls) <= cpu + .01,
          "cost below measured commands")
    stages["unallocated"] = cpu - math.fsum(stages.values())
    check(stages["unallocated"] >= 0, "negative overhead")
    return stages


def _nonnegative(x):
    return ev.number(x) and 0 <= x < 1.e10


def _validate(rows, key, family, hashes):
    check(key in policy.KEYS and bool(family) and hashes and all(ev.HEX.fullmatch(h) for h in hashes),
          "invalid action")
    seen, rtl = {family}, set(hashes)
    for row in rows:
        check(row["family"] and row["family"] not in seen and row["rtl"] and
              rtl.isdisjoint(row["rtl"]) and all(ev.HEX.fullmatch(h) for h in row["rtl"]) and
              row["key"] == key and row["signal"] in ("unknown", "severe", "normal", "pressure") and
              row["status"] in policy.STATUSES and ev.HEX.fullmatch(row["receipt"]) and
              type(row["cells"]) is int and row["cells"] > 0 and _nonnegative(row["probe"]) and
              set(row["stages"]) == set(STAGES) and all(_nonnegative(v) for v in row["stages"].values())
              and sum(row["stages"].values()) > 0, "unpaid, overlapping or malformed evidence")
        seen.add(row["family"])
        rtl.update(row["rtl"])


def forecast(history, *, key, family, hashes, cells):
    """Separate expected price from action quality. Never use target costs."""
    _validate(history, key, family, hashes)
    check(type(cells) is int and cells > 0, "invalid cell count")
    local = sorted(history, key=lambda v: abs(math.log(v["cells"]/cells)))[:8]
    # Keep one family one vote. Include observed zeros on skipped stages.
    prices = {stage: None if not local else cells * math.fsum(
        r["stages"][stage] / r["cells"] for r in local) / len(local) for stage in STAGES}
    severe = [r for r in history if r["signal"] == "severe"]
    evidence = [r for r in severe if r["status"] == "screened" and r["ppa"] is True]
    covered = bool(local) and min(v["cells"] for v in history) <= cells <= max(v["cells"] for v in history)
    supported = len(evidence) >= 2 and len(evidence) == len(severe)
    expected = median(v["probe"]/v["cells"] for v in local) * cells if local else None
    gross = math.fsum(v["stages"]["route"] / v["cells"] * cells for v in evidence)
    price = gross / len(history) if history else 0.
    return dict(version=VERSION, prefix=ev.digest(history), key=key, family=family,
                rtl=sorted(set(hashes)), cells=cells, stages=prices, in_range=covered,
                support=len(evidence), protected=not supported, probe_estimate=expected,
                route_opportunity=price,
                audit_bucket=int(ev.digest(["audit73", family, key])[:8], 16) % 3,
                buy=bool(supported and covered and expected and price > 2*expected))


def advise(quote, base, measurement, *, period, probe_cpu):
    """One in three nominal audits. Every recommendation is physically checked."""
    check(_nonnegative(probe_cpu) and quote["version"] == VERSION
          and quote["cells"] == base["after"]["cells"], "bad probe price or size")
    signal = "unknown" if measurement is None else screen.warning(
        base, measurement, period=period, key=quote["key"])
    candidate = (quote["buy"] and not quote["protected"] and quote["in_range"] and
                 signal == "severe" and 0 < probe_cpu < quote["stages"]["route"])
    label = ("audit" if quote["audit_bucket"] == 0 else "would_skip") if candidate else "keep"
    data = dict(price=quote, signal=signal, label=label, probe_cpu=probe_cpu, enforce=False)
    return dict(data, proof=ev.digest(data))

