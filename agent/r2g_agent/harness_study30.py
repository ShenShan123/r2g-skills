"""Reproducible R30 development comparison from sealed receipts. No EDA, network or writes to policy."""
from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import fsum
from pathlib import Path

from . import (harness_conditions30 as conditions, harness_evolution as he,
               harness_forge as forge, harness_joint as joint, harness_lab as lab,
               harness_physical as ph, harness_proposal30 as mp, harness_study29 as old,
               rsi_evidence as ev)
from .harness_study29 import read, write, snapshot

MODELS={"0.5":"compact","1.5":"large"}
LIMIT=240


def cohort(root):
    legacy=root/"legacy"
    enrollment,split,projects,_=old.cohort(legacy)
    retained=old.audit(legacy,legacy/"physical",compact=True)
    plan=read(root,"plan")
    focus=plan["discovery"]+plan["challenge"]
    cases=focus+plan["safe"]
    ev.check(len(cases)==len(set(cases))==15 and set(cases)==set(enrollment["controls"])
             and len(focus)==9 and len(plan["discovery"])==5 and plan["limit"]==LIMIT
             and plan["score_weight"]==.55 and plan["budgets"]==[240,320,480]
             and plan["models"]==list(MODELS) and len(plan["previous"])==3,
             "incomplete development panel")
    controls={c:retained[c+"/control"] for c in cases}
    ev.check({c:r["receipt"] for c,r in controls.items()}==plan["controls"],"control drift")
    for c,d in combinations(cases,2):
        ev.check(not he.overlaps(lab.source(projects[c]),lab.source(projects[d])),"related designs")
    for c in cases:
        lab.eligible(projects[c],split)
        symptom=conditions.symptom(projects[c],controls[c])
        ev.check((symptom in ("both","wns_only","tns_only") if c in focus else symptom=="safe"),
                 "changed cohort")
    return plan,split,projects,controls,retained


def _models(root, plan, projects, controls):
    focus=plan["discovery"]+plan["challenge"]
    tasks={c:mp.task(lab.baseline(projects[c]),controls[c]["metrics"]) for c in focus}
    ev.check(tasks==read(root,"input"),"model payload drift")
    weights=read(root,"weights")
    answers={}
    billing={}
    for n in MODELS:
        data=read(root,"q"+n)
        w=weights[n]
        model="Qwen2.5-"+n+"B@"+ev.digest(w)
        a=data["answers"]
        ev.check(data["model"]==model and data["hashes"]==w and data["request"]==ev.digest(tasks)
                 and set(w)=={"config.json","tokenizer_config.json","model.safetensors","tokenizer.json"}
                 and all(ev.HEX.fullmatch(v) for v in w.values())
                 and set(a)==set(tasks) and data["calls"]==len(a) and data["device"]=="cpu"
                 and data["precision"]=="fp32" and ev.number(data["setup_s"]) and data["setup_s"]>=0
                 and data["tokens"]==sum(r["tokens"] for r in a.values()),"model log drift")
        for c in tasks:
            mp.accept(tasks[c],a[c],model=model)
        answers[n]=a
        billing[n]=dict(model=model,calls=len(a),codes=dict(Counter(x["code"] for x in a.values())),
                        setup_s=data["setup_s"],tokens=data["tokens"],
                        inference_s=fsum(x["seconds"] for x in a.values()))
    return answers,billing


def _requests(root, plan, projects, controls, split, answers):
    by_type={}
    for c in plan["discovery"]:
        by_type.setdefault(conditions.symptom(projects[c],controls[c]),c)
    pilot=read(root,"model-pilot")
    ev.check(pilot["limit"]==LIMIT and pilot["models"]==list(MODELS)
             and len(by_type)==3 and pilot["cases"]==list(by_type.values()),"pilot selection drift")
    common,models={},{}
    for c in plan["discovery"]+plan["challenge"]:
        ctrl=controls[c]
        source=Path(ctrl["binding"]["source"]).parent
        name="auto1" if c+"/auto1" in plan["previous"] else "standard"
        jobs=[(name,forge.synthesize(ctrl["metrics"])),("light",forge.build([["setup",1,50]]))]
        if c in pilot["cases"]:
            jobs.extend((tag,answers[n][c]["program"]) for n,tag in MODELS.items())
        ev.check(len({ev.digest(p) for _,p in jobs})==len(jobs),"duplicate intervention")
        for tag,prog in jobs:
            target=models if tag in MODELS.values() else common
            target[c+"/"+tag]=lab.request(projects[c],source,tag,prog,LIMIT,split=split)
    ev.check(common==plan["requests"] and set(plan["previous"])=={k for k in common if k.endswith("/auto1")}
             and models==read(root,"model-requests"),"changed purchase or program")
    return common|models


