"""Sealed R31 reproduction. No EDA, model calls, active database or service changes."""
from __future__ import annotations

from itertools import combinations
from math import fsum
from pathlib import Path

from . import (harness_guard31 as guard, harness_conditions30 as cond, harness_editor31 as editor,
               harness_escalation31 as escalation, harness_evolution as he,
               harness_growth31 as growth, harness_history31 as history,
               harness_joint as joint, harness_lab as lab, harness_physical as ph,
               harness_source31 as source, harness_study30 as old, rsi_evidence as ev)
from .harness_study29 import read, write, snapshot

PANEL="3965ce56b78213b5067cb7ed234462b174b8322bb703f8f723dd0e230ba0791f"
MANIFEST="4ccb0dc1c1d7ccf1341b2596a22378e7088c0384391e675a32dca1caea6de3d7"
TRAIN="514fa9c21e87483895fdda144f38fd44847fac43eb0819bb9e5d0a9a4d729554"
EXCLUSION="55d20fcdccffa7dbd20299d79455aaf15fa79f6807740e425062f8128a70a45e"
BATCHES={"0.5":"000e041ca91a8ed0ee5091a8b50cf269b2e237d68039940463fe49b4ece4b347",
         "1.5":"93659c2d2d0c63f6aad3527d32e42499dce414760f3aa5f8af33c8ca5835a330"}
LIMIT=growth.LIMIT
MODELS={"0.5":"small","1.5":"large"}


def train(root):
    b=root/"R30"
    plan,split,projects,controls,_=old.cohort(b)
    rows=old.audit(b,b/"physical",compact=True)
    ledger=growth.Ledger(split)
    for c in plan["discovery"]+plan["challenge"]:
        ledger.record(projects[c],controls[c],rows[c+"/light"])
    tasks=ledger.tasks()
    ev.check(tasks==read(root,"editor-input") and ev.digest(tasks)==TRAIN
             and ledger.rows==read(root,"training"),"invalid paid teaching history")
    weights=read(b,"weights")
    batches={}
    edits={}
    for n in MODELS:
        identity="Qwen2.5-"+n+"B@"+ev.digest(weights[n])
        batch=read(root,"q"+n)
        ev.check(ev.digest(batch)==BATCHES[n],"changed editor batch")
        edits[n]=editor.verify(tasks,batch,model=identity,weights=weights[n])
        batches[n]=(identity,batch,weights[n])
    return ledger,batches,edits


def cohort(root):
    fresh=read(root,"fresh")
    manifest=read(root,"manifest")
    excluded=read(root,"exclusion")
    split=root/"R30/legacy/R26/inputs/split.json"
    reserved=ev.reserved_families(split,include_train=True)
    ev.check(ev.digest(fresh)==PANEL and ev.digest(manifest)==MANIFEST
             and ev.digest(excluded)==EXCLUSION
             and {r[1] for r in fresh}-set(manifest)=={excluded["case"]}
             and excluded["reason"]=="reserved_folder" and ev.number(excluded["seconds"])
             and excluded["seconds"]>0 and reserved.intersection(excluded["origin_folders"]),
             "panel, screening or provenance drift")
    projects={}
    for row in fresh:
        c=row[1]
        if c in manifest:
            p=source.screen(root/"baseline"/c,row,manifest_sha=manifest[c])
            lab.eligible(p,split)
            projects[c]=p
    old_projects=history.cohort(root/"R30",root/"seed.json")
    for a,b in combinations(old_projects+list(projects.values()),2):
        ev.check(not he.overlaps(lab.source(a),lab.source(b)),"non-independent comparison")
    return projects,split


def requests(p,control,edits,split):
    label=cond.symptom(p,control)
    if not joint.plan(p,control,split=split,order="light")["eligible"]:
        return {}
    programs={"light":growth.LIGHT}
    for n,tag in MODELS.items():
        if label in edits[n]:
            program=edits[n][label]["program"]
            if program not in programs.values():
                programs[tag]=program
    return {tag:lab.request(p,Path(p["source"]).parent,tag,op,LIMIT,split=split)
            for tag,op in programs.items()}


