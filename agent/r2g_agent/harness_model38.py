"""Profile-scoped, tool-free advice for an already authorized speed screen.

The host owns the measurements, identities, selection split, expected assessment
digest and inference transport. The model can request/skip early probes only.
No EDA, network, database, deployment or model side effects on import or replay.
"""
from __future__ import annotations

from hashlib import sha256
import json
from math import fsum
import re
from time import monotonic

from . import harness_evolution33 as history, harness_prompt32 as prompts
from . import harness_study32 as archive, harness_timing32 as timing, rsi_evidence as ev

SCHEMA = "fixed-asap7-speed-38.1"
ARMS = ("bare", "current", "revised")
SPLITS = ("selection", "validation")
MAX_INPUT = 24000
MAX_OUTPUT = 768


def profile(provider, model, revision, scope, settings):
    """Host must change revision for an alias update and scope for any PDK/tool change."""
    ev.check(all(type(x) is str and re.fullmatch(r"[\w./:+-]{1,160}", x)
                 and x.lower() not in ("default", "latest", "unknown", "auto")
                 for x in (provider, model, revision))
             and type(scope) is str and ev.HEX.fullmatch(scope)
             and type(settings) is dict and settings, "pin provider, revision, settings and scope")
    return ev.digest([SCHEMA, provider, model, revision, scope, settings])


def _validate(rows):
    ev.check(0 < len(rows) <= 32, "invalid batch size")
    for row in rows:
        timing.context(row)
        ev.check(set(row["item"]["baseline_metrics"]["drc_rules"]) <= timing.UM,
                 "unsupported DRC scope")
    return [history._source(t) for t in rows]


def learn(rows, receipts):
    """Use only training receipts. Freeze the example block and its cost."""
    sources = _validate(rows)
    history._independent(sources)
    table = archive.pairs(rows, receipts)
    ev.check(len(rows) >= 6 and all("failed_or_late" not in p["risks"] for p in table.values()),
             "insufficient complete discovery evidence")
    examples = history._examples(rows, table)
    return dict(sources=sources, examples=examples, evidence=ev.digest(receipts),
                training_speed_s=fsum(r["seconds"] for r in receipts.values() if r["arm"] == "speed"),
                training_area_s=fsum(r["seconds"] for r in receipts.values() if r["arm"] == "area"))


def instruction(guides, arm):
    """Replace row memorization with a discovery-only cost-sensitive prior."""
    ev.check(arm in ARMS, "unknown instruction")
    ev.check(set(guides) == {"training_speed_s", "training_area_s", "examples", "sources", "evidence"}
             and all(ev.number(guides[k]) and guides[k] > 0 for k in ("training_speed_s", "training_area_s"))
             and len(guides["sources"]) >= 6 and type(guides["evidence"]) is str
             and ev.HEX.fullmatch(guides["evidence"]), "incomplete training ledger")
    examples = guides["examples"]
    current = history._compile("guide", examples, guides["sources"])["SKILL.md"]
    if arm == "bare":
        return ""
    if arm == "current":
        return current
    n = len(examples)
    wins = sum(x["eligible"] for x in examples)
    prefer = "S" if 3 * wins >= n - wins else "K"
    return (f"In independent discovery designs {wins}/{n} speed trials qualified. "
            f"With a 3:1 miss penalty prefer {prefer} in uncertainty. "
            "A DRC count alone cannot certify a timing failure. "
            "Skip only with independent timing evidence against the trial.\n")


def packet(rows, arm, guides):
    """Anonymous numeric measurements only. No validation answers or variable prose."""
    sources = _validate(rows)
    history._independent(guides["sources"] + sources)
    text = prompts.keyed(rows)
    marker = "Test rows. Include every key exactly once.\n"
    ev.check(text.count(marker) == 1, "template changed")
    text = text.replace(marker, instruction(guides, arm) + marker)
    ev.check(len(text.encode()) <= 9000, "oversize prompt")
    return text


def _unique(entries):
    ev.check(len(dict(entries)) == len(entries), "duplicate response field")
    return dict(entries)


def _binding(rows, arm, guides, profile):
    ev.check(type(profile) is str and ev.HEX.fullmatch(profile), "missing model profile")
    text = packet(rows, arm, guides)
    return text, dict(profile=profile, arm=arm, input_sha256=sha256(text.encode()).hexdigest(),
                      sources=ev.digest(_validate(rows)), guides=ev.digest(guides))


def _usage(usage):
    inp, out, cached = [usage[k] for k in ("input_tokens", "output_tokens", "cached_tokens")]
    usd = usage["usd"]
    ev.check(all(type(v) is int for v in (inp, out, cached))
             and 0 < inp <= MAX_INPUT and 0 < out <= MAX_OUTPUT and 0 <= cached <= inp
             and (usd is None or (ev.number(usd) and usd >= 0)), "unverified usage")


