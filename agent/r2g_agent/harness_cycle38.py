"""Host-side RSI orchestration. Learners do not get the holdout or the selector.

Inputs are trusted, local timing-worker exports and a host-owned enrollment.
The only actions exposed to the EDA pipeline are named, bounded interventions.
"""
from __future__ import annotations

from pathlib import Path
import json

from . import (harness_physical as ph, harness_review38 as review,
               harness_rsi38 as rsi, rsi_evidence as ev)


def read(p):
    return ph._json(ph._read(Path(p)))


def native(folder, source, *, card=None):
    """Load a completed development job. A failed physical prelude buys no votes."""
    request, result = (read(Path(folder)/name) for name in ("request.json", "result.json"))
    j = result["job"]
    d, = j["designs"]
    spec = j["spec"]
    version = card["version"] if card else rsi.BASE
    policy = "rsi-timing-38-"+version if card else "rsi-timing-37"
    ev.check(spec["worker_policy"] == policy and spec["platform"] == request["platform"] == "asap7"
             and spec["output"] == "signoff" and d["status"] == "passed"
             and d["detail"]["acquisition"]["macro_count"] == 0
             and source["top"] == request["top"] == d["name"]
             and Path(request["origin"]).name.startswith(source["design"]+"__")
             and spec["params"]["period_ns"] == source["period"]/1000
             and request["period_ps"] == source["period"] and
             spec["collection"]["minutes_per_design"] == request["minutes"] and
             sorted(set(request["rtl"].values())) == source["hashes"], "source, settings or worker mismatch")
    r = d["detail"]["rsi33"]
    ev.check(sorted(set(r["original"]["rtl"].values())) == source["hashes"], "RTL was substituted")
    a = dict(version=version, family=ev.digest(source["family"].casefold()), record=r,
             seconds=result["wall"], cpu=result["cpu"], limit=request["minutes"]*60)
    review._audit(a, version)
    return a


def next_version(training, paid, prior, *, remaining, budget_s):
    """Credit only changes in a decision. Never count a proxy as a repaired design."""
    available = {r["family"]: r for r in training}
    pairs = []
    counts = {k: dict(used=0, chosen=0, seconds=0.) for k in prior["scripts"]}
    for arm in paid:
        b = available[arm["family"]]
        pair = review.compare(b,arm,version=prior["version"],shared=False)
        pairs.append(pair)
        for key,row in arm["record"].get("cts_trials",{}).get("trials",{}).items():
            if key in counts:
                stat = counts[key]
                stat["used"] += 1
                stat["chosen"] += int(pair["choice"] == key)
                stat["seconds"] += row["seconds"]
    revised, audit = rsi.propose(training, remaining=remaining, budget_s=budget_s,
                                 previous=prior, feedback=pairs)
    audit.update(feedback=pairs, script_trials=counts)
    if revised:
        # If a new script has already lost three elections, put it back in the
        # library. Its trials remain in the negative history, not in the prompt.
        quiet = sorted(k for k,c in counts.items() if c["used"] >= 3 and not c["chosen"])
        revived = set(revised["retire"]) - set(prior["retire"])
        if quiet or revived:
            # A rejection remains in scope for this lineage until a new
            # development cohort explicitly opens a separate proposal.
            revised["retire"] = sorted(set(revised["retire"])-revived)
            audit["unused_extensions"] = quiet
            revised["scripts"] = sorted(set(revised["scripts"])-set(quiet))
            if not revised["scripts"]:
                revised["schedule"] = "off"
            revised.pop("version")
            if (not revised["scripts"] and not revised["retire"]) or all(
                    revised[k]==prior[k] for k in ("retire","scripts","schedule")):
                return None, dict(audit,reason="quarantined_or_unchanged")
            revised["version"] = ev.digest(revised)
            rsi.verify(revised, revised["version"])
    return revised, audit