def audit(root,directory,*,compact=False):
    _,_,edits=train(root)
    projects,split=cohort(root)
    rows={}
    jobs={}
    for c,p in projects.items():
        folder=directory/c/"control"
        spec=lab.request(p,Path(p["source"]).parent,"control",None,LIMIT,split=split)
        ev.check(read(folder,"request")==spec,"control request changed")
        ctrl=ph.verify(folder,p,compact=compact)
        ev.check(ctrl["ok"] and ctrl["seconds"]<=LIMIT,"missing or late control")
        rows[c+"/control"]=ctrl
        for name,request in requests(p,ctrl,edits,split).items():
            path=directory/c/name
            ev.check(read(path,"request")==request,"changed program or purchase")
            jobs[c+"-"+name]=request
            rows[c+"/"+name]=ph.verify(path,p,control=ctrl,compact=compact)
    probes=guards(root)
    followup=read(root,"followup")
    ev.check(ev.digest(followup)=="91c273a376a1484ac8ce5b604956ebf5e753aa083dc4aeb6efb5883b1647a6fa"
             and set(jobs)|set(followup)==set(probes),"diagnostic program coverage")
    for name,req in followup.items():
        c,tag=name.split("-")
        original=c+"-"+tag.removeprefix("retry")
        ctrl=rows[c+"/control"]
        op=guard.alternative(jobs[original]["program"],probes[original])
        path=directory/c/tag
        ev.check(op and guard.verify(ctrl,op,probes[name],5) and req==read(path,"request")
                 and req==lab.request(projects[c],Path(projects[c]["source"]).parent,tag,op,LIMIT,split=split),
                 "wrong follow-up receipt")
        rows[c+"/"+tag]=ph.verify(path,projects[c],control=ctrl,compact=compact)
    ev.check(jobs==read(root,"purchases") and set(rows)=={
        str(v.parent.relative_to(directory)) for v in directory.glob("*/*/result.json")},
        "incomplete or extra purchases")
    if compact:
        ev.check(rows==read(root,"receipts"),"unverified compact archive")
    return rows


def _arm(p,ctrl,row):
    floor=joint.incumbent(p,ctrl)
    kept=floor
    reason="retain"
    gain=cost=0.
    comparison=None
    if row:
        cost=row["seconds"]
        reason,gain=cond.decision(p,ctrl,row)
        if row["ok"] and cost<=LIMIT:
            comparison=joint.compare(lab.baseline(p),floor["metrics"],row["metrics"])
        if gain:
            ev.check(comparison and comparison["gain"]==gain,"protection drift")
            kept=dict(id=row["id"],metrics=row["metrics"],receipt=row["receipt"],score=comparison["score"])
    return dict(before=floor["receipt"],selected=kept["receipt"],id=kept["id"],case=p["case"],
                score=kept["score"],gain=gain,reason=reason,seconds=cost,closed=ev.closed(kept["metrics"]),
                attempt=row["receipt"] if row else None,comparison=comparison)


def _summary(arm,reference,model_s=0.):
    score=fsum(r["score"] for r in arm.values())
    extra=fsum(r["seconds"] for r in arm.values())
    base=fsum(r["seconds"] for r in reference.values())
    return dict(score=score,extra_s=extra,model_s=model_s,total_s=extra+model_s,
                saved_s=base-extra-model_s,
                improved=[c for c,r in arm.items() if r["score"]>0],
                rescues=[c for c,r in arm.items() if r["gain"]>0],
                closed=[c for c,r in arm.items() if r["closed"]],
                ahead=[c for c,r in arm.items() if r["score"]>reference[c]["score"]],
                behind=[c for c,r in arm.items() if r["score"]<reference[c]["score"]])


def _vs_light(project,control,ref,trial):
    """A higher standalone score can still regress a protected timing path."""
    if not ref or not trial:
        return None
    reason,_=cond.decision(project,control,ref)
    if reason in ("timeout","failed","unchanged_proof"):
        return dict(accepted=False,risks=["inconclusive_reference"],gain=0.)
    trial_reason,gain=cond.decision(project,control,trial)
    if not gain:
        return dict(accepted=False,risks=[trial_reason],gain=0.)
    floor=joint.incumbent(project,control,[ref])
    return joint.compare(lab.baseline(project),floor["metrics"],trial["metrics"])


