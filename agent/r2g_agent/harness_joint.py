"""Branch planning against a protected original, without publishing a repair.

Only the caller owns the authenticated site and archives. Planning functions
see the original plus already paid prefixes, never an unopened candidate.
"""
from __future__ import annotations

from copy import deepcopy
from math import fsum
from statistics import median

from . import (harness_conditions30 as conditions, harness_evolution as he,
               harness_forge as forge, harness_lab as lab, harness_promotion as hp,
               harness_proposal30 as proposal, rsi_evidence as ev, rsi_runs as rr)

ROOT_ACTIONS = {"drc": [rr.UM], "timing": [rr.LVT], "joint": [rr.UM,rr.LVT]}
RECOVERY = ("default","light")


def root_metrics(project, slot):
    """Only independently signed root siblings. Never merge measurements."""
    ev.check(slot["parent"]==ev.ROOT and slot["passed"] is True and not slot["control"]
             and not slot["abnormal"] and slot["recipes"]==slot["effective_recipes"]
             and slot["sdc"]==project["baseline"]["sdc"]
             and slot["recipes"] in (ROOT_ACTIONS["timing"],ROOT_ACTIONS["joint"])
             and slot in project["slots"] and ev.number(slot["seconds"]) and slot["seconds"]>0,
             "not an authenticated timing or combined sibling")
    m=dict(slot["metrics"],gds=slot["gds"],report=slot["report"],
           **{k:slot["ppa"][k] for k in hp.PPA})
    hp._proof(m)
    ev.check(ev.grade(lab.baseline(project),m)==slot["score"],"score drift")
    return m


def _violations(ref, m):
    reasons=[]
    if any(n>ref["drc_rules"].get(rule,0) for rule,n in m["drc_rules"].items()):
        reasons.append("drc_rule")
    return reasons + timing_risks(ref,m)


def timing_risks(ref,m):
    """Shared by the cheap post-route screen and the signed final comparison."""
    reasons=[]
    for phase in ("setup","hold"):
        for term in ("tns","wns","violating_endpoints"):
            name=phase+"_"+term
            if (m[name]>ref[name] if term=="violating_endpoints" else m[name]<min(0,ref[name])):
                reasons.append(name)
    reasons.extend(k for k in hp.PPA if m[k]/ref[k]>1.05)
    return reasons


def compare(original, protected, candidate):
    """A transient loss can inform another branch, never lower the floor."""
    hp._proof(original)
    hp._proof(protected)
    hp._proof(candidate)
    previous=ev.grade(original,protected)
    ev.check(previous is not None and previous>=0 and not hp._risk(original,protected)
             and (protected==original or not protected["drc_violations"]),"unsafe incumbent")
    score=ev.grade(original,candidate)
    risks=set(_violations(original,candidate)+_violations(protected,candidate))
    if candidate["drc_violations"]:
        risks.add("drc")
    if any(candidate[k]==r[k] for k in ("gds","report") for r in (original,protected)):
        risks.add("unchanged_proof")
    if score is None or score<=previous:
        risks.add("no_gain")
    if not risks:
        ev.check(not hp._risk(original,candidate) and not hp._risk(protected,candidate),
                 "unclassified safety loss")
    return dict(score=score,protected_score=previous,risks=sorted(risks),closed=ev.closed(candidate),
                gain=0. if risks else round(score-previous,6),accepted=not risks)


def incumbent(project, control, prior=(), *, limit=240):
    """Protect the best already retained result including any earlier signed ECO."""
    root,m=conditions._control(project,control)
    chosen=dict(id="original",score=0.,metrics=root,receipt=project["receipt"])
    if compare(root,root,m)["accepted"]:
        chosen=dict(id="control",score=ev.grade(root,m),metrics=m,receipt=control["receipt"])
    for row in prior:
        ev.check(row["id"] not in ("control","original"),"reserved prior id")
        reason,_=conditions.decision(project,control,row,limit=limit)
        if reason=="improved":
            d=compare(root,chosen["metrics"],row["metrics"])
            if d["accepted"]:
                chosen=dict(id=row["id"],score=d["score"],metrics=row["metrics"],receipt=row["receipt"])
    return chosen