def freeze_next(sources, base, paid, prior, *, remaining, budget_s, demand, overhead_s=0.):
    """Only opened development evidence enters the optimizer. Freeze everything else."""
    rows = [v for v in sources.values() if v["split"] != "reserve"]
    cohort = {ev.digest(v["family"].casefold()):v for v in rows}
    ev.check(len(cohort)==len(rows) and ev.number(overhead_s) and overhead_s>=0,
             "duplicate family or negative training cost")
    ev.check(all(cohort[r["family"]]["split"]=="development"
                 and sorted(set(r["record"]["original"]["rtl"].values())) == cohort[r["family"]]["hashes"]
                 for r in base + paid),"opened a nondevelopment family")
    revised, audit = next_version(base, paid, prior, remaining=remaining, budget_s=budget_s)
    if not revised:
        return None, audit, None
    chosen = {k:v for k,v in cohort.items() if v["split"]!="development" or k in revised["training"]}
    def ids(name):
        return [k for k,v in chosen.items() if v["split"]==name]
    plan = review.freeze(revised, ids("validation"), ids("holdout"),
                         paid_seconds=overhead_s + sum(x["seconds"] for x in base+paid),
                         future=demand, sources={k:v["hashes"] for k,v in chosen.items()})
    return revised, audit, plan


def _attempt(root, key, source, card):
    """Permit a pinned retry only after a technical failure before either arm."""
    folder = Path(root)/(key+"_V")
    if "retry_of" not in source:
        return folder
    old = read(folder/"result.json")
    d, = old["job"]["designs"]
    ev.check(ev.digest(old) == source["retry_of"] and d["status"] == "failed"
             and d["stage"] == "signoff" and d["detail"]["signoff"]["dual_clean"] is True
             and not d["detail"].get("rsi33") and not d["detail"].get("rsi38_experiment")
             and old["job"]["spec"]["worker_policy"] == "rsi-timing-38-"+card["version"]
             and not any((folder/f).exists() for f in
                         ("paired.json", "prelude.json", "arm_E.json", "arm_B.json")),
             "cannot replace a measured attempt")
    retry = Path(root)/(key+"_R")
    first, second = (read(p/"request.json") for p in (folder,retry))
    ev.check(all(first[k] == second[k] for k in
                 ("platform","origin","top","rtl","period_ps","minutes","cores","stage_cap","filters")),
             "different retry inputs")
    return retry


def evidence(root, sources, plan, card):
    """Collect matched jobs. Missing or invalid arms cannot disappear from the gate."""
    pairs, missing = {}, {}
    planned = set(plan["selection"] + plan["holdout"])
    enrolled = [ev.digest(s["family"].casefold()) for s in sources.values()]
    ev.check(len(set(enrolled)) == len(enrolled) and planned <= set(enrolled),
             "missing or repeated source enrollment")
    for key,s in sources.items():
        ev.check(key.isalnum() and key.isascii(), "invalid case key")
        family = ev.digest(s["family"].casefold())
        if family not in planned:
            continue
        try:
            folder = _attempt(root,key,s,card)
            request = read(folder/"request.json")
            job = read(folder/"result.json")["job"]
            design, = job["designs"]
            ev.check(request["period_ps"] == s["period"] and request["top"] == s["top"]
                     and request["tag"] == folder.name and request["platform"] == "asap7"
                     and Path(request["origin"]).name.startswith(s["design"]+"__")
                     and job["spec"]["worker_policy"] == "rsi-timing-38-"+card["version"]
                     and design["name"] == s["top"] and design["status"] == "passed"
                     and design["detail"]["rsi38_experiment"] is True
                     and design["detail"]["acquisition"]["macro_count"] == 0
                     and job["spec"]["params"]["period_ns"] == s["period"]/1000
                     and sorted(set(request["rtl"].values())) == plan["sources"][family] == s["hashes"],
                     "different request")
            identity = read(folder/"paired.json")
            left, right = (read(folder/("arm_"+arm+".json")) for arm in ("B","E"))
            ev.check(identity["versions"] == [rsi.BASE,card["version"]]
                     and identity["protected"] == left["record"]["original"]
                     and identity["order"] == (["B","E"] if left["ordinal"] == 0 else ["E","B"]),
                     "host receipt mismatch")
            if (folder/"prelude.json").exists():
                pre = read(folder/"prelude.json")
                raw = pre["raw"]
                parent = identity["protected"]
                ev.check(pre["parent"] == parent and review.native.decide(raw,raw,parent)["accepted"],
                         "unprotected intermediate")
                for t in (left,right):
                    final = review.selected(t["record"])
                    ev.check(final == parent or review.native.decide(raw,parent,final)["accepted"],
                             "cumulative regression")
            review.compare(left,right, version=card["version"])
            pairs[family] = [left,right]
        except (ValueError,KeyError,OSError,TypeError,IndexError) as exc:
            missing[key] = str(exc)[:180]
    return pairs, missing