def trial(rows, arm, *, profile, guides, invoke):
    """One call. Discard raw text and exception details; retain known costs on failure."""
    text, record = _binding(rows, arm, guides, profile)
    start = monotonic()
    reason = "inference_unavailable"
    try:
        raw = invoke(text)
        reason = "usage_unavailable"
        usage = dict(input_tokens=raw["input_tokens"], output_tokens=raw["output_tokens"],
                     cached_tokens=raw.get("cached_tokens", 0), usd=raw.get("usd"))
        if all(v is None or ev.number(v) for v in usage.values()):
            record["usage"] = usage
        _usage(usage)
        reason = "different_profile"
        ev.check(raw["profile"] == profile, "changed provider")
        reason = "invalid_response"
        ev.check(type(raw["text"]) is str and len(raw["text"]) <= 2048, "invalid payload")
        results = json.loads(raw["text"], object_pairs_hook=_unique)
        keys = [f"r{i+1:02d}" for i in range(len(rows))]
        ev.check(type(results) is dict and set(results) == set(keys)
                 and all(results[k] in ("K", "S") for k in keys), "missing or invalid decision")
        record.update(ok=True, choices="".join(results[k] for k in keys))
    except Exception:
        record.update(ok=False, reason=reason)
    record["seconds"] = monotonic() - start
    return record


def _score(rows, receipts, record, expected):
    """Reconstruct the exact request. Only the host's measured pairs are labels."""
    ev.check(all(record.get(k) == v for k, v in expected.items())
             and ev.number(record["seconds"]) and record["seconds"] > 0, "stale request or time")
    if record.get("ok") is not True:
        ev.check(record["ok"] is False and "choices" not in record, "invalid failed inference")
        return None
    _usage(record["usage"])
    choices = record["choices"]
    ev.check(type(choices) is str and len(choices) == len(rows)
             and set(choices) <= {"K", "S"}, "invalid choices")
    return timing.compare(rows, receipts, [x == "S" for x in choices], inference_s=record["seconds"])


def _pick(arms):
    """Freeze on selection alone. A tied choice cannot be broken using validation."""
    if len({tuple(x["buy"] for x in arms[a]["log"]) for a in ARMS}) == 1:
        return None, "no_behavior_change"
    safe = [a for a in ARMS if not arms[a]["missed"] and arms[a]["net_saved_vs_all_s"] > 0]
    if not safe:
        return None, "no_safe_savings"
    # The cross-layer tournament charges inference as well as the EDA action.
    # Use the same objective when deciding which adviser to validate.
    safe.sort(key=lambda a: arms[a]["net_saved_vs_all_s"], reverse=True)
    # A second or less on a single batch is not distinguishable from timing jitter.
    if len(safe) > 1 and arms[safe[0]]["net_saved_vs_all_s"] - arms[safe[1]]["net_saved_vs_all_s"] <= 1:
        return None, "inconclusive_selection"
    return safe[0], None


def reassess(splits, receipts, records, *, profile, guides, historical=True, pinned=False):
    """Evaluate a profile under a fresh three-arm challenge.

    Selection and validation have one vote per family. No comparison is pooled
    across model revisions. For prospective opt-in, require explicit host
    attestations of new families and an immutable deployment revision.
    """
    ev.check(type(historical) is bool and type(pinned) is bool and set(splits) == set(SPLITS)
             and set(records) <= set(SPLITS), "invalid protocol")
    rows = [t for name in SPLITS for t in splits[name]]
    sources = [s for name in SPLITS for s in _validate(splits[name])]
    history._independent(guides["sources"] + sources)
    table = archive.pairs(rows, receipts)
    reasons, results, calls = [], {}, []
    if any("failed_or_late" in e["risks"] for e in table.values()):
        reasons.append("incomplete_physical_evidence")
    for split in SPLITS:
        batch = splits[split]
        arms = records.get(split, {})
        ev.check(type(arms) is dict and set(arms) <= set(ARMS), "unexpected model arm")
        base = timing.compare(batch, receipts, [True] * len(batch))
        scores = results[split] = dict(always_try=base)
        if len(batch) < 4 or not 0 < base["eligible"] < len(batch):
            reasons.append(split + "_insufficient_coverage")
        for arm in ARMS:
            if arm not in arms:
                reasons.append(split + "_" + arm + "_missing")
                continue
            record = arms[arm]
            _, expected = _binding(batch, arm, guides, profile)
            score = _score(batch, receipts, record, expected)
            calls.append(record)
            if score is None:
                reasons.append(split + "_" + arm + "_invalid")
            else:
                scores[arm] = score
    # Incomplete calls still cost elapsed time. Unknown usage stays unknown.
    usage = [r["usage"] for r in calls if r.get("usage") is not None]
    fees = dict(seconds=fsum(r["seconds"] for r in calls), calls=len(calls),
                usage_missing=len(calls) - len(usage),
                training_speed_s=guides["training_speed_s"], training_area_s=guides["training_area_s"])
    for k in ("input_tokens", "output_tokens", "cached_tokens", "usd"):
        vals = [u.get(k) for u in usage]
        fees[k] = sum(vals) if len(vals) == len(calls) and vals and all(
            ev.number(x) and x >= 0 for x in vals) else None
    candidate, savings = None, None
    if len(splits["selection"]) != len(splits["validation"]):
        reasons.append("batch_format_changed")
    if not reasons:
        candidate, why = _pick(results["selection"])
        if why:
            reasons.append(why)
        else:
            after = results["validation"][candidate]
            if after["missed"] or after["net_saved_vs_all_s"] <= 0:
                reasons.append("failed_validation")
            if _pick(results["validation"])[1] == "no_behavior_change":
                reasons.append("inconclusive_validation")
            gross = fsum(part["always_try"]["speed_s"] - part[candidate]["speed_s"]
                         for part in results.values())
            # All three arms participated in selection, even if the no-guide
            # adviser ultimately wins. Charge acquisition once to this search.
            savings = gross - fees["seconds"] - fees["training_speed_s"]
            if savings <= 0:
                reasons.append("not_amortized")
    if historical:
        reasons.append("development_replay")
    if not pinned:
        reasons.append("unverified_revision")
    return dict(schema=SCHEMA, template=ev.digest(prompts.keyed([])), profile=profile, guides=ev.digest(guides),
                evidence=ev.digest([records, receipts]), checked=sources, results=results,
                candidate=candidate, historical=historical, pinned=pinned, costs=fees,
                net_after_comparison_s=savings, reasons=reasons, batch_size=len(splits["validation"]),
                instruction_sha256={arm:sha256(instruction(guides, arm).encode()).hexdigest() for arm in ARMS},
                advisory=candidate if not reasons else None, promotion_authorized=False)