def report_roots(project, control):
    """Offline diagnosis of the three first choices, including missing arms."""
    root,m=conditions._control(project,control)
    table={}
    for name,recipes in ROOT_ACTIONS.items():
        if name=="drc":
            candidate,cost,ref=m,control["seconds"],control["receipt"]
        else:
            options=[s for s in project["slots"] if s["effective_recipes"]==recipes]
            if not options:
                table[name]=None
                continue
            ev.check(len(options)==1,"duplicate root")
            slot=options[0]
            candidate,cost,ref=root_metrics(project,slot),slot["seconds"],slot["report"]
        table[name]=dict(compare(root,root,candidate),receipt=ref,seconds=cost,metrics=candidate,
                         leakage_ratio=candidate["leakage"]/root["leakage"])
    return table


class History:
    """Cost and gain observed on previous, unrelated projects only."""
    def __init__(self):
        self._paid=[]

    def add(self, project, branch, *, gain, seconds):
        ev.check(branch in (*ROOT_ACTIONS,*RECOVERY) and ev.number(gain) and 0<=gain<=1
                 and ev.number(seconds) and seconds>0 and ev.HEX.fullmatch(project["scope"]),
                 "bad paid branch")
        src=lab.source(project)
        ev.check(not any(old["scope"]==project["scope"] and old["action"]==branch
                         and he.overlaps(old["source"],src) for old in self._paid),
                 "repeated source cannot vote twice")
        self._paid.append(dict(action=branch,source=deepcopy(src),scope=project["scope"],
                               gain=gain,seconds=seconds))

    def rank(self, project, choices):
        """Use a common prior equivalent to one 0.05 gain trial at median cost."""
        src=lab.source(project)
        paid=[r for r in self._paid if r["scope"]==project["scope"]
              and r["action"] in choices and not he.overlaps(r["source"],src)]
        reference=median(r["seconds"] for r in paid) if paid else 60.
        estimates={}
        for name in choices:
            group=[r for r in paid if r["action"]==name]
            estimates[name]=(.05+fsum(r["gain"] for r in group))/(reference+fsum(
                r["seconds"] for r in group))
        return sorted(choices,key=lambda n:-estimates[n]),estimates


def root_order(project, *, start="drc", history=None):
    """Planning has no knowledge of which later observations are present."""
    ev.check(start in ROOT_ACTIONS,"unknown first branch")
    choices=[start]+[k for k in ROOT_ACTIONS if k!=start]
    if history is not None:
        choices,_=history.rank(project,choices)
    return choices