def _retry_cost(root, sources, plan):
    cost = 0.
    for k,s in sources.items():
        if "retry_of" not in s or ev.digest(s["family"].casefold()) not in plan["selection"]+plan["holdout"]:
            continue
        old = read(Path(root)/(k+"_V")/"result.json")
        ev.check(ev.digest(old) == s["retry_of"] and ev.number(old["wall"]) and old["wall"] > 0,
                 "unverified retry cost")
        cost += old["wall"]
    return cost


def decide(root, sources, plan, card, *, expected, receipts):
    pairs, missing = evidence(root,sources,plan,card)
    result = review.decide(card,plan,pairs,expected=expected,receipts=receipts,
                           retry_s=_retry_cost(root,sources,plan))
    return dict(result, unavailable=missing)


def worker_options(card, decision, *, expected, model=None, assessment=None, assessment_id=None):
    """Combine the independent host decisions. No physical rules change with the model."""
    from . import harness_delivery38 as delivery
    pinned = rsi.verify(card,card["version"])
    ev.check(ev.digest(decision) == expected and decision.get("evaluator") == review.rules_id()
             and decision["version"] == pinned["version"]
             and decision["scope"] == pinned["scope"] and decision["production_authorized"] is False,
             "stale review")
    accepted = (decision["status"] == "development_only" and decision["selected"] == pinned["version"]
                and not decision["missing"] and not decision["blocked"])
    # The speed adviser also rechecks current inputs, prompts, model profile,
    # batch size and reservation at dispatch, even after a positive gate.
    guide = delivery.active(assessment, assessment_id, model)
    return dict(physical=pinned if accepted else None, guidance=guide,
                model_status=("available" if guide else "reassess_or_default"),
                production_authorized=False)


def run_cli(args):
    root = args.measurements
    sources = read(args.sources)
    ev.check(ev.digest(sources) == args.sources_digest, "unexpected enrollment")
    base, trial = [], []
    prior = rsi.load(args.parent,args.version) if args.parent else None
    if args.plan:
        ev.check(prior and args.receipts and args.expected_plan, "missing plan or receipt pins")
        plan = read(args.plan)
        result = decide(root, sources, plan, prior, expected=args.expected_plan,
                        receipts=read(args.receipts))
        if args.workspace:
            result = advance(args.workspace, root, sources, plan, prior,
                             expected=args.expected_plan, receipts=read(args.receipts), head=args.head)
    else:
        for key,s in sources.items():
            if s["split"] != "development":
                continue
            ev.check(key.isalnum() and key.isascii(), "invalid development id")
            base.append(native(root/(key+"_B"), s))
            if prior and (root/(key+"_A")/"result.json").exists():
                trial.append(native(root/(key+"_A"), s, card=prior))
        if prior:
            draft, audit, plan = freeze_next(sources,base,trial,prior,
                                            remaining=args.remaining,budget_s=args.budget_s,demand=args.demand)
        else:
            draft, audit = rsi.propose(base,remaining=args.remaining,budget_s=args.budget_s)
            plan = None
        result = dict(draft=draft, instructions=rsi.describe(draft) if draft else None,
                      development=audit, plan=plan, production_authorized=False)
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0