def audit(root, directory, *, compact=False):
    """Bind all 24 matched exports to the original project, worker, plan and proposal."""
    plan,split,projects,controls,_=cohort(root)
    answers,_=_models(root,plan,projects,controls)
    purchases=_requests(root,plan,projects,controls,split,answers)
    results={str(f.parent.relative_to(directory)) for f in directory.glob("*/*/result.json")}
    ev.check(results==set(purchases),"missing or extra physical evidence")
    rows={}
    for name,request in purchases.items():
        c=request["case"]
        path=directory/name
        ev.check(read(path,"request")==request,"unplanned request")
        rows[name]=ph.verify(path,projects[c],control=controls[c],compact=compact)
    if compact:
        ev.check(rows==read(root,"receipts"),"receipt index drift")
    return rows


def _callbacks(project, ctrl, table):
    def purchase(name, recipes, limit):
        if name=="drc":
            return ctrl
        return next((s for s in project["slots"] if s["recipes"]==recipes),None)

    def execute(action, program, limit):
        ev.check(limit==LIMIT,"deadline changed")
        matched=[v for v in table.values() if v["case"]==project["case"] and v["program"]==program]
        ev.check(len(matched)==1,"unmeasured intervention")
        return matched[0]
    return purchase,execute


def _summary(cases):
    rows=cases.values()
    delta={c:r.get("improvement",r["score"]) for c,r in cases.items()}
    seconds=fsum(r["spent"] for r in rows)
    gain=fsum(delta.values())
    return dict(count=len(delta),wins=[c for c,v in delta.items() if v>0],
                closed=[c for c,r in cases.items() if r["closed"]],
                abstained=[c for c,r in cases.items() if not r["events"]],
                gain=gain,seconds=seconds,calls=sum(len(r["events"]) for r in rows),
                tokens=sum(r["bill"]["tokens"] for r in rows if r.get("bill")),
                inference_s=fsum(r["bill"]["seconds"] for r in rows if r.get("bill")),
                gain_per_100s=100*gain/seconds if seconds else None)


def _train(plan, split, projects, controls, rows, roots):
    history=joint.History()
    memory=conditions.Memory(split)
    for c in plan["discovery"]:
        p,ctrl=projects[c],controls[c]
        for name,paid in roots[c].items():
            if paid:
                history.add(p,name,gain=paid["gain"],seconds=paid["seconds"])
        for key in plan["requests"]:
            if key.startswith(c+"/"):
                row=rows[key]
                memory.observe(p,ctrl,row)
                _,gain=conditions.decision(p,ctrl,row)
                name="light" if row["id"]=="light" else "default"
                history.add(p,name,gain=gain,seconds=row["seconds"])
    return history,memory


def _paired(plan, projects, controls, rows, split, history, memory):
    focus=plan["discovery"]+plan["challenge"]
    trajectories={}
    stats={}
    for budget in plan["budgets"]:
        for label,opts in {
                "baseline":dict(max_jobs=0),
                "default":dict(max_jobs=1),
                "light":dict(max_jobs=1,order="light"),
                "default-first":dict(),
                "light-first":dict(order="light"),
                "search":dict(stop=False),
                "cost":dict(history=history),
                "conditional":dict(memory=memory,history=history,validation=True),
                "probe":dict(memory=memory,history=history,validation=True,probe=True)}.items():
            # The frozen discovery evidence is not available to the fixed arms.
            # Evaluate learned policies only on separate sources. Never append
            # challenge observations until every single-arm trajectory is fixed.
            adaptive="history" in opts
            key=f"{budget}-{label}"
            cases=plan["challenge"] if adaptive else focus
            trials={}
            for c in cases:
                p,ctrl=projects[c],controls[c]
                _,buy=_callbacks(p,ctrl,rows)
                trials[c]=joint.run(p,ctrl,split=split,budget=budget,execute=buy,**opts)
            trajectories[key]=trials
            stats[key]=dict(challenge=_summary({c:trials[c] for c in plan["challenge"]}))
            if not adaptive:
                stats[key]["all"]=_summary(trials)
    return trajectories,stats


