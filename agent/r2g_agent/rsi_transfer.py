"""Family-held-out development diagnostics on the sealed ASAP7 history.

Each decision starts from an already signed screen1 layout, with at most
one additional flow. These are historical actions, not a validation of
the v3.4 second-slot policy. The two experiments reuse cases. Neither
their case counts nor their costs may be summed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from math import fsum, log1p
from pathlib import Path
from statistics import mean

from . import rsi_evidence as ev
from . import rsi_history as hist

_REF = "screen1"
_PAIRS = {
    "stack": (_REF, "d_stack_drc"),
    "gate": ("d_gate_pad1_um", "d_gap_even_um"),
    "m1": ("d_m1_noxor2x1", "d_m1_xor_pinwin"),
}
_PRICES = (.001, 0., .0005, .002)


def _cost(row):
    f, s = row["flow_s"], row["sign_s"]
    ev.check(ev.number(f) and ev.number(s) and f >= 0 and s >= 0, "invalid historical cost")
    return f + s


def _metrics(row):
    return dict(drc_violations=row["n"], lvs="clean",
                **{k: row[k] for k in ("setup_tns", "setup_wns", "hold_tns", "hold_wns")})


def _outcome(base, trial, arm):
    """Failed attempts buy no delivery and still consume the branch slot."""
    attempt = arm != _REF
    failed = trial["status"] == "fail"
    old = _metrics(base)
    raw = None if failed else _metrics(trial)
    score = ev.grade(old, raw) if raw else None
    delivered = raw if score and score > 0 else old
    return dict(arm=arm, attempt=attempt, failed=failed, seconds=round(_cost(trial), 6) if attempt else 0.,
                score=max(0., score or 0.), raw_score=score, kept=delivered is old,
                closed=ev.closed(delivered), metrics=delivered, raw_metrics=raw,
                raw_regressions=ev.regressions(old, raw) if raw else [],
                delivery_regressions=ev.regressions(old, delivered))


@dataclass(frozen=True)
class _Query:
    case: str
    family: str
    panel: str
    cells: int
    drc: int
    setup: float
    hold: float
    layers: frozenset


@dataclass(frozen=True)
class _Row:
    query: _Query
    base_seconds: float
    outcomes: tuple


def _row(data, panel, case):
    """Validate the root and both alternative receipts before comparing costs."""
    family = data["designs"][case]["family"]
    ev.check(hist._hash(family), "missing family")
    pair = _PAIRS[panel]
    names = set(pair) | {_REF}
    arms = data["arms"]
    records = {name: data["rows"].get(name + "/" + case) for name in names}
    ev.check(all(records.values()), "missing sibling")
    base = records[_REF]
    ev.check(not hist._problems(base), "incomplete baseline")
    ev.check(type(base.get("cells")) is int and base["cells"] > 0, "missing cells")
    ev.check(hist._hash(arms[_REF].get("tools"))
             and len({arms[k]["tools"] for k in names}) == len({arms[k]["cores"] for k in names}) == 1,
             "different tools or cores")
    # screen1 had ten workers. It is a common sunk cost, never an estimate
    # of what another attempt with a smaller pool would cost.
    ev.check(len({arms[k]["workers"] for k in names if k != _REF}) == 1, "different workers")
    for row in records.values():
        ev.check(_cost(row) > 0 and row["flow_s"] > 0, "unknown attempt cost")
        ev.check(row.get("sdc") == base["sdc"], "different constraints")
        if row["status"] == "fail":
            ev.check(row["stage"] != "final" and row["sign_s"] == 0 and hist._hash(row.get("result"))
                     and not row.get("report"), "ambiguous failure")
            continue
        ev.check(not hist._problems(row) and row["sign_s"] > 0, "incomplete signing")
        ev.check(row["env"] == base["env"], "different signoff environment")
    for key in ("gds", "result", "report"):
        observed = [v[key] for v in records.values() if v.get(key)]
        ev.check(len(observed) == len(set(observed)), "repeated artifact")
    layers = frozenset(k.split(".")[0] for k, v in base["rules"].items() if v)
    q = _Query(case, family, panel, base["cells"], base["n"], -base["setup_tns"], -base["hold_tns"], layers)
    return _Row(q, _cost(base), tuple(_outcome(base, records[a], a) for a in pair))


def _panel(data, panel, reserved):
    """Include all assignments to either arm, even if its sibling is missing."""
    assigned = {key.split("/")[1] for key in data["rows"]
                if key.split("/")[0] in _PAIRS[panel] and key.split("/")[0] != _REF}
    excluded, rows = [], []
    for case in sorted(assigned):
        if data["designs"][case]["family"] in reserved:
            excluded.append(dict(case=case, reason="reserved"))
            continue
        try:
            rows.append(_row(data, panel, case))
        except ValueError as exc:
            excluded.append(dict(case=case, reason=str(exc)))
    return rows, dict(assigned=len(assigned), included=len(rows), excluded=excluded,
                      reasons=dict(Counter(x["reason"] for x in excluded)))


def _distance(a, b):
    layers = len(a.layers ^ b.layers) / max(1, len(a.layers | b.layers))
    # Saturate continuous penalties at a factor of roughly e. No target
    # percentile or feature scale is estimated from held-out families.
    return layers + fsum(min(1., abs(log1p(getattr(a, k)) - log1p(getattr(b, k))))
                         for k in ("cells", "drc", "setup", "hold"))


def _neighbors(query, pool):
    best = {}
    for row in pool:
        p = row.query
        if p.family == query.family or p.case == query.case or p.panel != query.panel:
            continue
        key = (_distance(query, p), p.case)
        if p.family not in best or key < best[p.family][0]:
            best[p.family] = key, row
    return [r for _, r in sorted(best.values(), key=lambda z: z[0])[:5]]


def _diff(a, b, price):
    loss = ev.regressions(a["metrics"], b["metrics"])
    if a["closed"] and not b["closed"]:
        loss.append("closure")
    if b["score"] < a["score"]:
        loss.append("score")
    delta = b["score"] - a["score"]
    return dict(score=round(delta, 8), loss=loss, net=round(delta - price * (b["seconds"] - a["seconds"]), 8))


def _selection(query, pool, price):
    """No access to the target's arm quality or duration."""
    neighbors = _neighbors(query, pool)
    decisions = {"left": 0, "right": 1}
    trace = {}
    for old, label in ((0, "guarded_from_left"), (1, "guarded_from_right")):
        diffs = [_diff(row.outcomes[old], row.outcomes[1-old], price) for row in neighbors]
        gains = [v["net"] for v in diffs]
        total = fsum(gains)
        reasons = []
        if len(neighbors) < 3 or sum(x > 0 for x in gains) < 2:
            reasons.append("support")
        if total - max(gains, default=0.) <= 0:
            reasons.append("fragile")
        if any(v["loss"] for v in diffs):
            reasons.append("delivery")
        if old == 0:
            decisions["nearest"] = int(total > 0)
        decisions[label] = old if reasons else 1-old
        trace[label] = reasons
    return dict(choices=decisions, vetoes=trace, donors=[r.query.case for r in neighbors])


