"""Versioned off-line proposals for instructions, recipe routing and bounded ECOs.

Only the host can supply measurements, an expected revision and the model
identity. No proposal is executed or promoted. The archive reader authenticates
all measurements before replay. A draft can earn further review, never a vote
for deployment. Reusing its validation set creates a new untested draft.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from itertools import combinations
import json
from math import fsum
from pathlib import Path
import re

from . import (harness_editor31 as editor, harness_evolution as evolution,
               harness_forge as forge, harness_study31 as previous,
               harness_study32 as current, rsi_evidence as ev)

SCHEMA = "r2g-offline-evolution-33-v1"
MIN_SUPPORT = 3
FEATURES = {"cells", "nets", "drc", "endpoints", "wns_fraction", "placement_fraction",
            "cts_fraction", "mean_slack_fraction"}


def _source(t):
    item = t["item"]
    origin = ev.Origin.from_case(dict(top=t["top"], source_sha256=t["files"]))
    return dict(case=item["id"], family=sha256(item["family"].casefold().encode()).hexdigest(),
                origin=origin.as_record())


def _valid_source(source):
    ev.check(type(source) is dict and set(source) == {"case", "family", "origin"}
             and type(source["case"]) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", source["case"])
             and type(source["family"]) is str and ev.HEX.fullmatch(source["family"]),
             "missing family or case")
    o = ev.Origin.read(source["origin"])
    ev.check(o.top and o.files, "missing top or RTL fingerprint")


def _independent(sources):
    ev.check(type(sources) is list and sources, "empty source set")
    for src in sources:
        _valid_source(src)
    ev.check(not any(evolution.overlaps(a, b) for a, b in combinations(sources, 2)),
             "related development sources")


def _compile(layer, payload, training):
    """Allow only numeric examples, one threshold, or a bounded host grammar."""
    if layer == "guide":
        ev.check(type(payload) is list and len(payload) == len(training), "unbound examples")
        text = "Previous independent designs. Each row is followed by whether trying speed met the early criteria (Y/N).\n"
        for entry in payload:
            ev.check(type(entry) is dict and set(entry) == {"features", "eligible"}
                     and type(entry["features"]) is list and len(entry["features"]) == 10
                     and all(ev.number(x) for x in entry["features"])
                     and type(entry["eligible"]) is bool, "invalid instruction example")
            text += str(entry["features"]) + (" Y\n" if entry["eligible"] else " N\n")
        # This exact block was added to the prompts. No test rows in the guide.
        return {"SKILL.md": text}
    if layer == "recipe":
        ev.check(type(payload) is dict and set(payload) == {"feature", "op", "value", "training", "examples"}
                 and type(payload["feature"]) is str and payload["feature"] in FEATURES and payload["op"] in ("gt", "le")
                 and ev.number(payload["value"])
                 and payload["training"] == [t["case"] for t in training]
                 and type(payload["examples"]) is list and all(type(x) is str for x in payload["examples"])
                 and len(set(payload["examples"])) == len(payload["examples"]) >= MIN_SUPPORT
                 and set(payload["examples"]) <= set(payload["training"]), "invalid routing exception")
        recipe = dict(stage="2_1_floorplan", platform="asap7", action="suggest_skip_speed",
                      approval_required=True, condition=payload)
        return {"Recipe.json": json.dumps(recipe, sort_keys=True, indent=2, allow_nan=False) + "\n"}
    ev.check(layer == "script" and type(payload) is dict and payload and set(payload) <= editor.LABELS,
             "invalid script conditions")
    return {label + ".tcl": forge.tcl(program) for label, program in sorted(payload.items())}


def propose(layer, payload, training, *, scope, model, parent):
    """Build a draft. Parent is the preceding revision digest, including a rejected parent."""
    _independent(training)
    ev.check(all(type(v) is str and ev.HEX.fullmatch(v) for v in (scope, parent))
             and type(model) is str and 0 < len(model) <= 192, "missing model, parent or scope")
    body = deepcopy(dict(schema=SCHEMA, layer=layer, training=training, scope=scope,
                         model=model, parent=parent, payload=payload,
                         files=_compile(layer, payload, training), promotion_authorized=False))
    return dict(body, version=ev.digest(body))


def verify(draft, expected):
    restored = propose(draft["layer"], draft["payload"], draft["training"], scope=draft["scope"],
                       model=draft["model"], parent=draft["parent"])
    ev.check(restored == draft and restored["version"] == expected, "changed draft or lineage")


class Review:
    """A single version and one fixed reference. All comparisons are paid pairs.

    Keep the reference on any loss, unpinned identity, changed model or scope.
    A new identity starts from zero verified votes. Both the ordinary marginal
    cost and the extra cost of obtaining discovery examples are reported.
    """
    def __init__(self, draft, *, expected, reference, training_s, reference_s=0., proposal_s=0.):
        verify(draft, expected)
        ev.check(type(reference) is str and ev.HEX.fullmatch(reference)
                 and all(ev.number(x) and x >= 0 for x in (training_s, reference_s, proposal_s)),
                 "missing comparison cost or reference")
        self._draft = deepcopy(draft)
        self._reference = reference
        self._training_s = training_s
        self._reference_s = reference_s
        self._proposal_s = proposal_s
        self._pairs = []

    def record(self, source, *, model, scope, receipt, old, new, seconds_old, seconds_new,
               hazards=(), condition=None):
        """Host-side only. old and new are protected scores or binary early opportunities."""
        _valid_source(source)
        ev.check(model == self._draft["model"] and scope == self._draft["scope"],
                 "model or measurement scope changed")
        if self._draft["layer"] == "script":
            ev.check(type(condition) is str and condition in self._draft["payload"], "unmeasured condition")
        else:
            ev.check(condition is None, "wrong comparison layer")
        ev.check(not any(evolution.overlaps(source, x) for x in self._draft["training"])
                 and not any(evolution.overlaps(source, p["source"]) or receipt == p["receipt"]
                             for p in self._pairs), "recycled evidence")
        ev.check(type(receipt) is str and ev.HEX.fullmatch(receipt)
                 and all(ev.number(n) and 0 <= n <= 1 for n in (old, new))
                 and all(ev.number(n) and n >= 0 for n in (seconds_old, seconds_new))
                 and (seconds_new or seconds_old or old == new == 0)
                 and type(hazards) in (tuple, list) and all(type(v) is str for v in hazards),
                 "invalid comparison")
        ev.check((not old or seconds_old) and (not new or seconds_new), "unpaid gain")
        if self._draft["layer"] != "script":
            ev.check(old in (0, 1) and new in (0, 1), "early result must be binary")
        self._pairs.append(dict(source=deepcopy(source), receipt=receipt, old=old, new=new,
                                seconds_old=seconds_old, seconds_new=seconds_new, hazards=list(hazards), condition=condition))

    def verdict(self, *, model, scope):
        pairs = self._pairs
        draft = self._draft
        losses = [v["source"]["case"] for v in pairs if v["old"] > v["new"]]
        hazards = {v["source"]["case"]: v["hazards"] for v in pairs if v["hazards"]}
        wins = [v["source"]["case"] for v in pairs if v["new"] > v["old"] and not v["hazards"]]
        old_s = self._reference_s + fsum(v["seconds_old"] for v in pairs)
        new_s = self._proposal_s + fsum(v["seconds_new"] for v in pairs)
        net = old_s - new_s - self._training_s
        reasons = []
        changed = scope != draft["scope"] or model != draft["model"]
        if changed:
            reasons.append("revalidate_model_or_scope")
        if draft["layer"] != "recipe" and not re.fullmatch(r"[^@]+@[0-9a-f]{64}", draft["model"]):
            reasons.append("unversioned_model")
        if losses:
            reasons.append("lost_opportunity")
        if hazards:
            reasons.append("unsafe_or_failed")
        if len(pairs) < MIN_SUPPORT or not any(v["old"] or v["new"] for v in pairs):
            reasons.append("insufficient_support")
        if draft["layer"] == "script" and any(
            sum(v["condition"] == tag for v in pairs) < MIN_SUPPORT for tag in draft["payload"]
        ):
            reasons.append("sparse_script_coverage")
        if net < 0 or (net == 0 and not wins):
            reasons.append("cost_not_recovered")
        status = ("revalidate" if changed else "withdrawn" if losses or hazards else
                  "defer" if reasons else "review")
        return dict(status=status, reasons=reasons, scope=draft["scope"], model=draft["model"],
                    version=draft["version"], reference=self._reference, selected=self._reference,
                    lost=losses, ahead=wins, hazards=deepcopy(hazards), pairs=deepcopy(pairs),
                    cost=dict(reference_s=old_s, proposal_s=new_s, training_s=self._training_s,
                              marginal_saved_s=old_s-new_s, net_if_buying_examples_s=net),
                    verified_votes=len(pairs) if status == "review" else 0,
                    unit="protected_score" if draft["layer"] == "script" else "early_opportunity",
                    promotion_authorized=False)


def trial_budget(draft, *, expected, model, scope, pool, budget_s, per_pair_s,
                 learning_s, max_saving_s):
    """Before testing a proposed cost reduction, reserve paired evaluations.

    All costs are supplied by the host. max_saving_s bounds savings per
    *future* design. Never count validation pairs as deployment savings.
    This feasibility test cannot approve the draft or execute the plan.
    """
    verify(draft, expected)
    ev.check(type(pool) is list and ev.number(per_pair_s) and per_pair_s > 0
             and all(ev.number(x) and x >= 0 for x in (budget_s, learning_s, max_saving_s)),
             "missing cost bound")
    _independent(draft["training"] + pool)
    minimum = MIN_SUPPORT * (len(draft["payload"]) if draft["layer"] == "script" else 1)
    reserve = minimum * per_pair_s
    achievable = max(0, len(pool)-minimum) * max_saving_s
    reasons = []
    if model != draft["model"] or scope != draft["scope"]:
        reasons.append("model_or_scope")
    if len(pool) < minimum:
        reasons.append("too_few_families")
    if budget_s < reserve + learning_s:
        reasons.append("budget")
    if achievable <= reserve + learning_s:
        reasons.append("no_payback")
    return dict(feasible=not reasons, reasons=reasons, reserve_s=reserve, learning_s=learning_s,
                optimistic_s=achievable, minimum_pairs=minimum, promotion_authorized=False)


def _examples(items, table):
    return [dict(features=current.prompt.features(t), eligible=table[t["item"]["id"]]["eligible"])
            for t in items]


def _routing(panel, early, records):
    """Pair the same 16 inputs with and without history. Never count an early success as closure."""
    table = current.pairs(panel, early)
    replay = current.models(panel, table, early, records)
    train = [t for i, t in enumerate(panel) if i % 4 < 2]
    test = [t for i, t in enumerate(panel) if i % 4 >= 2]
    training = [_source(t) for t in train]
    scope = ev.digest([current.SCREEN, current.prompt.keyed([]), "floorplan-only"])
    feedback = {int(k): v for k, v in records["feedback"].items()}
    guide = _examples(train, table)
    out = {}
    for name in ("codex", "deepseek", "rule"):
        if name == "rule":
            layer, model, payload = "recipe", "threshold", replay["rule"]
            base, trial = replay["arms"]["all"], replay["arms"]["learned_rule"]
            reference = ev.digest([scope, "always_try"])
        else:
            layer, model, payload = "guide", records[name+"-learned"]["model"], guide
            base, trial = [replay["arms"][name+"_"+kind] for kind in ("blind", "learned")]
            ev.check(records[name+"-blind"]["model"] == model, "incompatible base model")
            reference = ev.digest([scope, model, "no_feedback"])
        draft = propose(layer, payload, training, scope=scope, model=model, parent=reference)
        if layer == "guide":
            blind, learned = current.prompt.keyed(test), current.prompt.keyed(panel, feedback)
            block = draft["files"]["SKILL.md"]
            ev.check(learned.count(block) == 1 and learned.replace(block, "") == blind,
                     "guide changed more than the example block")
        review = Review(draft, expected=draft["version"], reference=reference,
                        training_s=replay["discovery_speed_s"],
                        reference_s=base["inference_s"], proposal_s=trial["inference_s"])
        ev.check(len(base["log"]) == len(trial["log"]) == len(test), "missing validation pair")
        for t, before, after in zip(test, base["log"], trial["log"]):
            case = t["item"]["id"]
            ev.check(case == before["case"] == after["case"] and before["eligible"] == after["eligible"],
                     "different test row")
            review.record(_source(t), model=model, scope=scope, receipt=ev.digest([early[case+"/area"], early[case+"/speed"]]),
                          old=int(before["buy"] and before["eligible"]),
                          new=int(after["buy"] and after["eligible"]),
                          seconds_old=before["speed_s"] if before["buy"] else 0.,
                          seconds_new=after["speed_s"] if after["buy"] else 0.)
        result = review.verdict(model=model, scope=scope)
        # Independent of the incremental comparison, preserve every known opportunity.
        out[name] = dict(draft=draft, review=result, missed_vs_all=trial["missed"],
                         reference_missed_vs_all=base["missed"], reference_found=base["found"],
                         candidate_found=trial["found"], available=trial["eligible"])
    # Only now can the validation cohort enter a *different*, untested version.
    seen = train + test
    fit = current.policy.fit([(t, table[t["item"]["id"]]) for t in seen])
    children = {}
    for name, row in out.items():
        prior = row["draft"]
        payload = fit if name == "rule" else _examples(seen, table)
        if payload is not None:
            child = propose(prior["layer"], payload, [_source(t) for t in seen],
                            scope=scope, model=prior["model"], parent=prior["version"])
            children[name] = dict(draft=child, verified_votes=0, status="needs_new_sources")
    return dict(guide={n:out[n] for n in ("codex","deepseek")}, recipe=out["rule"],
                next_drafts=children, discovery_speed_s=replay["discovery_speed_s"],
                speed_s=fsum(r["seconds"] for r in early.values() if r["arm"] == "speed"),
                area_s=fsum(r["seconds"] for r in early.values() if r["arm"] == "area"),
                all_model_s=replay["model_total_s"], retired_s=replay["retired_s"])


def script_successor(draft, review, *, expected, tried):
    """Turn repeated timing regressions into one simpler bounded, untested ECO.

    Never infer that a timeout is a timing counterexample. Remove auxiliary
    power and buffer operations before varying only the setup coverage.
    """
    verify(draft, expected)
    ev.check(draft["layer"] == "script" and review._draft["version"] == expected,
             "unrelated review")
    result = review.verdict(model=draft["model"], scope=draft["scope"])
    tried = {ev.digest(forge.validate(p)) for p in tried}
    tried.add(ev.digest(previous.growth.LIGHT))
    tried.update(ev.digest(p) for p in draft["payload"].values())
    next_program = next((p for n in (100, 75, 25)
                         if ev.digest(p := forge.build([["setup", 1, n]])) not in tried), None)
    if next_program is None:
        return None
    programs = {}
    for label, program in draft["payload"].items():
        failures = [p for p in result["pairs"] if p["condition"] == label and
                    set(p["hazards"]).intersection(("setup_wns", "setup_tns"))]
        if len(failures) >= 2 and any(step[0] in ("power","buffer") for step in program["steps"]):
            programs[label] = next_program
    if not programs:
        return None
    sources = draft["training"] + [p["source"] for p in result["pairs"]]
    return propose("script", programs, sources, scope=draft["scope"],
                   model=draft["model"], parent=expected)


def _scripts(root):
    """Replay only purchased one-to-one comparisons. Charge timeout and setup in full."""
    rows = previous.audit(root, root/"physical", compact=True)
    ledger, batches, edits = previous.train(root)
    projects, _ = previous.cohort(root)
    training = [r["source"] for r in ledger.rows]
    reference = ev.digest([ledger.scope, previous.growth.LIGHT])
    training_s = fsum(r["seconds"] for r in ledger.rows)
    out = {}
    for size, (model, batch, _) in batches.items():
        programs = {key:edit["program"] for key, edit in edits[size].items() if type(edit["condition"]) is str}
        draft = propose("script", programs, training, scope=ledger.scope, model=model, parent=reference)
        inference = batch["setup_s"] + fsum(a["seconds"] for a in batch["answers"].values())
        review = Review(draft, expected=draft["version"], reference=reference,
                        training_s=training_s, proposal_s=inference)
        counts = {k:0 for k in programs}
        for c, p in projects.items():
            ctrl = rows[c+"/control"]
            label = previous.cond.symptom(p, ctrl)
            ref = rows.get(c+"/light")
            if not ref or label not in programs:
                continue
            trial = rows[c+"/"+previous.MODELS[size]]
            ev.check(trial["program"] == programs[label] and ref["program"] == previous.growth.LIGHT
                     and p["scope"] == ledger.scope, "substituted comparison")
            old, new = (previous._arm(p,ctrl,r) for r in (ref, trial))
            comparison = previous._vs_light(p,ctrl,ref,trial)
            risks = [k for k in comparison["risks"] if k != "no_gain"]
            review.record(previous.lab.source(p), model=model, scope=ledger.scope, condition=label,
                          receipt=ev.digest([ref["receipt"],trial["receipt"]]),
                          old=old["score"], new=new["score"], seconds_old=ref["seconds"],
                          seconds_new=trial["seconds"], hazards=risks)
            counts[label] += 1
        result = review.verdict(model=model, scope=ledger.scope)
        child = script_successor(draft, review, expected=draft["version"],
                                 tried=[v["program"] for v in rows.values() if v.get("program")])
        pending = dict(draft=child, verified_votes=0, status="needs_new_sources",
                       generator="bounded_setup_only") if child else None
        out[size] = dict(draft=draft, review=result, paired_per_condition=counts, next_draft=pending,
                         untested=[k for k, n in counts.items() if not n], tokens=batch["tokens"])
    return out


def study(root32):
    """Deterministic, read-only development replay. No EDA, LLM or publication."""
    root = Path(root32)
    (early, records, primary), _, _, extra = current.sealed(root)
    panel = current.cohort(root)
    routed = _routing(panel, early, records)
    table = current.pairs(panel, early)
    confirmed = current.full(root, panel, table, early, primary)
    confirmed.update(current.full(root, panel, table, early, extra, real=True))
    for item in [*routed["guide"].values(), routed["recipe"]]:
        # Post-route results only annotate already fixed decisions. Missing outcomes
        # cannot be used as evidence that a skipped trial would have failed.
        missed = item["missed_vs_all"]
        item["missed_confirmed_improvements"] = [c for c in missed if confirmed.get(c, {}).get("accepted")]
        item["missing_signoff"] = [c for c in missed if not confirmed.get(c, {}).get("ok")]
    scripts = _scripts(root/"R31")
    # Different editors can suggest byte-identical scripts. Deduplicate the
    # prospective physical acquisition without pooling statistical support.
    unique = {}
    for size, entry in scripts.items():
        if entry["next_draft"]:
            draft = entry["next_draft"]["draft"]
            key = ev.digest([draft["scope"], draft["files"]])
            unique.setdefault(key, []).append(size)
    return dict(schema=SCHEMA, **routed, scripts=scripts, replay=True,
                pending_script_groups=unique,
                promotion_authorized=False, live_writes=0,
                cost_scope="Paired incremental seconds per alternative. Shared trials count once per comparison. "
                           "Do not sum counterfactual alternatives. Acquisition and common upstream work excluded.")