def _cold(plan, projects, controls, rows, split, roots, history):
    common=[c for c,v in roots.items() if all(v.values())]
    diag={}
    for name in joint.ROOT_ACTIONS:
        available={c:r[name] for c,r in roots.items() if r[name]}
        measured=list(available.values())
        ratios=[r["leakage_ratio"] for r in measured]
        diag[name]=dict(count=len(measured),seconds=fsum(r["seconds"] for r in measured),
            accepted=[c for c,r in available.items() if r["accepted"]],
            closed=[c for c,r in available.items() if r["closed"]],
            drc_clean=sum(r["metrics"]["drc_violations"]==0 for r in measured),
            leakage_rejected=sum("leakage" in r["risks"] for r in measured),
            leakage_range=[min(ratios),max(ratios)],missing=sorted(set(roots)-set(available)),
            paired_seconds=fsum(available[c]["seconds"] for c in common),
            paired_drc_clean=sum(available[c]["metrics"]["drc_violations"]==0 for c in common))
    arms={}
    for budget in (480,720):
        for label in (*joint.ROOT_ACTIONS,"cost"):
            arm={}
            for c in common:
                if label=="cost" and c in plan["discovery"]:
                    continue
                p,ctrl=projects[c],controls[c]
                purchase,execute=_callbacks(p,ctrl,rows)
                result=joint.run_flow(p,split=split,purchase=purchase,execute=execute,budget=budget,
                                      start="drc" if label=="cost" else label,
                                      history=history if label=="cost" else None)
                ev.check(result["missing"] is None,"censored trajectory")
                arm[c]=result
            arms[str(budget)+"-"+label]=arm
    return arms,diag,{k:dict(matched=_summary(v),unseen_by_scheduler=_summary(
        {c:r for c,r in v.items() if c not in plan["discovery"]})) for k,v in arms.items()}


def _keep(plan, projects, controls, legacy, split):
    # Use R29 light in its entirety, including its earlier default on the seed.
    prior={"C02113":"eco1","C03366":"big"}
    retained={}
    def no_purchase(*args):
        raise ValueError("new spending on a protected case")
    for c in plan["safe"]:
        ctrl=controls[c]
        chosen=legacy[c+"/"+prior[c]] if c in prior else ctrl
        result=joint.run(projects[c],ctrl,split=split,execute=no_purchase,budget=480,
                         prior=[chosen] if c in prior else [])
        ev.check(result["selected"]==chosen["receipt"] and result["improvement"]==0
                 and not result["spent"],"retention regression")
        retained[c]=result
    return retained


def _pilot(pilot, answers, projects, controls, rows, split):
    arms={}
    for label in ("default","light",*MODELS):
        trials={}
        for c in pilot:
            p,ctrl=projects[c],controls[c]
            _,execute=_callbacks(p,ctrl,rows)
            opts={}
            if label in MODELS:
                a=answers[label][c]
                opts=dict(model=a["model"],provider=lambda payload:a)
            elif label=="light":
                opts=dict(order="light")
            result=joint.run(p,ctrl,split=split,execute=execute,budget=LIMIT,max_jobs=1,**opts)
            if label in MODELS:
                ev.check(result["events"][0]["id"]==MODELS[label],"model misattribution")
            trials[c]=result
        arms[label]=trials
    return arms,{k:_summary(v) for k,v in arms.items()}


def _stream(plan, projects, controls, rows, split, dest, *, mode):
    """Selected-only learning. Do not use the unpurchased sibling as a negative example."""
    session=joint.Session(split)
    for c in plan["discovery"]:
        session.seed(projects[c],controls[c],[rows[k] for k in plan["requests"] if k.startswith(c+"/")])
    dest.mkdir()
    snapshot(dest/"discovery",session.memory)
    trajectory={}
    for c in plan["challenge"]:
        _,execute=_callbacks(projects[c],controls[c],rows)
        if mode=="reference":
            trajectory[c]=session.reference(projects[c],controls[c],execute=execute,budget=480)
        else:
            trajectory[c]=session.visit(projects[c],controls[c],execute=execute,budget=480,probe=mode=="probe")
        snapshot(dest/c,session.memory)
    write(dest,"journal",session.journal)
    write(dest,"trajectory",trajectory)
    return _summary(trajectory)