def _family_effects(rows, decisions, policy, ref, price):
    groups = defaultdict(list)
    losses = []
    for row, decision in zip(rows, decisions):
        a, b = (row.outcomes[decision["choices"][name]] for name in (ref, policy))
        diff = _diff(a, b, price)
        groups[row.query.family].append(diff)
        if diff["loss"]:
            losses.append(dict(case=row.query.case, metrics=diff["loss"]))
    effects = {}
    for metric in ("score", "net"):
        values = [mean(d[metric] for d in group) for group in groups.values()]
        # Descriptive deletion sensitivity on the same realized decisions,
        # not a confidence interval or a training-pool re-fit.
        reduced = [(fsum(values)-v)/(len(values)-1) for v in values] if len(values) > 1 else []
        effects[metric] = dict(positive=sum(v > 0 for v in values), zero=values.count(0),
                               negative=sum(v < 0 for v in values), mean=round(mean(values), 8),
                               deletion_range=[round(f(reduced), 8) for f in (min, max)] if reduced else [])
    return dict(effects=effects, delivery_losses=losses)


def _summarize(rows, decisions, price):
    """Cost is per design, while mean utility and differences weight families equally."""
    summary = {}
    for label in decisions[0]["choices"]:
        outcomes = [r.outcomes[d["choices"][label]] for r, d in zip(rows, decisions)]
        scores = defaultdict(list)
        for r, outcome in zip(rows, outcomes):
            scores[r.query.family].append(outcome["score"])
        seconds = fsum(o["seconds"] for o in outcomes)
        summary[label] = dict(
            chosen_right=sum(d["choices"][label] for d in decisions),
            attempts=sum(o["attempt"] for o in outcomes),
            failures=sum(o["failed"] for o in outcomes),
            raw_adverse=sum(bool(o["raw_regressions"]) for o in outcomes),
            delivered_adverse_vs_root=sum(bool(o["delivery_regressions"]) for o in outcomes),
            family_mean_score=round(mean(mean(v) for v in scores.values()), 8),
            score_total=round(fsum(o["score"] for o in outcomes), 8),
            closures=sum(o["closed"] for o in outcomes),
            drc_clean=sum(o["metrics"]["drc_violations"] == 0 for o in outcomes),
            setup_clean=sum(o["metrics"]["setup_tns"] == 0 for o in outcomes),
            hold_clean=sum(o["metrics"]["hold_tns"] == 0 for o in outcomes),
            branch_seconds=round(seconds, 6),
            including_screen_seconds=round(seconds + fsum(r.base_seconds for r in rows), 6),
            vs={ref: _family_effects(rows, decisions, label, ref, price)
                for ref in ("left", "right") if ref != label})
    return summary


