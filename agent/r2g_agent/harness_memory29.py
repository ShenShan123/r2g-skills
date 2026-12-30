"""Development-only memory of exact, bounded ECO programs.

The caller authenticates physical receipts and supplies harness_lab.observation
rows in order. Replaying the same prefix rebuilds the same revision. Only the
target-filtered accessors can nominate programs. Rendered files are for review.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import re

from . import (harness_forge as forge, harness_promotion as hp,
               harness_transfer28 as transfer, rsi_evidence as ev)
from .harness_workspace import _json
from .rsi_acquisition import measured_context

SCHEMA = "r2g-eco-memory-29-v1"
MIN_SUPPORT = 2


def _target(project, reserved):
    """Look only at the source, scope and original baseline, never later slots."""
    src = hp._source(project, reserved)
    scope = project["scope"]
    seals = {project.get("receipt")}
    if "baseline" in project:
        b = project["baseline"]
        context = measured_context(b.get("metrics", b))
        ev.check(project.get("context", context) == context, "target symptom drift")
        seals.update((b.get("report"), b.get("gds")))
    else:
        context = project["context"]
    ev.check(ev.HEX.fullmatch(scope) and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,150}", context),
             "invalid target scope or context")
    seals.discard(None)
    return src, scope, context, seals


class Memory:
    """Separate single-source trials from supported L1 reuse and charge every attempt."""

    def __init__(self, split):
        self._reserved = ev.reserved_families(split, include_train=True)
        self._revision = ev.digest([SCHEMA, MIN_SUPPORT, ev.ASAP7_SPLIT])
        self._groups = []
        self._events = []
        self._receipts = {}
        self._rules = {}
        self._seconds = 0.

    @property
    def revision(self):
        return self._revision

    def observe(self, observation):
        """Return False only for an identical receipt already present in this prefix."""
        try:
            row = observation
            receipt, digest = row["receipt"], ev.digest(row)
            if receipt in self._receipts:
                ev.check(self._receipts[receipt] == digest, "conflicting receipt")
                return False
            ev.check(all(ev.HEX.fullmatch(row[k]) for k in
                         ("project", "control_receipt", "proposal_sha256"))
                     and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,150}", row["context"]),
                     "missing paired evidence")
            # Validates the program, script digest, physical proofs, measured
            # context, reserved families and every development source.
            entry = transfer._entry(row, self._reserved, len(self._events))
            reason, keep, gain = hp._compare(row)
            total = self._seconds + row["seconds"]
            ev.check(ev.number(total), "invalid aggregate cost")
        except (KeyError, AttributeError, TypeError, OverflowError) as exc:
            raise ValueError("invalid observation") from exc

        # Recompute votes after joining aliases. A later observation may reveal
        # that two earlier witnesses shared a source file or a physical report.
        merged, groups = [entry], []
        for group in self._groups:
            if any(entry.linked(e) for e in group):
                merged.extend(group)
            else:
                groups.append(group)
        self._groups = groups + [merged]
        key = ev.digest({k:row[k] for k in ("scope", "context", "program")})
        parent = self._revision
        self._revision = ev.digest([SCHEMA, parent, digest])
        self._receipts[receipt] = digest
        self._seconds = total
        event = dict(receipt=receipt, digest=digest, case=entry.source.case, recipe=key,
                     phase=row["phase"], reason=reason, gain=gain, keep=keep,
                     seconds=row["seconds"], parent=parent, revision=self.revision)
        self._events.append(event)
        old = self._rules
        self._rules = self._rebuild()
        event["status"] = self._rules[key]["status"]
        event["rollback"] = sorted(k for k, r in old.items() if r["status"] == "supported"
                                   and self._rules[k]["status"] != "supported")
        return True

    def _rebuild(self):
        rules, witnesses, exposed = {}, {}, {}
        ordered = sorted(((e.index, group_id, e) for group_id, group in enumerate(self._groups)
                          for e in group), key=lambda item:item[0])
        for i, group_id, entry in ordered:
            event = self._events[i]
            key, reason = event["recipe"], event["reason"]
            if key not in rules:
                card = entry.card
                rules[key] = dict(recipe=key, scope=card["scope"], context=card["context"],
                                  program=card["program"], witnesses=[], vetoes=[], seconds=0.)
                witnesses[key], exposed[key] = set(), set()
            rule = rules[key]
            rule["seconds"] += event["seconds"]
            if reason == "improved":
                # A discovery may originate on the design used to develop it.
                # A second vote must be from a fresh source, even if the caller
                # labels another in-sample success as a discovery.
                discovery = event["phase"] == "discovery" and not witnesses[key]
                # A later trial can also link this witness to a development
                # source that never had its own physical vote.
                development = exposed[key] | entry.development
                fresh = not any(ev.related(peer.source, s)
                                for peer in self._groups[group_id] for s in development)
                if group_id not in witnesses[key] and (discovery or fresh):
                    witnesses[key].add(group_id)
                    rule["witnesses"].append(event["receipt"])
            elif reason not in transfer.NEUTRAL:
                # A single counterexample vetoes the exact script, including
                # counterexamples from related sources. No broader blacklist.
                rule["vetoes"].append(dict(receipt=event["receipt"], reason=reason))
            exposed[key].update(entry.development)
            exposed[key].add(entry.source)
        for key, rule in rules.items():
            n = len(witnesses[key])
            rule["status"] = ("blocked" if rule["vetoes"] else "supported" if n >= MIN_SUPPORT
                              else "provisional" if n else "unconfirmed")
        return rules

    def _select(self, project, status):
        try:
            src, scope, context, seals = _target(project, self._reserved)
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValueError("invalid target") from exc
        excluded = set()
        for group in self._groups:
            if any(e.exposes(src) or not e.seals.isdisjoint(seals) for e in group):
                excluded.update(self._events[e.index]["recipe"] for e in group)
        # Retain incumbent order across updates. Exclude the entire recipe
        # when the target was used to develop or evaluate any of its evidence.
        return [deepcopy(forge.validate(rule["program"])) for k, rule in self._rules.items()
                if k not in excluded and rule["status"] == status and rule["scope"] == scope
                and rule["context"] == context]

    def recommend(self, project):
        """Supported programs for another isolated signoff, never automatic acceptance."""
        return self._select(project, "supported")

    def propose(self, project):
        """Unconfirmed discoveries for a separately charged independent challenge."""
        return self._select(project, "provisional")

    def lineage(self, project, program):
        """Carry all sources used for this program into the next independent test."""
        ev.check(program in self.propose(project)+self.recommend(project), "not a reusable program")
        _, scope, context, _ = _target(project,self._reserved)
        sources=set()
        for group in self._groups:
            for e in group:
                if (e.card["scope"]==scope and e.card["context"]==context
                        and e.card["program"]==program):
                    sources.add(e.source)
                    sources.update(e.development)
        rows=[dict(case=s.case,family=s.family,origin=s.origin.as_record()) for s in sources]
        return sorted(rows,key=ev.digest)

    def render(self):
        """Self-contained, flat audit snapshot. Omit withdrawn scripts and recipes."""
        files = {}
        guide = ["# ECO 修复经验", "", f"开发版本 `{self.revision}`。",
                 "只在相同工艺、工具环境和违例类型下参考。先排除同源设计及开发中接触过的目标。",
                 "单一来源的改善只供独立验证。至少两个独立来源改善且没有反例才可推荐复用。",
                 "每次都要重新签核。复查 setup、hold、DRC、LVS、面积、功耗和漏电。"]
        recipes, proposals = [], []
        for key, rule in self._rules.items():
            n = len(rule["witnesses"])
            actions = " → ".join(" ".join(map(str, op)) for op in rule["program"]["steps"][::3])
            guide += ["", f"## {rule['context']} · {rule['scope'][:12]} · `{key[:12]}`",
                      "", f"操作 `{actions}`。独立改善来源 {n} 个。"]
            if rule["vetoes"]:
                reason = rule["vetoes"][0]["reason"]
                guide.append("已停用。" + hp.CHECK.get(reason, "检查证据完整性。"))
            elif n:
                script = forge.tcl(rule["program"])
                name = key + ".tcl"
                files[name] = script
                item = dict(rule, script=name, proposal_sha256=sha256(script.encode()).hexdigest(),
                            promotion_authorized=False)
                if rule["status"] == "supported":
                    recipes.append(item)
                    guide.append("可在新设计上优先复核。")
                else:
                    proposals.append(item)
                    guide.append("仍需独立验证，不能作为已验证的配方使用。")
            else:
                guide.append("缺少可归因的改善证据，暂不使用。")
        audit = dict(schema=SCHEMA, revision=self.revision, minimum=MIN_SUPPORT,
                     seconds=self._seconds, events=self._events, rules=self._rules,
                     seen=len(self._events), promotion_authorized=False)
        files.update({"SKILL.md":"\n".join(guide)+"\n", "Recipes.json":_json(recipes),
                      "Proposals.json":_json(proposals), "audit.json":_json(audit)})
        return files