def study(root,dest):
    plan,split,p,ctrl,legacy=cohort(root)
    rows=audit(root,root/"physical",compact=True)
    answers,billing=_models(root,plan,p,ctrl)
    roots={c:joint.report_roots(p[c],ctrl[c]) for c in plan["controls"]}
    history,memory=_train(plan,split,p,ctrl,rows,roots)
    warm,arms=_paired(plan,p,ctrl,rows,split,history,memory)
    cold,diag,flow=_cold(plan,p,ctrl,rows,split,roots,history)
    keep=_keep(plan,p,ctrl,legacy,split)
    pilot=read(root,"model-pilot")["cases"]
    trials,models=_pilot(pilot,answers,p,ctrl,rows,split)
    dest.mkdir(mode=0o700)
    streams={k:_stream(plan,p,ctrl,rows,split,dest/k,mode=k) for k in ("strict","probe","reference")}
    evidence={}
    for c in plan["controls"]:
        base=lab.baseline(p[c])
        retained=joint.incumbent(p[c],ctrl[c],[legacy[c+"/"+keep[c]["id"]]] if (
            c in keep and keep[c]["id"]!="control") else [])
        record=dict(baseline=base,retained=retained,control=ctrl[c]["metrics"],
                    symptom=conditions.symptom(p[c],ctrl[c]),variants={})
        for r in rows.values():
            if r["case"]!=c:
                continue
            reason,gain=conditions.decision(p[c],ctrl[c],r)
            record["variants"][r["id"]]=dict(seconds=r["seconds"],program=r["program"],metrics=r["metrics"],
                receipt=r["receipt"],reason=reason,gain=gain,
                comparison=joint.compare(base,retained["metrics"],r["metrics"]) if r["ok"] else None)
        evidence[c]=record
    # Reconstruct all fixed-pair evidence only after all adaptive decisions.
    # A diagnostic retest of a failed rule cannot count as a new validation.
    snapshot(dest/"seed",memory)
    development=[lab.source(p[c]) for c in plan["discovery"]]
    for c in plan["challenge"]:
        for key in plan["requests"]:
            if key.startswith(c+"/"):
                memory.observe(p[c],ctrl[c],rows[key],phase="challenge",development=development)
    snapshot(dest/"all-pairs",memory)
    for key in read(root,"model-requests"):
        c=rows[key]["case"]
        memory.observe(p[c],ctrl[c],rows[key])
    snapshot(dest/"with-models",memory)
    new={k:r for k,r in rows.items() if k not in plan["previous"]}
    cost=dict(legacy_controls_s=fsum(v["seconds"] for v in ctrl.values()),
        legacy_other_s=fsum(v["seconds"] for v in legacy.values() if v["id"]!="control"),
        legacy_roots_s=fsum(v["seconds"] for r in roots.values() for k,v in r.items() if k!="drc" and v),
        legacy_pairs_s=fsum(rows[k]["seconds"] for k in plan["previous"]),
        all_pairs_s=fsum(rows[k]["seconds"] for k in plan["requests"]),
        discovery_pairs_s=fsum(v["seconds"] for k,v in rows.items() if k in plan["requests"]
                                and v["case"] in plan["discovery"]),
        pilot_s=fsum(v["seconds"] for v in rows.values() if v["id"] in MODELS.values()),
        new_s=fsum(v["seconds"] for v in new.values()),new_jobs=len(new),
        new_success=sum(v["ok"] for v in new.values()),models=billing,
        indexed_rows=len(rows)+len(legacy)+sum(1 for r in roots.values() for k,v in r.items()
                                               if k!="drc" and v))
    summary=dict(cost=cost,arms=arms,stream=streams,roots=diag,flow=flow,pilot=models,
                 protected_score=fsum(v["score"] for v in keep.values()),
                 protected_cases=len(keep),promotion_authorized=False)
    for name,content in (("summary",summary),("physical",evidence),("roots",roots),("pilot",trials),
                         ("warm",warm),("cold",cold),("protected",keep)):
        write(dest,name,content)
    return summary


def _run(args):
    print(lab._json(study(args.study,args.output)))
    return 0


def add_cli(cmds, run):
    p=cmds.add_parser("joint",help="核验多分支调度、时序恢复和条件经验")
    p.add_argument("--study",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.set_defaults(fn=run,operation=_run)
