"""Paid-prefix development study of undoing a successful DRC repair.

The older two-branch runs are useful for testing scheduling, not for accepting
layouts under today's leakage and timing guards. Only the host executor may
load a second result. Inputs to Memory never contain unpurchased evidence.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from math import fsum
from pathlib import Path

from . import (harness_evolution as he, harness_history31 as history,
               harness_replay as replay, rsi_evidence as ev)
from .harness_dispatch import Dispatch, Request
from .harness_study29 import read

UM = "asap7_upper_metal_skip"
LVT = "asap7_vt_swap_lvt"
FEATURES = ("markers_before", "setup_endpoints")
MODELS = {"0.5":"1414bf832b3405b18aae738df56062d7276e42f88e4bf8c51cbff584f6ce58c8",
          "1.5":"79b6ff6a02b4ef414caff0734ef88b0abefa1549777d96f3f47ef4f373aa5da1"}
PROMPTS = "a5eb378cbdbd40e43b1831de857f1450da280994fee7c45edd33e442b308ae74"


def _eligible(prefix):
    """Only the announced root rerun that removes the successful metal adjustment."""
    if (prefix.get("intent")!="root/"+LVT or prefix["first"]["recipes"]!=[UM,LVT]
            or prefix["first"].get("abnormal")):
        return None
    state=he.fingerprint(prefix)
    if state:
        _,x=state
        if x["markers_before"] and not x["markers_left"] and not x["hold_endpoints"]:
            return state
    return None


def _prefix(p,first):
    # Remove all aggregate counters, sibling fields and result seals.
    prefix=history._prefix(p,first)
    prefix["first"]["abnormal"]=bool(first.get("abnormal"))
    return prefix


def _observe_pair(p):
    """For a previously authenticated purchase, use just the paid root, first and second."""
    b=p["baseline"]
    a,second=p["slots"][:2]
    ids={s[k] for s in (b,a,second) for k in ("gds","report") if s.get(k)}
    if (any(s.get("abnormal") for s in (b,a,second))
            or not all(s.get(k) for s in (b,a,second) for k in ("gds","report"))):
        return None
    pair=dict(case=p["case"],family_hash=p["family_hash"],origin=p["origin"],scope=p["scope"],
              baseline=b,slots=[a,second],identities=sorted(ids),control=None,aliases=p["aliases"],
              receipt=ev.digest([p["case"],b,a,second]),abnormal=[])
    return he.observation(pair)


class Memory:
    """Independent one-sided exceptions per transition and feature.

    Each threshold starts at a witnessed positive counterexample. It takes
    three subsequent losses beyond that threshold to propose it and three
    more to support it. A positive beyond it revokes support immediately,
    moves the threshold and starts an entirely fresh validation sequence.
    """

    def __init__(self):
        self.rules={}
        self.events=[]
        self.seen=[]
        self.seals=set()

    def _independent(self,source):
        ev.check(not any(he.overlaps(source,s) for s in self.seen),"related learning source")

    def observe(self,row):
        if not row:
            return
        he._check(row)
        ev.check(not row.get("initial_only") and ev.number(row["seconds"]) and row["seconds"]>0,
                 "missing paid comparison")
        self._independent(row)
        seals={row["receipt"],*row["identities"]}
        ev.check(seals.isdisjoint(self.seals),"repeated physical evidence")
        self.seen.append(deepcopy({k:row[k] for k in ("case","family","origin")}))
        self.seals.update(seals)
        x=row["features"]
        if (row["invalid"] or row["child"] or row["first"]!=UM+"+"+LVT or row["second"]!=LVT
                or x["markers_left"] or not x["markers_before"] or x["hold_endpoints"]):
            return
        group=self.rules.setdefault(row["key"],{})
        for feature in FEATURES:
            rule=group.get(feature)
            if rule and x[feature]<=rule["above"]:
                continue
            if row["gain"]:
                action="withdraw" if rule and rule["active"] else "anchor"
                rule=group[feature]=dict(above=x[feature],anchor=row["case"],observations=[],active=False)
            elif rule:
                rule["observations"].append(row["case"])
                n=len(rule["observations"])
                action={3:"propose",6:"support"}.get(n,"observe")
                rule["active"]=n>=6
            else:
                continue
            self.events.append(dict(case=row["case"],feature=feature,action=action,key=row["key"],
                                    above=rule["above"],receipt=row["receipt"]))

    def advice(self,prefix):
        self._independent(dict(case=prefix["case"],family=prefix["family_hash"],origin=prefix["origin"]))
        state=_eligible(prefix)
        if not state:
            return []
        key,x=state
        return [k for k,r in self.rules.get(key,{}).items() if r["active"] and x[k]>r["above"]]


def _models(root,projects):
    tasks=read(root/"branch","input")
    ev.check(ev.digest(tasks)==PROMPTS and set(tasks)=={
        p["case"] for p in projects if not ev.closed(
            replay.retain(p["baseline"],p["baseline"],p["slots"][0])["metrics"])},
        "changed historical model inputs")
    data={}
    for name,digest in MODELS.items():
        batch=read(root/"branch","q"+name)
        ev.check(ev.digest(batch)==digest and batch["input"]==PROMPTS
                 and set(batch["answers"])==set(tasks),"changed branch responses")
        data[name]=batch
    return data


def stream(projects,mode,*,memory=None,budget=None,batch=None,order="priority"):
    """Use the fixed first-slot value/time prior and small-first follow-ups.

    Arrival order is available for sensitivity checks. Only fully paid
    attempts update the learner. Truncation consumes the entire remaining
    budget. A skip is never counted as support, even in shadow comparisons.
    """
    ev.check(mode in ("monitor","defer","fixed_multi","fixed_all","direct","ask","unmonitored")
             and order in ("priority","arrival")
             and (budget is None or (ev.number(budget) and budget>=0))
             and (mode in ("direct","ask"))==(batch is not None),"invalid schedule")
    learner=deepcopy(memory) if memory is not None else Memory()
    start=len(learner.events)
    ids=[p["case"] for p in projects]
    ev.check(ids and len(ids)==len(set(ids)),"duplicate or missing project")
    fixed=Dispatch("fixed")
    def priority(p):
        req=Request(p["case"],p["tag"],p["cells"],0,replay.ceiling(p["baseline"]["metrics"]))
        return -fixed.estimate(req)["priority"]
    todo=sorted(projects,key=priority) if order=="priority" else list(projects)
    winners={p["case"]:p["baseline"] for p in todo}
    queue=[]
    log=[]
    counts=Counter()
    charges=[]
    cold=True

    def consume(c,kind,seconds):
        ev.check(ev.number(seconds) and seconds>0,"invalid paid interval")
        left=budget-fsum(charges) if budget is not None else None
        if left is not None and seconds>left:
            if left>0:
                charges.append(left)
                log.append(dict(case=c,kind=kind,status="truncated",seconds=left))
            return False
        charges.append(seconds)
        log.append(dict(case=c,kind=kind,status="executed",seconds=seconds))
        return True

    for p in todo:
        if budget is not None and fsum(charges)>=budget:
            break
        case=p["case"]
        base=p["baseline"]
        if ev.closed(base["metrics"]):
            continue
        first=p["slots"][0]
        if not consume(case,"first",first["seconds"]):
            break
        ev.check(not first["control"],"invalid first purchase")
        winners[case]=best=replay.retain(base,base,first)
        if not ev.closed(best["metrics"]):
            queue.append((p,_prefix(p,first)))

    if order=="priority":
        queue.sort(key=lambda t:t[0]["cells"])
    while queue:
        if budget is not None and fsum(charges)>=budget:
            break
        # A newly observed reversal can restore the original queue immediately.
        position=0
        if mode=="defer":
            position=next((i for i,(_,pre) in enumerate(queue) if not learner.advice(pre)),0)
        p,prefix=queue.pop(position)
        c=p["case"]
        advice=learner.advice(prefix)
        state=_eligible(prefix)
        skip=mode=="fixed_multi" and bool(state and state[1]["markers_before"]>1)
        if mode=="unmonitored":
            skip=bool(advice)
        monitor=False
        if mode in ("monitor","ask") and advice:
            counts[state[0]]+=1
            monitor=counts[state[0]]%3==0
            skip=not monitor
        if mode=="direct" or (mode=="ask" and skip):
            if cold:
                if not consume(c,"setup",batch["setup_s"]):
                    break
                cold=False
            a=batch["answers"][c]
            if not consume(c,"model",a["seconds"]):
                break
            ev.check(a["action"] in ("R","S"),"unknown model decision")
            log[-1].update(tokens=a["tokens"],action=a["action"])
            skip=a["action"]=="S"
        if skip:
            log.append(dict(case=c,kind="second",status="skipped",seconds=0.,features=advice))
            continue
        if len(p["slots"])<2:
            log.append(dict(case=c,kind="second",status="missing",seconds=0.))
            continue
        second=p["slots"][1]
        if not consume(c,"second",second["seconds"]):
            break
        ev.check(not second["control"],"invalid second purchase")
        winners[c]=replay.retain(p["baseline"],winners[c],second)
        log[-1].update(monitor=monitor,features=advice)
        if mode in ("monitor","defer","ask","unmonitored"):
            learner.observe(_observe_pair(p))
    results={c:dict(run=x["run"],score=x["score"]) for c,x in winners.items()}
    return dict(summary=dict(seconds=round(fsum(charges),6),
                score=round(fsum(r["score"] for r in winners.values()),6),
                improved=sum(r["score"]>0 for r in winners.values()),
                closed=sum(ev.closed(r["metrics"]) for r in winners.values()),
                skipped=[x["case"] for x in log if x["status"]=="skipped"],
                monitors=sum(x.get("monitor",False) for x in log),
                tokens=sum(x.get("tokens",0) for x in log),
                calls=sum(x["kind"]=="model" for x in log),
                model_s=fsum(x["seconds"] for x in log if x["kind"] in ("setup","model"))),
                results=results,trace=log,updates=learner.events[start:])


def _learn(discovery):
    # These are previously purchased ordinary pairs. Only after a purchase
    # may its realized second action serve as evidence for a future request.
    memory=Memory()
    for p in discovery:
        if len(p["slots"])>=2:
            memory.observe(_observe_pair(p))
    return memory


def _comparison(result,reference):
    actual,ref=result["results"],reference["results"]
    ev.check(actual.keys()==ref.keys(),"unpaired schedules")
    return dict(saved_s=round(reference["summary"]["seconds"]-result["summary"]["seconds"],6),
                ahead=sorted(c for c in ref if actual[c]["score"]>ref[c]["score"]),
                behind=sorted(c for c in ref if actual[c]["score"]<ref[c]["score"]),
                different_runs=sorted(c for c in ref if actual[c]["run"]!=ref[c]["run"]))


def _stress(discovery,checks,reference,*,count=32):
    """Change BOTH the learning order and queue order, without changing membership.

    This deliberately drops size sorting during the stress check. Otherwise
    arrival-order perturbations would do nothing except break exact ties.
    """
    rows=[]
    for i in range(count):
        def key(p):
            return ev.digest(["order-32",i,p["case"]])
        memory=_learn(sorted(discovery,key=key))
        order=sorted(checks,key=key)
        result=stream(order,"monitor",memory=memory,order="arrival")
        rows.append(dict(seed=i,monitors=result["summary"]["monitors"],
                         skipped=result["summary"]["skipped"],**_comparison(result,reference)))
    return dict(permutations=count,with_loss=sum(bool(v["behind"]) for v in rows),
                with_savings=sum(v["saved_s"]>0 for v in rows),
                min_saved_s=min(v["saved_s"] for v in rows),
                mean_saved_s=round(fsum(v["saved_s"] for v in rows)/count,6),
                max_saved_s=max(v["saved_s"] for v in rows),rows=rows)


def study(root31):
    """Reconstruct an exploratory scheduling experiment from signed R31 development exports.

    Costs are serialized branch seconds, optionally including the billed
    historical model invocations. Baselines, controls and old rechecks are
    itemized once and are not incremental expenses of an offline replay.
    """
    root=Path(root31)
    projects=history.cohort(root/"R30",root/"seed.json")
    discovery,checks=projects[:20],projects[20:]
    models=_models(root,projects)
    memory=_learn(discovery)
    reference=replay.replay(checks,"serial")
    fees=dict(discovery=history.cost(discovery),evaluation=history.cost(checks),
              historical_models_s={n:batch["setup_s"]+fsum(a["seconds"] for a in batch["answers"].values())
                                   for n,batch in models.items()})
    panels={}
    for budget in (2400,3600,None):
        arms={m:replay.replay(checks,m,budget) for m in ("small_first","fixed","adaptive")}
        arms.update({m:history.stream(checks,m,budget) for m in ("no_second","no_um_second")})
        for mode in ("fixed_all","fixed_multi","monitor","unmonitored","defer"):
            arms[mode]=stream(checks,mode,memory=memory,budget=budget)
        if budget is None:
            for size,batch in models.items():
                for mode in ("direct","ask"):
                    arms[mode+size]=stream(checks,mode,memory=memory,batch=batch)
            arms["cold"]=stream(checks,"monitor")
        for v in arms.values():
            v["vs_full"]=_comparison(v,reference)
            v["vs_fixed"]=_comparison(v,arms["fixed_all"])
            v["vs_fixed_multi"]=_comparison(v,arms["fixed_multi"])
        panels["full" if budget is None else str(budget)]=arms
    monitored=panels["full"]["monitor"]
    saved=monitored["vs_full"]["saved_s"]
    fees.update(marginal_saved_s=saved,
                net_if_buying_discovery_branches_s=round(saved-fees["discovery"]["ordinary_s"],6),
                net_if_buying_all_discovery_s=round(saved-fees["discovery"]["all_measured_s"],6))
    return dict(schema="r2g-learning-32-v1",legacy_only=True,replay=True,promotion_authorized=False,
                discovery=[p["case"] for p in discovery],checks=[p["case"] for p in checks],
                historical_ppa=history.physical(projects)["all"],
                reference=reference["summary"],rules=memory.rules,learning=memory.events,
                costs=fees,panels=panels,stress=_stress(discovery,checks,reference))
