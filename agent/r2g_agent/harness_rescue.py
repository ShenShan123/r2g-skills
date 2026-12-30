"""Stage-gated rescue of a measured, failed default. Development only.

A provider sees numeric symptoms and bounded operations. The host owns every
physical purchase, verification, retention decision and memory update.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256

from . import (harness_forge as forge, harness_lab as lab, harness_promotion as hp,
               harness_specialists29 as experts, rsi_evidence as ev)

SCHEMA = "r2g-rescue-29-v1"
ROLES = {"T": "timing", "B": "physical", "P": "ppa"}
FIELDS = ("setup_tns", "setup_wns", "setup_violating_endpoints", "hold_tns",
          "hold_wns", "hold_violating_endpoints", "drc_violations", "area", "power", "leakage")
SYSTEM = ("You are a post-CTS OpenROAD engineer. Reduce negative setup TNS without worse WNS,"
          " more failing endpoints, DRC, hold or >5% PPA regression. New runs start at Control.")
DIAG = ("Choose the most useful next diagnostic expert. T=timing margin and coverage, "
        "B=physical slew buffering, P=power recovery. Output T, B or P.")
COMPOSE = ("Generate one bounded ECO script from these expert variants. Smmccc=setup margin "
           "mm ps and ccc percent TNS coverage, Bnn=slew margin, Pnn=power recovery. "
           "Prefer small effective changes. Output only the operation codes.")


def _code(program):
    return "".join(a[0][0].upper() + "".join(str(v).zfill(len(str(bound)))
                   for v, bound in zip(a[1:], forge.LIMITS[a[0]]))
                   for a in forge.validate(program)["steps"][::3])


def task(control, attempts):
    """Freeze an adapter request after an observed failure, with no source identifiers."""
    ev.check(0 < len(attempts) <= 4, "missing or excessive attempt history")
    def redact(m):
        hp._proof(m)
        return {k:m[k] for k in FIELDS}
    safe = [dict(program=forge.validate(a["program"]),
                 metrics=redact(a["metrics"]) if a["metrics"] is not None else None)
            for a in attempts]
    body = dict(schema=SCHEMA, units="ps", control=redact(control), attempts=safe)
    return dict(body, request=ev.digest(body))


def _validated(payload):
    ev.check(payload["request"] == ev.digest({k:v for k,v in payload.items() if k!="request"})
             and set(payload)=={"schema","units","control","attempts","request"}
             and payload["schema"]==SCHEMA and payload["units"]=="ps", "wrong task")
    m=payload["control"]
    attempts=payload["attempts"]
    ev.check(type(attempts) is list and 0<len(attempts)<=4, "invalid prefix")
    for a in attempts:
        ev.check(set(a)=={"program","metrics"}, "untrusted attempt")
        forge.validate(a["program"])
    for x in [m]+[a["metrics"] for a in attempts if a["metrics"] is not None]:
        ev.check(set(x)==set(FIELDS) and all(ev.number(n) and abs(n)<1e20 for n in x.values())
                 and all(x[k]>0 for k in hp.PPA) and all(type(x[k]) is int and x[k]>=0
                 for k in FIELDS if k.endswith(("endpoints","violations"))), "invalid symptoms")
    ev.check(m["setup_tns"]<0 and m["setup_wns"]<0 and m["setup_violating_endpoints"]>0
             and not m["hold_tns"] and not m["drc_violations"], "not a safe residual")
    return m, attempts


def diagnostic(payload):
    m, attempts = _validated(payload)
    def fmt(x):
        return " ".join(k+"="+str(x[k]) for k in FIELDS) if x else "execution failed"
    return ("Units ps. Control "+fmt(m)+"\n"+"".join(
        "Rejected "+_code(a["program"])+" "+fmt(a["metrics"])+"\n" for a in attempts)+DIAG)


def options(payload, label, *, reverse=False):
    """L3 independent rules. L4 generates within the selected expert's grammar."""
    ev.check(label in ROLES, "unknown role")
    m, attempts = _validated(payload)
    # Rules need numeric metrics, not names, input text, or signoff evidence.
    def numeric(x):
        if x is not None:
            return dict(x, time_unit="ps", lvs="clean",
                        drc_rules={"unknown":x["drc_violations"]} if x["drc_violations"] else {})
    rows=experts.specialists(numeric(m), [dict(a,metrics=numeric(a["metrics"])) for a in attempts])
    ev.check(rows, "no specialist available")
    focus=next((row for row in rows if row["role"]==ROLES[label]), rows[0])
    actions=focus["program"]["steps"][::3]
    seen={_code(a["program"]) for a in attempts}
    pool={}
    def add(ops):
        p=forge.build(ops)
        if _code(p) not in seen:
            pool[_code(p)]=p
    add(actions)
    # Vary only legal integer parameters. Different roles have different action
    # sequences, but the model can change both the margin and the path coverage.
    for i, step in enumerate(actions):
        if step[0]!="setup":
            continue
        _, margin, coverage = step
        for mm in sorted({1, max(1,margin//2),margin,min(80,margin*2)}):
            for percent in sorted({max(1,coverage//2),coverage,100}):
                add(actions[:i]+[["setup",mm,percent]]+actions[i+1:])
    ev.check(pool, "no untried program")
    context=" ".join(r["role"]+"="+r["reason"]+" "+_code(r["program"]) for r in rows)
    text=diagnostic(payload).removesuffix(DIAG)+context+"\n"+COMPOSE+"\n"+" ".join(sorted(pool,reverse=reverse))
    return text, pool, rows


def check_answer(payload, answer, *, model, token_cap, reverse=False):
    """The LLM cannot add commands, change the reserve or report a gain."""
    ev.check(set(answer)=={"request","model","role","code","tokens","seconds","prompts"}
             and answer["request"]==payload["request"] and answer["model"]==model
             and type(answer["tokens"]) is int and 0 < answer["tokens"] <= token_cap
             and ev.number(answer["seconds"]) and answer["seconds"]>0, "invalid model receipt")
    prompt, pool, rows = options(payload, answer["role"],reverse=reverse)
    ev.check(answer["prompts"]==ev.digest([SYSTEM,diagnostic(payload),prompt])
             and answer["code"] in pool, "invalid generation or prompt drift")
    return pool[answer["code"]], rows


def eligible_control(project, control, split):
    lab.eligible(project,split)
    ev.check(control["case"]==project["case"] and control["project"]==project["receipt"]
             and control["family_hash"]==project["family_hash"] and control["program"] is None
             and control["id"]=="control" and control["control"] is None
             and type(control["ok"]) is bool and control["ok"]==(control["metrics"] is not None)
             and ev.number(control["seconds"]) and control["seconds"]>0
             and control["receipt"]==ev.digest({k:v for k,v in control.items() if k!="receipt"}),
             "wrong control")
    if not control["ok"]:
        return "control_failed"
    base,m=lab.baseline(project),control["metrics"]
    hp._proof(base)
    hp._proof(m)
    if hp._risk(base,m) or ev.grade(base,m) is None:
        return "unsafe_control"
    if ev.closed(m):
        return "closed"
    if m["hold_tns"] or m["drc_violations"] or m["setup_tns"]>=0:
        return "out_of_scope"
    return None


def run(project, control, *, split, execute, budget, mode="auto", memory=None,
        provider=None, model=None, limit=240, token_cap=2048, max_extra=1, recheck=None):
    """Sequential admission over trusted, verified site callbacks or frozen receipts.

    budget covers the default AND retries. The verified control is separately
    accounted. Every retry uses the identical checkpoint. A tie keeps the
    previous safe result. Updates are applied by the caller only after the
    evaluation batch is closed. 'challenge' is never an ordinary reuse path.
    """
    ev.check(mode in {"default","fixed","challenge","model","auto","expert","guarded","light"}
             and type(limit) is int and 1<=limit<=600 and type(max_extra) is int
             and 0<=max_extra<=2 and ev.number(budget) and budget>=0 and
             type(token_cap) is int and token_cap>=0, "invalid policy or budget")
    blocked=eligible_control(project,control,split)
    outcome=dict(case=project["case"],mode=mode,control_s=control["seconds"],spent=0.,
                 budget=budget,overrun=0.,events=[],model=None,selected="baseline",
                 gain=0.,closed=False,promotion_authorized=False)
    def done(status):
        outcome["stop"]=status
        return outcome
    if blocked:
        if blocked=="closed":
            outcome.update(selected="control",closed=True)
        return done(blocked)
    m=control["metrics"]
    outcome["selected"]="control" if ev.grade(lab.baseline(project),m)>0 else "baseline"
    attempts=[]
    used=set()
    def buy(level,program):
        program=forge.validate(program)
        key=ev.digest(program)
        ev.check(key not in used and budget-outcome["spent"]>=limit, "duplicate or over budget")
        used.add(key)
        # Never give a callback access to the winning policy or scoring state.
        row=execute(level,forge.build(program["steps"][::3]),limit)
        ev.check(row["program"]==program and type(row["ok"]) is bool
                 and row["ok"]==(row["metrics"] is not None)
                 and ev.number(row["seconds"]) and row["seconds"]>0, "wrong intervention")
        observation=lab.observation(project,control,row,phase="discovery",development=[lab.source(project)])
        reason,_,gain=hp._compare(observation)
        outcome["spent"]+=row["seconds"]
        outcome["overrun"]=max(0.,outcome["spent"]-budget)
        if row["seconds"]>limit:
            reason,gain="timeout",None
        event=dict(level=level,program=program,script_sha256=sha256(forge.tcl(program).encode()).hexdigest(),receipt=row["receipt"],seconds=row["seconds"],
                   reason=reason,gain=gain or 0.,id=row["id"])
        attempts.append(row)
        outcome["events"].append(event)
        if gain:
            outcome.update(selected=row["id"],gain=gain,closed=ev.closed(row["metrics"]))
            return "safe_improvement"
        if not row["ok"] or reason in {"incomplete","timeout","unsafe_control"}:
            return "execution_failed"
        return None

    if budget<limit:
        return done("budget")
    stop=buy("L0",forge.synthesize(m))
    if stop or mode=="default" or not max_extra:
        return done(stop or "default_only")
    if budget-outcome["spent"]<limit:
        return done("budget")
    if mode in ("auto","challenge") and memory is not None:
        programs=memory.propose(project) if mode=="challenge" else memory.recommend(project)
        candidate=next((p for p in programs if ev.digest(p) not in used),None)
        if candidate:
            stop=buy("L1",candidate)
            if stop or mode=="challenge" or max_extra==1:
                return done(stop or "reuse_exhausted")
    if mode=="challenge":
        return done("no_independent_trial")
    if budget-outcome["spent"]<limit:
        return done("budget")
    if mode=="fixed":
        return done(buy("fixed",forge.build([["setup",1,5]])) or "fixed_exhausted")
    if mode in ("expert","light") or (mode=="auto" and recheck is None):
        pool=experts.specialists(m,attempts)
        if not pool:
            return done("no_specialist")
        if mode=="light":
            # Diagnostic baseline for first-option bias. No model inference.
            _, variants, _ = options(task(m,attempts), "T")
            return done(buy("light",variants[min(variants)]) or "light_exhausted")
        return done(buy("L3",pool[0]["program"]) or "expert_exhausted")
    guarded = mode in {"guarded","auto"}
    if (not provider or not model or token_cap < (4096 if guarded else 2048)
            or (guarded and not recheck)):
        return done("no_model_budget")
    payload=task(m,attempts)
    # Rebuild after the call. Treat a provider as untrusted even in process.
    reply=deepcopy(provider(deepcopy(payload)))
    clean=task(m,attempts)
    program,proposals=check_answer(clean,reply,model=model,token_cap=2048)
    requested=ROLES[reply["role"]]
    actual=next((r["role"] for r in proposals if r["role"]==requested),proposals[0]["role"])
    outcome["model"]=dict(role=reply["role"],expert=actual,model=model,code=reply["code"],
                          tokens=reply["tokens"],calls=2,seconds=reply["seconds"],
                          request=clean["request"],specialists=proposals,
                          script_sha256=sha256(forge.tcl(program).encode()).hexdigest())
    if guarded:
        alternate=deepcopy(recheck(deepcopy(clean)))
        second,_=check_answer(clean,alternate,model=model,token_cap=2048,reverse=True)
        stable=alternate["role"]==reply["role"] and second==program
        outcome["model"].update(stable=stable, reverse_code=alternate["code"],
                                reverse_role=alternate["role"],calls=4,
                                tokens=reply["tokens"]+alternate["tokens"],
                                seconds=reply["seconds"]+alternate["seconds"])
        if not stable:
            return done(buy("L3",proposals[0]["program"]) or "unstable_exhausted")
    return done(buy("L4",program) or "exploration_exhausted")


class Stability:
    """Development calibration, scoped by model weights, prompt and flow.

    Two independent order flips in a row pause this provider in this scope.
    Never feed in signoff gains to decide whether a provider was stable.
    """
    def __init__(self):
        self.events = []
        self._streaks = {}
        self._seen = {}

    @staticmethod
    def _key(project, model):
        ev.check(isinstance(model,str) and model and ev.HEX.fullmatch(project["scope"]),
                 "missing provider identity")
        return ev.digest([SCHEMA, SYSTEM, DIAG, COMPOSE, project["scope"], model])

    def paused(self, project, model):
        return len(self._streaks.get(self._key(project,model), []))>=2

    def run(self, project, control, *, model, **kw):
        from . import harness_evolution as he
        key = self._key(project,model)
        prior = self._seen.setdefault(key, [])
        source = lab.source(project)
        ev.check(not any(he.overlaps(source,other) for other in prior), "related calibration target")
        paused = self.paused(project,model)
        mode="expert" if paused else "guarded"
        if kw.get("memory") is not None:
            # The order check can pause model calls, never the confirmed L1 rules.
            mode="auto"
            if paused:
                kw["recheck"]=None
        result = run(project, control, model=model, mode=mode, **kw)
        decision = result["model"]
        event = dict(case=project["case"], key=key, paused=paused, stable=None, model=model)
        streak = self._streaks.setdefault(key, [])
        if decision is not None:
            event["stable"]=decision["stable"]
            if decision["stable"]:
                streak.clear()
            else:
                streak.append(project["case"])
        event["consecutive_flips"]=len(streak)
        self.events.append(event)
        prior.append(deepcopy(source))
        return result


class Session:
    """A serial development stream. Only earlier verified outcomes can affect a decision.

    The caller supplies the actual sources used to develop the policy. The
    stream owns its memory, which is separate from deployed knowledge.
    """
    def __init__(self, split, *, seed=()):
        from .harness_memory29 import Memory
        self.split=split
        self.memory=Memory(split)
        for row in seed:
            self.memory.observe(row)
        self.calibration=Stability()
        self.updates=[]

    def challenge(self, project, control, *, execute, **kw):
        """An explicit, separately paid, single-source validation. Never call a model."""
        before=self.memory.revision
        records=[]
        def collect(level,program,limit):
            row=execute(level,program,limit)
            if level=="L1":
                records.append(deepcopy(row))
            return row
        result=run(project,control,execute=collect,split=self.split,mode="challenge",
                   memory=self.memory,**kw)
        if records and result["events"][-1]["reason"]!="timeout":
            trial,=records
            sources=self.memory.lineage(project,trial["program"])
            obs=lab.observation(project,control,trial,phase="challenge",development=sources)
            self.memory.observe(obs)
        self.updates.append(dict(case=project["case"],before=before,after=self.memory.revision,
                                 receipts=[r["receipt"] for r in result["events"]],spent=result["spent"]))
        return result

    def run(self, project, control, *, execute, model, development=(), **kw):
        sources=deepcopy(list(development))
        reserved=ev.reserved_families(self.split,include_train=True)
        for item in sources:
            hp._source(item,reserved,"family")
        before=self.memory.revision
        source=lab.source(project)
        used=[]
        def checked(level, program, cap):
            row=execute(level,program,cap)
            used.append(deepcopy(row))
            return row
        calibration=deepcopy(self.calibration)
        result=calibration.run(project,control,execute=checked,model=model,
                               memory=self.memory,split=self.split,**kw)
        # Never let an over-time success or a partially written result vote.
        # Prepare the successor privately to avoid half-applied history.
        successor=deepcopy(self.memory)
        for event,row in zip(result["events"],used,strict=True):
            if event["reason"]=="timeout":
                continue
            phase="discovery"
            if event["level"]=="L1":
                phase="monitor"
                lineage=self.memory.lineage(project,row["program"])
            else:
                lineage=sources or [source]
            observation=lab.observation(project,control,row,phase=phase,development=lineage)
            ev.check(successor.observe(observation), "record already used by this session")
        self.calibration,self.memory=calibration,successor
        self.updates.append(dict(case=project["case"],before=before,after=successor.revision,
                                 receipts=[row["receipt"] for row in used],spent=result["spent"]))
        return result
