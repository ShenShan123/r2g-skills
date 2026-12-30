"""Bounded development learning. Only authenticated paid outcomes are evidence."""
from __future__ import annotations

from copy import deepcopy
from math import fsum

from . import (harness_conditions30 as cond, harness_editor31 as editor,
               harness_evolution as he, harness_forge as forge, harness_lab as lab,
               rsi_evidence as ev)

LIGHT=forge.build([["setup",1,50]])
LIMIT=240
SCHEMA="r2g-development-growth-31-v1"


def features(project,control):
    root,m=cond._control(project,control)
    values={k:m[k] for k in ("setup_tns","setup_wns","setup_violating_endpoints","hold_tns")}
    values["drc_violations"]=root["drc_violations"]
    for k in ("tns","wns"):
        values[k+"_delta"]=round(m["setup_"+k]-root["setup_"+k],8)
    values["endpoints_delta"]=m["setup_violating_endpoints"]-root["setup_violating_endpoints"]
    values["tns_per_endpoint"]=m["setup_tns"]/max(1,m["setup_violating_endpoints"])
    ev.check(set(values)==editor.FEATURES and all(ev.number(x) for x in values.values()),"bad measurements")
    return values


def match(test,values):
    ev.check(test["feature"] in editor.FEATURES and test["op"] in ("<=",">")
             and ev.number(test["value"]),"unsupported condition")
    x=values[test["feature"]]
    return x<=test["value"] if test["op"]=="<=" else x>test["value"]


def _fit(samples):
    """Find a pure loss region. Prefer avoiding more historical cost. Never fit on failures of the site."""
    usable=[r for r in samples if r["reason"] not in ("failed","timeout","unchanged_proof")]
    if sum(r["gain"]>0 for r in usable)<2:
        return None
    pool=[]
    for feature in sorted(editor.FEATURES):
        xs=sorted({r["features"][feature] for r in usable})
        for x,y in zip(xs,xs[1:]):
            for op in ("<=",">"):
                cut=dict(feature=feature,op=op,value=x/2+y/2)
                covers=[r for r in usable if match(cut,r["features"])]
                if len(covers)<3 or any(r["gain"] for r in covers):
                    continue
                pool.append((fsum(r["seconds"] for r in covers),len(covers),cut))
    return max(pool,key=lambda item:item[:2])[2] if pool else None


def _seals(project,control,rows=()):
    out={project["receipt"],control["receipt"]}
    for m in (lab.baseline(project),control["metrics"]):
        out.update((m["gds"],m["report"]))
    for row in rows:
        out.add(row["receipt"])
        if row["metrics"] is not None:
            out.update((row["metrics"]["gds"],row["metrics"]["report"]))
    return out


class Ledger:
    """One paid light attempt per independent design. No user-editable scores."""
    def __init__(self,split):
        self.split=split
        self._rows=[]
        self._seals=set()
        self.scope=None

    def independent(self,project,control):
        lab.eligible(project,self.split)
        cond._control(project,control)
        src=lab.source(project)
        ev.check(not self._seals.intersection(_seals(project,control)) and
                 self.scope in (None,project["scope"]) and not any(
            he.overlaps(r["source"],src) or r["control"]==control["receipt"]
            for r in self._rows),"non-independent or incompatible source")

    def record(self,project,control,trial):
        self.independent(project,control)
        symptom=cond.symptom(project,control)
        ev.check(symptom in ("tns_only","wns_only","both","endpoints") and trial["program"]==LIGHT
                 and trial["id"] not in ("control","original"),"not a light recovery trial")
        reason,gain=cond.decision(project,control,trial,limit=LIMIT)
        values=features(project,control)
        row=dict(source=lab.source(project),scope=project["scope"],case=project["case"],action="light",
                 control=control["receipt"],receipt=trial["receipt"],features=values,condition=symptom,
                 seconds=trial["seconds"],reason=reason,gain=gain)
        ev.check(not any(x["receipt"]==trial["receipt"] for x in self._rows),"repeated trial")
        seals=_seals(project,control,[trial])
        ev.check(self._seals.isdisjoint(seals),"non-independent physical evidence")
        self._seals.update(seals)
        self._rows.append(deepcopy(row))
        self.scope=project["scope"]

    @property
    def rows(self):
        return deepcopy(self._rows)

    def fit(self):
        return _fit(self._rows)

    def tasks(self):
        groups={label:editor.task(label,[r for r in self._rows if r["condition"]==label])
                for label in sorted({r["condition"] for r in self._rows})}
        test=self.fit()
        if test:
            groups["learned"]=editor.task(test,[r for r in self._rows if match(test,r["features"])])
        return groups


