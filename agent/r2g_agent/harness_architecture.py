"""Development-only learning of diagnostic teams and dispatch from audited histories.

Inputs are Evolution rows and *already verified* rsi_runs.load_runs batches,
oldest first. No flow, LLM, arbitrary code or policy file runs in this module.
A diagnostic hit measures risk coverage, not the effect of the ensuing ECO.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json

from . import harness_evolution as he, harness_replay as hr, rsi_evidence as ev
from .harness_dispatch import Dispatch, Request


def _labels(row):
    return row["risks"] + (["benefit"] if row["gain"] else [])


def _residual(features):
    return [k for k, name in (("hold", "hold_endpoints"), ("setup", "setup_endpoints"),
                              ("drc", "markers_left")) if features[name]]


def _team(rule, features):
    current = _residual(features)
    if not rule:
        return current[:2]
    names = rule["rank"]
    if rule["strategy"] == "augment":
        names = list(dict.fromkeys(current + names))
    # Never suppress an observed hold issue, even when the learned route is quiet.
    if "hold" in current and "hold" not in names[:1]:
        names = ["hold"] + [k for k in names if k != "hold"]
    return names[:2]


def _propose(history, blocked):
    counts = Counter(k for r in history for k in _labels(r))
    rank = sorted(counts, key=lambda k: (-counts[k], k))
    # A repeat-only history can propose omitting the optional second opinion.
    variants = [("quiet", [])] if rank == ["repeat"] else [
        ("focus", rank[:1]), ("committee", rank[:2]), ("augment", rank[:2])]
    trials = []
    for name, roles in variants:
        if (name == "committee" and len(roles) < 2) or [name, roles] in blocked:
            continue
        trials.append(dict(strategy=name, rank=roles, donors=len(history),
                           challenges=[], margin=0))
    return trials


def _compare(rule, row):
    # Compare at an identical two-call cap, before learning the new label.
    a, b = _team(rule, row["features"]), _team(None, row["features"])
    target = set(_labels(row))
    def utility(team):
        hits = len(target.intersection(team))
        return 8 * hits + 2 * bool(team and team[0] in target) - len(team)
    # A cheap skipped check may miss another repeat, never a new gain or hazard.
    lost = target.intersection(b).difference(a)
    if not a:
        lost.update(target - {"repeat"})
    return dict(team=a, default=b, lost=sorted(lost), delta=utility(a)-utility(b))


def _measure(stats, row, rule):
    """Only count traces where the action was known before the outcome."""
    targets = set(_labels(row))
    stats["announced"] += 1
    stats["targets"] += len(targets)
    for key, selected in (("baseline", None), ("learned", rule)):
        team = _team(selected, row["features"])
        stats[key]["calls"] += len(team)
        stats[key]["hits"] += len(targets.intersection(team))
        stats[key]["first_hits"] += int(bool(team and team[0] in targets))


def _observe(state, row, events):
    active = state["active"]
    survivors = []
    for rule in ([active] if active else state["trials"]):
        result = _compare(rule, row)
        rule["challenges"].append(row["case"])
        rule["margin"] += result["delta"]
        done = len(rule["challenges"]) >= he.CHALLENGE
        outcome = "retain" if active else "challenge"
        if result["lost"] or (done and rule["margin"] <= 0):
            state["blocked"].append([rule["strategy"], rule["rank"]])
            state["active"] = None
            outcome = "rollback" if active else "reject"
        else:
            survivors.append(rule)
        events.append(dict(case=row["case"], key=row["key"], strategy=rule["strategy"],
                           prior=rule["donors"], outcome=outcome, **result))
    if not active and survivors and len(survivors[0]["challenges"]) >= he.CHALLENGE:
        state["active"] = max(survivors, key=lambda v: v["margin"])
        events.append(dict(case=row["case"], key=row["key"], outcome="activate_dev",
                           rule=deepcopy(state["active"])))
    state["trials"] = [] if state["active"] else survivors
    state["history"].append(dict(case=row["case"], risks=row["risks"], gain=row["gain"],
                                 seconds=row["seconds"], features=row["features"]))
    if not state["active"] and not survivors and len(state["history"]) >= he.DISCOVERY:
        state["trials"] = _propose(state["history"], state["blocked"])


def _batches(obj, batches, seconds):
    """A safe win nominates a mode. It must win again on a later batch."""
    indices = {r["case"]: i for i, r in enumerate(obj.rows)}
    last, mode, pending = -1, "serial", None
    replay, vetoed, announced = [], set(), set()
    for batch in batches:
        projects = []
        for p in batch:
            case = p["case"]
            if case not in indices or p["aliases"] or p["abnormal"]:
                continue
            row = obj.by_case[case]
            sample = he.episode(p)
            ev.check(indices[case] > last, "reused or out-of-order archive")
            ev.check(sample and all(row.get(k) == v for k, v in sample.items() if k != "initial")
                     and ("initial" not in row or row["initial"] == sample["initial"])
                     and len(p["slots"]) <= 2, "archive disagrees with history")
            if not row.get("initial_only"):
                intent = ("child/" if row["child"] else "root/") + row["second"]
                if p.get("intent") == intent:
                    announced.add(case)
            projects.append(p)
            last = indices[case]
        if len(projects) < he.DISCOVERY:
            continue
        base = hr.replay(projects, "serial", seconds)
        record = dict(cases=[p["case"] for p in projects], prior=mode, trial=pending,
                      scores={"serial": base["summary"]}, comparisons={})
        wins = {}
        for other in Dispatch.modes:
            if other == "serial":
                continue
            out = hr.replay(projects, other, seconds)
            diff = hr.differences(out, base)
            diff["regressions"] = {k: bad for k, v in base["results"].items()
                                   if (bad := ev.regressions(v, out["results"][k]))}
            record["scores"][other] = out["summary"]
            record["comparisons"][other] = diff
            if diff["behind"] or diff["regressions"]:
                vetoed.add(other)
            elif other not in vetoed and diff["gain"] > 0:
                wins[other] = diff["gain"]
        if mode in vetoed:
            mode = "serial"
            record["rollback"] = True
        if pending in wins:
            mode, pending = pending, None
        elif mode == "serial" and (pending is None or pending in vetoed):
            pending = max(wins, key=wins.get, default=None)
        record.update(after=mode, nominated=pending, blocked=sorted(vetoed))
        replay.append(record)
    return mode, replay, announced


def learn(obj, batches=(), *, seconds=1500):
    """Deterministic revision. Append new evidence to Evolution, then rebuild."""
    ev.check(ev.number(seconds) and seconds > 0, "invalid replay budget")
    scopes = {r["scope"] for r in obj.rows}
    ev.check(len(scopes) <= 1, "mixed measurement scopes")
    scheduler, replay, announced = _batches(obj, batches, seconds)
    counters = dict(calls=0, hits=0, first_hits=0)
    stats = dict(announced=0, targets=0, baseline=counters, learned=counters.copy())
    routes, events, sources = {}, [], []
    for row in obj.rows:
        sources.append({k: row[k] for k in ("case", "family", "origin", "receipt")})
        if not row.get("initial_only"):
            state = routes.setdefault(row["key"], dict(context=row["context"], active=None,
                                                       trials=[], blocked=[], history=[]))
            if row["case"] in announced:
                _measure(stats, row, state["active"])
            _observe(state, row, events)
    policy = deepcopy(dict(schema="r2g-architecture-1", scope=next(iter(scopes), None),
                           sources=sources, events=events, routes=routes,
                           scheduler=scheduler, replay=replay, seconds=seconds, diagnostics=stats))
    return dict(policy, revision=ev.digest(policy))


def _independent(policy, project):
    if not project.get("origin") or not project.get("family_hash"):
        return False
    target = dict(case=project["case"], origin=project["origin"], family=project["family_hash"])
    src = ev.Origin.read(target["origin"])
    return (src.top and src.files and ev.HEX.fullmatch(target["family"])
            and not any(he.overlaps(r, target) for r in policy["sources"]))


def _verify_revision(policy):
    ev.check(policy.get("schema") == "r2g-architecture-1"
             and policy["revision"] == ev.digest({k: v for k, v in policy.items() if k != "revision"}),
             "architecture revision drift")


def order(policy, projects):
    """Order ready first attempts only. For later slots use Dispatch.observe."""
    _verify_revision(policy)
    ready, mode = [], policy["scheduler"]
    for p in projects:
        ev.check(policy["scope"] in (None, p["scope"]), "wrong scheduler scope")
        if mode != "serial" and not _independent(policy, p):
            mode = "serial"
        m = p["baseline"]["metrics"]
        ev.metrics(m)
        if not ev.closed(m):
            ready.append(Request(p["case"], p["tag"], p["cells"], 0, hr.ceiling(m)))
    dispatch = Dispatch(mode)
    ordered = []
    while ready:
        item = dispatch.select(ready)
        ordered.append(item.case)
        ready.remove(item)
    return ordered


def _memory(state, roles, features):
    history = state["history"]
    labels = Counter(k for r in history for k in _labels(r))
    memory = dict(totals=dict(observations=len(history), outcomes=dict(labels)))
    counter = [r for r in history if set(_labels(r)).difference(roles)]
    if counter:
        def distance(row):
            return sum(abs(row["features"][k]-v) / max(v, row["features"][k], 1)
                       for k, v in features.items())
        row = min(counter, key=distance)
        memory["counterexample"] = dict(outcomes=_labels(row), gain=row["gain"],
                                        seconds=row["seconds"], features=row["features"])
    return memory


def plan(policy, prefix, *, max_calls=2, max_workers=2, max_chars=1600):
    """Only two signoffs and a previously announced intent are visible here."""
    _verify_revision(policy)
    ev.check(all(type(n) is int and n >= 0 for n in (max_calls, max_workers, max_chars)),
             "invalid diagnostic budget")
    root, first = prefix["baseline"], prefix["first"]
    ev.check(root["passed"] and first["passed"] and not first["control"]
             and first["parent"] == root["run"], "unverified first arm")
    b, a = root["metrics"], first["metrics"]
    ev.metrics(b)
    ev.metrics(a)
    grade = ev.grade(b, a)
    ev.check(first["score"] == grade and first["valid"] == (grade is not None), "first score drift")
    # New experimental programs may not have a corresponding recipe lineage.
    # Keep their measured diagnostics, never map them onto a familiar policy.
    intent = prefix.get("intent")
    parent, _, action = intent.partition("/") if isinstance(intent, str) else ("", "", "")
    known = (parent in ("root", "child") and set(action.split("+")) <= ev.KNOWN
             and first.get("recipes") and set(first["recipes"]) <= ev.KNOWN)
    fp = he.fingerprint(prefix) if known else None
    features = dict(markers_left=a["drc_violations"], setup_endpoints=a["setup_violating_endpoints"],
                    hold_endpoints=a["hold_violating_endpoints"])
    state = None
    if fp and fp[0] in policy["routes"] and _independent(policy, prefix):
        state = policy["routes"][fp[0]]
    rule = state and state["active"]
    if max_calls == 1 and rule and len(_team(rule, features)) > 1:
        rule = None  # A two-role challenger was never validated with only its first check.
    roles = _team(rule, features)[:max_calls] if max_workers else []
    # No paths, raw reports, model text or hidden slots enter the plan.
    keys = ("drc_rules", "drc_violations", "setup_tns", "setup_wns", "hold_tns", "hold_wns",
            "setup_violating_endpoints", "hold_violating_endpoints")
    metrics = [{k: m[k] for k in keys} for m in (b, a)]
    memory = _memory(state, roles, fp[1]) if rule and max_calls and max_workers else {}
    workers = min(len(roles), max_workers, 2 if rule and rule["strategy"] != "focus" else 1)
    return deepcopy(dict(specialists=roles, strategy=rule["strategy"] if rule else "residual",
                         workers=workers, max_chars=max_chars, metrics=metrics, memory=memory))


def _expert(name, before, now):
    if name == "drc":
        counts = [m["drc_rules"] for m in (before, now)]
        rules = sorted(set(counts[0]) | set(counts[1]),
                       key=lambda k: (-counts[1].get(k, 0), -counts[0].get(k, 0), k))
        values = dict(violations=[before["drc_violations"], now["drc_violations"]],
                      rules={k: [r.get(k, 0) for r in counts] for k in rules[:5]})
    elif name in ("setup", "hold"):
        values = {k: [m[name+"_"+k] for m in (before, now)]
                  for k in ("tns", "wns", "violating_endpoints")}
    else:
        ev.check(name in ("repeat", "benefit"), "unknown diagnostic specialist")
        values = dict(score=ev.grade(before, now), unchanged=before == now,
                      regressions=ev.regressions(before, now))
    return dict(specialist=name, excerpt=values,
                check=he.QUESTIONS.get(name, "复核后续分支能否继续改善当前方案，保留已有成果。"))


def diagnose(plan):
    """Bounded built-in read-only workers. Deterministic collection in plan order."""
    roles, workers = plan["specialists"], plan["workers"]
    ev.check(len(roles) <= 2 and type(workers) is int and 0 <= workers <= len(roles)
             and bool(workers) == bool(roles), "invalid team")

    def run(name):
        return _expert(name, *plan["metrics"])

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            findings = list(pool.map(run, roles))
    else:
        findings = list(map(run, roles))
    context, data = "", {}
    for key, value in [("findings", findings), *plan["memory"].items()]:
        if not value:
            continue
        candidate = json.dumps({**data, key: value}, ensure_ascii=False, separators=(",", ":"))
        if len(candidate) <= plan["max_chars"]:
            data[key], context = value, candidate
        elif key == "findings":
            compact = json.dumps({r["specialist"]: r["excerpt"] for r in findings},
                                 separators=(",", ":"))
            if len(compact) <= plan["max_chars"]:
                context = compact
            break  # Never leave only old examples after dropping current measurements.
    return dict(findings=findings, calls=len(findings), workers=workers, context=context)


def manual(policy):
    d = policy["diagnostics"]
    lines = ["# 开发环境诊断与调度", "", f"版本 `{policy['revision'][:12]}`，使用 {len(policy['sources'])} 个设计。",
             "默认先查仍有违例的 Hold、Setup 和 DRC。每次最多执行两个只读检查。",
             "同类动作积累三个设计后冻结候选，用后续三个独立设计验证。漏掉原先命中的风险立即退回默认。",
             "每命中一项记 8 分，第一项命中再加 2 分，每调一次减 1 分。该指标只衡量诊断覆盖与调用次数。",
             "历史节选仅用于提出建议。修复效果需要独立执行并签核。",
             f"有 {d['announced']} 条记录提前明确了下一步动作。按历史顺序回放，累计 {d['targets']} 项结果标签。",
             f"默认分工预计调用 {d['baseline']['calls']} 次，覆盖 {d['baseline']['hits']} 项。"
             f"学习后预计调用 {d['learned']['calls']} 次，覆盖 {d['learned']['hits']} 项。", "", "## 专家分工"]
    for key, state in policy["routes"].items():
        r = state["active"]
        desc = f"{r['strategy']}，优先检查 {'、'.join(r['rank']) or '无需额外诊断'}" if r else "按当前违例检查"
        lines.append(f"- {state['context']}（{key[:8]}），{len(state['history'])} 次对照，{desc}。"
                     f"已排除 {len(state['blocked'])} 种分工。")
    lines.extend(["", "## 跨设计调度", f"按每批 {policy['seconds']} 秒回放，当前采用 `{policy['scheduler']}`。",
                  "候选需在两批独立历史上分别增加总分，且每个设计的得分、DRC、Setup 和 Hold 均未退步。"])
    for n, batch in enumerate(policy["replay"], 1):
        lines.append(f"- 第 {n} 批共 {len(batch['cases'])} 个设计，回放后采用 {batch['after']}，"
                     f"累计排除 {'、'.join(batch['blocked']) or '无'}。")
    return "\n".join(lines) + "\n"