def add_cli(cmds,run):
    sub = cmds.add_parser("cycle", help="从冻结的开发记录生成修复候选，或核对独立配对结果")
    sub.add_argument("--measurements",required=True,type=Path)
    sub.add_argument("--sources",required=True,type=Path)
    sub.add_argument("--sources-digest",required=True)
    sub.add_argument("--parent",type=Path)
    sub.add_argument("--version")
    sub.add_argument("--plan",type=Path)
    sub.add_argument("--expected-plan")
    sub.add_argument("--receipts",type=Path)
    sub.add_argument("--workspace",type=Path,help="原子更新独立开发工作区的评估记录与候选版本")
    sub.add_argument("--head",default="",help="已核对的上一条工作区记录摘要，初次为空")
    sub.add_argument("--budget-s",type=int,default=0)
    sub.add_argument("--remaining",type=int,default=0)
    sub.add_argument("--demand",type=int,default=0)
    sub.set_defaults(fn=run,operation=run_cli)


def repair_rejected(card, plan, pairs, *, expected, receipts):
    """Use a loss to restore useful actions. The failed validation cohort is spent.

    Do not mine any holdout, or transfer any votes. When attribution is ambiguous
    restore every deleted action. On rejection prefer deletion-only over bundling
    more script experiments in the same retest.
    """
    ev.check(set(pairs) <= set(plan["selection"]), "holdout is sealed")
    report = review.decide(card,plan,pairs,expected=expected,receipts=receipts)
    if report["status"] != "reject":
        return None, report
    restore, causes = set(), []
    for row in report["groups"]["selection"]:
        left, right = pairs[row["family"]]
        before, after = (v["record"].get("refinement") for v in (left,right))
        if before in card["retire"]:
            restore.add(before)
        if row["risks"] or row["loss"]:
            causes.append(dict(receipt=row["receipt"],before=before,after=after,risks=row["risks"]))
            if before not in card["retire"] and after not in card["scripts"]:
                restore.update(card["retire"])
    kept = sorted(set(card["retire"])-restore)
    report["counterexamples"] = causes
    if not kept:
        return None, report
    # A combination can hide interaction effects. Validate only the remaining
    # omission against R37. Never use the weaker, rejected version as control.
    child = dict(schema=card["schema"], scope=card["scope"], parent=card["version"],
                 training=sorted(card["training"]+plan["selection"]), retire=kept, scripts=[],
                 schedule="off", rejections=sorted(set(card["rejections"]+report["blocked"])),
                 evidence=ev.digest([plan, receipts, causes]))
    child["version"] = ev.digest(child)
    return rsi.verify(child,child["version"]), report


def current(workspace, expected):
    """Read the externally pinned, append-only development history."""
    root = Path(workspace)
    pointer = root/"HEAD"
    if not pointer.exists():
        ev.check(expected == "" and not pointer.is_symlink(), "missing HEAD")
        return None
    key = ph._read(pointer).decode().strip()
    ev.check(key == expected and rsi._hash(key), "stale development HEAD")
    entry = read(root/(key+".json"))
    ev.check(ev.digest(entry) == key, "changed review record")
    return entry


def _protected_probes(previous, card, decision, pairs):
    """Keep omitted winners from rejected selection runs across descendants.

    No holdout result or family label enters this learning signal. The
    immutable receipt is a pointer to the independently evaluated evidence.
    """
    protected = dict(previous.get("protected_probes", {})) if previous else {}
    for row in decision["groups"]["selection"]:
        if not (row["loss"] or row["risks"]):
            continue
        winner = pairs[row["family"]][0]["record"].get("refinement")
        if winner in card["retire"]:
            protected[winner] = row["receipt"]
    return protected


