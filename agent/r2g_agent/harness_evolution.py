"""Bounded, evidence-driven editing of an ASAP7 development harness.

Three linked outputs share one lineage. A guide chooses diagnostic questions,
a recipe memory records outcomes including counterexamples, and a program
can move repeat work behind other projects. Neither the policy nor the guide
can change the scorer, signoff, evidence, or any implementation command.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
import re

from . import rsi_evidence as ev
from .rsi_acquisition import measured_context

DISCOVERY = 3
CHALLENGE = 3
FEATURES = ("markers_before", "markers_left", "setup_endpoints", "hold_endpoints", "score_bp")
QUESTIONS = {
    "drc": "先核对已消除的 DRC 是否复现，逐层对照两次签核的违例数。",
    "hold": "先核对 Hold 最差裕量和总负裕量，避免用更快的单元换来新的短路径违例。",
    "setup": "先核对关键路径和 Setup 总负裕量，确认第二次实现是否让时序变差。",
    "repeat": "先核对两个分支是否确有不同的配置和布局，再判断重复执行的价值。",
}
SCHEMA = "r2g-workflow-1"
_ACTION_NAMES = {
    "asap7_upper_metal_skip": "高层金属布线调整",
    "asap7_vt_swap_lvt": "切换低阈值单元",
    "backend_aware_synth_retune": "时序优先重综合",
    "drop_adder_map": "移除加法器映射",
    "asap7_gate_pad1_um": "门间距和高层金属联合调整",
}
_FEATURE_NAMES = dict(markers_before="初始 DRC 数", markers_left="首轮剩余 DRC 数",
                      setup_endpoints="首轮剩余 Setup 违例端点数", hold_endpoints="首轮剩余 Hold 违例端点数",
                      score_bp="首轮得分（万分位取整）")


def _name(action):
    return " + ".join(_ACTION_NAMES.get(part, part) for part in action.split("+"))


def _context(label):
    return {"UM|setup":"高层金属 DRC 与 Setup 同时违例", "timing_only|setup":"仅 Setup 违例",
            "GATE+UM|setup":"栅极、高层金属与 Setup 同时违例"}.get(label,label)


def fingerprint(project):
    """Return fields known on completion of the first branch, or abstain."""
    root, first = project["baseline"], project["first"]
    if not (root["passed"] and first["passed"] and first["valid"] and not first["control"]):
        return None
    b, m = root["metrics"], first["metrics"]
    ev.metrics(b)
    ev.metrics(m)
    score = ev.grade(b, m)
    if score is None or score <= 0 or ev.closed(m):
        return None
    ev.check(score == first["score"] and first["parent"] == root["run"], "first slot drift")
    scope = project["scope"]
    ev.check(ev.HEX.fullmatch(scope), "unknown measurement scope")
    intent = project.get("intent")
    if not intent:
        return None
    parent, extra = intent.split("/", 1)
    ev.check(parent in ("root","child") and ev.action(extra.split("+")) == extra, "bad follow-up")
    key = ev.digest([scope, measured_context(b), ev.action(first["recipes"]), intent])
    features = dict(markers_before=b["drc_violations"], markers_left=m["drc_violations"],
                    setup_endpoints=m["setup_violating_endpoints"], hold_endpoints=m["hold_violating_endpoints"],
                    score_bp=round(10000*score))
    return key, features


def observation(p):
    """Project only a verified, ordinary two-slot comparison into the learner."""
    # An additional control may fail independently. Its outcome, cost, and
    # hashes are unavailable to the ordinary workflow. Global failures veto.
    flags = [f for f in p["abnormal"] if not (p.get("control") and f.startswith("RUN_004: "))]
    if flags or p["aliases"] or len(p["slots"]) != 2:
        return None
    first, second = p["slots"]
    # Training uses the actual transition. Inference requires an independently
    # announced, pre-execution action with the same parent and recipe order.
    second_ids = second.get("effective_recipes") or second["recipes"]
    intent = ("child/" if second["parent"] == first["run"] else "root/") + ev.action(second_ids)
    fp = fingerprint(dict(p, first=first, intent=intent))
    if not fp or not second["passed"] or second["control"] or second["abnormal"]:
        return None
    key, features = fp
    b, m, n = (o["metrics"] for o in (p["baseline"], first, second))
    ev.metrics(n)
    score = ev.grade(b, n)
    ev.check(second["score"] == score and second["valid"] == (score is not None)
             and second["parent"] in (first["run"], p["baseline"]["run"]), "second slot drift")
    risk = [k for k, flag in (("hold", n["hold_tns"] < m["hold_tns"] or
                               n["hold_wns"] < min(0, m["hold_wns"])),
                              ("drc", n["drc_violations"] > m["drc_violations"]),
                              ("setup", n["setup_tns"] < m["setup_tns"])) if flag]
    gain = round(max(0., score-first["score"]), 6) if score is not None else 0.
    seals = set(p["identities"])
    if p.get("control"):
        seals.difference_update(p["control"].get(k) for k in ("report", "gds"))
        # Layouts can match across an ordinary slot and a diagnostic control.
        seals.update(o[k] for o in [p["baseline"], first, second] for k in ("report", "gds") if o.get(k))
    return dict(case=p["case"], family=p["family_hash"], origin=p["origin"],
                receipt=p["receipt"], identities=sorted(seals), key=key,
                scope=p["scope"], context=measured_context(b), first=ev.action(first["recipes"]),
                second=ev.action(second_ids), child=second["parent"] == first["run"],
                features=features, risks=risk or ([] if gain else ["repeat"]),
                seconds=second["seconds"], gain=gain, invalid=score is None)


def entry_features(baseline, cells):
    """Integer features visible after baseline signoff, before any candidate flow."""
    ev.metrics(baseline)
    if type(cells) is not int or cells <= 0:
        return {}
    return dict(cells=cells, markers=baseline["drc_violations"],
                endpoints=baseline["setup_violating_endpoints"],
                setup_ps=round(-baseline["setup_tns"]))


def episode(p, *, review_probe=False):
    """Remember first-pass failures and closures, never count them as paired trials."""
    if p["aliases"] or not p["slots"]:
        return None
    first = p["slots"][0]
    if (not first["passed"] or first["control"] or not p["baseline"]["passed"]
            or any(not f.startswith(("RUN_003: ", "RUN_004: ")) for f in p["abnormal"])):
        return None
    b, a = p["baseline"]["metrics"], first["metrics"]
    ev.metrics(b)
    ev.metrics(a)
    score = ev.grade(b, a)
    ev.check(first["score"] == score and first["valid"] == (score is not None)
             and first["parent"] == p["baseline"]["run"], "unverified first action")
    context, action = measured_context(b), ev.action(first["recipes"])
    key = ev.digest([p["scope"],context,action])
    alerts = ev.regressions(b, a)
    stage = dict(key=key, score=score, seconds=first["seconds"], alerts=alerts, closed=ev.closed(a),
                 entry=entry_features(b,p.get("cells")))
    pair = observation(p)
    if pair:
        if review_probe and p.get("control"):
            from .harness_discovery import probe_feedback
            pair["probe"] = probe_feedback(p)
        return dict(pair, initial=stage)
    seals = [o[k] for o in (first,p["baseline"]) for k in ("report","gds") if o.get(k)]
    return dict(case=p["case"], family=p["family_hash"], origin=p["origin"], receipt=p["receipt"],
                identities=sorted(set(seals or p["identities"])), key=key, scope=p["scope"],
                context=context, first=action, initial=stage, initial_only=True)


def _check(row):
    o = ev.Origin.read(row["origin"])
    ev.check(o.top and o.files and re.fullmatch("C[0-9]{5}", row["case"]) and row["identities"]
             and all(ev.HEX.fullmatch(s) for s in [row["family"], row["scope"], row["receipt"],
                                                     *row["identities"]]), "missing lineage")
    if row.get("discovery"):
        card = row["discovery"]
        ev.check(all(card[k] == row[k] for k in ("case","family","receipt","scope","context")),
                 "mismatched discovery provenance")
    if "initial" in row:
        a = row["initial"]
        ev.check(a["key"] == ev.digest([row["scope"],row["context"],row["first"]])
                 and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,100}", row["context"])
                 and ev.action(row["first"].split("+")) == row["first"]
                 and ev.number(a["seconds"]) and a["seconds"] > 0
                 and (a["score"] is None or ev.number(a["score"]))
                 and set(a["alerts"]) <= {"drc_violations","setup_tns","hold_tns"}
                 and type(a["closed"]) is bool, "invalid first-branch evidence")
        if row.get("initial_only"):
            ev.check(row["key"] == a["key"], "mismatched first stage")
            return
    intent = ("child/" if row["child"] else "root/") + row["second"]
    ev.check(row["key"] == ev.digest([row["scope"], row["context"], row["first"], intent])
             and re.fullmatch(r"[A-Za-z0-9_+.|-]{1,100}", row["context"])
             and all(ev.action(row[k].split("+")) == row[k] for k in ("first", "second"))
             and set(row["features"]) == set(FEATURES)
             and all(type(n) is int and n >= 0 for n in row["features"].values())
             and ev.number(row["gain"]) and 0 <= row["gain"] <= 1
             and ev.number(row["seconds"]) and row["seconds"] > 0
             and set(row["risks"]) <= QUESTIONS.keys(), "malformed observation")


def overlaps(a, b):
    x, y = ev.Origin.read(a["origin"]), ev.Origin.read(b["origin"])
    return (a["case"] == b["case"] or a["family"] == b["family"]
            or a["family"] in y.folders or b["family"] in x.folders
            or bool(x.top and x.top == y.top) or not x.files.isdisjoint(y.files))


def matches(tests, features):
    return all(features[k] <= n if op == "<=" else features[k] > n for k, op, n in tests)


def discover(rows):
    """Synthesize a compact rule from failures and exceptions.

    Search conjunctions over actual decision-time boundaries. Rank only
    by measured support and cost from the discovery history. No fitted
    action may demote even one observed second-slot improvement.
    """
    if sum(not r["gain"] for r in rows) < DISCOVERY:
        return None
    # Predicates with identical support have the same opportunity. Dedup by
    # support mask, keep a deterministic short representative.
    full = (1 << len(rows))-1
    masks = {full: []}
    veto = sum(1 << i for i,r in enumerate(rows) if r["gain"])
    if veto:
        # No predicate on FEATURES can distinguish equal feature vectors.
        # A repeated gain vetoes every identical non-gain even in a conjunction.
        def signature(r):
            return tuple(r["features"][k] for k in FEATURES)
        protected = {signature(r) for r in rows if r["gain"]}
        if sum(signature(r) not in protected for r in rows) < DISCOVERY:
            return None
        for k in FEATURES:
            values = sorted({r["features"][k] for r in rows})
            for n in values[:-1]:
                left = sum(1 << i for i,r in enumerate(rows) if r["features"][k] <= n)
                for op, covered in (("<=",left), (">",full ^ left)):
                    if covered.bit_count() >= DISCOVERY:
                        masks.setdefault(covered, [[k,op,n]])
        singles = list(masks.items())[1:]
        for (a, t), (b, u) in combinations(singles, 2):
            if (a & b).bit_count() >= DISCOVERY:
                masks.setdefault(a & b, t+u)
    candidates = []
    for mask, tests in masks.items():
        if mask & veto:
            continue
        group = [r for i,r in enumerate(rows) if mask & (1 << i)]
        candidates.append((-len(group), len(tests), -sum(r["seconds"] for r in group), tests, group))
    if not candidates:
        return None
    _, _, _, tests, donors = min(candidates, key=lambda x:x[:-1])
    count = Counter(x for r in donors for x in r["risks"])
    risk = max(QUESTIONS, key=lambda k:count[k])
    return dict(tests=tests, question=risk, donors=[r["case"] for r in donors],
                challenges=[], candidates=len(candidates))


class Evolution:
    """Observe once per unrelated project. A challenger freezes until resolved.

    The incumbent is the unmodified queue. An accepted exception is revoked
    on the first counterexample. A narrower successor must start a fresh trial.
    """
    def __init__(self):
        self.rows, self.events, self.rules = [], [], {}
        self.by_case, self.seals = {}, set()
        self.families, self.tops, self.folders, self.files = set(), set(), set(), set()
        self.by_key = {}

    def related(self, row):
        # Index the exact overlap relation. Reopening a long-lived workspace
        # must not compare every pair of family/source manifests again.
        o = ev.Origin.read(row["origin"])
        return (row["case"] in self.by_case or row["family"] in self.families
                or row["family"] in self.folders or not self.families.isdisjoint(o.folders)
                or o.top in self.tops or not self.files.isdisjoint(o.files))

    def observe(self, row):
        _check(row)
        name, key = row["case"], row["key"]
        if name in self.by_case:
            ev.check(self.by_case[name] == row, "conflicting replay of " + name)
            return False
        seals = {row["receipt"], *row["identities"]}
        ev.check(self.seals.isdisjoint(seals), "repeated physical evidence")
        ev.check(not self.related(row), "related source")
        row = deepcopy(row)
        self.by_case[name] = row
        self.seals.update(seals)
        self.rows.append(row)
        src = ev.Origin.read(row["origin"])
        self.families.add(row["family"])
        self.tops.add(src.top)
        self.files.update(src.files)
        self.folders.update(src.folders)
        if row.get("initial_only"):
            self.events.append(dict(case=name, key=key, prior="initial", revision=len(self.rows),
                                    outcome="initial_only", matched=False, gain=None,
                                    seconds=row["initial"]["seconds"]))
            return True
        current = self.rules.get(key)
        event = dict(case=name, key=key, prior="default", revision=len(self.rows),
                     outcome="record", matched=False, gain=row["gain"], seconds=row["seconds"])
        if current:
            event["prior"] = current["status"]
            event["rule"] = current["id"]
            if matches(current["tests"], row["features"]):
                event["matched"] = True
                if row["gain"]:
                    event["outcome"] = "rollback" if current["status"] == "active" else "reject"
                    del self.rules[key]
                elif current["status"] == "trial":
                    current["challenges"].append(name)
                    event["outcome"] = "challenge"
                    if len(current["challenges"]) == CHALLENGE:
                        current["status"] = "active"
                        event["outcome"] = "activate_dev"
                else:
                    event["outcome"] = "retain"
        peers = self.by_key.setdefault(key, [])
        peers.append(row)
        if key not in self.rules:
            rule = discover(peers)
            if rule:
                rule.update(id=ev.digest([key, rule]), status="trial")
                self.rules[key] = rule
                event["proposed"] = rule["id"]
        self.events.append(event)
        return True

    def checklist(self, key):
        """Revise the diagnostic text separately from the frozen intervention.

        Count only matched observations. A checklist ranks what to examine
        first. All signoff checks still apply to every design.
        """
        rule = self.rules[key]
        group = [r for r in self.by_key[key] if matches(rule["tests"], r["features"])]
        counts = Counter(k for r in group for k in r["risks"])
        ordered = sorted(counts, key=lambda k:(-counts[k], k != rule["question"], k))
        return dict(first=ordered[0], order=ordered, total=len(group), counts=dict(counts))

    def decision(self, prefix, *, allow_trial=False):
        """Never pass a target's outcome or the later branch to this method."""
        fp = fingerprint(prefix)
        if not fp:
            return None
        key, features = fp
        rule = self.rules.get(key)
        if not rule or (not allow_trial and rule["status"] != "active") or not matches(rule["tests"], features):
            return None
        probe = dict(case=prefix["case"], family=prefix["family_hash"], origin=prefix["origin"])
        source = ev.Origin.read(probe["origin"])
        if (not source.files or not source.top or not ev.HEX.fullmatch(probe["family"])
                or self.related(probe)):
            return None
        return dict(order="defer", question=self.checklist(key)["first"], key=key,
                    status=rule["status"], rule=rule["id"])

    def initial_memory(self):
        """All verified first actions, regardless of second-branch eligibility."""
        result = {}
        for r in self.rows:
            a = r.get("initial")
            if not a:
                continue
            item = result.setdefault(a["key"], dict(context=r["context"], scope=r["scope"], first=r["first"],
                closed=[], partial=[], no_gain=[], invalid=[], alerts={}, paid_seconds=0.))
            outcome = ("closed" if a["closed"] else "invalid" if a["score"] is None
                       else "partial" if a["score"] > 0 else "no_gain")
            item[outcome].append(r["case"])
            item["paid_seconds"] = round(item["paid_seconds"]+a["seconds"],6)
            for risk in a["alerts"]:
                item["alerts"].setdefault(risk,[]).append(r["case"])
        for item in result.values():
            # One case can supply a cautionary example, but cannot redirect work.
            item["watch"] = sorted((k for k,v in item["alerts"].items() if len(v) >= DISCOVERY),
                                   key=lambda k:(-len(item["alerts"][k]), k))
        return result

    def memory(self):
        result = {}
        for r in self.rows:
            if r.get("initial_only"):
                continue
            entry = result.setdefault(r["key"], dict(context=r["context"], scope=r["scope"],
                first=r["first"], transitions={}))
            move = ("child/" if r["child"] else "root/") + r["second"]
            branch = entry["transitions"].setdefault(move, dict(gained=[], no_gain=[], invalid=[],
                                                                 risks={}, paid_seconds=0.))
            category = "invalid" if r["invalid"] else "gained" if r["gain"] else "no_gain"
            branch[category].append(dict(case=r["case"], gain=r["gain"]))
            branch["paid_seconds"] = round(branch["paid_seconds"]+r["seconds"], 6)
            for risk in r["risks"]:
                branch["risks"][risk] = branch["risks"].get(risk, 0)+1
        return result

    def render(self):
        """A canonical guide, a queryable RKB overlay and an inspectable pure program."""
        memory = self.memory()
        guide = ["# ASAP7 修复复核手册（开发版）", "",
                 "先核验当前设计的 STA、DRC 和 LVS。历史记录只能提供检查线索。", ""]
        code = ['"""Generated queue advisory. Caller verifies scope, source and eligibility."""',
                "def review(key, features):"]
        for key, item in sorted(memory.items()):
            guide.extend([f'## {_context(item["context"])}', "", f'首轮采用{_name(item["first"])}。',
                          f'<!-- scope {key} -->', ""])
            for move, t in sorted(item["transitions"].items()):
                parent, action = move.split("/",1)
                verb = "从初始版图另试" if parent=="root" else "沿首轮继续修，累计使用"
                guide.append(f'- {verb}{_name(action)}。{len(t["gained"])} 例提高交付分，{len(t["no_gain"])} 例未提高，'
                             f'{len(t["invalid"])} 例触发评分保护。')
                if t["gained"]:
                    gains = "、".join(r["case"] for r in t["gained"][-3:])
                    guide.append(f'- 第二轮有收益的案例包括 {gains}，不可一律取消第二轮。')
            rule = self.rules.get(key)
            if rule:
                questions = self.checklist(key)
                item["checklist"] = questions
                tests = rule["tests"]
                cond = " and ".join(f"features[{k!r}] {op} {n}" for k,op,n in tests)
                state = "开发回放中启用" if rule["status"] == "active" else "继续观察，保持当前队列"
                plain = " 且 ".join(f"{_FEATURE_NAMES[k]} {op} {n}" for k,op,n in tests)
                guide.extend(["", f'{state}，后续匹配家族复核 {len(rule["challenges"])}/{CHALLENGE}。'
                              f'适用条件为 {plain or "上述范围内的可比任务"}。',
                              QUESTIONS[questions["first"]], "保留已签核结果。候选策略让其他设计先试一轮，再回到本设计。", ""])
                labels = {"setup":"Setup 变差","hold":"Hold 变差","drc":"DRC 增加","repeat":"没有额外收益"}
                for risk in questions["order"]:
                    guide.append(f'- {labels[risk]}出现在 {questions["counts"][risk]}/{questions["total"]} 个条件匹配的设计中。')
                if rule["status"] == "active":
                    code.extend([f"    if key == {key!r}" + (f" and {cond}" if cond else "") + ":",
                                 f"        return 'defer', {questions['first']!r}"])
            guide.append("")
        code.extend(["    return 'normal', None", "", "def watch_first(key):"])
        initial = self.initial_memory()
        if initial:
            guide.extend(["## 首轮修复记录", ""])
        for key, item in sorted(initial.items()):
            n = sum(len(item[k]) for k in ("closed","partial","no_gain","invalid"))
            guide.append(f'- {_context(item["context"])}，采用{_name(item["first"])}共 {n} 例，'
                         f'{len(item["closed"])} 例一次达标，{len(item["invalid"])} 例触发评分保护。')
            for risk, cases in sorted(item["alerts"].items()):
                tag = "复核时优先查" if risk in item["watch"] else "个例，继续观察"
                guide.append(f'  - {risk} 变差 {len(cases)}/{n}，{tag}。')
            if item["watch"]:
                code.extend([f"    if key == {key!r}:", f"        return {tuple(item['watch'])!r}"])
        from .harness_discovery import summarize, reconcile
        discovery = reconcile(summarize(r["discovery"] for r in self.rows if "discovery" in r), self.rows)
        if discovery["proposal"]:
            idea = discovery["proposal"]
            question = f'保留{_name(idea["drc_arm"])}，再加入{_name(idea["timing_arm"].split("+")[-1])}，能否改善时序且不引入新违例？'
            guide.extend(["", "## 组合修复的依据与限制", "", question,
                          f'来自 {idea["supporting_families"]} 个项目的互补结果。'])
            if "measurements" in discovery:
                n = len(discovery["measurements"])
                guide.append(f'另有 {n} 个项目补测，{len(discovery["improved"])} 个提高了可交付分。')
                if discovery["counterexamples"]:
                    guide.append("保留原方案，取消通用建议。反例见 " + "、".join(discovery["counterexamples"]) + "。")
                else:
                    guide.append("还需核对成本、功耗与适用条件，暂不用于默认修复。")
            else:
                guide.append("先检查同一基线的独立对照和功耗，不能据此执行。")
        memory["initial"] = initial
        memory["hypothesis"] = discovery
        code.append("    return ()")
        def dump(x):
            return json.dumps(x, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)+"\n"
        return {"WORKFLOW.md": "\n".join(guide).rstrip()+"\n", "rkb.json": dump(memory),
                "dispatch.py": "\n".join(code)+"\n", "rules.json": dump(self.rules)}
