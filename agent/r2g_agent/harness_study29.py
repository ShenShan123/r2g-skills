"""Audited development evaluation for post-CTS default failures.

A study is a frozen set of signed comparisons, not a provider of live policy.
Rebuild each trajectory using the controller's paid-prefix interface.
"""
from __future__ import annotations

from collections import Counter
import json
from math import fsum
from pathlib import Path

from . import (harness_evolution as he, harness_lab as lab,
               harness_physical as ph, harness_promotion as hp, harness_rescue as rescue,
               rsi_evidence as ev, rsi_runs)


def read(folder, name):
    return json.loads((folder/(name+".json")).read_bytes())


def write(folder, name, content):
    with (folder/(name+".json")).open("x",encoding="utf-8") as dest:
        dest.write(lab._json(content))


def snapshot(folder, state):
    folder.mkdir(mode=0o700)
    for filename, text in state.render().items():
        ev.check(Path(filename).name==filename, "invalid experience path")
        with (folder/filename).open("x",encoding="utf-8") as dest:
            dest.write(text)


def cohort(root):
    split=root/"R26/inputs/split.json"
    reserved=ev.reserved_families(split,include_train=True)
    # Older records are suitable for screening only. They lack the paired
    # RVT control and the PPA proof required to make a rescue claim.
    rows=read(root,"seed20")
    current={}
    eligible={}
    for h in (root/"R26/prior",root/"R26"):
        for p in rsi_runs.load_runs(h):
            if p["aliases"]:
                continue
            case=p["case"]
            record=he.episode(p)
            ev.check(case not in current and record, "incomplete ordinary branch")
            current[case]=p
            rows.append(record)
            try:
                lab.eligible(p,split)
            except ValueError:
                continue
            eligible[case]=p
    seen=he.Evolution()
    screening=[]
    for row in rows:
        case=row["case"]
        ev.check(row["family"] not in reserved and ev.Origin.read(row["origin"]).folders.isdisjoint(reserved)
                 and seen.observe(row), "duplicate or protected screening case")
        screening.append(dict(case=case,context=row["context"],family=row["family"],
                              source="current" if case in current else "earlier",
                              eligible=case in eligible,receipt=row["receipt"]))
    plan=read(root,"enrollment")
    ev.check(set(plan["controls"])==set(eligible) and len(plan["controls"])==len(eligible)
             and len(plan["order"])==len(set(plan["order"])) and plan["order"][0]==plan["seed"]
             and plan["protocol"]=="rescue29" and plan["threshold"]==2
             and plan["limit"]==240 and plan["seconds"]==480, "changed enrollment or protocol")
    return plan,split,eligible,screening


def audit(root, directory, *, compact=False):
    """Verify all artifacts on initial collection. Replay matches a sealed index."""
    plan,split,projects,_=cohort(root)
    rows={}
    entered=[]
    for c in plan["controls"]:
        p=projects[c]
        ctrl=ph.verify(directory/c/"control",p,compact=compact)
        rows[c+"/control"]=ctrl
        blocked=rescue.eligible_control(p,ctrl,split)
        if not blocked:
            entered.append(c)
        for path in sorted((directory/c).glob("*/result.json")):
            folder=path.parent
            if folder.name=="control":
                continue
            ev.check(not blocked and read(folder,"request")["limit"]==plan["limit"],
                     "ineligible branch or deadline drift")
            rows[c+"/"+folder.name]=ph.verify(folder,p,control=ctrl,compact=compact)
    ev.check(set(entered)==set(plan["order"]) and set(rows)=={
        str(f.parent.relative_to(directory)) for f in directory.glob("*/*/result.json")},
        "unexpected or omitted measurement")
    if compact:
        ev.check(rows==read(root,"receipts"), "different from full physical index")
    return rows


