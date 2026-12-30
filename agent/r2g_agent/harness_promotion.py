"""Private development overlay for paired, verified physical ECO receipts.

The experiment runner verifies raw artifacts and supplies chronological records.
Here we independently recheck metrics, source disjointness and non-regression.
A recommendation is only a candidate for another isolated run. This module
neither executes a program nor writes to the live knowledge store.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from . import harness_forge as forge, harness_workspace as ws, rsi_evidence as ev
from .rsi_acquisition import measured_context

SCHEMA = "r2g-dev-eco-overlay-1"
CHALLENGES = 3
PPA = ("area", "power", "leakage")
CHECK = {
    "setup": "核对变差的 Setup 路径及新增违例端点。",
    "hold": "先检查最短路径，再考虑继续加速关键路径。",
    "drc": "逐条对照 DRC 规则，找出新引入或数量增加的违例。",
    "area": "检查新增缓冲器和单元尺寸对面积的影响。",
    "power": "核对单元替换后的总功耗。",
    "leakage": "检查低阈值单元占比与漏电功耗。",
    "no_gain": "对照版本表现相当或更好，保留原流程。",
    "failed": "检查失败阶段的工具日志和退出状态。",
    "unsafe_control": "先核实对照版本相较初始版图的退化。",
    "unchanged_proof": "核实签核报告和版图确实来自本次分支。",
}


@dataclass(frozen=True)
class _Source:
    case: str
    family: str
    origin: ev.Origin


def _source(row, reserved, key="family_hash"):
    family, case, origin = row[key], row["case"], ev.Origin.read(row["origin"])
    ev.check(ev.HEX.fullmatch(family) and re.fullmatch(r"C[0-9]{5}", case)
             and origin.top and origin.files, "incomplete source")
    ev.check(family not in reserved and origin.folders.isdisjoint(reserved), "reserved source")
    return _Source(case, family, origin)


def _proof(m):
    ev.metrics(m)
    ev.check(all(ev.HEX.fullmatch(m[k]) for k in ("gds", "report"))
             and all(ev.number(m[k]) and m[k] > 0 for k in PPA), "missing physical evidence")


def _risk(ref, m):
    if any(n > ref["drc_rules"].get(rule, 0) for rule, n in m["drc_rules"].items()):
        return "drc"
    for check in ("setup", "hold"):
        if (m[check+"_tns"] < ref[check+"_tns"]
                or m[check+"_wns"] < min(0, ref[check+"_wns"])
                or m[check+"_violating_endpoints"] > ref[check+"_violating_endpoints"]):
            return check
    for key in PPA:
        if m[key] / ref[key] > 1.05:
            return key
    return None


def _compare(row):
    """Fail closed on missing arms. Preserve the best independently safe fallback."""
    base, control, candidate = (row.get(k) for k in ("baseline", "control", "candidate"))
    keep = "baseline"
    try:
        _proof(base)
        if measured_context(base) != row["context"] or ev.closed(base):
            return "baseline_context", keep, None
        _proof(control)
        old = ev.grade(base, control)
        if old is None or _risk(base, control):
            return "unsafe_control", keep, None
        keep = "control" if old > 0 else keep
        if not row["development"] or not row["seconds"]:
            return "missing_development_or_cost", keep, None
        if candidate is None:
            return "failed", keep, None
        _proof(candidate)
        risk = _risk(base, candidate) or _risk(control, candidate)
        if risk:
            return risk, keep, None
        new = ev.grade(base, candidate)
        if new is None or new <= old:
            return "no_gain", keep, None
        if any(candidate[k] == m[k] for k in ("gds", "report") for m in (base, control)):
            return "unchanged_proof", keep, None
        return "improved", "candidate", round(new-old, 6)
    except (ValueError, KeyError, TypeError, OverflowError):
        return "incomplete", keep, None


def _guide(rule):
    if rule["status"] == "blocked":
        check = CHECK.get(rule["risk"], "先核实设计来源、签核证据和计时。")
        return f'停用，见回执 `{rule["blocked_by"]}`。{check}'
    if rule["status"] == "active":
        return (f'只在无关联的新家族上隔离复核。独立挑战中最小得分增量 '
                f'{rule["minimum_gain"]:+.6f}，已记录单次最长耗时 {rule["peak_seconds"]:.2f} 秒。')
    if rule["status"] == "trial":
        return f'冻结程序，还需 {CHALLENGES-len(rule["challenges"])} 个独立家族验证。'
    return "缺少发现阶段的有效对照。"


class _Ledger:
    def __init__(self, split):
        self.reserved = ev.reserved_families(split, include_train=True)
        self.sources, self.seals = set(), set()
        self.receipts, self.rules = {}, {}
        self.events, self.head = [], ""
        self.seconds = 0.0

    def fresh(self, src):
        return not any(ev.related(src, old) for old in self.sources)

    def observe(self, row):
        receipt, phase = row["receipt"], row["phase"]
        ev.check(ev.HEX.fullmatch(receipt) and ev.HEX.fullmatch(row["scope"])
                 and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,150}", row["context"])
                 and phase in ("discovery", "challenge", "monitor")
                 and ev.number(row["seconds"]) and row["seconds"] >= 0, "invalid receipt")
        digest = ev.digest(row)
        if receipt in self.receipts:
            ev.check(self.receipts[receipt] == digest, "conflicting receipt")
            return None
        proposal = forge.tcl(row["program"])  # validates the typed program before rendering
        proposal_sha256 = sha256(proposal.encode()).hexdigest()
        ev.check(row.get("proposal_sha256", proposal_sha256) == proposal_sha256, "proposal mismatch")
        src = _source(row, self.reserved)
        dev = {_source(d, self.reserved, "family") for d in row["development"]}
        self.sources.update(dev)
        seals = {m[k] for m in (row.get(a) for a in ("baseline", "control", "candidate"))
                 if isinstance(m, dict) for k in ("gds", "report") if isinstance(m.get(k), str)}
        independent = self.fresh(src) and self.seals.isdisjoint(seals)
        self.sources.add(src)
        self.seals.update(seals)
        self.receipts[receipt] = digest
        self.seconds += row["seconds"]
        ev.check(ev.number(self.seconds), "invalid total cost")
        identity = {k:row[k] for k in ("scope", "context", "program")}
        key = ev.digest(identity)
        rule = self.rules.setdefault(key, dict(identity, recipe=key, status="pending",
                                               proposal_sha256=proposal_sha256,
                                               challenges=[], attempts=0, seconds=0.0, peak_seconds=0.0))
        rule["attempts"] += 1
        rule["seconds"] += row["seconds"]
        rule["peak_seconds"] = max(rule["peak_seconds"], row["seconds"])
        prior = rule["status"]
        reason, keep, gain = _compare(row)
        decision = "record"
        # Counterexamples always count, including related designs and reruns.
        # A blocked program needs a changed intervention for another trial.
        if prior == "blocked":
            decision = "quarantined"
        elif reason != "improved":
            decision = "rollback" if prior == "active" else "reject"
            rule.update(status="blocked", blocked_by=receipt, risk=reason)
        elif prior == "active":
            decision = "retain"
        elif phase == "discovery" and prior == "pending":
            decision = "discover"
            rule.update(status="trial", discovery=receipt)
        elif phase == "challenge" and prior == "trial":
            if not independent:
                decision = "related"
            else:
                rule["challenges"].append(receipt)
                rule["minimum_gain"] = min(gain, rule.get("minimum_gain", gain))
                decision = "challenge"
                if len(rule["challenges"]) == CHALLENGES:
                    decision = "activate_dev"
                    rule.update(status="active", activated=len(self.events)+1)
        parent = self.head
        self.head = ev.digest([SCHEMA, parent, digest])
        event = dict(identity, version=self.head, recipe=key, receipt=receipt, case=src.case,
                     proposal_sha256=proposal_sha256,
                     phase=phase, prior=prior, status=rule["status"], reason=reason,
                     decision=decision, keep=keep, gain=gain, seconds=row["seconds"])
        self.events.append(event)
        return self._files(dict(schema=SCHEMA, parent=parent, row=row, evaluation=event), proposal)

    def _files(self, entry, proposal):
        recipes, guide = [], ["# ECO 开发版修复指引", "",
            "仅在工艺、工具、签核条件及违例类型匹配时参考。逐项对照初始版图和对照分支，"
            "复查 DRC、LVS、Setup、Hold、面积、功耗及漏电。证据不足时保留原流程。", ""]
        for rule in self.rules.values():
            status = rule["status"]
            if status == "active":
                recipes.append({k:rule[k] for k in ("recipe", "scope", "context", "program", "proposal_sha256")})
            guide.append(f'- `{rule["recipe"]}` 适用范围 `{rule["scope"]}`，症状 `{rule["context"]}`。'
                         f'独立挑战 {len(rule["challenges"])}/{CHALLENGES}，'
                         f'共 {rule["attempts"]} 次，累计 {rule["seconds"]:.2f} 秒。{_guide(rule)}')
        return {"event.json": ws._json(entry), "SKILL.md": "\n".join(guide)+"\n", "proposal.tcl": proposal,
                "Recipes.json": ws._json(recipes), "RKB.json": ws._json(self.rules)}

    def summary(self):
        return dict(current=self.head, seen=len(self.events), seconds=self.seconds,
                    active=sum(r["status"] == "active" for r in self.rules.values()),
                    promotion_authorized=False)


def _read(root, split):
    obj = _Ledger(split)
    head = root/"HEAD"
    ev.check(not root.is_symlink() and not head.is_symlink()
             and not (root/"versions").is_symlink(), "invalid overlay path")
    if not head.exists():
        ev.check(not (root/"versions").exists(), "missing overlay HEAD")
        return obj
    rev = head.read_text().strip()
    if rev == "empty":
        return obj
    trail = []
    while rev:
        ev.check(ev.HEX.fullmatch(rev), "invalid revision")
        path = root/"versions"/rev
        entry = json.loads((path/"event.json").read_bytes())
        parent, row = entry["parent"], entry["row"]
        ev.check(ev.digest([SCHEMA, parent, ev.digest(row)]) == rev, "changed history")
        trail.append((path, row))
        rev = parent
    ev.check(trail, "empty overlay HEAD")
    for path, row in reversed(trail):
        files = obj.observe(row)
        ev.check(files and obj.head == path.name, "inconsistent history")
        ws._verify(path, files)
    return obj


def _publish(root, rev):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp)/"next"
        path.write_text(rev+"\n")
        os.replace(path, root/"HEAD")


def append(root, records, *, split):
    """Atomically publish one batch in a dedicated directory, idempotent by receipt."""
    root = Path(root)
    ev.check(not root.is_symlink() and not (root/".writer").is_symlink(), "invalid writer path")
    if root.is_dir() and not (root/"HEAD").exists() and not (root/".writer").exists():
        ev.check(not any(root.iterdir()) or (root/".writer").exists(),
                 "use a dedicated empty development directory")
    with ws._writer(root):
        obj = _read(root, split)
        previous, start = obj.head, len(obj.events)
        if not (root/"HEAD").exists():
            _publish(root, "empty")
        for record in records:
            files = obj.observe(json.loads(ws._json(record)))
            if files is None:
                continue
            target = root/"versions"/obj.head
            target.parent.mkdir(exist_ok=True)
            if not target.exists():
                with tempfile.TemporaryDirectory(dir=root) as tmp:
                    for name, data in files.items():
                        (Path(tmp)/name).write_bytes(data.encode())
                    Path(tmp).rename(target)
            ws._verify(target, files)
        if obj.head != previous:
            _publish(root, obj.head)
        return dict(obj.summary(), previous=previous, added=obj.events[start:])


def load(root, *, split):
    obj = _read(Path(root), split)
    return dict(obj.summary(), recipes=list(obj.rules.values()), events=obj.events)


def recommend(root, target, *, split):
    """Return only a checked proposal. Never use a target's post-repair metrics."""
    obj = _read(Path(root), split)
    try:
        if not obj.fresh(_source(target, obj.reserved)):
            return None
        active = (r for r in obj.rules.values() if r["status"] == "active")
        # Independent comparisons against a control do not rank two candidates.
        # Prefer the first qualified incumbent while it fits the remaining budget.
        for rule in sorted(active, key=lambda r:r["activated"]):
            budget = target.get("remaining_seconds", rule["peak_seconds"])
            if (ev.number(budget) and budget >= rule["peak_seconds"] and rule["scope"] == target["scope"]
                    and rule["context"] == target["context"]):
                return dict(version=obj.head, recipe=rule["recipe"], program=rule["program"],
                            proposal_sha256=rule["proposal_sha256"],
                            guide=_guide(rule), peak_seconds=rule["peak_seconds"],
                            promotion_authorized=False)
    except (KeyError, TypeError, ValueError):
        return None
    return None
