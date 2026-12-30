"""Model-specific diagnostic rehearsal. All historical examples are advisory.

At the end of the first branch, predict one check to prioritize after the
announced second action. This has no authority to skip a check, change the
queue or deliver a layout. Keep optimizer experience apart from EDA facts.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import harness_evolution as he, harness_workspace as ws, rsi_evidence as ev

MODES = ("plain", "counts", "contrast")
LABELS = ("setup", "drc", "hold", "repeat", "gain")
VERSION = "r2g-diagnosis-1"
MODEL = re.compile(r"[A-Za-z0-9_./:@+-]{1,192}")
GUIDES = {
    "plain": "先依据当前设计核对两次实现，暂不引用案例。",
    "counts": "先查同工艺、同版本、同一对修复动作的风险分布，再逐项核对实测值。",
    "contrast": "比较相近案例与反例，重点检查当前设计与它们的差别。",
}
SYSTEM = ("You are an ASIC repair triage assistant. Predict ONE likely outcome of the next "
          "attempt relative to the first. This is a forecast, never waive signoff. "
          "S: Setup TNS worsens. D: DRC count increases. H: Hold worsens. "
          "N: none worsens but there is no score gain. G: none worsens and the score improves. "
          "If several worsen, any matching check is correct. Reply with one letter only.")
LETTERS = "SDHNG"


def labels(row):
    ev.check(bool(row["risks"]) or row["gain"]>0,"empty check record")
    return [q for q in LABELS if q in row["risks"]] or ["gain"]


def _vector(f):
    return [f[k] for k in he.FEATURES]


def _distance(a, b):
    # Normalize without reading any later design or fitting on evaluation data.
    return sum(abs(x-y)/max(1, x, y) for x,y in zip(_vector(a), _vector(b)))


def evidence(rows, features):
    """Counts are multi-label. A tiny contrast set always retains a rare win."""
    if len(rows) < he.DISCOVERY:
        return {}
    ranked = sorted(rows, key=lambda r:_distance(features,r["features"]))
    chosen = [ranked[0]]
    for predicate in (lambda r:r["gain"] > 0,
                      lambda r:labels(r) != labels(ranked[0]), lambda r:True):
        item = next((r for r in ranked if r not in chosen and predicate(r)),None)
        if item and len(chosen) < 3:
            chosen.append(item)
    counts = Counter(q for r in rows for q in labels(r))
    return dict(n=len(rows),counts={k:counts[k] for k in LABELS},
                improvements=sum(r["gain"]>0 for r in rows),
                examples=[dict(x=_vector(r["features"]),checks=labels(r),gain=r["gain"]) for r in chosen])


def methods(info):
    """Two zero-model controls and the same cold fallback when support is missing."""
    if not info:
        return {"frequency":"setup", "nearest":"setup"}
    return {"frequency":max(LABELS, key=info["counts"].get),
            "nearest":info["examples"][0]["checks"][0]}


def _brief(info, mode):
    if mode=="plain" or not info:
        return {}
    return {k:v for k,v in info.items() if mode=="contrast" or k!="examples"}


def prompts(rows, features, first, intent):
    """Only pre-action observations. No case identifiers, raw logs, or file names."""
    info = evidence(rows,features)
    common = ("The first attempt improved the score but did not close all checks. "
              f"First={first}. Next={intent} (root restarts from baseline, child continues). "
              "Vector x=[initial DRC, remaining DRC, failing Setup endpoints, failing Hold endpoints, "
              "first repair score out of 10000].")
    result = {}
    for mode in MODES:
        packet = _brief(info,mode)
        body = common
        if packet:
            body += " Prior attempts with these same actions (checks may overlap): " + json.dumps(
                packet,sort_keys=True,separators=(",",":"),allow_nan=False)
        body += " Current x=" + str(_vector(features)) + ". Next outcome (S/D/H/N/G)?"
        ev.check(len(body)<=1800, "oversized diagnostic packet")
        result[mode] = body
    return result


def query(obj, prefix, reserved):
    """Unknown menu, related source or different physical scope never borrows examples."""
    fp=he.fingerprint(prefix)
    if not fp:
        return None
    target=dict(case=prefix["case"],family=prefix["family_hash"],origin=prefix["origin"])
    origin=ev.Origin.read(target["origin"])
    if (not ev.HEX.fullmatch(target["family"]) or target["family"] in reserved or
            not origin.files or not origin.top or not origin.folders.isdisjoint(reserved) or obj.related(target)):
        return None
    key, feats=fp
    rows=obj.by_key.get(key,[])
    return dict(key=key,info=evidence(rows,feats),current=dict(
                x=_vector(feats),first=ev.action(prefix["first"]["recipes"]),intent=prefix["intent"]),
                texts=prompts(rows,feats,ev.action(prefix["first"]["recipes"]),prefix["intent"]))


def _tasks(obj, reserved):
    """Read each episode as an announced hypothetical action, then reveal its label.

    Historical paired actions need not have been announced online. They train a
    conditional check only. At inference the declared intent must be available.
    """
    groups=defaultdict(list)
    for row in obj.rows:
        ev.check(row["family"] not in reserved and
                 ev.Origin.read(row["origin"]).folders.isdisjoint(reserved),"non-development source")
        if row.get("initial_only"):
            continue
        peers=groups[row["key"]]
        if len(peers)>=he.DISCOVERY:
            intent=("child/" if row["child"] else "root/")+row["second"]
            yield row, prompts(peers,row["features"],row["first"],intent), len(peers), methods(evidence(peers,row["features"]))
        peers.append(row)


def prompt_id(body):
    return ev.digest([VERSION,SYSTEM,body])


def requests(obj, version, reserved):
    items={}
    for _, texts, _, _ in _tasks(obj,reserved):
        for body in texts.values():
            items[prompt_id(body)]=body
    return dict(schema=VERSION,workspace=version,system=SYSTEM,choices=LETTERS,prompts=items)


def read_answers(request, answers):
    """Validate a complete matrix. Never silently drop a difficult model response."""
    ev.check(set(answers)=={"schema","request","model","answers"} and answers["schema"]==VERSION
             and isinstance(answers["model"],str) and MODEL.fullmatch(answers["model"])
             and answers["request"]==ev.digest(request)
             and isinstance(answers["answers"],dict)
             and answers["answers"].keys()==request["prompts"].keys(),"unmatched diagnosis results")
    for key, v in answers["answers"].items():
        ev.check(isinstance(v,dict) and set(v)=={"pick","tokens"} and v["pick"] in LABELS
                 and type(v["tokens"]) is int and 0<v["tokens"]<=4096,"invalid diagnosis response")
    return answers["answers"]


def adapt(obj, version, reserved, answers):
    """Attempt, challenge and revoke context edits on independent later families.

    The caller replays the immutable prefix. Changes never take effect for their
    own discovery rows. Keep failed attempts and the evidence that stopped them.
    """
    request=requests(obj,version,reserved)
    responses=read_answers(request,answers)
    policies={}
    timeline=[]
    streak=defaultdict(int)
    for r, texts, n, simple in _tasks(obj,reserved):
        key=r["key"]
        s=policies.setdefault(key,dict(active="plain",trial=None,blocked=[],seen=0,
                                        wins={k:0 for k in MODES},losses={k:0 for k in MODES}))
        applied=s["active"]
        predictions={k:responses[prompt_id(t)]["pick"] for k,t in texts.items()}
        event=dict(scope=key,source=r["receipt"],case=r["case"],before=n,used=applied,
                   predicted=predictions,free=simple,actual=labels(r),change="observe")
        # A repeated equality on the same action and presentation can justify
        # a cheaper shadow forecast. The next disagreement invalidates it.
        # Rehearsal always pays for the model, including this audit stream.
        for k in MODES:
            ref=(key,k)
            streak[ref]=streak[ref]+1 if predictions[k]==simple["frequency"] else 0
        shortcut=s.get("shortcut",False)
        event["forecast"]=simple["frequency"] if shortcut else predictions[applied]
        event["used_frequency"]=shortcut
        event["shortcut_disagreed"]=shortcut and event["forecast"]!=predictions[applied]
        hits={k:v in event["actual"] for k,v in predictions.items()}
        s["seen"]+=1
        for k in MODES:
            s["wins"][k]+=int(hits[k] and not hits["plain"])
            s["losses"][k]+=int(not hits[k] and hits["plain"])
        trial=s["trial"]
        if applied!="plain" and hits["plain"] and not hits[applied]:
            s["blocked"].append(applied)
            s["active"]="plain"
            event.update(change="rollback",method=applied,reason="lost_previous_hit")
        elif trial:
            k=trial["method"]
            # Identical outputs provide no information about the edit.
            trial["checks"]+=int(predictions[k]!=predictions["plain"])
            trial["extra"]+=int(hits[k] and not hits["plain"])
            if hits["plain"] and not hits[k]:
                s["blocked"].append(k)
                event.update(change="reject",method=k,reason="lost_previous_hit")
                s["trial"]=None
            elif trial["checks"]>=he.CHALLENGE:
                if trial["extra"]:
                    s["active"]=k
                    event.update(change="activate_dev",method=k,reason="independent_extra_hit")
                else:
                    s["blocked"].append(k)
                    event.update(change="reject",method=k,reason="no_increment")
                s["trial"]=None
        elif applied=="plain" and s["seen"]>=he.DISCOVERY:
            candidates=[k for k in MODES[1:] if k not in s["blocked"] and s["wins"][k] and not s["losses"][k]]
            if candidates:
                k=max(candidates,key=s["wins"].get)
                s["trial"]=dict(method=k,checks=0,extra=0)
                event.update(change="propose",method=k,reason="recover_missed_check",
                             prediction="more_hits_without_losing_plain_hits")
        s["agreements"]=streak[key,s["active"]]
        s["shortcut"]=s["agreements"]>=he.DISCOVERY+he.CHALLENGE
        event["next"]=s["active"]
        event["next_shortcut"]=s["shortcut"]
        timeline.append(event)
    return dict(schema=VERSION,workspace=version,model=answers["model"],policies=policies,edits=timeline,
                calls=len(responses),tokens=sum(r["tokens"] for r in responses.values()),
                promotion_authorized=False)


def bundle(obj, version, reserved, answers):
    report=adapt(obj,version,reserved,answers)
    program={k:dict(mode=s["active"],shortcut=s["shortcut"]) for k,s in report["policies"].items()}
    guide=["# 开发用诊断手册","", "历史经验只决定先查什么。所有判断须核对当前设计的签核文件。",""]
    kb={}
    for key,rule in program.items():
        mode=rule["mode"]
        rows=obj.by_key[key]
        kb[key]=dict(first=rows[0]["first"],second=rows[0]["second"],child=rows[0]["child"],
                     cases=[dict(case=r["case"],source=r["receipt"],x=_vector(r["features"]),
                                 checks=labels(r),gain=r["gain"]) for r in rows])
        guide.extend([f"## {he._name(rows[0]['first'])} → {he._name(rows[0]['second'])}",
                      f"<!-- {key} -->", "", GUIDES[mode],
                      "优先用同组历史频率安排复核，继续抽查模型意见。" if rule["shortcut"] else "保留模型预判。",
                      f"共有 {len(rows)} 个匹配家族，{sum(r['gain']>0 for r in rows)} 个后续动作提高了得分。",""])
    return {"GUIDE.md":"\n".join(guide),"rkb.json":ws._json(kb),
            "diagnose.json":ws._json(program),"history.json":ws._json(report),
            "responses.json":ws._json(answers)}


def publish(root, files):
    root=Path(root)
    root.parent.mkdir(parents=True,exist_ok=True)
    ev.check(not root.exists() and not root.is_symlink(),"profile destination exists")
    with TemporaryDirectory(dir=root.parent) as tmp:
        dst=Path(tmp)/"revision"
        dst.mkdir(mode=0o700)
        for name,text in files.items():
            (dst/name).write_text(text,encoding="utf-8")
        dst.rename(root)


def health(history):
    """A separate, post-R26 reliability guard. Never rescales past trial scores.

    If both the baseline and its alternative fail, relative comparison alone
    misses the failure. Quarantine this task scope after six consecutive
    missed checks. During quarantine, collect shadow answers only. Require
    three fresh consecutive hits including an advantage over frequency.
    """
    states={}
    for event in history["edits"]:
        state=states.setdefault(event["scope"],dict(suspended=False,misses=0,streak=0,
                                                    beats_frequency=False,events=[]))
        # A newly validated presentation starts its own observation window.
        # It must not inherit the superseded method's miss or recovery streak.
        if event.get("next",event["used"])!=event["used"]:
            state.update(misses=0,streak=0,beats_frequency=False)
            continue
        correct=event["predicted"][event["used"]] in event["actual"]
        if state["suspended"]:
            state["streak"]=state["streak"]+1 if correct else 0
            state["beats_frequency"]=correct and (state["beats_frequency"] or
                                                  event["free"]["frequency"] not in event["actual"])
            if state["streak"]>=he.CHALLENGE and state["beats_frequency"]:
                state["events"].append(dict(change="resume",case=event["case"]))
                state.update(suspended=False,misses=0,streak=0,beats_frequency=False)
        else:
            state["misses"]=0 if correct else state["misses"]+1
            if state["misses"]>=he.DISCOVERY+he.CHALLENGE:
                state["suspended"]=True
                state["events"].append(dict(change="suspend",case=event["case"]))
    return states


def load_profile(root, obj, version, reserved, model):
    """Rebuild the profile from evidence. Do not import or execute supplied files."""
    path=Path(root)
    ev.check(not path.is_symlink() and not (path/"responses.json").is_symlink(),"unsafe profile path")
    answers=json.loads((path/"responses.json").read_bytes())
    ev.check(answers["model"]==model,"executor changed, recalibration required")
    files=bundle(obj,version,reserved,answers)
    ws._verify(path,files)
    return dict(program=json.loads(files["diagnose.json"]),id=ev.digest(files),model=model,
                health=health(json.loads(files["history.json"])))


def hint(obj, prefix, reserved, profile, plan):
    """Offer the selected evidence format, independently of queue eligibility."""
    q=query(obj,prefix,reserved)
    if not q or not q["info"] or q["key"] not in profile["program"]:
        return plan
    rule=profile["program"][q["key"]]
    mode=rule["mode"]
    payload=json.loads(plan["context"])
    payload.pop("historical_examples",None)
    if profile.get("health",{}).get(q["key"],{}).get("suspended"):
        text=json.dumps(payload,ensure_ascii=False,separators=(",",":"))
        return dict(plan,context=text,chars=len(text),examples=[],coach_id=profile["id"],
                    coach_mode="suspended",coach_executor=profile["model"],without_coach=plan)
    payload["review_question"]=GUIDES[mode]
    payload["current_action"]=q["current"]
    payload["feature_order"]=list(he.FEATURES)
    if rule["shortcut"]:
        payload["forecast_only"]=methods(q["info"])["frequency"]
    hints=_brief(q["info"],mode)
    if hints:
        payload["earlier_checks"]=hints
    text=json.dumps(payload,ensure_ascii=False,separators=(",",":"))
    if len(text)>1600:
        return plan
    return dict(plan,context=text,chars=len(text),examples=[],coach_id=profile["id"],coach_mode=mode,
                coach_executor=profile["model"],without_coach=plan)


def add_cli(cmds,run):
    def execute(a):
        obj,version=ws.load(a.workspace,audit=True)
        reserved=ev.reserved_families(a.split,include_train=True)
        ev.check(version,"empty diagnosis workspace")
        if a.operation_name=="forecast":
            from .rsi_runs import load_runs
            from .harness_models import _independent_panel
            profile=load_profile(a.profile,obj,version,reserved,a.executor)
            enrolled=load_runs(a.runs)
            panel=[p for p in enrolled if not p["aliases"] and not p["abnormal"]]
            _independent_panel(obj,panel,a.split)
            prefixes=[dict(first=p["slots"][0],**{k:p[k] for k in
                      ("case","scope","family_hash","origin","intent","baseline")}) for p in panel if p["slots"]]
            batch=forecast(obj,version,reserved,profile,prefixes)
            batch["excluded"]={p["case"]:p["aliases"] or p["abnormal"] or ["no_first"]
                               for p in enrolled if p["case"] not in batch["routes"]}
            files={"request.json":ws._json(batch["request"]),"routing.json":ws._json(batch)}
            if a.responses:
                files["checks.json"]=ws._json(resolve(batch,json.loads(a.responses.read_bytes())))
            publish(a.output,files)
        elif a.operation_name=="curriculum":
            with a.output.open("x",encoding="utf-8") as f:
                f.write(ws._json(requests(obj,version,reserved)))
        else:
            answers=json.loads(a.responses.read_bytes())
            files=bundle(obj,version,reserved,answers)
            publish(a.output,files)
            print(ws._json(dict(id=ev.digest(files),health=health(json.loads(files["history.json"])),
                                promotion_authorized=False)),end="")
    for op,help_text in (("curriculum","导出只含早期经验的分模型诊断练习"),
                         ("coach","根据逐例预判和真实结果编译开发版诊断手册"),
                         ("forecast","按模型和版本分配复核任务，导出尚需推理的问题")):
        p=cmds.add_parser(op,help=help_text)
        for name in ("workspace","split","output"):
            p.add_argument("--"+name,type=Path,required=True)
        if op=="coach":
            p.add_argument("--responses",type=Path,required=True)
        if op=="forecast":
            p.add_argument("--runs",type=Path,required=True)
            p.add_argument("--profile",type=Path,required=True)
            p.add_argument("--executor",required=True)
            p.add_argument("--responses",type=Path)
        p.set_defaults(fn=run,operation=execute)


def forecast(obj, version, reserved, profile, prefixes):
    """Prepare a bounded diagnostic batch for a specific executor, without labels.

    A stable 1-in-6 sample is sent to the model for audit even across restarts.
    Audit failures are learned only through later verified rehearsal, not here.
    """
    routes,items={},{}
    for prefix in prefixes:
        case=prefix["case"]
        ev.check(case not in routes,"duplicate diagnostic prefix")
        q=query(obj,prefix,reserved)
        if not q:
            routes[case]=dict(route="abstain")
            continue
        if profile.get("health",{}).get(q["key"],{}).get("suspended"):
            routes[case]=dict(route="abstain",scope=q["key"],reason="recent_misses")
            continue
        rule=profile["program"].get(q["key"],dict(mode="plain",shortcut=False))
        key,mode=q["key"],rule["mode"]
        record=dict(mode=mode,scope=key,route="model")
        if rule["shortcut"] and q["info"]:
            audit=int(ev.digest([key,prefix["family_hash"]]),16)%6==0
            record.update(route="audit" if audit else "local",pick=methods(q["info"])["frequency"])
        if record["route"]!="local":
            text=q["texts"][mode]
            record["prompt"]=prompt_id(text)
            items[prompt_id(text)]=text
        routes[case]=record
    request=dict(schema=VERSION,workspace=version,system=SYSTEM,choices=LETTERS,prompts=items)
    return dict(profile=profile["id"],model=profile["model"],routes=routes,request=request)


def resolve(batch, replies):
    """Resolve forecasts in request order. A wrong executor may not inherit the profile."""
    ev.check(replies["model"]==batch["model"],"different diagnosis executor")
    responses=read_answers(batch["request"],replies)
    out={}
    for case,r in batch["routes"].items():
        if r["route"]=="abstain":
            out[case]=None
        elif r["route"]=="local":
            out[case]=r["pick"]
        else:
            out[case]=responses[r["prompt"]]["pick"]
    return out
