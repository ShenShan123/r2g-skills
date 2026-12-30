"""Provider-neutral challengers for the development queue.

One opt-in, tool-free proposal from past measurements. Replaying a candidate
never calls a model. It can only change ordering, never the repair, caps,
grading, evidence or EDA arguments. Hashes bind inputs, not provider identity.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from time import monotonic

from . import harness_evolution as he, harness_workspace as ws, harness_replay as hr
from . import rsi_evidence as ev
from .harness_dispatch import Dispatch

MAX_OUTPUT = 2048
MAX_TOTAL = 16384
ENTRY = ("cells","markers","endpoints","setup_ps")
SYSTEM = """Propose a conservative scheduling program using only the supplied training evidence.
We maximize total delivered repair score at a fixed time budget. A second attempt is
never cancelled. It can be queued behind other projects when it is unlikely to add
value, but this risks missing an improvement near the deadline. A positive gain
means that the second attempt beat the incumbent. Never defer such a training row.
Group codes bind process, build, baseline symptom, first action, parent and next action.
Return one JSON object with keys scheduler, rules, and optionally first. To reorder arrivals
using baseline observations only, first may have a scope (integer from entry_groups)
and weights (one signed integer -1000..1000 per entry feature in column order).
Projects in that scope are sorted by decreasing dot product. Unmatched slots are
preserved. Entry markers are DRC counts, endpoints are failing Setup endpoints, setup_ps
is magnitude of total negative Setup slack. Arrival order breaks scheduler ties.
Use serial or round_robin for direct order control. A scheduler is one of serial
(project order), round_robin (all first slots), small_first (all first slots, sorted
by size), fixed (prior gain per second), adaptive (update from observed costs and gains).
Each rule is an object with keys group (integer group code), when (list of triples
[field, operator, integer threshold]), focus. Propose up to four rules, first matching
rule wins. A rule requests deferral plus a diagnostic focus from hold, setup, drc,
repeat. Conditions within a rule are AND, zero to three tests, an integer threshold,
operators <= or >. Use only the given fields. score_bp is the first score times 10000
rounded to integer. At least three observed matches per rule. Abstain with {"scheduler":"serial","rules":[]}.
No free text or tool calls."""


def entry_groups(obj):
    groups={}
    for r in obj.rows:
        if r.get("initial",{}).get("entry"):
            groups.setdefault(r["scope"],[]).append(r["initial"])
    return {k:group for k,group in sorted(groups.items()) if len(group)>=he.DISCOVERY}


_PACKET_CHARS = 12000  # Compact JSON payload only. Actual usage is checked independently.


def _representatives(rows, outcome):
    """Balance improvements, misses and invalid results. Spread each across measured costs."""
    buckets = {}
    for r in rows:
        score = r[outcome]
        buckets.setdefault(None if score is None else score > 0, []).append(r)
    # Visit the median, then both quartiles, etc. Rare outcomes get a slot
    # before the second example from any common outcome.
    pending = []
    for bucket in buckets.values():
        bucket.sort(key=lambda r:r["seconds"])
        pending.append((bucket, [(0,len(bucket))]))
    for _ in range(max(map(len,buckets.values()))):
        for bucket, spans in pending:
            if spans:
                lo, hi = spans.pop(0)
                mid = (lo + hi) // 2
                yield bucket[mid]
                spans.extend((a,b) for a,b in ((lo,mid),(mid+1,hi)) if a < b)


def _priority(groups, recent, scope):
    """Alternate recency with support, taking one group per build before extras."""
    newest = sorted(groups, key=recent.get, reverse=True)
    largest = sorted(newest, key=lambda k:len(groups[k]), reverse=True)
    depths, counts = {}, {}
    for key in dict.fromkeys(k for pair in zip(newest,largest) for k in pair):
        build = scope(key)
        depths[key] = counts.get(build,0)
        counts[build] = depths[key]+1
    return sorted(depths,key=depths.get)


def _entry_vector(r):
    values = [r["entry"][k] for k in ENTRY]
    ev.check(all(type(x) is int and x>=0 for x in values), "invalid entry feature")
    return [*values,r["score"],round(r["seconds"],2),list(r["alerts"])]


def _second_vector(r):
    return [*(r["features"][k] for k in he.FEATURES),round(r["seconds"],2),r["gain"],list(r["risks"])]


def _packet(obj):
    """Return the wire data and both private code maps from the same selection."""
    from itertools import islice, zip_longest
    pairs = {k:v for k,v in obj.by_key.items() if len(v)>=he.DISCOVERY}
    entries = entry_groups(obj)
    data = dict(columns=[*he.FEATURES,"second_seconds","gain","risks"],groups=[],
                entry_columns=[*ENTRY,"first_score","first_seconds","regressions"],entry_groups=[])
    keys, scopes, refill = [], [], []
    compact = (len(pairs)>8 or len(entries)>4 or sum(map(len,pairs.values()))+sum(map(len,entries.values()))>64 or
               any(len(v)>24 for v in pairs.values()) or any(len(v)>32 for v in entries.values()))
    if compact:
        data["sampling"] = dict(available_groups=len(pairs),available_scopes=len(entries),
            method="Outcome-balanced examples. Counts cover all rows. Unshown gains still veto deferral.")
        order = _priority(pairs, {r["key"]:i for i,r in enumerate(obj.rows)}, lambda k:pairs[k][0]["scope"])
        initial = _priority(entries, {r["scope"]:i for i,r in enumerate(obj.rows)}, lambda k:k)
    else:
        # Preserve the original wire format for small, fully visible workspaces.
        order, initial = sorted(pairs), list(entries)

    def size(value):
        return len(json.dumps(value, separators=(",",":"), allow_nan=False))

    left = _PACKET_CHARS - size(data)
    for pair in zip_longest(order, initial):
        for early, key in enumerate(pair):
            if key is None:
                continue
            if early:
                rows, codes, group = entries[key], scopes, data["entry_groups"]
                card = dict(scope=len(codes))
                outcome, vector = "score", _entry_vector
            else:
                rows, codes, group = pairs[key], keys, data["groups"]
                first = rows[0]
                card = dict(group=len(codes),first=first["first"],next=first["second"],
                            parent="first" if first["child"] else "baseline",history_size=len(rows))
                outcome, vector = "gain", _second_vector
            if compact:
                card.update(history_size=len(rows),improved=sum((r[outcome] or 0)>0 for r in rows))
                chosen = _representatives(rows,outcome)
            else:
                chosen = iter(rows if early else sorted(rows,key=lambda r:(-r["gain"],-r["seconds"])))
            selected = map(vector,chosen)
            card["observations"] = list(islice(selected,he.DISCOVERY))
            cost = size(card) + bool(group)
            if cost <= left:
                left -= cost
                codes.append(key)
                group.append(card)
                refill.append((card["observations"],selected))
    # Round-robin refill so that a long-lived group cannot use the entire
    # context. Only serialized fields count against the model's input size.
    while refill:
        active = []
        for observations, selected in refill:
            example = next(selected,None)
            if example is not None:
                cost = size(example)+1
                if cost <= left:
                    left -= cost
                    observations.append(example)
                    active.append((observations,selected))
        refill = active
    return data, keys, scopes


def packet(obj):
    data, keys, _ = _packet(obj)
    return data, keys


def _unique(pairs):
    obj = dict(pairs)
    ev.check(len(obj)==len(pairs),"duplicate response field")
    return obj


def compile_rules(obj, proposal):
    """Check proposed behavior, including donors not shown to the model."""
    _, keys, scopes = _packet(obj)
    ev.check(isinstance(proposal,dict) and set(proposal) in ({"scheduler","rules"},{"scheduler","rules","first"})
             and proposal["scheduler"] in Dispatch.modes
             and type(proposal["rules"]) is list and len(proposal["rules"])<=4,"invalid program")
    compiled, used = [], set()
    if "first" in proposal:
        f=proposal["first"]
        ev.check(isinstance(f,dict) and set(f)=={"scope","weights"} and type(f["scope"]) is int
                 and 0<=f["scope"]<len(scopes) and isinstance(f["weights"],list)
                 and len(f["weights"])==len(ENTRY)
                 and all(type(w) is int and abs(w)<=1000 for w in f["weights"])
                 and any(f["weights"]), "invalid initial priority")
        compiled.append(dict(entry_scope=scopes[f["scope"]],weights=f["weights"]))
    for rule in proposal["rules"]:
        ev.check(isinstance(rule,dict) and set(rule)=={"group","when","focus"},"unexpected model field")
        group, tests = rule["group"],rule["when"]
        ev.check(type(group) is int and 0<=group<len(keys) and rule["focus"] in he.QUESTIONS
                 and isinstance(tests,list) and len(tests)<=3,"unknown scope, focus or predicate")
        for t in tests:
            ev.check(isinstance(t,list) and len(t)==3 and t[0] in he.FEATURES and t[1] in ("<=",">")
                     and type(t[2]) is int and 0<=t[2]<=10**8,"invalid decision feature")
        key = keys[group]
        rows = [r for r in obj.by_key[key] if r["case"] not in used and he.matches(tests,r["features"])]
        ev.check(len(rows)>=he.DISCOVERY and not any(r["gain"] for r in rows),
                 "insufficient support or historical counterexample")
        ev.check(any(rule["focus"] in r["risks"] for r in rows),"unsupported diagnostic focus")
        used.update(r["case"] for r in rows)
        compiled.append(dict(key=key,tests=tests,focus=rule["focus"],support=len(rows)))
    return compiled


def propose(obj, version, adapter, model):
    """One billed proposal at most, no model tools or retries at this layer."""
    payload,_ = packet(obj)
    ev.check((payload["groups"] or payload["entry_groups"]) and ev.HEX.fullmatch(version),"insufficient history")
    prompt = json.dumps(payload,separators=(",",":"),sort_keys=True,allow_nan=False)
    ev.check(len(prompt)<=24000,"prompt too large")
    result = dict(schema="r2g-model-proposal-1", version=version, model=model, status="abstain",
                  prompt=ev.digest([SYSTEM,prompt]), token_limit=MAX_TOTAL, max_output=MAX_OUTPUT,
                  total_tokens=None,calls=1,promotion_authorized=False)
    begin = monotonic()
    text, usage, done = "", None, False
    try:
        for event in adapter.stream([dict(role="user",content=prompt)], [], SYSTEM):
            ev.check(not done,"data after completion")
            if event["type"]=="text":
                text += event["delta"]
                ev.check(len(text)<=12000,"oversized response")
            elif event["type"]=="thinking":
                # Private reasoning never enters proposals, transcripts or RKB.
                continue
            elif event["type"]=="usage":
                ev.check(usage is None,"ambiguous usage")
                usage=event
                n=event.get("total_tokens")
                if type(n) is int and n>0:
                    result["total_tokens"]=n
            elif event["type"]=="done":
                ev.check(event.get("stop_reason") in ("stop","end_turn","completed"),"incomplete response")
                done=True
            else:
                raise ValueError("tool or provider error")
        ev.check(done and usage and usage.get("usage_reported") and usage.get("stream_complete")
                 and (usage.get("output_tokens") is None or
                      type(usage["output_tokens"]) is int and 0<=usage["output_tokens"]<=MAX_OUTPUT)
                 and result["total_tokens"] and result["total_tokens"]<=MAX_TOTAL,
                 "incomplete or over-budget usage")
        proposal=json.loads(text,object_pairs_hook=_unique)
        compiled=compile_rules(obj,proposal)
        result.update(status="challenger" if compiled else "abstain",proposal=proposal,compiled=compiled)
    except Exception as exc:
        # Never write the raw response, transport exception, endpoint or API key.
        result["failure"]=type(exc).__name__
    result["seconds"]=round(monotonic()-begin,6)
    return dict(result,digest=ev.digest(result))


def evaluator(obj,version,record):
    """Recompile under the same observation ledger. Never trust supplied code."""
    payload,_=packet(obj)
    prompt=json.dumps(payload,separators=(",",":"),sort_keys=True,allow_nan=False)
    ev.check(isinstance(record,dict) and "proposal" in record and "compiled" in record
             and "failure" not in record and record.get("promotion_authorized") is False
             and isinstance(version,str) and ev.HEX.fullmatch(version)
             and record.get("schema")=="r2g-model-proposal-1" and record.get("version")==version
             and record.get("prompt")==ev.digest([SYSTEM,prompt]) and record.get("status")=="challenger"
             and isinstance(record.get("model"),str)
             and re.fullmatch(r"[A-Za-z0-9:/_.-]{1,386}",record["model"])
             and ev.number(record.get("seconds")) and record["seconds"]>=0
             and all(type(record.get(k)) is int and record[k]==v for k,v in
                     (("calls",1),("token_limit",MAX_TOTAL),("max_output",MAX_OUTPUT)))
             and type(record.get("total_tokens")) is int and 0<record["total_tokens"]<=MAX_TOTAL
             and record.get("digest")==ev.digest({k:v for k,v in record.items() if k!="digest"}),
             "unmatched model challenger")
    rules=compile_rules(obj,record["proposal"])
    # JSON numbers and booleans are distinct even though Python compares 1 == True.
    ev.check(rules and ev.digest(rules)==ev.digest(record["compiled"]),"changed model program")

    transitions = [rule for rule in rules if "key" in rule]

    def evaluate(prefix, *, trace=False):
        fp=he.fingerprint(prefix)
        if not fp:
            return None
        key, features=fp
        target=dict(case=prefix["case"],family=prefix["family_hash"],origin=prefix["origin"])
        origin=ev.Origin.read(target["origin"])
        if not origin.files or not origin.top or obj.related(target):
            return None
        for index, rule in enumerate(transitions):
            if rule["key"]==key and he.matches(rule["tests"],features):
                result = dict(order="defer", focus=rule["focus"])
                if trace:
                    result.update(rule=index, expected_key=key)
                return result
        return None
    return evaluate


def arrange(compiled, projects):
    """Stable ordering on signed entry features. Nothing from a later slot is read."""
    first=next((r for r in compiled if "entry_scope" in r),None)
    ordered=list(projects)
    if not first:
        return ordered
    indices=[i for i,p in enumerate(ordered) if p["scope"]==first["entry_scope"]]
    def rank(i):
        p=projects[i]
        vector=he.entry_features(p["baseline"]["metrics"],p["cells"])
        return -sum(w*vector[k] for k,w in zip(ENTRY,first["weights"]))
    for target,source in zip(indices, sorted(indices,key=rank)):
        ordered[target]=projects[source]
    return ordered


def _independent_panel(obj, projects, split):
    """The API also accepts in-memory traces. Check the entire panel, not only
    each row against the old ledger. The sealed archive loader remains responsible
    for verifying the measurements and deriving the aliases in the first place.
    """
    from hashlib import sha256
    from .rsi_acquisition import _identities

    reserved = ev.reserved_families(split, include_train=True)
    families = reserved | obj.families
    cases, seals = set(obj.by_case), set(obj.seals)
    tops, files, folders = set(obj.tops), set(obj.files), set(obj.folders)
    ev.check(reserved.isdisjoint(obj.families | folders), "reserved development history")
    scopes = set()
    for p in projects:
        ev.check(isinstance(p, dict) and p.get("aliases") == [] and p.get("abnormal") == []
                 and isinstance(p.get("case"), str) and re.fullmatch(r"C[0-9]{5}", p["case"])
                 and isinstance(p.get("identities"), (list, tuple)) and p["identities"]
                 and all(isinstance(x, str) and ev.HEX.fullmatch(x)
                         for x in [p.get("scope"), p.get("family_hash"), p.get("receipt"), *p["identities"]]),
                 "invalid challenge metadata")
        try:
            source = ev.Origin.read(p.get("origin"))
        except TypeError as exc:
            raise ValueError("invalid challenge source") from exc
        identities = {p["family_hash"]}
        if "family" in p:
            family = p["family"]
            ev.check(isinstance(family, str) and family.strip()
                     and sha256(family.encode()).hexdigest() == p["family_hash"], "unbound challenge family")
            identities.update(_identities(family))
        signatures = {p["receipt"], *p["identities"]}
        # An archive has GDS and report hashes on every ordinary slot.
        # When available, these must be covered by the identity manifest too.
        ev.check(isinstance(p.get("baseline"), dict) and isinstance(p.get("slots"), list)
                 and len(p["slots"]) <= 2, "invalid challenge branches")
        for obs in [p["baseline"], *p["slots"]]:
            ev.check(isinstance(obs, dict) and obs.get("passed") is True and obs.get("control") is False
                     and obs.get("abnormal", []) == [] and isinstance(obs.get("metrics"), dict)
                     and all(obs[k] in p["identities"] for k in ("report", "gds") if k in obs),
                     "unverified challenge branch")
            ev.metrics(obs["metrics"])
            score = ev.grade(p["baseline"]["metrics"], obs["metrics"])
            ev.check("score" in obs and obs["score"] == score and obs.get("valid") is (score is not None),
                     "unverified challenge score")
        for index, obs in enumerate(p["slots"]):
            first = p["slots"][0]
            if obs.get("parent") == p["baseline"]["run"]:
                inherited = []
            else:
                ev.check(index == 1 and obs.get("parent") == first["run"], "invalid follow-up parent")
                inherited = first["recipes"]
            ev.action(obs.get("recipes"))
            effective = inherited + obs["recipes"]
            ev.check(obs.get("effective_recipes", effective) == effective, "invalid effective recipes")
        ev.check(source.files and source.top and p["case"] not in cases
                 and source.top not in tops and files.isdisjoint(source.files)
                 and families.isdisjoint(source.folders) and identities.isdisjoint(families)
                 and identities.isdisjoint(folders) and seals.isdisjoint(signatures)
                 and len(signatures) == len(p["identities"])+1, "not an independent challenge")
        scopes.add(p["scope"])
        cases.add(p["case"])
        tops.add(source.top)
        files.update(source.files)
        folders.update(source.folders)
        families.update(identities)
        seals.update(signatures)
    ev.check(len(scopes) == 1, "empty panel or mixed challenge environments")


def _protected(controls):
    best = max(x["summary"]["score"] for x in controls.values())
    names = {k for k, v in controls.items() if v["summary"]["score"] == best}
    if "workspace" in controls:
        names.add("workspace")
    return sorted(names)


def opportunity(projects, controls, budget, incumbent=None):
    """Post-replay upper bound. Relax queue order but keep prefixes and guards.

    An oracle may stop after any observed prefix for each project independently.
    It still must pay for earlier slots and retain the best verified result. The
    cheapest admissible prefix for every project already matches or exceeds the
    strongest total. A strict win therefore needs at most one additional upgrade.
    Possible here means only that the relaxed problem has room for improvement.
    """
    from math import fsum

    ev.check(controls and projects and ev.number(budget) and budget > 0, "empty controls or budget")
    references = [controls[k] for k in _protected(controls)]
    if incumbent is not None:
        references.append(incumbent)
    best = max(v["summary"]["score"] for v in references)
    cheapest, maxima, full = [], [], []
    extra_costs = []
    for p in projects:
        base = winner = p["baseline"]
        required = [r["results"][p["case"]] for r in references]
        feasible, costs = [], []
        for obs in [None, *p["slots"]]:
            if obs is not None:
                ev.check(not obs["control"] and ev.number(obs["seconds"]) and obs["seconds"] > 0,
                         "unverified ordinary prefix")
                costs.append(obs["seconds"])
                winner = hr.retain(base, winner, obs)
            if all(winner["score"] >= ref["score"] and not ev.regressions(ref, winner["metrics"])
                   for ref in required):
                feasible.append((winner["score"], tuple(costs)))
        full.append(winner["score"])
        if feasible:
            score, paid = feasible[0]
            cheapest.append((score, paid))
            maxima.append(feasible[-1][0])
            extra_costs.extend(fsum(s[len(paid):]) for value, s in feasible if value > score)
    result = dict(status="quality_conflict", target_score=best, full_score=round(fsum(full), 6),
                  protected_ceiling=None, minimum_protected_seconds=None, minimum_improvement_seconds=None)
    if len(cheapest) != len(projects):
        return result
    minimum = fsum(x for _, costs in cheapest for x in costs)
    floor = round(fsum(score for score, _ in cheapest), 6)
    upper = round(fsum(maxima), 6)
    result.update(protected_ceiling=upper, minimum_protected_seconds=round(minimum, 6))
    if upper <= best:
        result["status"] = "saturated" if result["full_score"] <= best else "quality_conflict"
        return result
    needed = minimum if floor > best else fsum((minimum, min(extra_costs)))
    result.update(minimum_improvement_seconds=round(needed, 6),
                  status="protection_over_budget" if minimum > budget else
                         "improvement_over_budget" if needed > budget else "possible")
    return result


def _paid_order(replay):
    return {(p["case"], p["slot"]): i for i, p in enumerate(
        row for row in replay["purchases"] if row["status"] == "executed")}


def _support(record, projects, ordered, scheduler, budget, choose, moved, calls, out, controls):
    """Count effects, not edits to the nominal input order.

    Compare each component to the same program without that component. Only
    completed first purchases count. For second slots, require a paid ordinary
    comparison with the announced action that would have run earlier without
    deferral. Neither these receipts nor the ablations are visible to choose().
    """
    reasons, changed = [], []
    paid = _paid_order(out)
    if "first" in record["proposal"]:
        def decisions(prefix):
            answer = choose(prefix)
            return answer["order"] if answer else None
        unchanged = hr.replay(projects, scheduler, budget, advisor=decisions)
        other = _paid_order(unchanged)
        changed = [case for case in moved if (case, 1) in paid
                   and paid[case, 1] != other.get((case, 1))]
        if len(changed) < he.CHALLENGE:
            reasons.append("insufficient_executed_reordering")
    counts = [0] * len(record["proposal"]["rules"])
    if counts:
        direct = hr.replay(ordered, scheduler, budget) if moved else controls[scheduler]
        before = _paid_order(direct)
        catalog = {p["case"]:p for p in projects}
        for call in calls:
            case = call["case"]
            expected = call.pop("expected_key")
            actual = he.observation(catalog[case])
            if actual is None or actual["key"] != expected:
                actual = None
            call["matched"] = actual is not None
            call["gain_at_risk"] = actual["gain"] if actual else None
            call["focus_observed"] = call["focus"] in actual["risks"] if actual else None
            target = (case, 2)
            call["effective"] = bool(actual and target in before
                                     and (target not in paid or before[target] < paid[target]))
            if call["effective"]:
                counts[call["rule"]] += 1
        if any(not x["matched"] for x in calls):
            reasons.append("unmatched_follow_up")
        if any(x["gain_at_risk"] for x in calls):
            reasons.append("observed_gain_at_risk")
        if any(n < he.CHALLENGE for n in counts):
            reasons.append("insufficient_effective_deferrals")
    return changed, counts, reasons


def race(obj,version,records,projects,*,budget,split,incumbent=None):
    """Retrospective development feedback. No winner is deployed by this code."""
    ev.check(records and ev.number(budget) and budget > 0, "empty race or invalid budget")
    _independent_panel(obj, projects, split)
    controls = {k: hr.replay(projects, k, budget) for k in Dispatch.modes}
    controls["workspace"] = hr.replay(projects, "serial", budget, advisor=obj.decision)
    guard = _protected(controls)
    results, replays = [], {}
    for record in records:
        choose = evaluator(obj, version, record)
        name = record["model"]
        ev.check(name not in replays, "duplicate model version")
        calls = []
        def apply(prefix):
            decision = choose(prefix, trace=True)
            if decision:
                calls.append(dict(case=prefix["case"], **decision))
                return decision["order"]
            return None

        scheduler = record["proposal"]["scheduler"]
        ordered = arrange(record["compiled"], projects)
        moved = [p["case"] for i,p in enumerate(ordered) if p["case"] != projects[i]["case"]]
        out = hr.replay(ordered, scheduler, budget, advisor=apply)
        replays[name] = out
        changed, counts, reasons = _support(record, projects, ordered, scheduler, budget, choose,
                                           moved, calls, out, controls)
        comp = {k:hr.differences(out, ref) for k, ref in controls.items()}
        if any(comp[k]["behind"] or any(ev.regressions(controls[k]["results"][case], m)
               for case, m in out["results"].items()) for k in guard):
            reasons.append("protected_regression")
        if not all(x["gain"] > 0 for x in comp.values()):
            reasons.append("no_incremental_gain")
        results.append(dict(model=name, protected_controls=guard, arrival_changes=moved,
                            executed_reordering=changed, effective_deferrals=counts,
                            summary=out["summary"], vs=comp, advice=calls, candidate=record["digest"],
                            tokens=record["total_tokens"], model_seconds=record["seconds"],
                            reasons=reasons, eligible_for_review=not reasons))
    if incumbent is not None:
        ev.check(incumbent in replays, "missing incumbent model")
        ref = replays[incumbent]
        for row in results:
            challenger = replays[row["model"]]
            delta = hr.differences(challenger, ref)
            row["vs_incumbent_model"] = delta
            if (delta["gain"] <= 0 or delta["behind"]
                    or any(ev.regressions(ref["results"][k], v) for k,v in challenger["results"].items())):
                row["reasons"].append("did_not_beat_incumbent_safely")
                row["eligible_for_review"] = False
    bounds = opportunity(projects, controls, budget, replays.get(incumbent))
    return dict(cohort=ev.digest([p["receipt"] for p in projects]), budget=budget, incumbent=incumbent,
                controls={k:v["summary"] for k,v in controls.items()}, results=results, opportunity=bounds,
                status="review_only" if any(r["eligible_for_review"] for r in results) else "retain",
                promotion_authorized=False)


def run_cli(a):
    obj,version=ws.load(a.workspace,audit=True)
    if a.operation_name=="propose":
        if not a.call_model:
            payload,_=packet(obj)
            result=dict(version=version,system=SYSTEM,payload=payload,model_calls=0)
        else:
            from . import config, llm
            mc=config.load().model
            if a.model:
                ev.check(re.fullmatch(r"[A-Za-z0-9:/_.-]{1,128}",a.model),"invalid model")
                mc=replace(mc,model=a.model)
            mc=replace(mc,max_tokens=MAX_OUTPUT)
            info=mc.resolved()
            ev.check(all(re.fullmatch(r"[A-Za-z0-9:/_.-]{1,128}",s)
                         for s in (info.provider,info.protocol,info.model)),"invalid provider name")
            # Reserve the destination first. A duplicate path must not spend a model call.
            with a.output.open("x", encoding="utf-8") as out:
                result=propose(obj,version,llm.make_adapter(mc),
                               "/".join((info.provider,info.protocol,info.model)))
                out.write(ws._json(result))
            return
    else:
        from .rsi_runs import load_runs
        cases=load_runs(a.runs)
        records=[json.loads(path.read_bytes()) for path in a.candidate]
        result=race(obj,version,records,[p for p in cases if not p["aliases"]],
                    budget=a.seconds,split=a.split,incumbent=a.incumbent)
        result["excluded_aliases"]=[p["case"] for p in cases if p["aliases"]]
    with a.output.open("x",encoding="utf-8") as out:
        out.write(ws._json(result))


def add_cli(cmds, run):
    p=cmds.add_parser("propose",help="导出脱敏历史。仅 --call-model 会请求已配置的模型")
    p.add_argument("--call-model",action="store_true")
    p.add_argument("--model",help="同一个已配置端点提供的模型版本")
    q=cmds.add_parser("race",help="在共同的开发记录上比较不同模型提出的策略")
    q.add_argument("--runs",type=Path,required=True)
    q.add_argument("--split",type=Path,required=True)
    q.add_argument("--incumbent",help="现用模型提案文件中的完整 model 字段")
    q.add_argument("--seconds",type=int,default=2500)
    q.add_argument("--candidate",type=Path,action="append",required=True)
    for parser in (p,q):
        parser.add_argument("--workspace",type=Path,required=True)
        parser.add_argument("--output",type=Path,required=True)
        parser.set_defaults(fn=run, operation=run_cli)