def serve(rows, *, profile, assessment, expected, guides, invoke):
    """Advise on a batch the host had already budgeted. Fail open to existing probes.

    The caller supplies the *independently pinned* assessment digest. This
    cannot authorize expenditure, change constraints, accept layouts or promote
    model versions. One advisory request at most, zero on stale evidence.
    """
    def fallback(reason, record=None):
        return dict(try_speed=[True] * len(rows), reason=reason, record=record)

    try:
        if not (assessment and assessment["schema"] == SCHEMA
                and ev.digest(assessment) == expected and assessment["profile"] == profile
                and assessment["template"] == ev.digest(prompts.keyed([]))
                and assessment["guides"] == ev.digest(guides)):
            return fallback("needs_reassessment")
        arm = assessment["advisory"]
        if (arm not in ARMS or assessment["reasons"] or assessment["historical"] is not False
                or assessment["pinned"] is not True or len(rows) != assessment["batch_size"]
                or assessment["instruction_sha256"][arm] != sha256(instruction(guides, arm).encode()).hexdigest()):
            return fallback("keep_existing")
        history._independent(assessment["checked"] + _validate(rows))
        record = trial(rows, arm, profile=profile, guides=guides, invoke=invoke)
        if not record["ok"]:
            return fallback("unavailable", record)
        return dict(try_speed=[x == "S" for x in record["choices"]], reason=arm, record=record)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
        return fallback("unusable_evidence")


def route(rows, options, *, inference_budget_s, **adviser):
    """Wrap R32 proposals. Apply advice only to eligible, unpurchased probes.

    The host must supply a transport with an external timeout no larger than
    inference_budget_s. Debit elapsed time even on failure, then ask the host
    planner again. Never add an action or discard already-purchased evidence.
    """
    ev.check(len(rows) == len(options) and ev.number(inference_budget_s) and inference_budget_s >= 0,
             "invalid batch budget")
    plans = [timing.propose(t, **opt) for t, opt in zip(rows, options)]
    eligible = [i for i, p in enumerate(plans) if p["reason"] == "needs_paired_check"]
    if not eligible or not inference_budget_s:
        return dict(plans=plans, advised=[], reason="no_authorized_batch", record=None, charged_s=0.)
    # This batch waits synchronously. Every scheduled action, including light
    # and previously screened probes, must survive the entire inference budget.
    if any(p["action"] and opt["budget"] < p["reserve_s"] + inference_budget_s
           for p, opt in zip(plans, options)):
        return dict(plans=plans, advised=[], reason="preserve_batch_budget", record=None, charged_s=0.)
    start = monotonic()
    decision = serve([rows[i] for i in eligible], **adviser)
    spent = monotonic() - start if decision["record"] else 0.
    if spent:
        plans = [timing.propose(t, **dict(opt, budget=max(0., opt["budget"] - spent)))
                 for t, opt in zip(rows, options)]
        if spent > inference_budget_s:
            decision["reason"] = "inference_timeout"
        else:
            for i, buy in zip(eligible, decision["try_speed"]):
                if not buy and plans[i]["reason"] == "needs_paired_check":
                    plans[i] = dict(plans[i], action=None, recipe=None, retain_upper_metal=False,
                                    reserve_s=0, reason="defer_optional_speed")
    return dict(plans=plans, advised=eligible if spent else [], charged_s=spent,
                reason=decision["reason"], record=decision["record"])
