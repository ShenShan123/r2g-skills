"""Model-authored development proposals from aggregate, already paid evidence.

The caller selects independent training sources and verifies their physical
receipts. This module never reads a site, assesses a target or promotes a rule.
The model selects a diagnostic instruction, a route and a new experimental
program. Only the reviewed host grammar can produce executable artifacts.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import fsum
import re

from . import harness_forge as forge, harness_proposal30 as eco, rsi_evidence as ev

SCHEMA = "r2g-editor-31-v1"
FEATURES = frozenset(("drc_violations", "setup_tns", "setup_wns", "setup_violating_endpoints",
                      "hold_tns", "tns_delta", "wns_delta", "endpoints_delta", "tns_per_endpoint"))
LABELS = frozenset(("tns_only", "wns_only", "both", "endpoints", "safe", "setup", "drc",
                    "mixed", "hold", "other", "area", "power", "leakage"))
ACTIONS = frozenset(("default", "light", "specialist", "model", "drc", "joint", "timing"))
LOSSES = frozenset(("setup", "hold", "drc", "power", "area", "leakage", "timeout",
                    "failed", "no_gain", "other"))
FILES = frozenset(("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"))
ROUTES = {"L":"light", "D":"default", "K":"skip", "X":"specialist"}
FOCUS = {"T":"tns", "W":"wns", "E":"endpoints", "R":"drc", "H":"hold", "P":"ppa"}
ALPHABET = "".join(sorted(set(ROUTES) | set(FOCUS) | set("SBPE0123456789")))
MAX_TOKENS = 1024 + 2 + 12
SYSTEM = (
    "Edit an ASAP7 repair playbook for future independent designs. "
    "Historical gains are relative to a safe incumbent. Favor gain per second and avoid regressions. "
    "Counts are paid attempts. A missing action is unknown. "
    "First output one diagnostic priority T setup TNS, W setup WNS, E failing endpoints, "
    "R DRC, H hold, P area/power/leakage. "
    "Next output one route L light setup (1 ps, 50%), D computed setup, K skip, "
    "X request specialist diagnosis. "
    "Then invent one experimental post-CTS program for a separate trial on a DRC-clean setup residual. "
    "Use S once with two digits setup margin 01..80 ps and three digits coverage 001..100 percent. "
    "Optional B slew 01..30 and P power recovery 01..20 once each, in any order. "
    "End programs shorter than three operations with E. Output only symbols and digits."
)


def _condition(condition):
    if type(condition) is str:
        ev.check(condition in LABELS, "unknown symptom")
        return condition
    ev.check(type(condition) is dict and set(condition)=={"feature","op","value"}
             and type(condition["feature"]) is str and condition["feature"] in FEATURES
             and condition["op"] in ("<=",">") and ev.number(condition["value"])
             and abs(condition["value"])<1e20, "invalid condition")
    return dict(condition)


def _body(condition, stats, limit):
    condition = _condition(condition)
    ev.check(type(limit) is int and 1 <= limit <= 600 and type(stats) is dict
             and stats and set(stats)<=ACTIONS, "bad evidence or deadline")
    for row in stats.values():
        ev.check(type(row) is dict and set(row)=={"n","wins","gain","seconds","losses"}
                 and type(row["n"]) is int and 1 <= row["n"] <= 100000
                 and type(row["wins"]) is int and 0 <= row["wins"] <= row["n"]
                 and ev.number(row["gain"]) and 0 <= row["gain"] <= row["wins"]
                 and (row["gain"]>0)==(row["wins"]>0)
                 and ev.number(row["seconds"]) and 0 < row["seconds"] <= 1e6*row["n"]
                 and type(row["losses"]) is dict and set(row["losses"])<=LOSSES
                 and all(type(n) is int and n>0 for n in row["losses"].values())
                 and sum(row["losses"].values())==row["n"]-row["wins"],
                 "invalid paid aggregates")
    return dict(schema=SCHEMA,condition=condition,stats=stats,limit=limit)


def task(condition, rows, limit=240):
    """Aggregate verified rows from unrelated sources, one record per source and action.

    Row fields are action, seconds and gain (zero for rejected attempts).
    Optional case/receipt detect duplicates locally. Neither enters the prompt.
    """
    groups=defaultdict(list)
    cases=set()
    receipts=set()
    for row in rows:
        ev.check(type(row) is dict and type(row.get("action")) is str and row["action"] in ACTIONS
                 and ev.number(row.get("seconds")) and 0 < row["seconds"] <= 1e6
                 and ev.number(row.get("gain")) and 0 <= row["gain"] <= 1,
                 "expected a paid attempt")
        action=row["action"]
        if "case" in row:
            case=row["case"]
            ev.check(type(case) is str and case and (case,action) not in cases,"duplicate attempt")
            cases.add((case,action))
        if "receipt" in row:
            ref=row["receipt"]
            ev.check(type(ref) is str and ev.HEX.fullmatch(ref) and ref not in receipts,
                     "invalid or duplicate receipt")
            receipts.add(ref)
        groups[action].append(row)
    stats={}
    for name,group in groups.items():
        losses=Counter()
        for item in group:
            if item["gain"]==0:
                why=item.get("reason")
                losses[why if type(why) is str and why in LOSSES else "other"]+=1
        stats[name]=dict(n=len(group),wins=len(group)-sum(losses.values()),losses=dict(losses),
                         gain=fsum(r["gain"] for r in group),seconds=fsum(r["seconds"] for r in group))
    body=_body(condition,stats,limit)
    return dict(body,request=ev.digest(body))


def _label(cond):
    return cond if type(cond) is str else f'{cond["feature"]} {cond["op"]} {cond["value"]}'


def prompt(payload):
    ev.check(type(payload) is dict and set(payload)=={"schema","condition","stats","limit","request"},
             "invalid editor request")
    body=_body(payload["condition"],payload["stats"],payload["limit"])
    ev.check(payload==dict(body,request=ev.digest(body)),"editor task drift")
    lines=[f'Condition {_label(body["condition"])}. New trial limit {body["limit"]} seconds.',
           "Paid route | wins/attempts | total gain | total seconds | rejected by cause"]
    for name,row in sorted(body["stats"].items()):
        failed=", ".join(f"{k} {v}" for k,v in sorted(row["losses"].items())) or "none"
        lines.append(f'{name} | {row["wins"]}/{row["n"]} | {row["gain"]:.9g} | {row["seconds"]:.9g} | {failed}')
    lines.append("Priority, route, experimental ECO")
    return "\n".join(lines)


def generate(pick):
    """Every branch, operation and argument is selected by the provider."""
    def select(allowed):
        value=pick("".join(sorted(allowed)))
        ev.check(type(value) is str and value in allowed,"invalid playbook symbol")
        return value
    priority=select(FOCUS)
    route=select(ROUTES)
    code,program=eco.generate(pick)
    return priority+route+code,program


def _instruction(focus,route):
    check={"tns":"比较总负裕量与原设计的差值", "wns":"核对最差路径是否恶化",
           "endpoints":"检查新增的违例端点", "drc":"检查各层布线违例是否重现",
           "hold":"检查是否引入新的保持时间违例", "ppa":"核对面积、功耗和漏电的变化"}
    act={"light":"优先验证 1 ps、50% 覆盖的轻量时序修复", "default":"按当前路径裕量与端点密度计算修复参数",
         "skip":"建议保留已有结果，跳过前仍须核对独立失败证据", "specialist":"预算允许时请求专项诊断"}
    return "先"+check[focus]+"。"+act[route]+"。"


def accept(task,answer,*,model):
    """Reconstruct the edit from the model trace. The program is a separate hypothesis."""
    text=prompt(task)
    ev.check(type(answer) is dict and set(answer)=={
        "model","request","prompt","code","program","prefill","tokens","seconds","receipt"}
        and type(model) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}(?:@[0-9a-f]{64})?",model)
        and answer["model"]==model and answer["request"]==task["request"]
        and answer["prompt"]==ev.digest([SYSTEM,text])
        and type(answer["code"]) is str and 1 <= len(answer["code"]) <= 14
        and type(answer["prefill"]) is int and 0 < answer["prefill"] <= 1024
        and type(answer["tokens"]) is int and answer["tokens"]==answer["prefill"]+len(answer["code"])
        and ev.number(answer["seconds"]) and answer["seconds"]>0
        and ev.digest({k:v for k,v in answer.items() if k!="receipt"})==answer["receipt"],
        "invalid editor receipt")
    symbols=iter(answer["code"])
    code,program=generate(lambda _:next(symbols,""))
    ev.check(code==answer["code"] and forge.validate(answer["program"])==program,
             "different experiment or trailing symbols")
    focus,route=FOCUS[code[0]],ROUTES[code[1]]
    return dict(focus=focus,route=route,program=program,instruction=_instruction(focus,route),
                condition=_condition(task["condition"]),limit=task["limit"],request=task["request"],
                model=model,receipt=answer["receipt"],promotion_authorized=False)


def verify(tasks,data,*,model,weights):
    """Require a complete local batch. The caller supplies independently trusted weight digests."""
    ev.check(type(tasks) is dict and 0 < len(tasks) <= 64 and type(data) is dict
             and set(data)=={"request","model","hashes","setup_s","torch","transformers","device",
                             "precision","calls","tokens","answers","receipt"}
             and type(weights) is dict and set(weights)==FILES
             and all(type(v) is str and ev.HEX.fullmatch(v) for v in weights.values())
             and type(model) is str and model.endswith("@"+ev.digest(weights))
             and model==data["model"] and data["hashes"]==weights
             and data["request"]==ev.digest(tasks) and data["device"]=="cpu" and data["precision"]=="fp32"
             and all(type(data[k]) is str and data[k] for k in ("torch","transformers"))
             and ev.number(data["setup_s"]) and data["setup_s"]>=0
             and type(data["answers"]) is dict and set(tasks)==set(data["answers"])
             and type(data["calls"]) is int and data["calls"]==len(tasks)
             and type(data["tokens"]) is int
             and data["receipt"]==ev.digest({k:v for k,v in data.items() if k!="receipt"}),
             "incomplete model batch or changed weights")
    edits={k:accept(t,data["answers"][k],model=model) for k,t in tasks.items()}
    ev.check(data["tokens"]==sum(a["tokens"] for a in data["answers"].values()),"token bill drift")
    return edits


def render(task,answer,*,model):
    """Reviewable development snapshot. A route never authorizes its example script."""
    edit=accept(task,answer,model=model)
    script=forge.tcl(edit["program"])
    content=(f'# 修复建议草案\n\n适用条件为 `{_label(edit["condition"])}`。\n\n'
             f'{edit["instruction"]}\n\n新脚本独立待验，仅在已消除 DRC、保持时间无违例的 '
             f'ASAP7 RVT 设计上评估。每次最多 {edit["limit"]} 秒。'
             '签核和保护条件由宿主检查，未经验证不得上线。\n')
    recipe=dict(edit,platform="asap7",vt="RVT",hook="PRE_GLOBAL_ROUTE_TCL",
                script="eco.tcl",script_sha256=sha256(script.encode()).hexdigest(),
                guide_sha256=sha256(content.encode()).hexdigest(),experimental=True)
    return {"SKILL.md":content,"Recipe.json":json.dumps(recipe,indent=2,sort_keys=True,
            ensure_ascii=False,allow_nan=False)+"\n","eco.tcl":script}


def verify_files(task,answer,files,*,model):
    """Recompile all artifacts from the authenticated proposal, including the guide."""
    expected=render(task,answer,model=model)
    ev.check(files==expected,"altered guide, recipe or program")
    return {key:sha256(value.encode()).hexdigest() for key,value in expected.items()}
