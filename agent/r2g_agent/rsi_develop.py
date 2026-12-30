"""Inspect or withdraw local releases, develop offline and acquire new samples."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median
import tempfile

from . import rsi_acquisition as acquire, rsi_patches as patches
from .rsi_context import context_plan
from .rsi_evidence import (ASAP7_SPLIT, check, closed, digest, effects, interactions, load_archives,
                           load_veto_archive, reserved_families)
from .rsi_policy import compare_editors, decide, evaluate, fit, group, guard, lesson, replay_veto


def _artifact_chain(rows, store, price, rounds, veto=()):
    p = rows[0].prefix
    feature, lineage = compare_editors(rows, price, rounds=rounds)
    parent, versions = "", []
    context = p.context + "/" + digest(group(p))
    donors = sorted({r.prefix.family for r in rows})
    # Preserve both editors so a rejected revision can always be inspected.
    for attr in ["", *[x["proposal"] for x in lineage if x["accepted"]]]:
        rule = fit(rows, attr, price)
        examples = [lesson(r, a) for r in rows for a in r.arms if a and a != r.prefix.first
                    and (not rule.action or rule.action == a)]
        policy = dict(platform="asap7", context=context, parent=parent,
                      evidence=donors, action=rule.action, gate=rule.gate)
        check_data = patches.build_candidate(store, policy, examples)
        key = check_data["digest"]
        check(patches.rollback(store, key)["digest"] == parent, "snapshot rollback failed")
        for s in rows:
            q = s.prefix
            plan = patches.propose(store, key, "asap7", context, q.offers, q.features)
            check(plan == (rule.action if rule.matches(q) else ""), "candidate drift")
        versions.append(dict(editor=attr, rule=asdict(rule), digest=key, parent=parent))
        parent = key
    audit = replay_veto(guard(rows, feature, price, rule=rule), p, rule, veto)
    return dict(scope=context, versions=versions, lineage=lineage, editor=feature,
                audit=audit, promotion_authorized=False,
                review_digest=parent if audit["allow_development"] else "",
                fallback="baseline", training_cases=[s.prefix.case for s in rows])


def _gaps(samples):
    buckets = defaultdict(list)
    for s in samples:
        buckets[group(s.prefix)].append(s)
    gaps = []
    for group_rows in buckets.values():
        p = group_rows[0].prefix
        families = sorted({s.prefix.family for s in group_rows})
        sizes = [s.prefix.features["cells"] for s in group_rows if "cells" in s.prefix.features]
        target = dict(context=p.context, families=families)
        if sizes:
            target["cells"] = round(median(sizes))
        outcomes = defaultdict(set)
        kinds = set()
        for s in group_rows:
            for a in s.arms:
                if a and a != p.first:
                    outcomes[a].add(lesson(s, a)["outcome"])
            for q in interactions(s):
                if q["status"] == "missing_control":
                    kinds.add("missing_control")
                elif q["status"] in ("mixed", "conflict"):
                    kinds.add("interaction")
        if any(len(v) > 1 for v in outcomes.values()):
            kinds.add("negative_transfer")
        if len(families) < 6:
            kinds.add("sparse")
        gaps.extend(dict(target, kind=k) for k in sorted(kinds))
    return gaps


def _diagnose(s, samples, price, rounds, veto=()):
    p = s.prefix
    advice = decide(p, samples, price=price, rounds=rounds, veto=veto)
    state = dict(p.m, case=p.case, family=p.family, platform="asap7", remaining_s=p.remaining_s,
                 overlap=p.features.get("overlap"))
    plan = context_plan(state, advice["examples"])
    # Remove one donor family, then refit and replan. Decision impact does
    # not imply that a different physical result has been established.
    changed = []
    # Large panels: only a small number of examples enter the context.
    # Test these first and report which families were actually ablated.
    ablated = advice["evidence"] if len(advice["evidence"]) <= 12 else sorted(
        {e["family"] for e in advice["examples"]})
    for family in ablated:
        without = decide(p, [q for q in samples if q.prefix.family != family], price=price, rounds=rounds, veto=veto)
        if without["action"] != advice["action"] or without["guarded"] != advice["guarded"]:
            changed.append(family)
    return dict(case=p.case, family=p.family, context=p.context, features=p.features,
                signed=[dict(action=a.action, score=a.score, seconds=a.seconds, closed=closed(a.m))
                        for a in s.arms.values()], contrasts=effects(s), interactions=interactions(s),
                plan=advice, context_plan=plan, ablated_families=ablated, influential_families=changed)


def develop(archives, output, *, history=None, rounds=4, price=.001, exclude=(), split=None,
            veto_archives=()):
    samples, ledger = load_archives(archives)
    if split:
        exclude = sorted(set(exclude) | reserved_families(split))
        ledger["asap7_split"] = ASAP7_SPLIT
    reserved = {item for name in exclude for item in acquire._identities(name)}
    known = set(exclude) | {s.prefix.family for s in samples}
    protected = {s.prefix.family for s in samples if s.prefix.family in reserved
                 or not s.prefix.origin.folders.isdisjoint(reserved)}
    ledger["reserved"] = sorted(s.prefix.case for s in samples if s.prefix.family in protected)
    samples = [s for s in samples if s.prefix.family not in protected]
    samples.sort(key=lambda s: (s.prefix.family, s.prefix.case))
    check(samples, "no usable signed samples")
    veto, archive_info = load_veto_archive(veto_archives, samples, reserved)
    if archive_info:
        ledger["veto_only"] = archive_info
        known.update(archive_info["families"])
    output = Path(output)
    check(not output.exists() and not output.is_symlink(), "output must be a new directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".rsi-") as tmp:
        work = Path(tmp)
        buckets = defaultdict(list)
        for s in samples:
            if s.prefix.default and not closed(s.prefix.m):
                buckets[group(s.prefix)].append(s)
        report = dict(schema="r2g-rsi-development-1", ledger=ledger, price_per_second=price,
                      editor_rounds=rounds, promotion_authorized=False,
                      validation=evaluate(samples, price=price, rounds=rounds, veto=veto),
                      evidence=[_diagnose(s, samples, price, rounds, veto) for s in samples],
                      candidates=[_artifact_chain(rows, work/"candidates", price, rounds, veto)
                                  for rows in buckets.values()])
        if history:
            from .rsi_history import audit_history
            report["history"] = audit_history(history)
            known.update(report["history"]["known_families"])
        report["gaps"] = _gaps(samples)
        report["acquisition"] = acquire.plan_acquisition(report["gaps"], platform="asap7",
                                                         exclude_families=sorted(known))
        report["digest"] = digest(report)
        (work/"report.json").write_text(json.dumps(report, allow_nan=False, indent=2, sort_keys=True)
                                        + chr(10), encoding="utf-8")
        work.rename(output)
    return report


def _develop(a):
    report = develop(a.archive, a.output, history=a.history, rounds=a.rounds,
                     price=a.price, exclude=a.exclude_family, split=a.asap7_split, veto_archives=a.veto_archive)
    print(json.dumps(dict(report=str(a.output/"report.json"), digest=report["digest"],
                          ledger=report["ledger"], summary=report["validation"]["summary"],
                          requests=len(report["acquisition"]["requests"])), indent=2))
    return 0


def _acquire(a):
    obj = json.loads(a.report.read_text(encoding="utf-8"))
    key = obj.pop("digest")
    check(digest(obj) == key, "report changed")
    requests = obj["acquisition"]["requests"]
    check(0 <= a.index < len(requests), "unknown request")
    request = requests[a.index]
    if a.verify:
        measured = json.loads(a.verify.read_text(encoding="utf-8"))
        result = dict(matches=acquire.matches_acquisition(request, **measured), votes=0)
    elif a.repository:
        from .cli import _runtime, _follow
        from . import tools
        _runtime()
        result = acquire.start_acquisition(request, repositories=a.repository, target=a.target,
                                           max_attempts=a.max_attempts, minutes_per_design=a.minutes)
        if result.get("error"):
            raise ValueError(result["error"])
        job = _follow(tools.RT.store, result["job_id"], quiet=True)
        print(json.dumps(dict(job_id=result["job_id"], result=job.get("result"),
                              needs_baseline_check=True, votes=0), ensure_ascii=False))
        return 0 if (job.get("result") or {}).get("passed") else 1
    else:
        result = acquire.search_acquisition(request, count=a.count)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def add_cli(sub):
    def run(a):
        try:
            return a.operation(a)
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError) as exc:
            raise SystemExit(f"r2g RSI: {exc}") from exc

    r = sub.add_parser("rsi", help="自进化状态、版本撤回、开发与离线审计")
    cmds = r.add_subparsers(dest="operation_name", required=True)
    from . import harness_admin50
    harness_admin50.add_cli(cmds, run)
    from . import rsi_challenge
    rsi_challenge.add_cli(cmds, run)
    from . import harness_workspace
    harness_workspace.add_cli(cmds, run)
    from . import harness_models
    harness_models.add_cli(cmds, run)
    from . import harness_coach
    harness_coach.add_cli(cmds, run)
    from . import harness_lab
    harness_lab.add_cli(cmds, run)
    from . import harness_study28
    harness_study28.add_cli(cmds, run)
    from . import harness_study29
    harness_study29.add_cli(cmds, run)
    from . import harness_study30
    harness_study30.add_cli(cmds, run)
    from . import harness_study31
    harness_study31.add_cli(cmds, run)
    from . import harness_study32
    harness_study32.add_cli(cmds, run)
    from . import harness_pipeline33
    from . import harness_cycle38
    harness_cycle38.add_cli(cmds, run)
    from . import harness_delivery38
    harness_delivery38.add_cli(cmds, run)
    harness_pipeline33.add_cli(cmds, run)
    d = cmds.add_parser("develop", help="回放开发归档，生成经验、候选脚本及采集计划")
    d.add_argument("--archive", type=Path, action="append", required=True)
    d.add_argument("--veto-archive", type=Path, action="append", help="历史反例只用于否决，不能贡献支持票")
    d.add_argument("--output", type=Path, required=True)
    d.add_argument("--history", type=Path, help="可选，原始 history18.json")
    d.add_argument("--rounds", type=int, default=4)
    d.add_argument("--price", type=float, default=.001, help="每秒的综合分成本，默认 0.001")
    d.add_argument("--exclude-family", action="append", default=[], help="从学习及采集中排除指定家族，可重复")
    d.add_argument("--asap7-split", type=Path, help="按 v3.4 固定划分排除验证及保留家族")
    d.set_defaults(fn=run, operation=_develop)
    a = cmds.add_parser("acquire", help="搜索开发候选，提供 --repository 后才提交采集")
    a.add_argument("--report", required=True, type=Path)
    a.add_argument("--index", type=int, default=0)
    a.add_argument("--count", type=int, default=10)
    mode = a.add_mutually_exclusive_group()
    mode.add_argument("--repository", action="append", help="明确授权下载的仓库 URL，可重复")
    mode.add_argument("--verify", type=Path, help="按实测来源、网表及初始签核指标检查匹配，无网络")
    a.add_argument("--target", type=int, default=1)
    a.add_argument("--max-attempts", type=int, default=3)
    a.add_argument("--minutes", type=int, default=20)
    a.set_defaults(fn=run, operation=_acquire)
