"""R31 scheduling on the 44 independent historical development streams.

The old scoring objective is deliberately separate from R30 protected
delivery. No additional probe is an ordinary action. Only archive import
opens unpurchased evidence, dispatch gets paid prefixes and no final IDs.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from math import fsum
import json
from pathlib import Path

from . import (harness_evolution as he, harness_replay as replay, harness_study29 as old,
               harness_workspace as ws, rsi_evidence as ev, rsi_runs as rr)
from .harness_dispatch import Dispatch

# Seal the selected development panel and original enrollment order, not
# merely the self-declared checksum inside each copied directory.
SEED = "36c547920e6048108392533c0b24b70c3283e4b94cdde4675bf41354ee3b36c7"
READINGS = "65b5606e2d38b59c5252c9deda0c83f39a017d1c164e02733f41bdae32ded517"
BATCHES = (("R26/prior","6ae5184977fcdc8d710253f5ab848c2f5dc277ae90409527937a598f4f43df57"),
           ("R26","b82b7862fa44e7fce810bc2cec844f1acc6553421f31dce174495fdd0377eed8"))


def _legacy(bundle):
    root = Path(bundle)
    return root/"legacy" if (root/"legacy").is_dir() else root


def _seed(bundle):
    rows = old.read(_legacy(bundle),"seed20")
    ev.check(ev.digest(rows)==SEED, "changed historical enrollment")
    return rows


def extract(bundle, source):
    """Read only the 20 admitted older receipts. Return JSON for offline verification."""
    wanted = {r["case"] for r in _seed(bundle)}
    data = {}
    for group in ("r21","r22","larger","moderate"):
        d = Path(source)/group
        for line in (d/"SHA256SUMS").read_text().splitlines():
            digest,name = line.split(None,1)
            parts = name.removeprefix("./").split("/")
            if len(parts)!=3 or parts[0]!="artifacts" or parts[2]!="readings.json":
                continue
            c = parts[1]
            if c not in wanted:
                continue
            payload = (d/"artifacts"/c/"readings.json").read_bytes()
            ev.check(c not in data and sha256(payload).hexdigest()==digest,"unverified old reading")
            data[c] = json.loads(payload)
    ev.check(ev.digest(data)==READINGS,"changed older physical exports")
    return data


def _older(record, data):
    sample = ev.parse(data,record["initial"]["entry"]["cells"])
    origin = ev.Origin.read(record["origin"])
    ev.check(ws._sibling_episode(sample,origin)==record, "historical projection drift")
    p = ws.from_sample(sample,origin)
    p.update(tag=rr._tag(p["baseline"]["metrics"]),control=None,
             baseline_signoff_s=data["baseline_signoff_s"],
             recheck_s=fsum(r["seconds"] for r in data.get("rechecks",{}).values()),
             promotion_authorized=False)
    arms = sorted(sample.arms.values(),key=lambda a:a.run)
    for target,a in zip([p["baseline"],*p["slots"]],arms):
        target.update(ppa=a.physical,closed=ev.closed(a.m),
                      gds=data["ledger"][a.run]["gds"],report=data["ledger"][a.run]["report"])
    if len(arms)>3:
        ev.check(len(arms)==4,"extra probe")
        a = arms[3]
        p["control"] = dict(run=a.run,seconds=a.seconds,control=True,ppa=a.physical)
    return p


def _panel(bundle, seed20):
    root = _legacy(bundle)
    seed = _seed(root)
    data = json.loads(Path(seed20).read_bytes()) if not isinstance(seed20,dict) else seed20
    ev.check(ev.digest(data)==READINGS,"changed older physical exports")
    _,_,_,screen = old.cohort(root)
    projects = [_older(r,data[r["case"]]) for r in seed]
    excluded = []
    for name,digest in BATCHES:
        group = rr.load_runs(root/name)
        ev.check(ev.digest(group)==digest,"changed enrollment or physical traces")
        for p in group:
            if p["aliases"]:
                # Cost only. No excluded feature or label reaches the study.
                excluded.append(p["total_s"]+p["baseline_signoff_s"])
            else:
                projects.append(p)
    ev.check(len(projects)==44 and len(excluded)==4 and len({p["scope"] for p in projects})==1
             and [(p["case"],p["receipt"]) for p in projects]==[(r["case"],r["receipt"]) for r in screen],
             "wrong development stream")
    return projects,excluded


def cohort(bundle, seed20):
    """20 discovery projects followed by 24 source-disjoint development checks."""
    return _panel(bundle,seed20)[0]


def cost(projects):
    """Historical spend. Probe, incident re-signoff and baseline are disjoint from ordinary work."""
    def charges(items):
        return round(fsum(items),6)
    first = charges(p["slots"][0]["seconds"] for p in projects)
    seconds = [p["slots"][1] for p in projects if len(p["slots"])>1]
    probes = [p["control"] for p in projects if p.get("control")]
    second = charges(a["seconds"] for a in seconds)
    baseline = charges(p["baseline_signoff_s"] for p in projects)
    probe = charges(a["seconds"] for a in probes)
    rechecks = charges(p.get("recheck_s",0.) for p in projects)
    invalid = [p["slots"][1] for p in projects
               if len(p["slots"])>1 and not p["slots"][0]["valid"]]
    return dict(designs=len(projects),first_s=first,second_s=second,
                second_count=len(seconds),after_invalid_first_n=len(invalid),
                after_invalid_first_s=charges(a["seconds"] for a in invalid),
                ordinary_s=charges([first,second]),probes=len(probes),probe_s=probe,
                baseline_signoff_s=baseline,recheck_s=rechecks,
                all_measured_s=charges([first,second,probe,baseline,rechecks]))


def physical(projects):
    """Recheck old root siblings against the R30 floor. Never reset leakage on a child."""
    from .harness_joint import compare

    def metrics(arm):
        return dict(arm["metrics"],gds=arm["gds"],report=arm["report"],
                    **{k:arm["ppa"][k] for k in ("area","power","leakage")})
    rows = []
    missing = []
    for p in projects:
        if not p["baseline"]["ppa"]:
            missing.append(p["case"])
            continue
        root = metrics(p["baseline"])
        kept = root
        for i,slot in enumerate(p["slots"],1):
            ev.check(slot["passed"] and not slot["control"],"unverified physical branch")
            candidate = metrics(slot)
            d = compare(root,kept,candidate)
            rows.append(dict(case=p["case"],context=p["tag"],slot=i,run=slot["run"],
                             seconds=slot["seconds"],receipt=p["receipt"],
                             leakage_ratio=candidate["leakage"]/root["leakage"],**d))
            if d["accepted"]:
                kept = candidate

    def stats(items):
        ratios = [r["leakage_ratio"] for r in items]
        return dict(cases=len({r["case"] for r in items}),slots=len(items),
                    seconds=round(fsum(r["seconds"] for r in items),6),
                    leakage_rejections=sum("leakage" in r["risks"] for r in items),
                    leakage_range=[min(ratios),max(ratios)] if ratios else [],
                    accepted_cases=sorted({r["case"] for r in items if r["accepted"]}))
    return dict(unverified=missing,all=stats(rows),by_tag={
        tag:stats([r for r in rows if r["context"]==tag]) for tag in sorted({r["context"] for r in rows})},
        rows=rows,promotion_authorized=False)


def _prefix(p, first):
    # The second action, terminal state, identity seals and future bill must
    # not influence this decision. intent is the previously announced menu.
    def clean(a):
        return {k:a[k] for k in ("control","run","parent","metrics","valid","passed","recipes","score")}
    return dict(case=p["case"],origin=p["origin"],family_hash=p["family_hash"],scope=p["scope"],
                baseline=clean(p["baseline"]),first=clean(first),intent=p.get("intent"))


def stream(projects, method, budget=None, *, memory=None):
    """Serial replay. The monitor buys every third recommended skip to check for reversals."""
    ev.check(method in ("no_second","no_um_second","learned_skip","monitor")
             and (budget is None or (ev.number(budget) and budget>=0)),"invalid serial policy")
    if method in ("learned_skip","monitor"):
        ev.check(memory is not None,"missing development history")
    # A fresh copy keeps concurrent policy comparisons independent.
    from copy import deepcopy
    memory = deepcopy(memory)
    charges = []
    log = []
    results = {}
    monitors = Counter()
    for p in projects:
        c = p["case"]
        ev.check(c not in results,"duplicate replay case")
        base = kept = p["baseline"]
        for index in (0,1):
            left = budget-fsum(charges) if budget is not None else None
            if (left is not None and left<=0) or ev.closed(kept["metrics"]):
                break
            event = dict(case=c,slot=index+1)
            if index:
                skip = method=="no_second" or (method=="no_um_second" and p["tag"]=="UM")
                if method in ("learned_skip","monitor"):
                    advice = memory.decision(_prefix(p,first))
                    if advice is not None:
                        rule = advice["rule"]
                        monitors[rule] += 1
                        skip = method=="learned_skip" or monitors[rule]%3!=0
                        event.update(rule=rule,monitor=not skip)
                if skip:
                    log.append(dict(event,status="stopped",charged=0.))
                    break
            # Only the executor sees the requested slot, after the decision.
            if index>=len(p["slots"]):
                log.append(dict(event,status="unavailable",charged=0.))
                break
            arm = p["slots"][index]
            dt = arm["seconds"]
            ev.check(ev.number(dt) and dt>0 and not arm["control"],"invalid slot charge")
            if left is not None and fsum([*charges,dt])>budget:
                charges.append(left)
                log.append(dict(event,status="truncated",charged=left))
                break
            charges.append(dt)
            kept = replay.retain(base,kept,arm)
            if index==0:
                first = arm
            elif method=="monitor":
                feedback = he.episode(p)
                ev.check(feedback and memory.observe(feedback),"duplicate or unbound feedback")
                event["update"] = memory.events[-1]["outcome"]
            log.append(dict(event,status="executed",charged=dt,delivered=kept["run"],score=kept["score"]))
        results[c] = dict(run=kept["run"],score=kept["score"],**{f:kept["metrics"][f]
                         for f in ("drc_violations","hold_tns","setup_tns")})
    executed = [x for x in log if x["status"]=="executed"]
    v = list(results.values())
    return dict(summary=dict(projects=len(v),covered=len({x["case"] for x in executed}),
                slots=len(executed),seconds=round(fsum(charges),6),
                score=round(fsum(x["score"] for x in v),6),improved=sum(x["score"]>0 for x in v),
                drc_clean=sum(not x["drc_violations"] for x in v),
                drc_fixed=sum(bool(p["baseline"]["metrics"]["drc_violations"]) and
                              not results[p["case"]]["drc_violations"] for p in projects),
                setup_clean=sum(not x["setup_tns"] for x in v),
                hold_clean=sum(not x["hold_tns"] for x in v),
                closed=sum(x["drc_violations"]==x["setup_tns"]==x["hold_tns"]==0 for x in v)),
                results=results,purchases=log)


def study(bundle,seed20):
    """One discovery stream and a separate check. All R31 schedules are retrospective."""
    projects,excluded = _panel(bundle,seed20)
    discovery,target = projects[:20],projects[20:]
    memory = he.Evolution()
    for p in discovery:
        ev.check(memory.observe(he.episode(p)),"non-independent history")
    arms = {}
    for budget in (2400,3600,None):
        schedules = {m:replay.replay(target,m,budget) for m in Dispatch.modes}
        schedules["learned_defer"] = replay.replay(target,"serial",budget,advisor=memory.decision)
        for m in ("no_second","no_um_second","learned_skip","monitor"):
            schedules[m] = stream(target,m,budget,memory=memory if m in ("learned_skip","monitor") else None)
        for result in schedules.values():
            result["vs_serial"] = replay.differences(result,schedules["serial"])
            result["vs_round_robin"] = replay.differences(result,schedules["round_robin"])
            result["vs_no_second"] = replay.differences(result,schedules["no_second"])
        arms[str(budget) if budget is not None else "full"] = schedules
    return dict(cost=dict(all=cost(projects),discovery=cost(discovery),check=cost(target),
                          excluded_n=len(excluded),excluded_s=round(fsum(excluded),6)),
                order=[p["case"] for p in projects],discovery_count=len(discovery),
                rules=memory.rules,legacy=arms,legacy_all=replay.replay(projects,"serial"),
                physical=physical(projects),promotion_authorized=False)
