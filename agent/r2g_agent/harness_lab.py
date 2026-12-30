"""Development-only closed loop. Ground proposals in receipts, never in a model's verdict."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from . import (harness_architecture as ha, harness_forge as forge, harness_promotion as hp,
               harness_workspace as ws, rsi_evidence as ev, rsi_runs)
from .rsi_acquisition import measured_context


def source(project):
    return dict(case=project["case"], origin=project["origin"], family=project["family_hash"])


def _config(p):
    if "source_protocol" in p:
        from .harness_source31 import staged_hash
        return staged_hash(p)
    ev.check(p["slots"] and p["slots"][0]["recipes"] == [rsi_runs.UM,rsi_runs.LVT]
             and p["slots"][0]["passed"] and p["slots"][0]["valid"],"ineligible source")
    return p["slots"][0].get("config_hash")


def eligible(p, split):
    reserved = ev.reserved_families(split,include_train=True)
    _config(p)
    ev.check(not p["aliases"] and not p["abnormal"] and p["baseline"]["passed"]
             and p["family_hash"] not in reserved
             and ev.Origin.read(p["origin"]).folders.isdisjoint(reserved)
             and measured_context(p["baseline"]["metrics"]) == "UM|setup", "ineligible source")


def architecture(workspace, archives, split, seconds=1500):
    obj, version = ws.load(workspace,audit=True)
    reserved = ev.reserved_families(split,include_train=True)
    ev.check(version and all(r["family"] not in reserved and
             ev.Origin.read(r["origin"]).folders.isdisjoint(reserved) for r in obj.rows),
             "missing or protected history")
    policy = ha.learn(obj,[rsi_runs.load_runs(p) for p in archives],seconds=seconds)
    return policy


def prepare(policy, project, control, installed, *, budget, limit, remaining, previous=()):
    """Observe an actual signed UM-only control. Never present LVT measurements as RVT."""
    b = project["baseline"]
    ev.check(control["ok"] and control["case"] == project["case"] and
             control["program"] is None and policy["scope"] == project["scope"], "wrong control")
    m = control["metrics"]
    score = ev.grade(b["metrics"],m)
    first = dict(passed=True, control=False, metrics=m, parent=b["run"],
                 recipes=[rsi_runs.UM], score=score, valid=score is not None)
    prefix = {k:project[k] for k in ("case","scope","family_hash","origin","baseline")}
    prefix.update(first=first,intent=None)
    # 'support' measures recurrence of the setup symptom, not votes for an action.
    support = sum(
        len(r["history"]) for r in policy["routes"].values()
        if r["context"] == measured_context(b["metrics"]))
    gate = forge.trigger(m,support=support,budget=budget,limit=limit,remaining=remaining)
    plan = ha.plan(policy,prefix,max_calls=gate["calls"],max_workers=gate["calls"])
    diagnostic = ha.diagnose(plan)
    task = forge.packet(m,diagnostic,installed,previous) if gate["calls"] else None
    auto = forge.synthesize(m,previous) if task else None
    return dict(revision=policy["revision"], control=control["receipt"], gate=gate,
                support=support, plan=plan, diagnostic=diagnostic, task=task, automatic=auto,
                promotion_authorized=False)


def request(project, source_root, arm, program, limit, *, split):
    eligible(project,split)
    ev.check(type(limit) is int and 0 < limit <= 600 and (arm=="control") == (program is None),
             "invalid job")
    if program is not None:
        forge.validate(program)
    case = project["case"]
    ev.check(isinstance(_config(project),str) and ev.HEX.fullmatch(_config(project)),"missing config identity")
    if "source_protocol" in project:
        ev.check(str(Path(source_root)/case)==project["source"],"changed staging directory")
    return dict(case=case,id=arm,source=str(Path(source_root)/case),
                report=project["baseline"]["report"],gds=project["baseline"]["gds"],
                config=_config(project),program=program,limit=limit)


def _json(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2,sort_keys=True)+"\n"


def cli(a):
    from .harness_physical import verify
    policy = architecture(a.workspace,a.history,a.split)
    projects = {p["case"]:p for p in rsi_runs.load_runs(a.runs)}
    project = projects[a.case]
    eligible(project,a.split)
    control = verify(a.control,project)
    ev.check(control["ok"] and not hp._risk(baseline(project),control["metrics"]),
             "control regression prevents automatic exploration")
    ctx = dict(case=project["case"],origin=project["origin"],family_hash=project["family_hash"],
               scope=project["scope"],context=measured_context(project["baseline"]["metrics"]),
               remaining_seconds=a.seconds)
    reuse = hp.recommend(a.overlay,ctx,split=a.split) if a.overlay else None
    prev = hp.load(a.overlay,split=a.split)["events"] if a.overlay else []
    context = measured_context(project["baseline"]["metrics"])
    prev = [x for x in prev if x["scope"] == project["scope"] and x["context"] == context]
    item = prepare(policy,project,control,a.docs.read_text(),budget=a.seconds,limit=a.limit,
                   remaining=a.remaining,previous=prev)
    if reuse and item["task"]:
        item["recommended"] = reuse
    out = a.output
    out.mkdir(mode=0o700,parents=True)
    (out/"architecture.json").write_text(_json(policy))
    (out/"SKILL.md").write_text(ha.manual(policy))
    (out/"decision.json").write_text(_json(item))
    task = item["task"]
    if task:
        (out/"request.json").write_text(_json(task))
    program, author = item["automatic"], "residual"
    if reuse and task and not a.response:
        program, author = reuse["program"], "development/"+reuse["version"]
    if a.response:
        ev.check(task and item["gate"]["mode"] == "deep","model disabled")
        answer = json.loads(a.response.read_bytes())
        program, author = forge.accept(task,answer), answer["model"]
        ev.check(all(x["program"] != program for x in prev), "duplicate intervention")
    if program:
        forge.materialize(out/"recipes",program,task,author)
    print(_json(dict(gate=item["gate"],program=program,output=str(out),promotion_authorized=False)))


def architect(a):
    policy = architecture(a.workspace,a.history,a.split,a.seconds)
    plan = []
    if a.targets:
        pool = {p["case"]:p for p in rsi_runs.load_runs(a.targets)}
        ev.check(a.cases and set(a.cases) <= pool.keys(),"select eligible development cases")
        plan = dispatch(policy,[pool[c] for c in a.cases],a.split,
                        max_calls=a.calls,max_workers=a.workers,max_chars=a.characters)
    path = policy_snapshot(a.output,policy,parent=a.parent)
    print(_json(dict(path=str(path), version=policy["revision"],scheduler=policy["scheduler"],
                     diagnostics=policy["diagnostics"],dispatch=plan,promotion_authorized=False)))


def add_cli(cmds,run):
    arch = cmds.add_parser("architect",help="学习开发环境的专家分工、上下文和调度，逐例回放验证")
    for key in ("workspace","split","output"):
        arch.add_argument("--"+key,type=Path,required=True)
    arch.add_argument("--history",type=Path,action="append",default=[])
    arch.add_argument("--seconds",type=int,default=1500)
    arch.add_argument("--targets",type=Path)
    arch.add_argument("--cases",nargs="+")
    arch.add_argument("--parent",default="")
    arch.add_argument("--calls",type=int,default=2)
    arch.add_argument("--workers",type=int,default=2)
    arch.add_argument("--characters",type=int,default=1200)
    arch.set_defaults(fn=run,operation=architect)

    p = cmds.add_parser("forge",help="根据开发签核回执和本机 OpenROAD 帮助生成待验证的 ECO")
    for k in ("workspace","split","runs","docs","control","output"):
        p.add_argument("--"+k,type=Path,required=True)
    p.add_argument("--history",action="append",type=Path,default=[])
    p.add_argument("--case",required=True)
    p.add_argument("--seconds",type=int,required=True)
    p.add_argument("--remaining",type=int,required=True)
    p.add_argument("--limit",type=int,default=240)
    p.add_argument("--response",type=Path)
    p.add_argument("--overlay",type=Path)
    p.set_defaults(fn=run,operation=cli)


def baseline(project):
    b = project["baseline"]
    return dict(b["metrics"],**{k:b["ppa"][k] for k in hp.PPA},gds=b["gds"],report=b["report"])


def observation(project, control, trial, *, phase, development):
    """Bind feedback to the original archive, paired control and compiled program."""
    for item in (control,trial):
        ev.check(item["project"] == project["receipt"] and item["case"] == project["case"]
                 and item["receipt"] == ev.digest({k:v for k,v in item.items() if k!="receipt"}),
                 "unbound physical measurement")
    ev.check(control["ok"] and control["program"] is None and trial["control"] == control["receipt"]
             and (not trial["ok"] or trial["binding"] == control["binding"]), "not a matched pair")
    before = baseline(project)
    return dict(case=project["case"], family_hash=project["family_hash"], origin=project["origin"],
                scope=project["scope"], context=measured_context(before), program=trial["program"],
                phase=phase, receipt=trial["receipt"], baseline=before, control=control["metrics"],
                candidate=trial["metrics"], seconds=trial["seconds"], development=development,
                control_receipt=control["receipt"], project=project["receipt"],
                proposal_sha256=sha256(forge.tcl(trial["program"]).encode()).hexdigest())


def dispatch(policy, projects, split, *, max_calls=2, max_workers=2, max_chars=1200):
    """Dispatch first-pass diagnoses against a frozen policy, without any later slots."""
    targets = {}
    for p in projects:
        eligible(p,split)
        ev.check(p["case"] not in targets,"duplicate job")
        targets[p["case"]] = p
    rows = []
    for case in ha.order(policy,list(targets.values())):
        p = targets[case]
        prefix = {k:p[k] for k in ("case","scope","family_hash","origin","baseline","intent")}
        prefix["first"] = p["slots"][0]
        plan = ha.plan(policy,prefix,max_calls=max_calls,max_workers=max_workers,max_chars=max_chars)
        rows.append(dict(case=case,plan=plan,result=ha.diagnose(plan)))
    return rows


def policy_snapshot(root, policy, parent=""):
    """Content-addressed bundle. A failed update never replaces an existing snapshot."""
    ha._verify_revision(policy)
    root = Path(root)
    if parent:
        ev.check(ev.HEX.fullmatch(parent) and (root/parent/"architecture.json").is_file(),
                 "missing policy parent")
        old = json.loads((root/parent/"architecture.json").read_bytes())
        ha._verify_revision(old)
        ev.check(old["revision"] == parent and old["sources"] == policy["sources"][:len(old["sources"])],
                 "non-monotone evidence")
    out = root/policy["revision"]
    out.mkdir(mode=0o700,parents=True)
    (out/"architecture.json").write_text(_json(policy))
    (out/"SKILL.md").write_text(ha.manual(policy))
    (out/"manifest.json").write_text(_json(dict(revision=policy["revision"],parent=parent,
        sha256={p.name:sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir())},
        promotion_authorized=False)))
    return out

def analyze(record):
    """Run only code recompiled in memory from the validated program, never a file."""
    code = forge.python_source(record["program"])
    measured = {k:record[k] for k in ("control","candidate")}
    out = subprocess.run([sys.executable,"-ISB","-c",code],input=_json(measured),text=True,
                         capture_output=True,timeout=5,check=True,env={})
    return json.loads(out.stdout)