def review_advice(p,ctrl,edit,paid):
    """Check the diagnostic and first route independently of the experimental Tcl."""
    from . import harness_specialists29 as roles, harness_forge as forge
    base=lab.baseline(p)
    m=ctrl["metrics"]
    risks=joint.compare(base,base,m)["risks"]
    focus=edit["focus"]
    checks={"tns":{"setup_tns"},"wns":{"setup_wns"},"endpoints":{"setup_violating_endpoints"},
            "hold":{"hold_tns","hold_wns","hold_violating_endpoints"},"drc":{"drc","drc_rule"},
            "ppa":{"area","power","leakage"}}
    route=edit["route"]
    entry=dict(focus=focus,detected=sorted(checks[focus].intersection(risks)),
               risks=risks,route=route,promotion_authorized=False)
    if route=="specialist":
        role={"drc":"physical","hold":"physical","ppa":"ppa"}.get(focus,"timing")
        pick=next((v for v in roles.specialists(m,[]) if v["role"]==role),None)
        if pick is None:
            return dict(entry,status="abstained")
        entry["specialist"]=pick
        op=pick["program"]
    elif route=="skip":
        # A skip proposal alone is not evidence that the light attempt has no value.
        return dict(entry,status="would_miss_gain" if cond.decision(p,ctrl,paid["light"])[1]
                    else "requires_confirmation")
    else:
        ev.check(route in ("light","default"),"unsupported editor route")
        op=growth.LIGHT if route=="light" else forge.synthesize(m)
    row=next((r for r in paid.values() if r["program"]==op),None)
    return dict(entry,program=op,status="measured" if row else "unmeasured",
                outcome=_arm(p,ctrl,row) if row else None)


