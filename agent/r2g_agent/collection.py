"""Bounded target-based acquisition. Only a terminal pipeline pass fills a slot.

The job spec persists the ordered reserve. Designs are created when admitted,
so an unused candidate is never reported as failed, cancelled or delivered.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median

from . import project, rtl_search

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "description": "Optional. Stop at target verified successes. Use only user-authorized sources and repository URLs.",
    "required": ["target", "max_attempts"],
    "properties": {
        "target": {"type": "integer", "minimum": 1, "maximum": 5000},
        "max_attempts": {"type": "integer", "minimum": 1, "maximum": 5000},
        "minutes_per_design": {"type": "integer", "minimum": 1, "maximum": 10080},
        "history": {"type": "boolean", "description": "Rank comparable candidates by observed delivery cost."},
        "repositories": {"type": "array", "items": {"type": "string"}, "maxItems": 30,
                         "description": "Explicit reserve URLs, fetched one at a time only on shortage."},
    },
}


def validate(raw):
    if not isinstance(raw, dict) or set(raw) - SCHEMA["properties"].keys():
        raise ValueError("invalid collection options")
    for field in ("target", "max_attempts", "minutes_per_design"):
        if field == "minutes_per_design" and field not in raw:
            continue
        n = raw.get(field)
        if type(n) is not int or not 1 <= n <= SCHEMA["properties"][field]["maximum"]:
            raise ValueError(f"invalid collection.{field}")
    if raw["target"] > raw["max_attempts"]:
        raise ValueError("target exceeds max_attempts")
    if type(raw.get("history", True)) is not bool:
        raise ValueError("collection.history must be boolean")
    urls = raw.get("repositories", [])
    if not isinstance(urls, list) or len(urls) > 30:
        raise ValueError("expected up to 30 reserve repositories")
    for url in urls:
        if not isinstance(url, str) or not re.fullmatch(
                r"https://(?:github\.com|gitlab\.com|gitee\.com)/[\w-][\w.-]*/[\w-][\w.-]*/?", url):
            raise ValueError("invalid reserve repository URL")
    return dict(raw, repositories=list(dict.fromkeys(u.rstrip("/").removesuffix(".git") for u in urls)),
                fetched=0, duplicates=0, ineligible=0, revision=0)


def fingerprint(path, top, cache=None):
    """Content identity across identical checkouts, including auxiliary inputs."""
    root = Path(path)
    if cache is not None and root in cache:
        return hashlib.sha256(json.dumps(top).encode() + cache[root]).hexdigest()
    paths = project.find_hdl(root)
    if root.is_dir():
        paths += [p for p in root.rglob("*") if p.is_file() and (
            p.name == "design.json" or p.suffix.lower() in {".sdc", ".hex", ".bin", ".mem", ".dat", ".inc"})]
    h = hashlib.sha256()
    for p in sorted(set(paths)):
        h.update((str(p.relative_to(root)) if root.is_dir() else p.name).encode())
        with p.open("rb") as f:
            part = hashlib.sha256()
            for block in iter(lambda: f.read(1 << 18), b""):
                part.update(block)
        h.update(part.digest())
    if cache is not None:
        cache[root] = h.digest()
    return hashlib.sha256(json.dumps(top).encode() + h.digest()).hexdigest()


def bucket(loc, macros):
    return [int(math.log(max(1, loc), 4)), bool(macros)]


def estimates(rows):
    """One vote per source. Ignore sparse buckets and interrupted/filtered runs.

    A run stopped by its per-design time limit is a FAILURE that cost at least
    that long, not a missing sample: leaving it out made the buckets whose
    designs time out look both cheaper and more reliable than they are."""
    groups = defaultdict(dict)
    for row in rows:
        info = row["detail"]
        key = info.get("acquisition_key")
        group = info.get("acquisition_group")
        elapsed = info.get("elapsed_seconds")
        if (not key or not group or row["status"] not in ("passed", "failed") or info.get("filtered")
                or not elapsed or elapsed <= 0 or info.get("restarts") or info.get("resumed_after_start")
                or str(info.get("reason", "")).startswith("内部错误")):
            continue
        groups[tuple(group)].setdefault(key, (elapsed, row["status"] == "passed"))
    result = {}
    for group, unique in groups.items():
        if len(unique) >= 5:
            seconds = median(t for t, _ in unique.values())
            wins = sum(ok for _, ok in unique.values())
            # Shrink the probability toward 1/2, even for all-failure groups.
            result[group] = dict(samples=len(unique), passed=wins, median_seconds=round(seconds, 2),
                                 cost=round(seconds * (len(unique) + 2) / (wins + 1), 2))
    return result


def extend(spec, candidates, store):
    """Append a ranked pool. Previously authorized attempts keep their order."""
    cfg = spec["collection"]
    fspec = rtl_search.filter_spec(spec.get("filters"))
    F = rtl_search.filters_mod()
    pool = spec["sources"]
    seen = {row["key"] for row in pool if not row.get("tb_mismatch")}
    names = {row["name"] for row in pool}
    next_suffix = {}
    past = estimates(store.acquisition_history(spec)) if cfg.get("history", True) else {}
    unique, ineligible = {}, set()
    cache, indexes = {}, {}
    for source in candidates:
        path = Path(source["path"])
        top = source.get("top")
        manifest = path / "design.json"
        config = json.loads(manifest.read_text()) if manifest.is_file() else {}
        if not isinstance(config, dict):
            raise ValueError("invalid design.json in %s" % path)
        files = project.find_hdl(path)
        if config.get("files"):
            listed = config["files"]
            if not isinstance(listed, list) or not all(isinstance(f, str) for f in listed):
                raise ValueError("invalid design.json files in %s" % path)
            keep = {path / f for f in listed}
            files = [p for p in files if p in keep]
        top = top or config.get("top") or project.infer_top(files, hint=path.stem)[0]
        if not isinstance(top, str):
            raise ValueError("invalid design top in %s" % path)
        key = fingerprint(path, top, cache)
        if key in seen:
            cfg["duplicates"] += 1
            continue
        metrics = source.get("metrics")
        if metrics is None:
            if len(indexes) >= 8:     # limit memory on large cross-repository batches
                indexes.clear()
            metrics = rtl_search.source_metrics(path, files, top, spec["platform"], indexes=indexes)
        # Identical RTL can have different sibling testbenches outside the
        # design directory. Keep the copy that satisfies the source gate.
        wants_tb = fspec.testbench == "required"
        mismatch = fspec.testbench_active and metrics.get("has_testbench") is not wants_tb
        # A candidate whose testbench evidence contradicts the filter can never
        # pass: the prepare gate filters every non-PASS testbench verdict, an
        # unknown one included. Admitting it spent an attempt on a certain
        # rejection, and while such rows filled the reserve the next authorized
        # repository was never fetched (review, 2026-12-20).
        if mismatch:
            if key in ineligible or key in unique:
                cfg["duplicates"] += 1
            ineligible.add(key)
            continue
        if key in ineligible:
            cfg["duplicates"] += 1
        seen.add(key)
        name = re.sub(r"[^A-Za-z0-9_]+", "_", source.get("name") or path.stem)[:120]
        base, n = name, next_suffix.get(name, 2)
        while name in names:
            name = f"{base}_{n}"
            n += 1
        next_suffix[base] = n
        names.add(name)
        group = bucket(metrics["rtl_loc"], metrics["macro_refs"])
        fit, loc = F.priority(fspec, metrics)
        unique[key] = dict(name=name, path=str(path), top=top, key=key, group=group,
                           fit=fit, loc_order=loc, estimate=past.get(tuple(group)))
    cfg["ineligible"] = cfg.get("ineligible", 0) + len(ineligible - set(unique))
    pending = list(unique.values())
    # Keep a cold bucket in its original position. Compare cost only among
    # similarly fitting, measured rows, never filter on a guess.
    pending.sort(key=lambda r: (r.get("tb_mismatch", False), r["fit"], r["loc_order"]))
    measured = iter(sorted((r for r in pending if r["estimate"]),
                           key=lambda r: (r.get("tb_mismatch", False), r["fit"], r["estimate"]["cost"])))
    pool.extend(next(measured) if r["estimate"] else r for r in pending)


def reserve_repo(spec, store):
    cfg = spec["collection"]
    url = cfg["repositories"][cfg["fetched"]]
    cfg["fetched"] += 1
    # Use the same source checks and no-match cleanup as the Find page.
    # Its display limit must not hide distinct designs after deduplication.
    fetched = rtl_search.fetch(url, spec.get("filters"), spec["platform"],
                               usable_only=True, max_listed=None)
    summary = fetched.get("summary")
    if summary:
        cfg["ineligible"] = cfg.get("ineligible", 0) + summary["total"] - summary["selectable"]
    candidates = []
    for d in fetched["designs"]:
        if not rtl_search.selectable(d):
            continue
        top = d["top_candidates"][0]
        if not re.fullmatch(r"[A-Za-z_][\w$]*", top):
            continue
        candidates.append(dict(path=d["path"], top=top, name=fetched["repo"].split("/")[-1] + "_" + top,
                               metrics=d))
    extend(spec, candidates, store)


def state(job):
    cfg = job["spec"]["collection"]
    rows = job["designs"]
    passed = sum(d["status"] == "passed" for d in rows)
    active = sum(d["status"] in ("pending", "running") for d in rows)
    left = len(job["spec"]["sources"]) - len(rows)
    if job["status"] == "cancelling":
        reason = "cancelled"
    elif passed >= cfg["target"]:
        reason = "target_reached"
    elif len(rows) >= cfg["max_attempts"]:
        reason = "attempt_limit"
    elif left <= 0 and cfg["fetched"] >= len(cfg["repositories"]):
        reason = "pool_exhausted"
    else:
        reason = None
    return dict(target=cfg["target"], passed=passed, attempts=len(rows), active=active, reserve=left,
                max_attempts=cfg["max_attempts"], duplicates=cfg["duplicates"],
                ineligible=cfg.get("ineligible", 0), fetched=cfg["fetched"], fetch_errors=cfg.get("fetch_errors", 0),
                stop=reason if not active else None)