def _answers(folder, tasks, weights, size, reverse):
    name="Qwen2.5-"+size+"B@"+ev.digest(weights)
    data=read(folder,"q"+size)
    ev.check(data["request"]==ev.digest(tasks) and data["model"]==name and data["hashes"]==weights
             and set(weights)=={"config.json","tokenizer_config.json","model.safetensors","tokenizer.json"}
             and all(ev.HEX.fullmatch(v) for v in weights.values())
             and data["precision"]=="fp32" and data["device"]=="cpu"
             and ev.number(data["setup_s"]) and data["setup_s"]>=0 and
             data["answers"].keys()==tasks.keys() and data["calls"]==2*len(tasks)
             and data["tokens"]==sum(a["tokens"] for a in data["answers"].values()),
             "incomplete model run")
    for c,a in data["answers"].items():
        rescue.check_answer(tasks[c],a,model=name,token_cap=2048,reverse=reverse)
    return data


def aggregate(cases, baseline):
    defaults=sum(b["gain"]<=0 for b in baseline.values())
    wins=[k for k,r in cases.items() if r["gain"]>baseline[k]["gain"]]
    losses=[k for k,r in cases.items() if r["gain"]<baseline[k]["gain"]]
    total=fsum(r["spent"] for r in cases.values())
    extra=total-fsum(r["spent"] for r in baseline.values())
    gain=fsum(r["gain"]-baseline[k]["gain"] for k,r in cases.items())
    return dict(eligible_failures=defaults,rescued=wins,lost=losses,extra_score=gain,
                improved=sum(r["gain"]>0 for r in cases.values()),
                closed=sum(r["closed"] for r in cases.values()), branch_s=total,extra_s=extra,
                gain_per_1000_extra_s=1000*gain/extra if extra else None,
                model_s=fsum(r["model"]["seconds"] for r in cases.values() if r["model"]),
                tokens=sum(r["model"]["tokens"] for r in cases.values() if r["model"]),
                calls=sum(r["model"]["calls"] for r in cases.values() if r["model"]))


def _decision(observation, limit):
    if observation["seconds"]>limit:
        return "timeout", "control", None
    return hp._compare(observation)


