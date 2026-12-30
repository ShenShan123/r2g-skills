"""Append-only development snapshots. A single atomic pointer publishes each bundle.

Writers are single-host processes sharing a private directory. Readers rebuild
the policy from its ledger and verify all current files. No generated Python is
imported. Checksums detect corruption, not forged measurements by a writer.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from . import rsi_evidence as ev
from .harness_evolution import SCHEMA, Evolution, episode, QUESTIONS


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False, indent=2)+"\n"


def _revision(parent, row):
    return ev.digest([SCHEMA, parent, row])


def _payload(obj, parent):
    return {**obj.render(), "event.json": _json(dict(schema=SCHEMA, parent=parent,
            row=obj.rows[-1], evaluation=obj.events[-1]))}


def _verify(path, files):
    ev.check(not path.is_symlink() and {p.name for p in path.iterdir()} == set(files)
             and all(not (path/n).is_symlink() and (path/n).read_bytes() == v.encode()
                     for n,v in files.items()), "changed harness revision")


def load(root, *, audit=False):
    """Read one consistent snapshot. Fail closed on a torn or edited bundle."""
    root = Path(root)
    obj = Evolution()
    head = root/"HEAD"
    if not head.exists() and not head.is_symlink():
        ev.check(not (root/"versions").exists(), "missing harness HEAD")
        return obj, ""
    current = rev = head.read_text().strip()
    if current == "empty":
        return obj, ""
    trail = []
    while rev:
        ev.check(ev.HEX.fullmatch(rev), "invalid harness pointer")
        entry = json.loads((root/"versions"/rev/"event.json").read_bytes())
        row, parent = entry["row"], entry["parent"]
        ev.check(_revision(parent, row) == rev, "invalid harness history")
        trail.append((row, rev, parent, entry))
        rev = parent
    ev.check(trail, "empty harness pointer")
    for row, rev, parent, entry in reversed(trail):
        ev.check(obj.observe(row) and entry["evaluation"] == obj.events[-1]
                 and entry["schema"] == SCHEMA, "changed harness evaluation")
        if audit or rev == current:
            _verify(root/"versions"/rev, _payload(obj, parent))
    return obj, current


@contextmanager
def _writer(root):
    import fcntl
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root/".writer").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def append(root, rows, *, split):
    """Update only the overlay. Identical resubmissions have no effect."""
    reserved = ev.reserved_families(split, include_train=True)
    root = Path(root)
    with _writer(root):
        obj, current = load(root)
        if not current and not (root/"HEAD").exists():
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                next_head = Path(tmp)/"initial"
                next_head.write_text("empty"+chr(10))
                os.replace(next_head, root/"HEAD")
        start = current
        added = []
        for row in rows:
            if row is None:
                continue
            ev.check(row["family"] not in reserved and ev.Origin.read(row["origin"]).folders.isdisjoint(reserved),
                     "reserved development family")
            if not obj.observe(row):
                continue
            files = _payload(obj, current)
            current = _revision(current, row)
            path = root/"versions"/current
            path.parent.mkdir(exist_ok=True)
            if not path.exists():
                with tempfile.TemporaryDirectory(dir=root) as tmp:
                    for name, data in files.items():
                        (Path(tmp)/name).write_bytes(data.encode())
                    Path(tmp).rename(path)
            _verify(path, files)
            added.append(dict(obj.events[-1], version=current))
        if current != start:
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                new = Path(tmp)/"next"
                new.write_text(current+"\n")
                os.replace(new, root/"HEAD")
        return dict(previous=start, current=current, seen=len(obj.rows), added=added,
                    active=sum(r["status"] == "active" for r in obj.rules.values()),
                    promotion_authorized=False)


def from_sample(sample, origin=None):
    """Old sibling-only exports. Only use the original two measured slots."""
    p = sample.prefix
    src = origin or p.origin
    ev.check(p.origin in (src, ev.Origin()), "conflicting source fingerprints")
    arms = sorted(sample.arms.values(), key=lambda a:a.run)
    def measured(a):
        return dict(run=a.run, parent=ev.ROOT, recipes=a.action.split("+"), score=a.score,
                    valid=a.score is not None, metrics=a.m, seconds=a.seconds,
                    passed=True, control=False, abnormal=[])
    return dict(case=p.case, scope=p.scope, family_hash=p.family, origin=src.as_record(),
                intent=("root/" + p.default if p.default else None),cells=p.features.get("cells"),
                baseline=measured(arms[0]), slots=[measured(a) for a in arms[1:3]],
                identities=sorted(sample.identities), receipt=sample.receipt, abnormal=[], aliases=[])


def _sibling_episode(sample, origin=None):
    from .harness_discovery import sketch
    row = episode(from_sample(sample, origin))
    if row:
        row["discovery"] = sketch(sample)
    return row


def harvest(path):
    """Read an already validated controller archive, never a chat transcript."""
    if (Path(path)/"child.json").is_file():
        from .harness_child import read_child
        return [episode(read_child(path))]
    samples, ledger = ev.load_archives([path])
    ev.check(not ledger["excluded"] and not ledger["unknown_cost_runs"], "unverified source archive")
    return [_sibling_episode(s) for s in samples]


def seed(path, split):
    """Historical bootstrap for the 24 measured designs. Keep original panel order."""
    path = Path(path)
    sources = []
    for name in ("larger", "moderate"):
        data = json.loads((path/name/"origins.json").read_bytes())
        if not sources:
            sources.extend(data["old"])
        else:
            ev.check(sources[:len(data["old"])] == data["old"], "inconsistent source history")
        sources.extend(data["fresh"])
    provenance = {r["case"]:r for r in sources}
    ev.check(len(sources) == len(provenance), "duplicate source case")
    aliases = ev.source_flags([], sources)
    reserved = ev.reserved_families(split, include_train=True)
    output, skipped, seen = [], {}, set()
    for name in ("r21","r22","larger","moderate"):
        folder = path/name
        samples, ledger = ev.load_archives([folder], enrollment=True)
        ev.check(not ledger["excluded"] and not ledger["unknown_cost_runs"], "invalid historical panel")
        mapping = {s.prefix.case:s for s in samples}
        order = json.loads((folder/("probes" if name == "r21" else "data")/"fresh.json").read_bytes())
        ids = [r[1] for r in order]
        if name == "r21":
            # Two older receipts predate its fresh list. They belong to the excluded train split.
            ids = sorted(mapping.keys() - set(ids)) + ids
        ev.check(set(ids) == mapping.keys() and len(ids) == len(mapping), "partial seed")
        for case in ids:
            s, src = mapping[case], provenance[case]
            ev.check(sha256(src["family"].encode()).hexdigest() == s.prefix.family
                     and case not in seen, "mismatched source")
            seen.add(case)
            o = ev.Origin.from_case(dict(top=src["top"], source_sha256=src["files"]))
            if case in aliases:
                skipped[case] = aliases[case]
            elif s.prefix.family in reserved or not o.folders.isdisjoint(reserved):
                skipped[case] = ["partition"]
            else:
                row = _sibling_episode(s, o)
                if row:
                    output.append(row)
                else:
                    skipped[case] = ["unavailable_or_ineligible"]
    ev.check(seen == provenance.keys(), "incomplete source history")
    return output, skipped


def enrich(obj, prefix, context):
    """Apply a verified guide and retrieve paired experience, before the next action."""
    decision = obj.decision(prefix)
    if not decision:
        return context, None
    files = obj.render()
    key = decision["key"]
    table = json.loads(files["rkb.json"])[key]["transitions"]
    # Match against the generated section, never ingest free-form user text.
    section = files["WORKFLOW.md"].split(f'<!-- scope {key} -->', 1)[1].split("\n## ", 1)[0]
    question = QUESTIONS[decision["question"]]
    ev.check(question in section, "guide and program disagree")
    candidates = []
    for action, t in table.items():
        for category in ("gained", "invalid", "no_gain"):
            if t[category]:
                item = t[category][-1]
                candidates.append(dict(**item, action=action, outcome="positive" if category=="gained"
                                       else "negative"))
    candidates.sort(key=lambda item:item["outcome"] != "positive")
    examples = []
    for item in candidates:
        if not examples or examples[0]["outcome"] != item["outcome"]:
            examples.append(item)
        if len(examples) == 2:
            break
    payload = json.loads(context["context"])
    payload["historical_examples"] = examples
    payload["review_question"] = question
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 1600:
        return context, decision
    return dict(context, examples=examples, context=text, chars=len(text)), decision


def configured():
    value = os.environ.get("R2G_RSI_WORKSPACE")
    return Path(value) if value else None


def update_from_export(target):
    """Opt-in post-export callback. An invalid archive cannot modify the controller."""
    root = configured()
    if not root:
        return None
    return append(root, harvest(target), split=Path(os.environ["R2G_RSI_SPLIT"]))


def evolve(a):
    rows, skipped = seed(a.seed, a.split) if a.seed else ([], {})
    for path in a.archive:
        rows.extend(harvest(path))
    for path in a.runs:
        from .rsi_runs import load_runs
        for p in load_runs(path):
            row = episode(p, review_probe=True)
            if row:
                rows.append(row)
            else:
                skipped[p["case"]] = p["aliases"] or p["abnormal"] or ["unavailable_or_ineligible"]
    result = append(a.workspace, rows, split=a.split)
    load(a.workspace, audit=True)
    print(_json(dict(result, skipped=skipped)), end="")


def add_cli(cmds, run):
    p = cmds.add_parser("evolve", help="从开发归档增量更新操作手册、配方记忆和调度脚本")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--split", type=Path, required=True)
    p.add_argument("--archive", type=Path, action="append", default=[])
    p.add_argument("--seed", type=Path)
    p.add_argument("--runs", type=Path, action="append", default=[])
    p.set_defaults(fn=run, operation=evolve)


def controller_context(prefix, baseline, context):
    """Read the current revision only for a signed development decision."""
    root = configured()
    if not root:
        return context, None
    try:
        reserved = ev.reserved_families(os.environ["R2G_RSI_SPLIT"], include_train=True)
        ev.check(prefix.family not in reserved and prefix.origin.folders.isdisjoint(reserved),
                 "target outside development split")
        obj, version = load(root)
        first = dict(metrics=prefix.m, score=ev.grade(baseline, prefix.m), recipes=prefix.first.split("+"),
                     parent=ev.ROOT, passed=True, valid=True, control=False)
        target = dict(case=prefix.case, family_hash=prefix.family, origin=prefix.origin.as_record(),
                      intent="root/"+prefix.default, scope=prefix.scope, baseline=dict(metrics=baseline, passed=True, run=ev.ROOT), first=first)
        plan, advisory = enrich(obj, target, context)
        return plan, dict(version=version, decision=advisory, queue_only=True)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError, IndexError) as exc:
        return context, dict(abstain=type(exc).__name__)


def capture(tools, case, build, result, menu, target):
    """Post-run feedback is independent of grading and delivery.

    The development runner calls this only after its two ordinary shadow
    slots. Exclude applied changes, experiments with early stopping and probes.
    """
    from .rsi_controller import collect_archive
    try:
        ev.check(not result.get("leaf_bound") and not result.get("terminal_bound"), "nonstandard slots")
        from .harness_child import is_child, export_child
        export = export_child if is_child(result) else collect_archive
        status = export(tools, case, build, result, menu, target)
        if status != "recorded":
            return dict(status=status)
        update = update_from_export(target)
        return dict(status="observed" if update and update["added"] else "no_new_pair", update=update)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError, IndexError) as exc:
        return dict(status="abstain", reason=type(exc).__name__)


def first_watch(obj, identity, metrics, recipes):
    """Before the first flow, retrieve recurring regressions for the announced plan."""
    from .rsi_acquisition import measured_context
    ev.metrics(metrics)
    src = ev.Origin.read(identity["origin"])
    if (not src.files or not src.top or not ev.HEX.fullmatch(identity["family"])
            or obj.related(identity)):
        return []
    key = ev.digest([identity["scope"], measured_context(metrics), ev.action(recipes)])
    return obj.initial_memory().get(key,{}).get("watch",[])


def preview(controller, tools, plans):
    """Read-only development hook before a plan starts. Never alter tool arguments."""
    root = configured()
    if not root or not plans or controller.apply:
        return None
    try:
        from evolution_cost import complete, environment
        reserved = ev.reserved_families(os.environ["R2G_RSI_SPLIT"], include_train=True)
        ev.check(controller.family not in reserved and controller.origin.folders.isdisjoint(reserved),
                 "target outside development split")
        base = tools._signoff_json(tools.root)
        ev.check(complete(base) and base["inputs"]["original_gds_sha256"] == controller.layout
                 and plans[0]["parent"] == tools.root.name, "unverified baseline")
        scope = ev.digest(["asap7", environment(base),controller.build,controller.cores,.55])
        obj, version = load(root)
        info = dict(scope=scope, case=controller.case, family=controller.family,
                    origin=controller.origin.as_record())
        return dict(version=version, watch=first_watch(obj,info,tools.initial,plans[0]["recipes"]))
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError, IndexError) as exc:
        return dict(abstain=type(exc).__name__)