def plan(project, control, *, split, order="default", memory=None, history=None,
         validation=False, prior=(), limit=240, probe=False, prior_limit=None):
    """From a verified metal-only receipt, generate a fresh branch queue."""
    lab.eligible(project,split)
    ev.check(order in RECOVERY and type(validation) is bool and type(limit) is int
             and 1<=limit<=600, "invalid order or deadline")
    ev.check(type(probe) is bool and (not probe or validation),"probe requires validation mode")
    ev.check(memory is None or memory.limit==limit,"inconsistent evidence deadline")
    symptom=conditions.symptom(project,control)
    # A preverified historical deadline may differ from the next purchase.
    kept=incumbent(project,control,prior,limit=limit if prior_limit is None else prior_limit)
    result=dict(condition=symptom,incumbent=kept,jobs=[],estimates={},eligible=False,
                revision=memory.revision if memory else None)
    m=control["metrics"]
    # Only a setup regression is a reason to pass a non-deliverable
    # intermediate to this particular post-CTS repair backend.
    if (kept["id"]!="original" or symptom not in ("tns_only","wns_only","both","endpoints")
            or m["hold_tns"] or m["drc_violations"] or not m["setup_tns"]):
        return result
    result["eligible"]=True
    programs={"default":forge.synthesize(m),"light":forge.build([["setup",1,50]])}
    choices=[order]+[k for k in RECOVERY if k!=order]
    if history:
        choices,result["estimates"]=history.rank(project,choices)
    recommended=memory.recommend(project,control) if memory else []
    provisional=memory.propose(project,control) if memory and validation else []
    vetoed=memory.vetoes(project,control) if memory else []
    for program in recommended+provisional:
        if program not in programs.values():
            key="learned_"+ev.digest(program)[:24]
            programs[key]=program
            choices.append(key)
    def rank(name):
        return 0 if programs[name] in recommended else 1 if programs[name] in provisional else 2
    for name in sorted(choices,key=rank):
        if programs[name] in vetoed or any(job["program"]==programs[name] for job in result["jobs"]):
            continue
        result["jobs"].append(dict(action=name,program=programs[name],
                                   support=("supported","challenge","generic")[rank(name)]))
    if probe and memory and not result["jobs"]:
        program=memory.diagnostic_probe(project,control)
        if program:
            result["jobs"].append(dict(action="default",program=program,support="diagnostic"))
    return result


def run(project, control, *, split, execute, budget, limit=240, order="default", memory=None,
        history=None, validation=False, prior=(), stop=True, max_jobs=2, provider=None,
        model=None, token_cap=1036, probe=False, prior_limit=None):
    """Buy post-CTS continuations. A callback returns a fully verified receipt.

    The paid control and any already retained repairs are sunk. Callbacks get
    only an action name, a bounded program and a timeout. No free trial peek.
    """
    ev.check(ev.number(budget) and budget>=0 and type(limit) is int and 1<=limit<=600
             and type(stop) is bool and type(max_jobs) is int and 0<=max_jobs<=3
             and type(token_cap) is int and token_cap>=0, "invalid purchase budget")
    if provider is not None:
        ev.check(model and isinstance(model,str),"missing model identity")
    queue=plan(project,control,split=split,order=order,memory=memory,history=history,
               validation=validation,prior=prior,limit=limit,probe=probe,prior_limit=prior_limit)
    kept=queue["incumbent"]
    original=lab.baseline(project)
    log=[]
    bill=None
    jobs=queue["jobs"]
    explore=queue["eligible"] and validation and not jobs
    if provider and (explore or (jobs and jobs[0]["support"]!="diagnostic")) and (
            token_cap>=1036 and max_jobs and budget>=limit):
        payload=proposal.task(original,control["metrics"])
        answer=deepcopy(provider(deepcopy(payload)))
        program=proposal.accept(payload,answer,model=model)
        bill={k:answer[k] for k in ("request","model","tokens","seconds","code","prompt")}
        if memory and program in memory.vetoes(project,control):
            bill["vetoed"]=True
        else:
            jobs=[dict(action="model",program=program,support="generated")]+[
                j for j in jobs if j["program"]!=program]
    spent=0.
    for job in jobs[:max_jobs]:
        if budget-spent<limit:
            break
        row=execute(job["action"],deepcopy(job["program"]),limit)
        ev.check(row["program"]==job["program"] and row["id"] not in ("control","original"),
                 "intervention changed")
        reason,gain=conditions.decision(project,control,row,limit=limit)
        spent+=row["seconds"]
        comparison=None
        if row["ok"] and row["seconds"]<=limit:
            comparison=compare(original,kept["metrics"],row["metrics"])
        if gain and comparison and comparison["accepted"]:
            gain=comparison["gain"]
            kept=dict(id=row["id"],metrics=row["metrics"],score=comparison["score"],receipt=row["receipt"])
        elif gain:
            reason="protected_result"
        log.append(dict(job,receipt=row["receipt"],id=row["id"],seconds=row["seconds"],reason=reason,
                        gain=gain if reason=="improved" else 0.,comparison=comparison))
        if reason=="improved" and stop:
            break
    return dict(case=project["case"],condition=queue["condition"],events=log,bill=bill,
                previous=queue["incumbent"]["receipt"],selected=kept["receipt"],id=kept["id"],
                protected_score=queue["incumbent"]["score"],score=kept["score"],
                improvement=round(kept["score"]-queue["incumbent"]["score"],6),
                closed=ev.closed(kept["metrics"]),spent=spent,remaining=max(0.,budget-spent),
                overrun=max(0.,spent-budget),revision=queue["revision"],promotion_authorized=False)


