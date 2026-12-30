"""Convert unresolved repair questions into bounded RTL acquisition requests.

Planning is offline. Discovery can search, but cannot authorize a download.
Only start_acquisition accepts source URLs, explicitly supplied by the caller.
The normal acquisition pipeline checks source and synthesized properties.
The requested physical symptom still needs to be observed in signoff. A new
family cannot stand in for an unmeasured branch of a previous design.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from hashlib import sha256
import math

from . import collection, platforms, rtl_search


_PRIORITY = ("negative_transfer", "interaction", "missing_control", "sparse")
_FEATURES = ("cells", "rtl_loc", "macro_count", "has_testbench")


def _label(value, field):
    if (not isinstance(value, str) or not value or len(value) > 512
            or value.strip() != value or not value.isprintable()):
        raise ValueError(f"invalid {field}")
    return value


def _families(values):
    if not isinstance(values, (list, tuple)):
        raise ValueError("expected list of family IDs")
    return {_label(v, "family") for v in values}


def _slug(value):
    return value.rstrip("/").removesuffix(".git").split("/")[-1].casefold()


def _identities(url):
    """Compare project names and same-name forks. Round 22 also uses hashed slugs.

    A different name or migrated project can still be related. Treat source
    screening as a development filter, never proof of an independent family.
    """
    repo = url.rstrip("/").removesuffix(".git")
    slug = _slug(repo)
    aliases = (repo, "/".join(repo.split("/")[-2:]), repo.split("/")[-1])
    ids = {sha256(v.encode()).hexdigest() for name in aliases for v in (name, name.casefold())}
    ids.add(slug)
    return ids


def _filters(features, platform):
    """Keep a 25% neighborhood and stay in the same default clock-period tier."""
    out = {}
    for key, value in features.items():
        if key == "has_testbench":
            if type(value) is not bool:
                raise ValueError("invalid has_testbench")
            out["testbench"] = "required" if value else "absent"
            continue
        if type(value) is not int or value < (0 if key == "macro_count" else 1):
            raise ValueError(f"invalid {key}")
        if key == "macro_count":
            out.update(min_macros=value, max_macros=value)
            continue
        low, high = value - value // 4, value + value // 4
        if key == "cells":
            for ceiling, _ in platform.period_bins:
                if ceiling is None:
                    break
                if value < ceiling:
                    high = min(high, ceiling - 1)
                    break
                low = max(low, ceiling)
        out["min_" + key], out["max_" + key] = low, high
    return rtl_search.filter_spec(out).to_dict(drop_defaults=True)


def plan_acquisition(gaps, *, platform, limit=3, exclude_families=()):
    """Create development requests. All known families, even beyond limit, are excluded.

    A gap has kind, context, families and optional measured cells, rtl_loc,
    macro_count and has_testbench. None means unknown, never zero or False.
    """
    pf = platforms.get(_label(platform, "platform"))
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit must be 1..30")
    if not isinstance(gaps, (list, tuple)):
        raise ValueError("expected list of gaps")
    known, by_target = _families(exclude_families), {}
    for gap in gaps:
        if not isinstance(gap, dict) or gap.get("kind") not in _PRIORITY:
            raise ValueError("invalid acquisition gap kind")
        kind = gap["kind"]
        context = _label(gap.get("context"), "context")
        families = _families(gap.get("families"))
        known.update(families)
        features = {k: gap[k] for k in _FEATURES if gap.get(k) is not None}
        filters = _filters(features, pf)
        key = (_PRIORITY.index(kind), context, tuple(sorted(filters.items())))
        if key not in by_target:
            by_target[key] = dict(kind=kind, context=context, features=features,
                                  search=dict(keyword="", platform=platform, filters=filters))
    ordered = sorted(by_target)
    requests = [dict(by_target[key], families=sorted(known)) for key in ordered[:limit]]
    return dict(platform=platform, requests=requests, deferred=max(0, len(ordered) - limit))


def _check(request, *, live=True):
    """Rebuild the typed filter spec before using a serialized request."""
    if not isinstance(request, dict) or not isinstance(request.get("search"), dict):
        raise ValueError("invalid acquisition request")
    search = request["search"]
    features = request.get("features")
    if not isinstance(features, dict) or features.keys() - set(_FEATURES):
        raise ValueError("invalid acquisition features")
    gap = dict(features, kind=request.get("kind"), context=request.get("context"),
               families=request.get("families"))
    canonical = plan_acquisition([gap], platform=search.get("platform"))["requests"][0]
    if request != canonical:
        raise ValueError("inconsistent acquisition request")
    if live and features.get("macro_count") and not rtl_search.macro_catalog(search["platform"]):
        raise ValueError("no hard macro catalog for the requested platform")
    return canonical["search"], {i for f in canonical["families"] for i in _identities(f)}


def _drc_context(metrics):
    if not isinstance(metrics, dict):
        raise ValueError("missing baseline metrics")
    rules = metrics.get("drc_rules")
    n = metrics.get("drc_violations")
    if (not isinstance(rules, dict) or type(n) is not int or metrics.get("lvs") != "clean"
            or any(type(v) is not int or v < 0 for v in rules.values()) or sum(rules.values()) != n):
        raise ValueError("incomplete signoff metrics")
    classes = set()
    for rule, count in rules.items():
        layer = _label(rule, "DRC rule").split(".")[0]
        if not layer or any(x in layer for x in "+|"):
            raise ValueError("invalid DRC class")
        if count:
            classes.add("UM" if layer in {"M5", "M6", "M7"} else layer)
    return "+".join(sorted(classes)) or "timing_only"


def measured_context(metrics):
    """Physical symptom of an already verified baseline, independent of repair success."""
    result = _drc_context(metrics)
    for check in ("setup", "hold"):
        value = metrics.get(check + "_tns")
        if type(value) not in (int, float) or not math.isfinite(value) or value > 0:
            raise ValueError("missing timing metrics")
        if value < 0:
            result += "|" + check
    return result


def matches_acquisition(request, *, family, platform, metrics, cells=None, rtl_loc=None,
                        macro_count=None, has_testbench=None):
    """Recheck the measured source, netlist and baseline before a research comparison.

    A pipeline pass alone is insufficient. Reuse the acquisition skill's exact
    checks, never the cell prediction. This filter grants no validation votes.
    """
    search, excluded = _check(request, live=False)
    if platform != search["platform"] or excluded.intersection(_identities(_label(family, "family"))):
        return False
    try:
        if request["context"] != measured_context(metrics):
            return False
    except ValueError:
        return False
    values = dict(cells=cells, rtl_loc=rtl_loc, macro_count=macro_count, has_testbench=has_testbench)
    F = rtl_search.filters_mod()
    return _accepts_features(F, F.FilterSpec.from_dict(search["filters"]), request["features"], values)


def _accepts_features(F, spec, features, values):
    for key, expected in features.items():
        if type(values[key]) is not type(expected) or values[key] < 0:
            return False
    source = F.FilterSpec(min_rtl_loc=spec.min_rtl_loc, max_rtl_loc=spec.max_rtl_loc,
                          testbench=spec.testbench)
    return (F.static_verdict(source, values)["verdict"] == F.PASS and
            F.post_synth_verdict(spec, values["cells"], values["macro_count"])["verdict"] == F.PASS)


def _screen_context(metrics):
    """Screen-only symptom. Hold WNS can identify a sign, never a TNS magnitude."""
    def real(x):
        return type(x) in (int, float) and math.isfinite(x)

    result = _drc_context(metrics)
    period = metrics.get("period")
    if not real(period) or period <= 0:
        raise ValueError("invalid screening period")
    for phase in ("setup", "hold"):
        wns, tns = metrics.get(phase + "_wns"), metrics.get(phase + "_tns")
        if not real(wns) or wns >= period:
            raise ValueError("invalid screening WNS")
        if phase == "setup" or tns is not None:
            if (not real(tns) or tns > 0 or (tns < 0) != (wns < 0)
                    or (tns > wns and not math.isclose(tns, wns, rel_tol=1e-5))):
                raise ValueError("inconsistent screening TNS")
        if wns < 0:
            result += "|" + phase
    return result


def screen_queue(requests, rows, *, limit, max_cells, exclude_families=(), context=None,
                 min_setup_ratio=None, allow_size_shift=False):
    """Freeze a bounded offline preview from baseline metadata only.

    rows are dictionaries with case, family, platform, eligible, signed, metrics,
    measured cells and optional rtl_loc, macro_count, has_testbench. This queue
    never downloads or grants evidence. Every selected design needs a fresh
    complete measurement. A size-shift probe cannot count as an in-range hit.
    """
    if (type(limit) is not int or not 1 <= limit <= 1000 or type(max_cells) is not int or max_cells <= 0
            or type(allow_size_shift) is not bool or not isinstance(requests, list) or not requests
            or min_setup_ratio is not None and (type(min_setup_ratio) not in (int, float)
                or not math.isfinite(min_setup_ratio) or min_setup_ratio < 0)):
        raise ValueError("invalid screening limits or requests")
    blocked = {alias for v in _families(exclude_families) for alias in _identities(v)}
    F = rtl_search.filters_mod()
    specs = []
    for request in requests:
        search, known = _check(request, live=False)
        blocked.update(known)
        specs.append(F.FilterSpec.from_dict(search["filters"]))
    pf = platforms.get(requests[0]["search"]["platform"])
    if any(r["search"]["platform"] != pf.name for r in requests):
        raise ValueError("mixed platforms")
    if context is not None and context not in {r["context"] for r in requests}:
        raise ValueError("unknown screening context")
    rejects, candidates, seen = Counter(), [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid screening row")
        case = _label(row.get("case"), "case")
        family = _label(row.get("family"), "family")
        if not _slug(family) or _slug(family) in (".", ".."):
            raise ValueError("missing repository family")
        if case in seen:
            raise ValueError("duplicate case")
        seen.add(case)
        ids = _identities(family)
        if blocked.intersection(ids):
            rejects["excluded_family"] += 1
            continue
        if row.get("eligible") is not True or row.get("signed") is not True or row.get("platform") != pf.name:
            rejects["unavailable"] += 1
            continue
        values = {k: row.get(k) for k in _FEATURES}
        cells = values["cells"]
        if type(cells) is not int or not 0 < cells <= max_cells:
            rejects["missing_or_outside_cell_cap"] += 1
            continue
        metrics = row.get("metrics")
        try:
            symptom = _screen_context(metrics)
        except (ValueError, OverflowError):
            rejects["incomplete_screen"] += 1
            continue
        if (context and context != symptom or min_setup_ratio is not None
                and metrics["setup_wns"] >= -min_setup_ratio * metrics["period"]):
            rejects["outside_target"] += 1
            continue
        hits, shifts = [], []
        for index, (r, spec) in enumerate(zip(requests, specs)):
            if symptom != r["context"]:
                continue
            if _accepts_features(F, spec, r["features"], values):
                hits.append(index)
            elif (allow_size_shift and spec.cells_active
                  and _accepts_features(F, replace(spec, min_cells=None, max_cells=None), r["features"], values)):
                shifts.append(index)
        if not hits and not shifts:
            rejects["no_compatible_request"] += 1
            continue
        tier = next(i for i, (n, _) in enumerate(pf.period_bins) if n is None or cells < n)
        item = dict(case=case, family=family, cells=cells, context=symptom, size_tier=tier,
                    in_range=hits, size_shift=[] if hits else shifts,
                    hold_wns_only=metrics.get("hold_tns") is None)
        candidates.append((item, ids))

    covered, selected, counts = set(), [], Counter()

    def stratum(item):
        return item["context"], item["size_tier"], bool(item["size_shift"])

    def priority(pair):
        item = pair[0]
        # First cover as many untouched requests as possible in one design.
        # Then rotate through contexts and size strata, independent of file
        # order, without giving a family extra draws for its multiple tops.
        return (-len(set(item["in_range"]) - covered), counts[stratum(item)],
                sha256(_slug(item["family"]).encode()).digest(), item["case"])

    while candidates and len(selected) < limit:
        chosen, ids = min(candidates, key=priority)
        selected.append(chosen)
        counts[stratum(chosen)] += 1
        covered.update(chosen["in_range"])
        left = [(v, aliases) for v, aliases in candidates if ids.isdisjoint(aliases)]
        rejects["same_family"] += len(candidates) - len(left) - 1
        candidates = left
    return dict(platform=pf.name, rows=len(seen), selected=selected, unselected_rows=len(candidates),
                rejected=dict(sorted(rejects.items())), covered_request_indices=sorted(covered),
                needs_baseline_verification=True, votes=0, promotion_authorized=False)


def search_acquisition(request, *, count=10):
    """Return new candidate repositories only. Never clone a search result."""
    search, excluded = _check(request)
    if type(count) is not int or not 1 <= count <= 30:
        raise ValueError("count must be 1..30")
    candidates = rtl_search.search(**search, count=count)
    out = []
    for row in candidates:
        url = row.get("url")
        if row.get("skip") or not url or excluded.intersection(_identities(url)):
            continue
        excluded.add(_slug(url))
        out.append(row)
        if len(out) == count:
            break
    return out


def start_acquisition(request, *, repositories, target=1, max_attempts=3, minutes_per_design=20):
    """Start an explicit, bounded research job in the configured agent runtime.

    Only URLs supplied separately from the plan are eligible. This function
    does not publish a policy or treat a successful job as evidence for RSI.
    """
    from . import tools

    search, excluded = _check(request)
    options = dict(repositories=repositories, target=target, max_attempts=max_attempts,
                   minutes_per_design=minutes_per_design)
    urls = collection.validate(options)["repositories"]
    if not urls:
        raise ValueError("supply authorized repository URLs")
    for url in urls:
        if excluded.intersection(_identities(url)):
            raise ValueError("known or repeated repository family")
        excluded.add(_slug(url))
    if tools.RT.pipeline is None:
        raise RuntimeError("configure the agent pipeline before submitting an acquisition")
    return tools.start_job(designs=[], platform=search["platform"], output="signoff",
                           title="RSI · " + request["kind"], filters=search["filters"],
                           collection=dict(options, repositories=urls))
