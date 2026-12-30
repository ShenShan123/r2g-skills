"""Development-only, paired-receipt transfer policy for controlled ablations.

Input must come from harness_lab.observation after full physical verification.
The policy can change the order of experiments but cannot authorize a repair.
The cost ledger is separate from its frozen or evolving decision state.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import re

from . import harness_forge as forge, harness_promotion as hp, rsi_evidence as ev
from .harness_workspace import _json
from .rsi_acquisition import measured_context


SCHEMA = "r2g-transfer-28-v1"
MIN_SUPPORT = 2
FEATURES = ("setup_tns", "setup_wns", "setup_violating_endpoints",
            "hold_tns", "hold_wns", "hold_violating_endpoints", "drc_violations")
# A bad control says nothing about the candidate's mechanism.
NEUTRAL = {"unsafe_control", "baseline_context", "unchanged_proof"}


@dataclass(frozen=True)
class _Entry:
    index: int
    source: hp._Source
    development: frozenset
    seals: frozenset
    card: dict

    def linked(self, other):
        return (ev.related(self.source, other.source)
                or not self.seals.isdisjoint(other.seals))

    def exposes(self, target):
        return (ev.related(self.source, target)
                or any(ev.related(d, target) for d in self.development))


def _entry(record, reserved, index):
    source = hp._source(record, reserved)
    dev = frozenset(hp._source(d, reserved, "family") for d in record["development"])
    ev.check(dev and ev.HEX.fullmatch(record["scope"]) and ev.HEX.fullmatch(record["receipt"])
             and record["phase"] in ("discovery", "challenge", "monitor")
             and ev.number(record["seconds"]) and record["seconds"] > 0, "invalid receipt")
    program = record["program"]
    script = sha256(forge.tcl(program).encode()).hexdigest()
    ev.check(record.get("proposal_sha256", script) == script, "program mismatch")
    base, ctrl, after = (record[k] for k in ("baseline", "control", "candidate"))
    seals = set()
    for metrics in (base, ctrl) if after is None else (base, ctrl, after):
        hp._proof(metrics)
        seals.update((metrics["gds"], metrics["report"]))
    for key in ("control_receipt", "project"):
        if key in record:
            ev.check(ev.HEX.fullmatch(record[key]), "invalid parent receipt")
            seals.add(record[key])
    ev.check(record["context"] == measured_context(base) and not ev.closed(base),
             "inconsistent context")
    reason, _, _ = hp._compare(record)
    revisit = []
    if after is not None:
        for ref in (ctrl, base):
            for key in FEATURES:
                if key.endswith(("_wns", "_tns")):
                    worse = after[key] < min(0, ref[key])
                else:
                    worse = after[key] > ref[key]
                if worse:
                    revisit.append(key)
            if any(n > ref["drc_rules"].get(rule, 0) for rule, n in after["drc_rules"].items()):
                revisit.append("drc_violations")
            revisit.extend(k for k in hp.PPA if after[k] / ref[k] > 1.05)
    card = dict(case=source.case, context=record["context"], scope=record["scope"],
                features={k:ctrl[k] for k in FEATURES}, program=deepcopy(program),
                reason=reason, revisit=sorted(set(revisit)), seconds=record["seconds"])
    return _Entry(index, source, dev, frozenset(seals), card)


def _sequence(program):
    return tuple(step[0] for step in program["steps"][::3])


def _priors(groups, exact):
    """One vote per connected source component per mechanism, with vetoes.

    By default, only repeated failures at the same parameters can defer an action. Positive
    evidence applies only to the exact parameters. Even a single contrary
    result withdraws that preference. Ties preserve the incoming order.
    """
    wins, losses, risks, mixed = defaultdict(set), set(), defaultdict(set), set()
    for group_id, group in enumerate(groups):
        for entry in group:
            card = entry.card
            key = ev.digest(card["program"])
            seq = (key,) if exact else _sequence(card["program"])
            if card["reason"] == "improved":
                wins[key].add(group_id)
                mixed.add(seq)
            else:
                if not exact or card["reason"] not in NEUTRAL:
                    losses.add(key)
                if card["reason"] not in NEUTRAL:
                    risks[seq].add(group_id)
    prefer = {k:len(v) for k,v in wins.items() if len(v) >= MIN_SUPPORT and k not in losses}
    defer = {k:len(v) for k,v in risks.items() if len(v) >= MIN_SUPPORT and k not in mixed}
    return prefer, defer


class Policy:
    """Forkable in-memory development state. Frozen arms still pay for observations."""

    def __init__(self, seed, *, enabled, split, exact=True):
        ev.check(type(exact) is bool, "invalid transfer version")
        self._exact = exact
        ev.check(type(enabled) is bool, "invalid transfer switch")
        self._reserved = ev.reserved_families(split, include_train=True)
        self._enabled = enabled
        self._groups = []
        self._receipts = {}
        self._seed_seconds = self._seconds = 0.0
        self._revision = ev.digest([SCHEMA, MIN_SUPPORT, ev.ASAP7_SPLIT]+(["exact"] if exact else []))
        for row in seed:
            self._observe(row, seed=True)
        self._seed_revision = self._revision

    @property
    def revision(self):
        return self._revision

    @property
    def seconds(self):
        return self._seconds

    @property
    def seed_seconds(self):
        return self._seed_seconds

    @property
    def seen(self):
        return len(self._receipts)

    def fork(self, *, enabled=None):
        """Clone a branch. An explicit switch starts a fresh bill at this prefix."""
        child = deepcopy(self)
        if enabled is not None:
            ev.check(type(enabled) is bool, "invalid transfer switch")
            child._enabled = enabled
            child._seed_revision = self._revision
            child._seed_seconds += child._seconds
            child._seconds = 0.0
        return child

    def observe(self, record):
        """Charge a verified attempt once, including failed and related attempts."""
        return self._observe(record, seed=False)

    def _observe(self, record, *, seed):
        try:
            receipt, digest = record["receipt"], ev.digest(record)
            if receipt in self._receipts:
                ev.check(self._receipts[receipt]["digest"] == digest, "conflicting receipt")
                return False
            entry = _entry(record, self._reserved, self.seen)
        except (TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise ValueError("invalid transfer record") from exc
        seconds = record["seconds"]
        ev.check(ev.number(self.seconds+self.seed_seconds+seconds), "invalid total cost")
        learn = seed or self._enabled
        if learn:
            # Joining all matching groups handles e.g. a third source sharing a
            # file with one design and a top name with another. Sharing a generic
            # directory alone is not a link. Never join via a common curriculum.
            merged, separate = [entry], []
            for group in self._groups:
                if any(entry.linked(other) for other in group):
                    merged.extend(group)
                else:
                    separate.append(group)
            self._groups = separate+[merged]
            self._revision = ev.digest([SCHEMA, self.revision, digest])
        if seed:
            self._seed_seconds += seconds
        else:
            self._seconds += seconds
        self._receipts[receipt] = dict(digest=digest, seconds=seconds, learned=learn,
                                       reason=entry.card["reason"], revision=self.revision)
        return True

    def _view(self, scope, context, target=None):
        groups = []
        for group in self._groups:
            if target and any(e.exposes(target) for e in group):
                continue
            rows = [e for e in group if e.card["scope"] == scope and e.card["context"] == context]
            if rows:
                groups.append(rows)
        return groups

    def _for(self, target):
        try:
            src = hp._source(target, self._reserved)
            scope, context = target["scope"], target["context"]
            ev.check(ev.HEX.fullmatch(scope) and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,150}", context),
                     "invalid transfer target")
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError("invalid transfer target") from exc
        return self._view(scope, context, src)

    def cards(self, target, *, preserve_wins=False):
        """Oldest to newest. Each independent source contributes one example."""
        def priority(e):
            reason = e.card["reason"]
            return (preserve_wins and reason == "improved",
                    reason not in NEUTRAL and reason != "improved", reason == "improved", e.index)
        chosen = [max(g, key=priority) for g in self._for(target)]
        return [deepcopy(e.card) for e in sorted(chosen,key=lambda e:e.index)]

    def rank(self, target, programs):
        """Only reorder the submitted programs. Validation and signoff are unchanged."""
        prefer, defer = _priors(self._for(target),self._exact)
        def priority(program):
            forge.validate(program)
            if ev.digest(program) in prefer:
                return -1
            return int(((ev.digest(program),) if self._exact else _sequence(program)) in defer)
        return sorted(programs, key=priority)

    def render(self):
        """Audit view only. Always use cards/rank for a target-filtered decision."""
        entries = sorted((e for g in self._groups for e in g),key=lambda e:e.index)
        domains = sorted({(e.card["scope"], e.card["context"]) for e in entries})
        rules = []
        guide = ["# 跨设计开发经验", "", f"版本 `{self.revision}`。",
                 "只影响候选的尝试顺序。实跑前须排除与目标同源的案例及其开发记录。",
                 "同一程序至少在两个独立来源上改善才可优先尝试，出现反例即撤回优先。",
                 ("同一参数程序" if self._exact else "同类操作")+"在至少两个独立来源上失败且没有成功记录时后置。所有方案仍需签核。"]
        for scope, context in domains:
            groups = self._view(scope, context)
            prefer, defer = _priors(groups,self._exact)
            rules.append(dict(scope=scope,context=context,sources=len(groups),prefer=prefer,
                              defer={"+".join(k):v for k,v in defer.items()}))
            guide.extend(["",f"## {context} · {scope[:12]}", "",f"独立来源 {len(groups)} 个。"])
            for key, n in sorted(prefer.items()):
                guide.append(f"- 优先复核程序 `{key[:12]}`，有 {n} 个来源改善。")
            for seq, n in sorted(defer.items()):
                guide.append(f"- 将 `{'+'.join(seq)}` 后置，有 {n} 个来源未获安全收益。")
        policy = dict(schema=SCHEMA,revision=self.revision,minimum=MIN_SUPPORT,
                      rules=rules,negative_scope="program" if self._exact else "sequence",promotion_authorized=False)
        audit = dict(enabled=self._enabled,initial=self._seed_revision,revision=self.revision,
                     seconds=self.seconds,seed_seconds=self.seed_seconds,seen=self.seen,
                     receipts=self._receipts,promotion_authorized=False)
        return {"SKILL.md":"\n".join(guide)+"\n","cards.json":_json([e.card for e in entries]),
                "policy.json":_json(policy),"audit.json":_json(audit)}