def study(root, dest):
    plan,split,projects,screening=cohort(root)
    rows=audit(root,root/"physical",compact=True)
    by_case={}
    controls={}
    original=read(root,"discovery")
    for key,row in rows.items():
        c=row["case"]
        if row["program"] is None:
            controls[c]=row
            continue
        programs=by_case.setdefault(c,{})
        k=ev.digest(row["program"])
        ev.check(k not in programs,"duplicate physical experiment")
        programs[k]=row
    used=set()
    def run(c, variant, gate=None, **kw):
        def execute(level,program,limit):
            row=by_case[c][ev.digest(program)]
            used.add(row["receipt"])
            return row
        params=dict(budget=plan["seconds"],limit=plan["limit"],execute=execute,**kw)
        if gate:
            sources=original["development"] if c==plan["seed"] else [lab.source(projects[c])]
            return gate.run(projects[c],controls[c],development=sources,**params)
        return rescue.run(projects[c],controls[c],mode=variant,split=split,**params)
    order=plan["order"]
    arms={"default":{c:run(c,"default") for c in order}}
    failures=[c for c in order if not arms["default"][c]["gain"]]
    def first(c):
        return by_case[c][ev.digest(rescue.forge.synthesize(controls[c]["metrics"]))]
    tasks={c:rescue.task(controls[c]["metrics"],[first(c)]) for c in failures}
    ev.check(tasks==read(root,"input") and plan["target"] in failures, "default drift")
    for variant in ("fixed","expert","light"):
        arms[variant]={c:run(c,variant) for c in order}
    weights=read(root,"weights")
    allocation=read(root,"allocation")
    ev.check(allocation.keys()==tasks.keys() and all(set(v)==set(weights) for v in allocation.values()),
             "incomplete allocation")
    billing,stability,sessions=[],{},{}
    environments=set()
    for size in ("0.5","1.5"):
        data=_answers(root,tasks,weights[size],size,False)
        rev=_answers(root/"reverse",tasks,weights[size],size,True)
        for d in (data,rev):
            environments.add((d["torch"],d["transformers"],d["device"],d["precision"]))
            billing.append(dict(model=d["model"],reverse=d is rev,calls=d["calls"],tokens=d["tokens"],
                                setup_s=d["setup_s"],seconds=fsum(a["seconds"] for a in d["answers"].values())))
        for method in ("model","guarded","adaptive"):
            gate=rescue.Session(split) if method=="adaptive" else None
            records={}
            for c in order:
                res=run(c,method,gate,model=data["model"],token_cap=4096,
                        provider=lambda payload:data["answers"][c],
                        recheck=lambda payload:rev["answers"][c])
                if method=="model" and c in tasks:
                    ev.check(c+"-"+res["events"][-1]["id"]==allocation[c][size],"record drift")
                records[c]=res
            arms[method+size]=records
            if gate:
                stability[size]=gate.calibration.events
                sessions[size]=gate
    ev.check(len(environments)==1,"mixed inference environments")
    origin=plan["seed"]
    start=lab.observation(projects[origin],controls[origin],first(origin),phase="discovery",
                          development=original["development"])
    ev.check(original==start and _decision(start,plan["limit"])[0]=="improved","invalid seed")
    challenge_stream=rescue.Session(split,seed=[start])
    mem=challenge_stream.memory
    target=plan["target"]
    allowed=[c for c in failures if mem.propose(projects[c])]
    ev.check(allowed==[target],"changed independent challenge")
    def buy_challenge(level,program,limit):
        trial=by_case[target][ev.digest(program)]
        used.add(trial["receipt"])
        return trial
    trial=challenge_stream.challenge(projects[target],controls[target],execute=buy_challenge,
                                     limit=plan["limit"],budget=plan["seconds"])
    ev.check(len(trial["events"])==2 and trial["events"][-1]["level"]=="L1","missing transfer test")
    ev.check(used=={r["receipt"] for r in rows.values() if r["program"] is not None},
             "unaccounted physical receipt")
    dest.mkdir(mode=0o700)
    for name,session in sessions.items():
        snapshot(dest/("adaptive-"+name),session.memory)
        write(dest,"stream-"+name,session.updates)
    snapshot(dest/"seed",rescue.Session(split,seed=[start]).memory)
    challenge=by_case[target][ev.digest(start["program"])]
    snapshot(dest/"after-transfer",mem)
    # Post-batch memory is built only after every policy decision is frozen.
    # A failed attempt is evidence against the exact program, not its operation class.
    trace=[]
    for c in order:
        for row in by_case[c].values():
            if row["receipt"] in (start["receipt"],challenge["receipt"]) or row["seconds"]>plan["limit"]:
                continue
            obs=lab.observation(projects[c],controls[c],row,phase="discovery",
                                development=[lab.source(projects[c])])
            mem.observe(obs)
        state=json.loads(mem.render()["audit.json"])
        trace.append(dict(case=c,revision=mem.revision,seen=state["seen"],
                          status=dict(Counter(r["status"] for r in state["rules"].values()))))
    snapshot(dest/"after-batch",mem)
    summary={k:aggregate(v,arms["default"]) for k,v in arms.items()}
    diag={}
    for c,v in controls.items():
        diagnostic=dict(control=v["metrics"],original=lab.baseline(projects[c]),
                        reason=rescue.eligible_control(projects[c],v,split),trials={})
        for row in by_case.get(c,{}).values():
            observation=lab.observation(projects[c],v,row,phase="discovery",development=[lab.source(projects[c])])
            diagnostic["trials"][row["id"]]=dict(metrics=row["metrics"],seconds=row["seconds"],
                program=row["program"],decision=_decision(observation,plan["limit"]))
        diag[c]=diagnostic
    totals=dict(controls_s=fsum(r["seconds"] for r in controls.values()),
                trials_s=fsum(r["seconds"] for r in rows.values() if r["program"] is not None),
                measurements=len(rows),models=billing,incremental_s=fsum(
                r["seconds"] for r in rows.values() if r["id"] in {"fixed","transfer","big","expert"}
                or (r["case"] in plan["new_controls"] and r["id"]=="control")))
    write(dest,"screen",screening)
    write(dest,"physical",diag)
    write(dest,"arms",arms)
    write(dest,"summary",dict(arms=summary,cost=totals,stability=stability,transfer=trial,updates=trace,
                               promotion_authorized=False))
    return summary


def _run(args):
    groups=study(args.study,args.output)
    print(lab._json(groups))
    return 0


def add_cli(cmds, run):
    p=cmds.add_parser("rescue",help="核验默认修复后的追加收益与推理成本")
    p.add_argument("--study",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.set_defaults(fn=run,operation=_run)