def gate(task,*,remaining,budget,setup_s,inference_s,trial_limit=LIMIT,token_cap=1038):
    """Conservative screening, not an estimate of realized gain.

    Use the saved physical time in the failure stratum as an upper bound
    on payback. No trials if even that bound cannot cover two confirmations.
    """
    editor.prompt(task)
    ev.check(all(ev.number(x) and x>=0 for x in (budget,setup_s,inference_s))
             and all(type(x) is int and x>=0 for x in (remaining,token_cap))
             and type(trial_limit) is int and trial_limit==task["limit"] and "light" in task["stats"],
             "invalid update cost")
    group=task["stats"]["light"]
    n=group["n"]
    losses=n-group["wins"]-sum(group["losses"].get(k,0) for k in ("timeout","failed","other"))
    reserve=setup_s+inference_s+2*trial_limit
    optimistic=max(0,remaining-2)*group["seconds"]/n
    reasons=[]
    if losses<2:
        reasons.append("no_recurrence")
    if budget<reserve or token_cap<editor.MAX_TOKENS:
        reasons.append("budget")
    if remaining<3 or optimistic<=reserve:
        reasons.append("payback")
    return dict(allow=not reasons,reasons=reasons,reserve=reserve,max_savings_s=optimistic,
                request=task["request"],remaining=remaining)