def _evaluate(rows, price):
    decisions = [_selection(r.query, rows, price) for r in rows]
    return dict(price=price, summary=_summarize(rows, decisions, price),
                decisions={r.query.case: d for r, d in zip(rows, decisions)})


def _posthoc(data, rows, primary):
    """Sensitivity only. Never rerank arms or donors after seeing outcomes.

    The screen is the only fallback. A veto does not refund a paid attempt.
    """
    filtered, decisions = [], []
    for r in rows:
        q = r.query
        baseline = _metrics(data["rows"][_REF + "/" + q.case])
        outcomes = tuple(dict(o, metrics=baseline, score=0., kept=True, closed=ev.closed(baseline),
                              delivery_regressions=[]) if o["delivery_regressions"] else o
                         for o in r.outcomes)
        filtered.append(_Row(q, r.base_seconds, outcomes))
        decisions.append(primary["decisions"][q.case])
    return _summarize(filtered, decisions, primary["price"])


def _study(data, panels, reserved):
    rows, membership = [], {}
    for panel in panels:
        subset, membership[panel] = _panel(data, panel, reserved)
        rows.extend(subset)
    ev.check(rows and len({r.query.case for r in rows}) == len(rows), "empty or overlapping panel")
    primary = _evaluate(rows, _PRICES[0])
    return dict(
        alternatives={k: list(_PAIRS[k]) for k in panels}, membership=membership, cases=len(rows),
        families=len({r.query.family for r in rows}),
        records={r.query.case: dict(family=r.query.family, panel=r.query.panel, cells=r.query.cells,
                                   baseline=_metrics(data["rows"][_REF + "/" + r.query.case]),
                                   baseline_s=r.base_seconds, outcomes=r.outcomes) for r in rows},
        primary=primary, sensitivity=[_evaluate(rows, p) for p in _PRICES[1:]],
        posthoc_root_pareto_fixed_choices=_posthoc(data, rows, primary))


def _overlap(fresh, data, reserved, studies):
    """Compare identifiers only. Different names do not prove RTL independence."""
    raw = Path(fresh).read_bytes()
    cases = json.loads(raw)
    known = {x["family"] for x in data["designs"].values()}
    families = [sha256(item[2].encode()).hexdigest() for item in cases]
    targets = set(families)
    ids = [item[1] for item in cases]
    return dict(sha256=sha256(raw).hexdigest(), cases=len(cases), families=len(targets),
                repeated_cases=len(ids)-len(set(ids)), repeated_families=len(cases)-len(targets),
                archive_cases=sorted(set(ids) & data["designs"].keys()),
                archive_families=sorted(known & targets), reserved_families=sorted(reserved & targets),
                panel_families={name: sorted({r["family"] for r in study["records"].values()} & targets)
                                for name, study in studies.items()})


def transfer(history, split, *, fresh=None):
    raw = Path(history).read_bytes()
    ev.check(sha256(raw).hexdigest() == hist.HISTORY_SHA256, "unrecognized history18 archive")
    reserved = ev.reserved_families(split)
    data = json.loads(raw)
    stack = _study(data, ["stack"], reserved)
    substitution = _study(data, ["gate", "m1"], reserved)
    used = set()
    for study in (stack, substitution):
        for case, item in study["records"].items():
            for arm in (*_PAIRS[item["panel"]], _REF):
                used.add(arm + "/" + case)
    paid = fsum(_cost(row) for row in data["rows"].values())
    used_cost = fsum(_cost(data["rows"][name]) for name in used)
    comparisons = {"stack": stack, "substitution": substitution}
    overlap = _overlap(fresh, data, reserved, comparisons) if fresh is not None else None
    return dict(schema="r2g-transfer-24-1", history=hist.HISTORY_SHA256, split=ev.ASAP7_SPLIT,
                development_only=True, votes=0, promotion_authorized=False, stack=stack,
                substitution=substitution, prospective_overlap=overlap,
                ledger=dict(archive_rows=len(data["rows"]), used_rows=len(used),
                            archive_seconds=round(paid, 6), used_seconds=round(used_cost, 6),
                            other_seconds=round(paid - used_cost, 6),
                            overlapping_cases=len(set(stack["records"]) & set(substitution["records"]))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--split", type=Path, required=True)
    parser.add_argument("--fresh", type=Path, help="Optional family-overlap audit only")
    args = parser.parse_args()
    print(json.dumps(transfer(args.history, args.split, fresh=args.fresh), sort_keys=True, indent=2, allow_nan=False))