def stream(root,rows,dest):
    ledger,batches,edits=train(root)
    projects,split=cohort(root)
    policy=growth.Revision(ledger,list(batches.values()))
    # A separate ordinary stream has no access to the extra trial outcomes.
    routine=growth.Revision(ledger,[])
    split30=ledger.split
    frozen=cond.Memory(split30)
    _,_,earlier,prefix,_=old.cohort(root/"R30")
    verified=old.audit(root/"R30",root/"R30/physical",compact=True)
    for item in ledger.rows:
        c=item["case"]
        frozen.observe(earlier[c],prefix[c],verified[c+"/light"])
    recommendations=0
    test=ledger.fit()
    archive=dest/"stream"
    archive.mkdir()
    snapshot(archive/"initial",policy)
    arms={k:{} for k in ["light","threshold-shadow","reference30","validated-shadow","ordinary",*MODELS]}
    diagnostics={}
    advice={n:{k:dict(cases={}) for k in edits[n]} for n in MODELS}
    for c,p in projects.items():
        ctrl=rows[c+"/control"]
        label=cond.symptom(p,ctrl)
        paid={row["id"]:row for row in rows.values() if row["case"]==c and row["id"]!="control" and not row["id"].startswith("retry")}
        ref=paid.get("light")
        plan=policy.plan(p,ctrl)
        values=growth.features(p,ctrl)
        match=bool(ref and test and growth.match(test,values))
        evidence=frozen.reference_evidence(p,ctrl,"light")
        fixed=evidence["skip"]
        by_program={ev.digest(r["program"]):r for r in paid.values()}
        def execute(action,program,limit):
            ev.check(limit==LIMIT and ev.digest(program) in by_program,"unmeasured policy choice")
            return by_program[ev.digest(program)]
        ordinary_plan=routine.plan(p,ctrl)
        if ordinary_plan["action"]=="skip":
            recommendations+=1
        monitor=ordinary_plan["action"]=="skip" and recommendations%3==0
        ordinary=routine.run(p,ctrl,execute=execute,monitor=monitor)
        observed=ref if ordinary["events"] else None
        if observed:
            routine.validate(p,ctrl,observed,[])
        before=policy.run(p,ctrl,execute=execute)
        chosen=None if not before["events"] else by_program[ev.digest(before["events"][0]["program"])]
        for name,row in (("light",ref),("threshold-shadow",None if match else ref),
                         ("reference30",None if fixed else ref),("validated-shadow",chosen),("ordinary",observed)):
            arms[name][c]=_arm(p,ctrl,row)
        ev.check(before["selected"]==arms["validated-shadow"][c]["selected"] and
                 ordinary["selected"]==arms["ordinary"][c]["selected"],"dispatch mismatch")
        for n in MODELS:
            trial=None
            if ref:
                for key,edit in edits[n].items():
                    test=edit["condition"]
                    if (test==label if isinstance(test,str) else growth.match(test,values)):
                        advice[n][key]["cases"][c]=review_advice(p,ctrl,edit,paid)
            if ref and label in edits[n]:
                op=edits[n][label]["program"]
                ev.check(ev.digest(op) in by_program,"unmeasured model proposal")
                trial=by_program[ev.digest(op)]
            arms[n][c]=dict(_arm(p,ctrl,trial),unsupported=bool(ref and label not in edits[n]),
                            vs_light=_vs_light(p,ctrl,ref,trial))
        event=None
        if ref:
            event=policy.validate(p,ctrl,ref,[v for k,v in paid.items() if k!="light"])
        diagnostics[c]=dict(plan=plan,features=values,base=lab.baseline(p),metal=ctrl["metrics"],
                             event=event,threshold_match=match,reference30_skip=fixed,reference30_evidence=evidence,
                             ordinary=ordinary,monitor=monitor)
        snapshot(archive/c,policy)
    snapshot(dest/"ordinary-final",routine)
    billing={}
    suggestions=dest/"candidates"
    suggestions.mkdir()
    for n,(identity,data,weights) in batches.items():
        charges=fsum(v["seconds"] for v in data["answers"].values())
        billing[n]=dict(calls=data["calls"],tokens=data["tokens"],setup_s=data["setup_s"],
                        inference_s=charges,model_s=data["setup_s"]+charges)
        folder=suggestions/n
        folder.mkdir()
        for key,task in ledger.tasks().items():
            current=folder/key
            current.mkdir()
            for filename,content in editor.render(task,data["answers"][key],model=identity).items():
                ev.check(Path(filename).name==filename,"unsafe output path")
                with (current/filename).open("x") as f:
                    f.write(content)
            files={f.name:f.read_bytes().decode("utf-8") for f in current.iterdir()}
            advice[n][key]["artifacts"]=editor.verify_files(task,data["answers"][key],files,model=identity)
    write(dest,"advice",advice)
    summaries={name:_summary(arm,arms["light"],billing.get(name,{}).get("model_s",0.))
               for name,arm in arms.items()}
    for n in MODELS:
        pairs={c:t["vs_light"] for c,t in arms[n].items() if t["vs_light"] is not None}
        summaries[n].update(paired=len(pairs),protected_wins=[c for c,d in pairs.items() if d["accepted"]])
    signoff=fsum(p["baseline_signoff_s"] for p in projects.values())
    excluded=read(root,"exclusion")["seconds"]
    control_s=fsum(row["seconds"] for row in rows.values() if row["id"]=="control")
    total=fsum(r["seconds"] for r in rows.values())
    model=fsum(m["model_s"] for m in billing.values())
    reference=control_s+signoff+excluded+summaries["light"]["extra_s"]
    cost=dict(controls_s=control_s,signoff_s=signoff,excluded_screen_s=excluded,physical_s=total,
              old_light_s=fsum(row["seconds"] for row in ledger.rows),
              editor_s=model,n=len(rows),physical_success=sum(r["ok"] for r in rows.values()),
              actual_s=total+model+signoff+excluded,reference_s=reference,
              extra_validation_and_learning_s=total+model+signoff+excluded-reference)
    followup_s=fsum(row["seconds"] for row in rows.values() if row["id"].startswith("retry"))
    # The first local script harness aborted on a nonzero exit after
    # printing an elapsed value rounded to milliseconds. Charge the upper
    # rounding bound for that additional diagnostic, not a second vote.
    probe_s=fsum(r["seconds"] for r in guards(root).values())+1.834
    cost.update(primary_physical_s=total-followup_s,followup_s=followup_s,preflight_s=probe_s,
                preflight_extra_error_s_upper=1.834,primary_actual_s=cost["actual_s"]-followup_s)
    cost["actual_s"]+=probe_s
    cost["extra_validation_and_learning_s"]+=probe_s
    cost["net_saved_s"]=reference-cost["actual_s"]
    cost["net_if_collecting_s"]=cost["net_saved_s"]-cost["old_light_s"]
    summaries["validated-shadow"]["evidence_cost_s"]=cost["extra_validation_and_learning_s"]
    summaries["validated-shadow"]["note"]="Diagnostic shadow only. Validation was separately paid."
    # This is a separate, prospective update-admission check. The research
    # batch was deliberately purchased in full regardless of the decision.
    limits={label:growth.gate(task,remaining=len(projects),budget=1200,setup_s=10,inference_s=30)
            for label,task in ledger.tasks().items()}
    write(dest,"arms",arms)
    write(dest,"diagnostics",diagnostics)
    return dict(fresh=summaries,cost=cost,editors=billing,learned=test,ordinary_gate=limits,
                cases=list(projects),revision=policy.revision,promotion_authorized=False)