class Revision:
    """Candidate, independent challenges and retraction. Only the site may supply verified rows.

    A policy learned from development records cannot write to the application.
    A new script must beat the *fixed* protected result on two independent
    designs. A skip can only be validated by paying for the omitted attempt.
    """
    def __init__(self,ledger,batches):
        self._training=deepcopy(ledger)
        self._test=ledger.fit()
        self._tasks=ledger.tasks()
        self._models={}
        self._origins=[]
        self._seals=set(ledger._seals)
        self._events=[]
        self._rules={}
        if self._test:
            self._rules["skip"]=self._rule("skip",self._test,None,None)
        for name,data,weights in batches:
            ev.check(name not in self._models,"repeated model")
            selected={k:v for k,v in self._tasks.items() if k in data["answers"]}
            edits=editor.verify(selected,data,model=name,weights=weights)
            self._models[name]=data["receipt"]
            for label,edit in edits.items():
                key=ev.digest([name,label,edit["receipt"]])
                self._rules[key]=self._rule("program",edit["condition"],name,deepcopy(edit))
        self.revision=ev.digest([SCHEMA,ledger.rows,self._models,self._test])

    @staticmethod
    def _rule(kind,condition,model,edit):
        return dict(kind=kind,condition=condition,model=model,edit=edit,
                    wins=[],vetoes=[],status="candidate",seconds=0.)

    def _check(self,p,ctrl):
        self._training.independent(p,ctrl)
        ev.check(self._seals.isdisjoint(_seals(p,ctrl)) and not any(he.overlaps(src,lab.source(p)) for src in self._origins),
                 "repeated or related evaluation")

    def plan(self,p,ctrl,*,prior=(),budget=LIMIT,monitor=False):
        """Use only the control. A fresh policy, missing budget or protected incumbent never buys a probe."""
        from . import harness_joint as joint
        self._check(p,ctrl)
        ev.check(ev.number(budget) and budget>=0 and type(monitor) is bool,"invalid policy budget")
        prior=tuple(prior)
        ev.check(all(row["seconds"]<=LIMIT for row in prior),"verify original deadline before reuse")
        queue=joint.plan(p,ctrl,split=self._training.split,order="light",prior=prior)
        kind=queue["condition"]
        result=dict(condition=kind,retained=queue["incumbent"]["receipt"],revision=self.revision,
                    action="retain",rule=None,program=None,proposals={},monitor=monitor,
                    promotion_authorized=False)
        if not queue["eligible"] or budget<LIMIT or any(x["program"]==LIGHT for x in prior):
            return result
        result.update(action="light",program=deepcopy(LIGHT))
        values=features(p,ctrl)
        options=[]
        for key,r in self._rules.items():
            test=r["condition"]
            if not (test==kind if isinstance(test,str) else match(test,values)):
                continue
            if r["status"]=="withdrawn" or (r["edit"] and
                    any(r["edit"]["program"]==row["program"] for row in prior)):
                continue
            result["proposals"][key]=r["status"]
            if r["status"]=="supported" and not monitor:
                if r["kind"]=="skip":
                    options.append((0.,key,"skip",None))
                else:
                    # Higher measured incremental score per paid second wins.
                    rate=fsum(x["increment"] for x in r["wins"])/r["seconds"]
                    options.append((-rate,key,"learned",r["edit"]["program"]))
        if options:
            _,key,action,program=min(options)
            result.update(rule=key,action=action,program=deepcopy(program))
        return result

    def validate(self,p,ctrl,reference,trials):
        """A reference plus zero or more paired scripts on a new family. No inferred labels."""
        from . import harness_joint as joint
        plan=self.plan(p,ctrl,monitor=True)
        ev.check(plan["action"]=="light" and reference["program"]==LIGHT,"missing reference")
        rows=[reference,*trials]
        ev.check(len({ev.digest(x["program"]) for x in rows})==len(rows)
                 and len({x["receipt"] for x in rows})==len(rows)
                 and len({x["id"] for x in rows})==len(rows)
                 and all(x["id"] not in ("control","original") for x in rows),"duplicate trial")
        payments={}
        for row in rows:
            reason,gain=cond.decision(p,ctrl,row,limit=LIMIT)
            payments[ev.digest(row["program"])]=row,reason,gain
        seals=_seals(p,ctrl,rows)
        ev.check(self._seals.isdisjoint(seals),"non-independent trial evidence")
        base=lab.baseline(p)
        _,ref_reason,ref_gain=payments[ev.digest(LIGHT)]
        floor=reference["metrics"] if ref_gain else base
        observations={}
        updated=deepcopy(self._rules)
        withdrawn=[]
        allowed=set()
        for key,r in updated.items():
            test=r["condition"]
            if not (test==plan["condition"] if isinstance(test,str) else match(test,features(p,ctrl))):
                continue
            skip=r["kind"]=="skip"
            program=LIGHT if skip else r["edit"]["program"]
            h=ev.digest(program)
            allowed.add(h)
            if h not in payments or r["status"]=="withdrawn":
                continue
            row,why,gain=payments[h]
            r["seconds"]+=row["seconds"]
            change=0.
            verdict="inconclusive"
            if ref_reason not in ("failed","timeout","unchanged_proof"):
                if skip:
                    verdict="lost_repair" if ref_gain else "saved_attempt"
                elif program==LIGHT:
                    verdict="duplicate"
                elif not gain:
                    verdict=why if why!="no_gain" or ref_gain else "neutral"
                else:
                    d=joint.compare(base,floor,row["metrics"])
                    if d["accepted"]:
                        verdict="improved"
                        change=d["gain"]
                    elif any(x not in ("no_gain","unchanged_proof") for x in d["risks"]):
                        verdict="protected"
                    elif gain<ref_gain:
                        verdict="lost_score"
                    else:
                        verdict="neutral"
            entry=dict(case=p["case"],receipt=row["receipt"],reference=reference["receipt"],
                       verdict=verdict,increment=change)
            before=r["status"]
            if verdict in ("improved","saved_attempt"):
                r["wins"].append(entry)
                if len(r["wins"])>=2:
                    r["status"]="supported"
            elif verdict not in ("neutral","inconclusive","duplicate"):
                r["vetoes"].append(entry)
                r["status"]="withdrawn"
                if before=="supported":
                    withdrawn.append(key)
            observations[key]=dict(entry,before=before,after=r["status"])
        ev.check(all(ev.digest(t["program"]) in allowed for t in rows[1:]),"unproposed program")
        event=dict(case=p["case"],parent=self.revision,control=ctrl["receipt"],
                   paid=[x["receipt"] for x in rows],seconds=fsum(x["seconds"] for x in rows),
                   observations=observations,rollback=withdrawn)
        event["revision"]=ev.digest(event)
        self.revision=event["revision"]
        self._rules=updated
        self._events.append(event)
        self._origins.append(deepcopy(lab.source(p)))
        self._seals.update(seals)
        return deepcopy(event)

    def render(self):
        files={}
        guide=["# 开发环境修复记录","",f"版本 `{self.revision}`。","",
               "所有修改都需要独立验证。新脚本必须超过固定轻量方案，反例会撤回推荐。"]
        rules=[]
        schedule=[]
        for key,r in self._rules.items():
            status=r["status"]
            condition=r["condition"]
            title=condition if isinstance(condition,str) else (
                f'{condition["feature"]} {condition["op"]} {condition["value"]:.8g}')
            if r["kind"]=="skip":
                note="仅在有独立验证时考虑跳过轻量尝试。抽查时仍执行并记录实际结果。"
            else:
                note="脚本验证不授权诊断顺序或调度修改。模型原建议单独存档。"
            label={"candidate":"待验","supported":"通过开发复查","withdrawn":"已撤回"}[status]
            guide.extend(["",f"## {title} · {label} · {key[:10]}","",
                          f"独立胜例 {len(r['wins'])} 个，反例 {len(r['vetoes'])} 个。"])
            if status=="withdrawn":
                guide.append("保留原有方案。")
                continue
            guide.append(note)
            if status!="supported":
                continue
            schedule.append(dict(id=key,condition=condition,action=r["kind"],promotion_authorized=False))
            if r["edit"]:
                filename=key+".tcl"
                files[filename]=forge.tcl(r["edit"]["program"])
                rules.append(dict(id=key,condition=condition,program=r["edit"]["program"],script=filename,
                                  model=r["model"],promotion_authorized=False))
        files.update({"SKILL.md":"\n".join(guide)+"\n","Recipes.json":lab._json(rules),
                      "schedule.json":lab._json(schedule),"audit.json":lab._json(dict(
                      revision=self.revision,rules=self._rules,events=self._events,
                      model_receipts=self._models,promotion_authorized=False))})
        return files

    def run(self,p,ctrl,*,execute,budget=LIMIT,prior=(),monitor=False,collect=None):
        """Spend at most one reference or supported intervention. Return a safe selection.

        collect is an independent next-generation Ledger. The deployed snapshot
        never learns from an unpurchased skip. Use validate for paired checks.
        """
        from . import harness_joint as joint, harness_route31 as route
        prior=tuple(prior)
        plan=self.plan(p,ctrl,prior=prior,budget=budget,monitor=monitor)
        if plan["action"] in ("retain","skip","light"):
            paid=[]
            def purchase(action,program,limit):
                row=execute(action,program,limit)
                paid.append(deepcopy(row))
                return row
            result=route.run(p,ctrl,split=self._training.split,execute=purchase,budget=budget,
                             order="light",prior=prior,max_jobs=1,skip=plan["action"]!="light")
            if paid and collect is not None and paid[0]["program"]==LIGHT:
                collect.record(p,ctrl,paid[0])
        else:
            floor=joint.incumbent(p,ctrl,prior)
            ev.check(plan["program"] not in [v["program"] for v in prior],"repeat intervention")
            job=dict(action="learned",program=plan["program"],support=plan["rule"])
            row,event=route._buy(p,ctrl,floor,job,execute,LIMIT,{v["id"] for v in prior})
            keep=row if event["gain"] else floor
            result=dict(case=p["case"],condition=plan["condition"],events=[event],spent=row["seconds"],
                        selected=keep["receipt"],id=keep["id"],previous=floor["receipt"],
                        protected_score=floor["score"],improvement=event["gain"],
                        score=round(floor["score"]+event["gain"],6),closed=ev.closed(keep["metrics"]),
                        total_s=row["seconds"],tokens=0,inference_s=0.,promotion_authorized=False)
        return dict(result,policy=plan,revision=self.revision)