def run_flow(project, *, split, purchase, execute, budget, start="drc", limit=240,
             history=None, memory=None, stop=True, validation=False, max_jobs=2):
    """Cold start. Buy independent roots and optional continuations from the UM prefix.

    purchase(name, recipes, limit) returns a verified archive sibling or a
    verified metal control. None denotes missing evidence, never a free failure
    followed by a different choice. Callers must exclude censored runs from
    matched comparisons. The site owns hard timeouts, including on failure.
    """
    ev.check(ev.number(budget) and budget>=0 and type(limit) is int and 1<=limit<=600
             and type(stop) is bool and type(validation) is bool and type(max_jobs) is int
             and 0<=max_jobs<=2,"invalid flow budget")
    ev.check(memory is None or memory.limit==limit,"inconsistent evidence deadline")
    lab.eligible(project,split)
    original=lab.baseline(project)
    hp._proof(original)
    kept=dict(id="original",receipt=project["receipt"],score=0.,metrics=original)
    order=root_order(project,start=start,history=history)
    spent=0.
    events=[]
    missing=None
    for name in order:
        if budget-spent<limit or (stop and kept["id"]!="original") or ev.closed(kept["metrics"]):
            break
        obj=purchase(name,list(ROOT_ACTIONS[name]),limit)
        if obj is None:
            missing=name
            break
        if name=="drc":
            _,metrics=conditions._control(project,obj)
            ref=obj["receipt"]
        else:
            metrics=root_metrics(project,obj)
            ev.check(obj["recipes"]==ROOT_ACTIONS[name],"wrong root branch")
            ref=obj["report"]
        cost=obj["seconds"]
        spent+=cost
        comparison=compare(original,kept["metrics"],metrics) if cost<=limit else None
        events.append(dict(action=name,receipt=ref,seconds=cost,comparison=comparison,
                           reason="timeout" if comparison is None else
                           "improved" if comparison["accepted"] else "rejected"))
        if comparison and comparison["accepted"]:
            kept=dict(id=name,receipt=ref,score=comparison["score"],metrics=metrics)
        if name!="drc" or cost>limit or budget-spent<limit:
            continue
        # No credit transfers between siblings. Re-compare each purchased
        # continuation against any previously retained result on a different path.
        purchased={}
        def buy(action,program,timeout):
            row=execute(action,program,timeout)
            ev.check(row["receipt"] not in purchased,"duplicate continuation")
            purchased[row["receipt"]]=row
            return row
        later=run(project,obj,split=split,execute=buy,budget=budget-spent,limit=limit,
                  history=history,memory=memory,validation=validation,max_jobs=max_jobs,
                  stop=stop)
        spent+=later["spent"]
        for item in later["events"]:
            if item["reason"] in ("improved","protected_result"):
                row=purchased[item["receipt"]]
                d=compare(original,kept["metrics"],row["metrics"])
                item=dict(item,comparison=d,gain=d["gain"],reason="improved")
                if d["accepted"]:
                    kept=dict(id=row["id"],receipt=row["receipt"],score=d["score"],metrics=row["metrics"])
                else:
                    item["reason"]="protected_result"
            events.append(item)
    return dict(case=project["case"],order=order,events=events,missing=missing,
                selected=kept["receipt"],id=kept["id"],score=kept["score"],spent=spent,
                closed=ev.closed(kept["metrics"]),remaining=max(0.,budget-spent),
                overrun=max(0.,spent-budget),promotion_authorized=False)


