"""Conditional development memory for verified post-CTS interventions.

An unsafe intermediate is a symptom, never the reference for a claimed win.
The caller must authenticate all worker exports with harness_physical.verify
and feed only observations that have already been purchased.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import fsum

from . import (harness_forge as forge, harness_lab as lab, harness_promotion as hp,
               harness_transfer28 as transfer, rsi_evidence as ev)
from .harness_workspace import _json

SCHEMA = "r2g-conditional-memory-30-v1"
_LABELS = {
    "safe": "高层金属处理后安全",
    "tns_only": "总负裕量变差",
    "wns_only": "最差负裕量变差",
    "both": "总负裕量和最差负裕量都变差",
    "endpoints": "违例端点增加",
    "hold": "保持时间退化",
    "drc": "仍有物理规则违例",
    "area": "面积超限", "power": "功耗超限", "leakage": "漏电超限",
}


def _control(project, control):
    ev.check(project["baseline"]["passed"] and not project["aliases"] and not project["abnormal"]
             and ev.HEX.fullmatch(project["scope"]) and ev.HEX.fullmatch(project["receipt"])
             and control["ok"] is True and control["program"] is None
             and control["control"] is None and control["id"]=="control"
             and control["case"]==project["case"] and control["project"]==project["receipt"]
             and control["family_hash"]==project["family_hash"] and control["binding"]
             and ev.number(control["seconds"]) and control["seconds"]>0
             and control["receipt"]==ev.digest({k:v for k,v in control.items() if k!="receipt"}),
             "invalid intermediate receipt")
    base, m = lab.baseline(project), control["metrics"]
    hp._proof(base)
    hp._proof(m)
    ev.check(lab.measured_context(base)=="UM|setup" and not ev.closed(base),
             "outside the development protocol")
    return base, m


def symptom(project, control):
    """Classify from root and the paid intermediate alone, before observing any ECO."""
    base, m = _control(project, control)
    if m["drc_violations"]:
        return "drc"
    if m["hold_tns"] < base["hold_tns"] or m["hold_wns"] < min(0,base["hold_wns"]) or (
            m["hold_violating_endpoints"] > base["hold_violating_endpoints"]):
        return "hold"
    if m["setup_violating_endpoints"] > base["setup_violating_endpoints"]:
        return "endpoints"
    tns = m["setup_tns"] < base["setup_tns"]
    wns = m["setup_wns"] < min(0,base["setup_wns"])
    if tns or wns:
        return "both" if tns and wns else "tns_only" if tns else "wns_only"
    return hp._risk(base,m) or "safe"


def _evaluate(row, limit):
    base, ctrl, candidate = row["baseline"], row["control"], row["candidate"]
    if row["seconds"] > limit:
        return "timeout", 0.
    if candidate is None:
        return "failed", 0.
    hp._proof(candidate)
    protected = hp._risk(base,ctrl) is None and ev.grade(base,ctrl) is not None
    risk = hp._risk(base,candidate) or (hp._risk(ctrl,candidate) if protected else None)
    if risk or candidate["drc_violations"]:
        return risk or "drc", 0.
    if any(candidate[k]==prev[k] for k in ("gds","report") for prev in (base,ctrl)):
        return "unchanged_proof", 0.
    score = ev.grade(base,candidate)
    floor = max(0.,ev.grade(base,ctrl)) if protected else 0.
    if score is None or score<=floor:
        return "no_gain", 0.
    return "improved", round(score-floor,6)


def _record(project, control, trial, phase, development):
    _control(project,control)
    ev.check(type(trial["ok"]) is bool and trial["ok"]==(trial["metrics"] is not None)
             and trial.get("family_hash",project["family_hash"])==project["family_hash"]
             and ev.number(trial["seconds"]) and trial["seconds"]>0,
             "invalid branch status or cost")
    return lab.observation(project,control,trial,phase=phase,development=development)


def decision(project, control, trial, *, limit=240):
    """Return (reason, incremental score over the best safe pre-ECO reference)."""
    ev.check(type(limit) is int and 0<limit<=600, "invalid deadline")
    return _evaluate(_record(project,control,trial,"discovery",[lab.source(project)]),limit)


def _template(metrics, program):
    if not (metrics["drc_violations"] or metrics["hold_tns"]) and metrics["setup_tns"]<0:
        if program==forge.synthesize(metrics):
            return "default"
    return "light" if program==forge.build([["setup",1,50]]) else "exact"


def _apply(rule, metrics):
    if rule["template"]=="default":
        return forge.synthesize(metrics)
    if rule["template"]=="light":
        return forge.build([["setup",1,50]])
    return deepcopy(forge.validate(rule["program"]))


class Memory:
    """One discovery plus an independent, subsequent challenge per conditional rule."""

    def __init__(self, split, *, limit=240):
        ev.check(type(limit) is int and 0<limit<=600, "invalid deadline")
        self._reserved=ev.reserved_families(split,include_train=True)
        self._limit=limit
        self._revision=ev.digest([SCHEMA,ev.ASAP7_SPLIT,limit])
        self._events=[]
        self._receipts={}
        self._groups=[]
        self._rules={}

    @property
    def revision(self):
        return self._revision

    @property
    def limit(self):
        return self._limit

    def observe(self, project, control, trial, *, phase="discovery", development=()):
        """Idempotently ingest one paired result. A second discovery cannot self-confirm."""
        try:
            row=_record(project,control,trial,phase,list(development))
            receipt=row["receipt"]
            digest=ev.digest(row)
            if receipt in self._receipts:
                ev.check(self._receipts[receipt]==digest,"conflicting receipt")
                return False
            condition=symptom(project,control)
            name=_template(row["control"],row["program"])
            action=row["program"] if name=="exact" else name
            key=ev.digest([row["scope"],row["context"],condition,action])
            if not row["development"]:
                if phase!="discovery" and key in self._rules:
                    row["development"]=self._sources(key)
                else:
                    row["development"]=[lab.source(project)]
            entry=transfer._entry(row,self._reserved,len(self._events))
            reason,gain=_evaluate(row,self._limit)
            total=fsum([row["seconds"],*(e["seconds"] for e in self._events)])
            ev.check(ev.number(total),"invalid total cost")
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("invalid conditional evidence") from exc
        # A bridge discovered later can collapse two previously independent votes.
        joined, groups=[entry],[]
        for group in self._groups:
            if any(e.linked(entry) for e in group):
                joined.extend(group)
            else:
                groups.append(group)
        self._groups=groups+[joined]
        parent=self.revision
        self._revision=ev.digest([SCHEMA,parent,digest])
        self._receipts[receipt]=digest
        event=dict(case=project["case"],receipt=receipt,digest=digest,recipe=key,
                   condition=condition,template=name,phase=phase,reason=reason,gain=gain,
                   seconds=row["seconds"],parent=parent,revision=self.revision)
        self._events.append(event)
        old=self._rules
        self._rules=self._rebuild()
        event["status"]=self._rules[key]["status"]
        event["rollback"]=sorted(k for k,r in old.items() if r["status"]=="supported"
                                 and self._rules[k]["status"]!="supported")
        return True

    def _rebuild(self):
        rules, witnesses, exposed = {}, {}, {}
        timeline=sorted((e.index,g,e) for g,group in enumerate(self._groups) for e in group)
        for i,g,entry in timeline:
            event=self._events[i]
            k=event["recipe"]
            if k not in rules:
                witnesses[k],exposed[k]=set(),set()
                rules[k]=dict(recipe=k,scope=entry.card["scope"],context=entry.card["context"],
                              condition=event["condition"],template=event["template"],
                              program=entry.card["program"],witnesses=[],vetoes=[],seconds=0.)
            rule=rules[k]
            rule["seconds"]+=event["seconds"]
            if event["reason"]!="improved":
                rule["vetoes"].append(dict(receipt=event["receipt"],reason=event["reason"],
                                            program=entry.card["program"]))
            else:
                discover=not witnesses[k] and event["phase"]=="discovery"
                challenge=bool(witnesses[k]) and event["phase"]=="challenge"
                dependencies=exposed[k] | entry.development
                fresh=not any(ev.related(peer.source,src) for peer in self._groups[g]
                              for src in dependencies)
                if discover or (challenge and g not in witnesses[k] and fresh):
                    if discover:
                        rule["program"]=entry.card["program"]
                    witnesses[k].add(g)
                    rule["witnesses"].append(event["receipt"])
            exposed[k].update(entry.development)
            exposed[k].add(entry.source)
        failed={(r["scope"],r["condition"],ev.digest(v["program"]))
                for r in rules.values() for v in r["vetoes"]}
        for rule in rules.values():
            n=len(rule["witnesses"])
            # A script does not become safe by changing its template name.
            alias=(rule["scope"],rule["condition"],ev.digest(rule["program"])) in failed
            rule["status"]=("blocked" if rule["vetoes"] or alias else "supported" if n>=2
                            else "provisional" if n else "unconfirmed")
        return rules

    def _sources(self,key):
        seen=set()
        for group in self._groups:
            for entry in group:
                if self._events[entry.index]["recipe"]==key:
                    seen.add(entry.source)
                    seen.update(entry.development)
        rows=[dict(case=s.case,family=s.family,origin=s.origin.as_record()) for s in seen]
        return sorted(rows,key=ev.digest)

    def vetoes(self, project, control):
        """Reinstantiate all negative rules in this context, including exact exceptions."""
        hp._source(project,self._reserved)
        condition=symptom(project,control)
        programs={}
        for rule in self._rules.values():
            if (rule["scope"]!=project["scope"] or rule["condition"]!=condition
                    or not rule["vetoes"]):
                continue
            for program in [_apply(rule,control["metrics"])]+[v["program"] for v in rule["vetoes"]]:
                programs[ev.digest(program)]=deepcopy(program)
        return list(programs.values())

    def reference_evidence(self, project, control, name):
        """Skipping a fixed comparison needs more evidence than withdrawing a recommendation.

        Require two independent measured losses and no contrary success.
        Timeouts and tool failures do not prove a physical intervention is useless.
        """
        ev.check(name in ("default","light"),"unknown reference")
        src=hp._source(project,self._reserved)
        condition=symptom(project,control)
        groups=set()
        wins=[]
        losses=[]
        for g,group in enumerate(self._groups):
            if any(peer.exposes(src) for peer in group):
                continue
            for entry in group:
                e=self._events[entry.index]
                if (e["condition"]!=condition or e["template"]!=name
                        or self._rules[e["recipe"]]["scope"]!=project["scope"]):
                    continue
                if e["reason"]=="improved":
                    wins.append(e["receipt"])
                elif e["reason"] in ("setup","hold","drc","area","power","leakage","no_gain"):
                    groups.add(g)
                    losses.append(e["receipt"])
        return dict(reference=name,independent_losses=len(groups),positive=wins,negative=losses,
                    skip=len(groups)>=2 and not wins)

    def diagnostic_probe(self, project, control):
        """Development only. A single failing family can justify a fresh parameter test.

        Never reissue a rejected script, a withdrawn success, or a template
        contradicted by multiple origins. A probe cannot restore a blocked rule.
        """
        src=hp._source(project,self._reserved)
        condition=symptom(project,control)
        m=control["metrics"]
        if condition not in ("tns_only","wns_only","both","endpoints") or not m["setup_tns"]:
            return None
        program=forge.synthesize(m)
        groups=set()
        for g,group in enumerate(self._groups):
            for entry in group:
                event=self._events[entry.index]
                rule=self._rules[event["recipe"]]
                if rule["scope"]!=project["scope"] or rule["condition"]!=condition:
                    continue
                if event["reason"]!="improved" and entry.card["program"]==program:
                    return None
                if rule["template"]!="default":
                    continue
                if event["reason"]=="improved" or any(peer.exposes(src) for peer in group):
                    return None
                groups.add(g)
        return program if len(groups)==1 else None

    def _select(self, project, control):
        try:
            condition=symptom(project,control)
            src=hp._source(project,self._reserved)
            base,m=lab.baseline(project),control["metrics"]
            if ev.closed(m):
                return {}
            seals={project["receipt"],control["receipt"],base["gds"],base["report"],m["gds"],m["report"]}
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("invalid target") from exc
        excluded=set()
        for group in self._groups:
            if any(e.exposes(src) or not seals.isdisjoint(e.seals) for e in group):
                excluded.update(self._events[e.index]["recipe"] for e in group)
        # An exact exception can coincide with an instantiated default template.
        # Never evade a veto by changing the name of an identical program.
        programs,blocked={},{ev.digest(p) for p in self.vetoes(project,control)}
        for k,rule in self._rules.items():
            if rule["scope"]!=project["scope"] or rule["condition"]!=condition:
                continue
            program=_apply(rule,m)
            key=ev.digest(program)
            if k in excluded or rule["vetoes"]:
                blocked.add(key)
            if rule["status"] in ("provisional","supported"):
                programs.setdefault(key,[]).append((program,k,rule["status"]))
        return {k:v for k,v in programs.items() if k not in blocked}

    def recommend(self, project, control):
        return [group[0][0] for group in self._select(project,control).values()
                if any(status=="supported" for _,_,status in group)]

    def propose(self, project, control):
        return [group[0][0] for group in self._select(project,control).values()
                if all(status=="provisional" for _,_,status in group)]

    def lineage(self, project, control, program):
        entries=self._select(project,control).get(ev.digest(forge.validate(program)))
        ev.check(entries,"not an eligible recommendation")
        sources={ev.digest(s):s for _,key,_ in entries for s in self._sources(key)}
        return [sources[k] for k in sorted(sources)]

    def render(self):
        """Export audit data and bounded example Tcl. Instantiate anew for each target."""
        files,recipes,proposals={},[],[]
        guide=["# 条件修复经验","",f"开发版本 `{self.revision}`。",
               "先比较原始设计与完成高层金属处理后的签核结果。只在相同环境和症状下参考。",
               "默认方案按当前设计重新计算裕量和覆盖比例。示例脚本仅供审阅。",
               "至少一次发现和一次独立验证都成功才推荐复用。出现反例后停用对应条件下的这一方案。"]
        for key,r in self._rules.items():
            action={"default":"按当前 WNS 和违例密度计算参数","light":"1 ps 裕量，50% 覆盖",
                    "exact":" → ".join(" ".join(map(str,s)) for s in r["program"]["steps"][::3])}
            guide.extend(["",f"## {_LABELS[r['condition']]} · {key[:12]}","",
                          f"方案为 {action[r['template']]}。独立支持来源 {len(r['witnesses'])} 个。"])
            if r["status"]=="blocked" and not r["vetoes"]:
                guide.append("已停用。相同脚本在同类问题下已有反例。")
            elif r["vetoes"]:
                reason=r["vetoes"][0]["reason"]
                guide.append("已停用。"+hp.CHECK.get(reason,"检查实际用时和物理证据。"))
            elif r["witnesses"]:
                script=forge.tcl(r["program"])
                filename=key+".tcl"
                files[filename]=script
                item=dict(r,script=filename,example_only=True,promotion_authorized=False,
                          proposal_sha256=sha256(script.encode()).hexdigest())
                if r["status"]=="supported":
                    recipes.append(item)
                    guide.append("可在新家族优先验证。交付前必须重新签核。")
                else:
                    proposals.append(item)
                    guide.append("仅供独立试验。")
            else:
                guide.append("尚无发现阶段的有效证据。")
        audit=dict(schema=SCHEMA,revision=self.revision,limit=self._limit,seen=len(self._events),
                   seconds=fsum(e["seconds"] for e in self._events),events=self._events,
                   rules=self._rules,promotion_authorized=False)
        files.update({"SKILL.md":"\n".join(guide)+"\n","Recipes.json":_json(recipes),
                      "Proposals.json":_json(proposals),"audit.json":_json(audit)})
        return files