def request_updates(ledger,*,model,weights,provider,remaining,budget,token_cap,
                    setup_s,inference_s,previous=()):
    """Filter before inference. A measured exploratory batch is distinct from this routine path.

    A caller can store completed tickets and suppress identical requests. Budget
    reserves one cold start per batch and two physical confirmations per edit.
    """
    ev.check(isinstance(model,str) and model.endswith("@"+ev.digest(weights))
             and set(weights)==editor.FILES and all(isinstance(v,str) and ev.HEX.fullmatch(v)
             for v in weights.values()) and callable(provider),"unverified editor identity")
    ev.check(type(remaining) is int and remaining>=0 and type(token_cap) is int and token_cap>=0
             and all(ev.number(x) and x>=0 for x in (budget,setup_s,inference_s)),
             "invalid update budget")
    tasks=ledger.tasks()
    queued,skipped,tickets={},{},[]
    covered=set()
    available=budget
    tickets_left=remaining
    tokens=token_cap
    for label,task in tasks.items():
        key=ev.digest([ledger.scope,model,task["request"]])
        check=gate(task,remaining=tickets_left,budget=available,setup_s=0 if queued else setup_s,
                   inference_s=inference_s,token_cap=tokens)
        support={r["receipt"] for r in ledger.rows
                 if (r["condition"]==label if isinstance(task["condition"],str)
                     else match(task["condition"],r["features"]))}
        if key in previous:
            skipped[label]=["already_requested"]
            covered.update(support)
        elif support & covered:
            skipped[label]=["overlapping_evidence"]
        elif check["allow"]:
            queued[label]=deepcopy(task)
            tickets.append(key)
            covered.update(support)
            tokens-=editor.MAX_TOKENS
            available-=check["reserve"]
            tickets_left-=2
        else:
            skipped[label]=check["reasons"]
    info=dict(skipped=skipped,tickets=tickets,reserved_s=budget-available,tokens=0,
              spent_s=0.,proposals={},promotion_authorized=False)
    if not queued:
        return info
    data=provider(deepcopy(queued))
    edits=editor.verify(queued,data,model=model,weights=weights)
    spent=data["setup_s"]+fsum(x["seconds"] for x in data["answers"].values())
    over=spent>setup_s+len(queued)*inference_s or any(
        a["seconds"]>inference_s for a in data["answers"].values())
    return dict(info,proposals={} if over else edits,spent_s=spent,overrun=over,
                tokens=data["tokens"],batch=data["receipt"],measured=data)