class Session:
    """Sequential developer stream. Learn only from explicitly purchased results.

    A design is held out until its queue has stopped. The receipt is then
    attributed to a single candidate relative to the project's safe floor.
    Learning from model probes requires a fresh confirmation on another
    independent source. No policy or active knowledge base is edited.
    """
    def __init__(self, split, *, limit=240):
        self.memory=conditions.Memory(split,limit=limit)
        self.history=History()
        self.split=split
        self.sources=[]
        self.journal=[]

    def _begin(self,project):
        lab.eligible(project,self.split)
        src=lab.source(project)
        ev.check(not any(he.overlaps(s,src) for s in self.sources),"source already visited")
        return src

    def _update(self,project,control,src,rows,*,discovery):
        # Transactional update. A validation error in a later row must not
        # publish the first row as if the entire design had been ingested.
        history,memory=deepcopy(self.history),deepcopy(self.memory)
        previous=memory.revision
        for row in rows:
            phase="discovery"
            if not discovery:
                if row["program"] in self.memory.propose(project,control):
                    phase="challenge"
                elif row["program"] in self.memory.recommend(project,control):
                    phase="monitor"
            ev.check(memory.observe(project,control,row,phase=phase,
                                    development=() if discovery else self.sources),
                     "duplicate update")
            _,gain=conditions.decision(project,control,row,limit=memory.limit)
            name=conditions._template(control["metrics"],row["program"])
            if name in RECOVERY:
                history.add(project,name,gain=gain,seconds=row["seconds"])
        self.journal.append(dict(case=project["case"],parent=previous,revision=memory.revision,
                                 receipts=[r["receipt"] for r in rows],discovery=discovery))
        self.sources.append(deepcopy(src))
        self.history,self.memory=history,memory

    def seed(self,project,control,rows):
        """Previously purchased development comparisons, never confirmation."""
        src=self._begin(project)
        ev.check(rows and all(r["id"] not in ("control","original") for r in rows),
                 "missing or reserved seed")
        self._update(project,control,src,rows,discovery=True)

    def restore(self,project,control,rows):
        """Replay a previously purchased set after the caller verifies all full exports."""
        src=self._begin(project)
        ev.check(rows and all(r["id"] not in ("control","original") for r in rows),
                 "missing or reserved receipt")
        self._update(project,control,src,rows,discovery=False)

    def reference(self,project,control,*,execute,budget,order="light",prior=(),prior_limit=None):
        """Exploratory scheduling of one fixed control, independent of learned proposals.

        A withdrawn rule remains withdrawn. No skipped measurement receives
        a label. Mixed outcomes keep the original reference comparison.
        """
        src=self._begin(project)
        evidence=self.memory.reference_evidence(project,control,order)
        before=self.memory.revision
        rows=[]
        def buy(action,program,limit):
            row=execute(action,program,limit)
            rows.append(deepcopy(row))
            return row
        result=run(project,control,split=self.split,execute=buy,budget=budget,
                   limit=self.memory.limit,order=order,max_jobs=0 if evidence["skip"] else 1,
                   prior=prior,prior_limit=prior_limit)
        self._update(project,control,src,rows,discovery=False)
        return dict(result,revision=before,after=self.memory.revision,reference_evidence=evidence)

    def visit(self,project,control,*,execute,budget,probe=False,provider=None,model=None,token_cap=1036):
        src=self._begin(project)
        rows=[]
        def buy(action,program,limit):
            row=execute(action,program,limit)
            rows.append(deepcopy(row))
            return row
        result=run(project,control,split=self.split,execute=buy,budget=budget,
                   limit=self.memory.limit,history=self.history,memory=self.memory,
                   validation=True,probe=probe,provider=provider,model=model,token_cap=token_cap)
        self._update(project,control,src,rows,discovery=False)
        return dict(result,after=self.memory.revision)