def advance(workspace, root, sources, plan, card, *, expected, receipts, head, observed=()):
    """Host side. Append one sealed decision or return the same revision on replay.

    A losing omission restores the baseline immediately and creates a *new
    unverified* proposal. A revised deployment has to earn its own evidence.
    """
    import os
    import tempfile
    from .harness_workspace import _writer
    workspace = Path(workspace)
    with _writer(workspace):
        last = current(workspace,head)
        same = last and last["decision"]["version"]==card["version"]
        if same:
            ev.check(last["plan"] == plan, "cannot change a frozen plan")
            ev.check(last.get("enrollment",ev.digest(sources)) == ev.digest(sources),
                     "cannot change a frozen enrollment")
            ev.check(all(receipts.get(k)==v for k,v in last["receipts"].items()),
                     "lost or replaced an earlier trial")
            old_monitor = last["monitor"]
            ev.check(list(observed)[:len(old_monitor)] == old_monitor, "lost negative history")
        else:
            ev.check(not observed, "monitor requires a reviewed version")
            if last:
                spent = set(last["decision"]["blocked"]) | set(last["card"]["rejections"])
                ev.check(card["parent"] == last["decision"]["version"] and
                         spent <= set(card["rejections"]), "unlinked or suppressed counterexample")
                ev.check(not set(last.get("protected_probes",{})).intersection(card["retire"]),
                         "repeating a disproved omission")
                if last["proposal"]:
                    ev.check(set(card["retire"]) <= set(last["proposal"]["retire"]),
                             "reinstated a rejected omission")
                # Keep ancestry and content identity, including previous
                # training sets and outcomes used to roll back a version.
                opened = set(last["card"]["training"]) | set(last["receipts"])
                origins = {f:last["plan"]["sources"][f] for f in opened}
                for left,_ in last["monitor"]:
                    origins[left["family"]] = sorted(set(left["record"]["original"]["rtl"].values()))
                ev.check(set(origins) <= set(card["training"]) and all(
                    plan["sources"].get(f) == files for f,files in origins.items()),
                    "reopening validation evidence")
        pairs, missing = evidence(root,sources,plan,card)
        if (same and "protected_probes" in last and last["receipts"] == receipts and last["monitor"] == list(observed)
                and last["decision"].get("evaluator") == review.rules_id()):
            ev.check(plan["digest"] == expected and card == last["card"], "unverified policy")
            ev.check(set(pairs)==set(receipts) and all(ev.digest(pairs[k])==v for k,v in receipts.items()),
                     "changed historical comparison")
            return dict(head=head,entry=last)
        active = bool(same and last["decision"]["status"]=="development_only")
        decision = review.decide(card,plan,pairs,expected=expected,receipts=receipts,
                                 previously_active=active, observed=observed,
                                 retry_s=_retry_cost(root,sources,plan))
        draft = None
        if decision["status"] == "reject" and set(pairs) <= set(plan["selection"]):
            draft, _ = repair_rejected(card,plan,pairs,expected=expected,receipts=receipts)
        entry = dict(previous=head, plan=plan, receipts=receipts, monitor=list(observed),
                     enrollment=ev.digest(sources),
                     protected_probes=_protected_probes(last,card,decision,pairs),
                     card=card, decision=decision, missing=missing, proposal=draft,
                     instructions=rsi.describe(draft) if draft else None)
        new = ev.digest(entry)
        with tempfile.TemporaryDirectory(dir=workspace) as folder:
            here = Path(folder)
            payload = here/"entry"
            payload.write_text(json.dumps(entry,sort_keys=True,ensure_ascii=False,allow_nan=False)+"\n")
            os.replace(payload,workspace/(new+".json"))
            pointer = here/"HEAD"
            pointer.write_text(new+"\n")
            os.replace(pointer,workspace/"HEAD")
        return dict(head=new,entry=entry)


def worker(store, workspace, expected):
    """Opt-in dispatch uses only an approved private revision, never its child."""
    entry = current(workspace,expected)
    if entry:
        decision = entry["decision"]
        options = worker_options(entry["card"],decision,expected=ev.digest(decision))
        if options["physical"] is not None:
            return review.native.EvolvingTimingPipeline(store,card=options["physical"],
                                                       expected=decision["selected"])
    return review.native.ResidualClosurePipeline(store)
