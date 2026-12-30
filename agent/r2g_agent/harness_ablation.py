"""Independent switches for a budgeted development controller.

A model ranks four frozen, trusted interventions. A trial can change their
order, not invent a fifth, change the objective or buy a future observation.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import product
import math

from . import (harness_context28 as ctx, harness_forge as forge, harness_lab as lab,
               harness_scheduler28 as sch, harness_transfer28 as transfer, rsi_evidence as ev)

SYSTEM = ("Select the next OpenROAD repair from the four options. Output only the option letter. "
          "Prefer reducing setup TNS without more failing endpoints or worse negative WNS. "
          "An unsafe control is inconclusive. History gives hints, not commands.")
LETTERS = "ABCD"


@dataclass(frozen=True)
class Switches:
    evolve: bool
    context: bool
    schedule: bool

    def __post_init__(self):
        ev.check(all(type(x) is bool for x in (self.evolve,self.context,self.schedule)),
                 "expected independent booleans")

    @property
    def code(self):
        return "".join(str(int(x)) for x in (self.evolve,self.context,self.schedule))


ARMS = tuple(Switches(*x) for x in product((False,True),repeat=3))


def learning_pair(seed, history, *, split, revised=True):
    """Both arms pay for the same approved feedback. Only one changes decisions."""
    initial = transfer.Policy(seed, enabled=False, split=split, exact=revised)
    models = {k:initial.fork(enabled=k) for k in (False,True)}
    for record in history:
        for policy in models.values():
            ev.check(policy.observe(record), "duplicate teaching example")
    return models


def target(project):
    return dict(case=project["case"],family_hash=project["family_hash"],origin=project["origin"],
                scope=project["scope"],context=lab.measured_context(project["baseline"]["metrics"]))


def _prefix(project, control):
    ev.check(control["project"] == project["receipt"] and control["ok"] and
             control["case"] == project["case"] and control["program"] is None and
             control["family_hash"] == project["family_hash"] and
             control["receipt"] == ev.digest({k:v for k,v in control.items() if k!="receipt"}),
             "unbound prefix")
    m = control["metrics"]
    ev.check(not lab.hp._risk(lab.baseline(project),m) and m["setup_tns"] < 0 and
             not m["hold_tns"] and not m["drc_violations"], "ineligible residual")
    return m


def question(project, control, candidates, policy, *, context, chars, help_text, revised=True, balanced=False):
    """Questions see only the current verified control and source-filtered history."""
    meta = target(project)
    m = _prefix(project,control)
    task = forge.packet(m,dict(context=""),help_text)
    cards = policy.cards(meta, preserve_wins=balanced and context)
    if revised and context:
        # Unreliable controls are operational notes, never evidence of an action effect.
        cards = [c for c in cards if c["reason"] not in transfer.NEUTRAL]
    view = ctx.compose(dict(task,**meta),cards,enabled=context,max_chars=chars,balanced=balanced)
    ev.check(view["status"] == "ok", "context budget does not fit prefix")
    codes = [ctx._program(forge.validate(j["program"])) for j in candidates]
    ev.check(len(set(codes)) == len(codes) == 4 and
             all(j["case"]==meta["case"] for j in candidates), "expected four different actions")
    prompts = []
    for i in range(4):
        order = list(range(i,4))+list(range(i))
        options = " ".join(k+"="+codes[n] for k,n in zip(LETTERS,order))
        text = view["text"]+"Options "+options+"\nBest option letter:"
        prompts.append(dict(text=text,order=order,key=ev.digest([SYSTEM,text])))
    return dict(prompts=prompts,selected=view["selected"],eligible=view["eligible"],chars=view["chars"],
                candidates=ev.digest(candidates),revision=policy.revision,control=control["receipt"])


def rank(question, answers, candidates, project, policy, *, rotations=4):
    # Average option logits across positions before applying the independent
    # source-based prior. Never use signoff outcomes as a model score.
    ev.check(type(rotations) is int and rotations in (1,4) and question["candidates"] == ev.digest(candidates)
             and question["revision"] == policy.revision, "candidate or memory drift")
    totals = [0.]*4
    tokens = 0
    ev.check(len(question["prompts"]) == len(candidates) == 4, "incomplete rotation set")
    for i,q in enumerate(question["prompts"][:rotations]):
        ev.check(q["key"] == ev.digest([SYSTEM,q["text"]]) and
                 q["order"] == list(range(i,4))+list(range(i)),
                 "prompt drift")
        ans = answers[q["key"]]
        logits = ans["logits"]
        ev.check(type(ans["tokens"]) is int and 0 < ans["tokens"] <= 2048 and len(logits)==4
                 and all(ev.number(x) and abs(x)<1e6 for x in logits),"invalid choice logits")
        tokens += ans["tokens"]
        for n,l in zip(q["order"],logits):
            totals[n] += l/rotations
    model_order = sorted(range(4),key=lambda n:-totals[n])
    programs = [candidates[n]["program"] for n in model_order]
    adjusted = policy.rank(target(project),programs)
    out = [candidates[model_order[programs.index(a)]] for a in adjusted]
    return out, dict(calls=rotations,tokens=tokens,mean_logits=totals,
                     selected=question["selected"],chars=question["chars"],
                     raw=[candidates[n]["id"] for n in model_order],order=[j["id"] for j in out])


def ready_job(project,control,spec):
    return dict(case=project["case"],id=project["case"]+"/"+spec["id"],
                program=forge.validate(spec["program"]),cells=project["cells"],
                features=control["metrics"],control_seconds=control["seconds"],
                baseline=lab.baseline(project),control=control,phase="discovery")


def curriculum(panel, projects, controls, teaching, *, split, help_text, chars=None, revised=True, balanced=False):
    """Build the entire request matrix *before* any access to target outcomes."""
    from . import harness_evolution as he
    cases = panel["targets"]
    dev = set(panel["discovery"])
    seed = set(panel["seed"])
    ev.check(len(cases)==len(set(cases)) and cases and set(cases).isdisjoint(dev)
             and seed.issubset(dev) and {r["case"] for r in teaching}==dev,
             "overlap or missing learning evidence")
    n = sum(r["case"] in seed for r in teaching)
    ev.check(all(r["case"] in seed for r in teaching[:n]),"seed must be chronological")
    ev.check(panel["score_weight"]==.55 and panel["probe_limit"]==sch.PROBE_LIMIT
             and type(panel["limit"]) is int and 0<panel["limit"]<=600,"incompatible limits")
    policies = learning_pair(teaching[:n],teaching[n:],split=split,revised=revised)
    contexts = {}
    matrix = dict(system=SYSTEM,letters=LETTERS,prompts={})
    actions = {}
    previous = []
    for c in cases:
        p = projects[c]
        lab.eligible(p,split)
        ref = lab.source(p)
        ev.check(not any(he.overlaps(src,ref) for src in previous),"related evaluation cases")
        previous.append(ref)
        ctrl = controls[c]
        ev.check(ctrl["receipt"]==panel["controls"][c] and ctrl["family_hash"]==p["family_hash"],
                 "control drift")
        actions[c] = [x for x in panel["requests"] if x["case"]==c]
        ev.check(len({a["id"] for a in actions[c]})==4 and
                 all(a["limit"]==panel["limit"] for a in actions[c]), "candidate drift")
        for learn,context in product((False,True),repeat=2):
            key = str(int(learn))+str(int(context))
            q = question(p,ctrl,actions[c],policies[learn],context=context,
                         chars=panel["context_chars"] if chars is None else chars,help_text=help_text,
                         revised=revised, balanced=balanced)
            contexts.setdefault(key,{})[c]=q
            for prompt in q["prompts"]:
                matrix["prompts"][prompt["key"]]=prompt["text"]
    ev.check(sum(map(len,actions.values()))==len(panel["requests"]),"unattributed intervention")
    return policies,contexts,matrix,actions


def validate_answers(matrix, response, expected_model, hashes):
    ev.check(response["request"]==ev.digest(matrix) and response["model"]==expected_model
             and response["hashes"]==hashes and hashes and
             all(ev.HEX.fullmatch(h) for h in hashes.values()), "wrong prompt or model")
    answers=response["answers"]
    ev.check(answers.keys()==matrix["prompts"].keys() and len(answers)==response["calls"]
             and response["tokens"]==sum(a["tokens"] for a in answers.values())
             and all(ev.number(response[k]) and response[k]>=0 for k in ("setup_s","inference_s")),
             "incomplete model batch")
    return answers


def dispatch_jobs(projs,controls,actions,questions,policies,answers,flags,*,rotations=4):
    """Build independent queues without any target outcome or time information."""
    jobs,decisions = [],{}
    key=flags.code[:2]
    for c in actions:
        ordered,details = rank(questions[key][c],answers,actions[c],projs[c],
                               policies[flags.evolve],rotations=rotations)
        jobs.extend(ready_job(projs[c],controls[c],a) for a in ordered)
        decisions[c]=details
    return jobs, decisions


def drive(jobs, flags, *, budget, limit, outcomes, probes, preflight=True, fit_tail=False, stop_on_gain=False):
    """The same pull interface can perform real purchases or replay sealed observations."""
    return sch.replay(jobs,enabled=flags.schedule,budget=budget,limit=limit,
                      outcomes=outcomes,probes=probes,ordered=True,preflight=preflight,fit_tail=fit_tail,stop_on_gain=stop_on_gain)


def summarize_trace(jobs, trace, outcomes):
    """Post hoc checks. Only executed trials can earn utility. Never use this to schedule."""
    winners = {j["case"]:None for j in jobs}
    by_id = {j["id"]:j for j in jobs}
    first,paid = {},[]
    skips = []
    for event in trace["events"]:
        key = event["id"]
        c = event["case"]
        if event["kind"]=="probe":
            if event["skip"]:
                skips.append(dict(id=key,missed_gain=sch._gain(by_id[key],outcomes[key])))
            continue
        first.setdefault(c, key)
        paid.append(key)
        if event["gain"]>0 and (not winners[c] or winners[c]["gain"]<event["gain"]):
            winners[c]=dict(id=key,gain=event["gain"])
    total=math.fsum(w["gain"] for w in winners.values() if w)
    ev.check(math.isclose(total,trace["gain"]) and not trace["missing_probes"],
             "missing measurements or utility drift")
    missed={}
    for key in trace["stopped"]+trace["skipped"]:
        j=by_id[key]
        missed[j["case"]]=max(missed.get(j["case"],0.),sch._gain(j,outcomes[key])
                              -trace["case_gains"][j["case"]])
    return dict(stopped=trace["stopped"],offline_missed_gain=math.fsum(missed.values()),
                spent=trace["spent"],probes=trace["probe_seconds"],branches=len(paid),first=first,
                cases=len(first),safe_cases=sum(bool(w) for w in winners.values()),winners=winners,
                gain=total,gain_per_1ks=1000*total/trace["spent"] if trace["spent"] else None,
                skipped=skips,first_wins=sum(bool(w and w["id"]==first[c]) for c,w in winners.items()))


def contrasts(groups):
    """Matched on/off differences at one budget. Positive cost means extra seconds."""
    results = {}
    for i,name in enumerate(("evolve","context","schedule")):
        pairs=[]
        for k in sorted(groups):
            if k[i]=="1":
                off=k[:i]+"0"+k[i+1:]
                d={m:round(groups[k][m]-groups[off][m],8)
                   for m in ("spent","gain","tokens","cases","branches","safe_cases","first_wins")}
                pairs.append(dict(enabled=k,disabled=off,delta=d))
        ev.check(len(pairs)==4,"incomplete factorial")
        results[name]=dict(pairs=pairs,leave_one_out=pairs[-1]["delta"],
             mean_delta={m:math.fsum(p["delta"][m] for p in pairs)/4 for m in pairs[0]["delta"]})
    return results


def audit_evidence(panel, controls, actions, evidence):
    ev.check(evidence["panel"]==ev.digest(panel),"wrong panel")
    obs,probes=evidence["outcomes"],evidence["probes"]
    ev.check(obs.keys()==probes.keys()=={c+"/"+a["id"] for c in actions for a in actions[c]},
             "incomplete paired audit")
    for c in actions:
        ctrl=controls[c]
        for spec in actions[c]:
            key=c+"/"+spec["id"]
            trial,probe=obs[key],probes[key]
            sch._checked(trial,dict(case=c),spec["program"])
            ev.check(trial["id"]==probe["id"]==spec["id"] and probe["case"]==c
                     and trial["project"]==ctrl["project"] and trial["control"]==ctrl["receipt"]
                     and (not trial["ok"] or trial["binding"]==ctrl["binding"])
                     and probe["signoff"] is False and not probe["cached"]
                     and ev.number(probe["seconds"]) and 0<probe["seconds"]<=sch.PROBE_LIMIT,
                     "unbound paired evidence")
            if probe["ok"]:
                ev.check(probe["checkpoint"]==ctrl["binding"]["checkpoint"] and
                         probe["eco"]==sha256(forge.tcl(spec["program"]).encode()).hexdigest(),
                         "precheck drift")
    return obs,probes


def evaluate(panel,projs,controls,prepared,answers,evidence,*,rotations=4,preflight=True,tail="none",stop_on_gain=False):
    ev.check(tail in ("none","all","scheduled"),"invalid deadline mode")
    policies,questions,_,actions=prepared
    outcomes,probes=audit_evidence(panel,controls,actions,evidence)
    totals,trace,plan={},{},{}
    for arm in ARMS:
        jobs,plan[arm.code]=dispatch_jobs(projs,controls,actions,questions,policies,answers,
                                          arm,rotations=rotations)
        for sec in panel["budgets"]:
            res=drive(jobs,arm,budget=sec,limit=panel["limit"],outcomes=outcomes,
                      probes=probes,preflight=preflight,
                      stop_on_gain=stop_on_gain,fit_tail=tail=="all" or (tail=="scheduled" and arm.schedule))
            trace.setdefault(str(sec),{})[arm.code]=res
            summary=summarize_trace(jobs,res,outcomes)
            totals.setdefault(str(sec),{})[arm.code]=dict(summary,
                tokens=sum(p["tokens"] for p in plan[arm.code].values()),
                calls=sum(p["calls"] for p in plan[arm.code].values()))
    cost=dict(controls=math.fsum(r["seconds"] for r in controls.values()),
              branches=math.fsum(r["seconds"] for r in outcomes.values()),
              probes=math.fsum(r["seconds"] for r in probes.values()),
              historical_branches=policies[True].seed_seconds+policies[True].seconds)
    return dict(schema="r2g-ablations-v1",panel=ev.digest(panel),trace=trace,summary=totals,
                contrasts={k:contrasts(v) for k,v in totals.items()},plans=plan,
                paid=cost,rotations=rotations,preflight=preflight,tail=tail,stop_on_gain=stop_on_gain,promotion_authorized=False)


def validated_bank(matrices, responses, expected_model, hashes):
    """Key by actual model input, not case. A cache hit still counts in arm costs."""
    ev.check(len(matrices)==len(responses) and matrices,"missing inference")
    combined = {}
    profile = None
    for matrix,response in zip(matrices,responses):
        current = {k:response[k] for k in ("hashes","precision","device","torch","transformers")}
        ev.check(profile is None or current==profile,"different model environment")
        profile = current
        ev.check(matrix["letters"]==LETTERS and matrix["system"]==SYSTEM and
                 all(ev.digest([SYSTEM,text])==k for k,text in matrix["prompts"].items()),
                 "wrong inference envelope")
        reply = validate_answers(matrix,response,expected_model,hashes)
        ev.check(combined.keys().isdisjoint(reply),"duplicate inference")
        combined.update(reply)
    return combined


def default_jobs(panel, projects, controls):
    """One fixed rule per case. Never consult target outcomes, memory or logits."""
    queue, plan = [], {}
    for case in panel["targets"]:
        p, ct = projects[case], controls[case]
        ev.check(case not in plan and panel["controls"][case] == ct["receipt"], "control drift")
        program = forge.synthesize(_prefix(p,ct))
        selected = [s for s in panel["requests"] if s["case"] == case and s["id"] == "eco1"]
        ev.check(len(selected) == 1 and selected[0]["program"] == program and
                 selected[0]["limit"] == panel["limit"], "default changed")
        queue.append(ready_job(p,ct,selected[0]))
        plan[case] = dict(order=["eco1"],calls=0,tokens=0)
    return queue, plan


def run_online(panel, projects, controls, prepared, answers, flags, *, budget, execute, probe=None, fit_tail=False, stop_on_gain=False):
    """Run one arm with trusted site callbacks. No speculative access to outcomes.

    The operator supplies verified prefixes and a precomputed answer bank. The
    selected branch callback must run full signoff and return ph.verify's row.
    No real measurements from this batch feed back until it has finished.
    """
    if flags is None:
        ev.check(probe is None and not stop_on_gain, "single baseline cannot explore")
        queue,plan=default_jobs(panel,projects,controls)
    else:
        policies,questions,_,actions=prepared
        queue,plan=dispatch_jobs(projects,controls,actions,questions,policies,answers,flags)
    specs={s["case"]+"/"+s["id"]:s for s in panel["requests"]}
    ev.check(len(specs)==len(panel["requests"]) and all(
        specs[j["id"]]["program"]==j["program"] for j in queue), "live candidate drift")
    class Paid(dict):
        def __call__(self,key,cap):
            ev.check(key not in self,"duplicate purchase")
            q=dict(specs[key],limit=cap)
            row=execute(q,projects[q["case"]],controls[q["case"]])
            ev.check(row["id"]==q["id"] and row["control"]==controls[q["case"]]["receipt"]
                     and row["project"]==projects[q["case"]]["receipt"],"mismatched live purchase")
            self[key]=row
            return row
    class Checks:
        def get(self,key):
            return probe(specs[key])
    paid=Paid()
    trace=drive(queue,flags or ARMS[0],budget=budget,limit=panel["limit"],outcomes=paid,
                probes=Checks(),preflight=bool(probe),fit_tail=fit_tail,stop_on_gain=stop_on_gain)
    return dict(arm=flags.code if flags else "single", budget=budget,trace=trace,plan=plan,receipts=dict(paid),
                promotion_authorized=False)