def study(root,dest):
    rows=audit(root,root/"physical",compact=True)
    hist=history.study(root/"R30",root/"seed.json")
    route=escalation.study(root/"R30")
    dest.mkdir(mode=0o700)
    summary=stream(root,rows,dest)
    summary.update(legacy={k:r["summary"] for k,r in hist["legacy"]["full"].items()},
                   sources=len(hist["order"])+len(summary["cases"]))
    write(dest,"guard",guard_comparison(root,rows,retry=False))
    write(dest,"retry",guard_comparison(root,rows,retry=True))
    write(dest,"history",hist)
    write(dest,"routing",route)
    write(dest,"summary",summary)
    return summary


def _run(args):
    print(lab._json(study(args.study,args.output)))
    return 0


def add_cli(cmds,run):
    p=cmds.add_parser("growth",help="核验日常经验学习、模型提案和独立开发复查")
    p.add_argument("--study",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.set_defaults(fn=run,operation=_run)


def guards(root):
    tests={f.stem:read(f.parent,f.stem) for f in (root/"probes").glob("*.json")}
    ev.check(ev.digest(tests)=="8a4254ba27fb8408dcf5b1cc3e7efdfdf911381b3a43851813cb13229f19d9b8",
             "different diagnostic run")
    return tests


def guard_comparison(root,rows,*,retry):
    """Replay only matched, paid programs. Never turn a preflight pass into a score."""
    projects,split=cohort(root)
    trace=guards(root)
    table={}
    for c,p in projects.items():
        ctrl=rows[c+"/control"]
        candidates={ev.digest(r["program"]):r for r in rows.values() if r["case"]==c and r["id"]!="control"}
        def probe(program,limit):
            ref=candidates[ev.digest(program)]
            return trace[c+"-"+ref["id"]]
        def execute(action,program,limit):
            return candidates[ev.digest(program)]
        for row in candidates.values():
            if row["id"].startswith("retry"):
                continue
            key=c+"-"+row["id"]
            result=guard.run(p,ctrl,row["program"],split=split,preflight=probe,execute=execute,
                             budget=260,retry=retry)
            direct=_arm(p,ctrl,row)
            table[key]=dict(result,direct_s=row["seconds"],direct_gain=direct["gain"],
                            direct_reason=direct["reason"],saved_s=row["seconds"]-result["total_s"])
    def summary(items):
        return dict(calls=len(items),direct_s=fsum(t["direct_s"] for _,t in items),
                    probe_s=fsum(t["probe_s"] for _,t in items),
                    guarded_s=fsum(t["total_s"] for _,t in items),saved_s=fsum(t["saved_s"] for _,t in items),
                    held=[key for key,t in items if not t["events"]],
                    missed=[key for key,t in items if t["direct_gain"]>t["gain"]],
                    gained=[key for key,t in items if t["direct_gain"]<t["gain"]])
    return dict(all=summary(list(table.items())),models=summary(
        [(key,t) for key,t in table.items() if not key.endswith("-light")]),
        light=summary([(key,t) for key,t in table.items() if key.endswith("-light")]),
        leave_one_out={c:summary([(key,t) for key,t in table.items() if t["case"]!=c])
                       for c in sorted({t["case"] for t in table.values()})},cases=table)
