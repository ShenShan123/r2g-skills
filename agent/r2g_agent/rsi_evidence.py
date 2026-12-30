"""Development evidence for R2G. Never executes scripts or grants promotion votes.

A Sample contains sibling measurements. A Prefix is everything a proposer may
observe before buying another flow. Never give a proposer a target Sample.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
import json
import math
from pathlib import Path
import re
import sys

HEX = re.compile("[0-9a-f]{64}")
ROOT = "RUN_001"
FIRST = "RUN_002"
KNOWN = frozenset(("asap7_upper_metal_skip", "asap7_vt_swap_lvt",
                   "backend_aware_synth_retune", "drop_adder_map", "asap7_gate_gap_close",
                   "asap7_gate_pad1_um", "asap7_gate_pad2", "asap7_v1_obs_bloat",
                   "asap7_m1_xor_pinwin"))
FROZEN = {"427c3ae4df9730ef10920734954a5cce7bd97cbe53f59e8a84e638e23fb2310a",
          "92d332f0ebf1cb250bfdc0830acc6033b3a0a37854c5b639e4ac93e4c0009998"}
ASAP7_SPLIT = "a99d3608376951c1bfaee94201e9948b3560bd9a59372ff2835fac38fb99515d"


def reserved_families(path, *, include_train=False):
    """Load the frozen v3.4 split without importing the experimental runner."""
    data = Path(path).read_bytes()
    check(sha256(data).hexdigest() == ASAP7_SPLIT, "changed ASAP7 development split")
    split = json.loads(data)
    names = split["validation"] + split["protected"]
    if include_train:
        names += split.get("train", [])
    return {sha256(alias.encode()).hexdigest() for name in names for alias in (name, name.casefold())}


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def number(x):
    # isfinite() converts ints to doubles and can overflow on corrupt exports.
    return type(x) in (float, int) and abs(x) <= sys.float_info.max


def action(ids):
    check(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids)
          and len(ids) == len(set(ids))
          and set(ids) <= KNOWN, "unknown or duplicate recipe")
    return "+".join(ids)


def metrics(m):
    check(m["lvs"] == "clean", "unverified LVS")
    check(m.get("time_unit", "ps") == "ps", "wrong timing unit")
    n, rules = m["drc_violations"], m["drc_rules"]
    check(type(n) is int and n >= 0 and isinstance(rules, dict)
          and all(re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", k) and type(v) is int and v >= 0
                  for k, v in rules.items()) and sum(rules.values()) == n, "invalid DRC histogram")
    for phase in ("setup", "hold"):
        w, t, count = (m[phase + suffix] for suffix in ("_wns", "_tns", "_violating_endpoints"))
        check(number(t) and number(w) and t <= 0 and (t <= w or math.isclose(t, w, rel_tol=1e-5))
              and type(count) is int and count >= 0
              and (count == 0) == (t == 0) == (w >= 0), "inconsistent timing")


def closed(m):
    return m["lvs"] == "clean" and m["drc_violations"] == m["setup_tns"] == m["hold_tns"] == 0


def grade(base, m):
    """Read-only replay of v3.4 utility at the frozen .55 timing weight."""
    if (m["hold_wns"] < min(0, base["hold_wns"] * 1.05)
            or m["hold_tns"] < min(0, base["hold_tns"] * 1.05)
            or (not base["drc_violations"] and m["drc_violations"])
            or m["setup_tns"] < min(0, base["setup_tns"] * 1.05)
            or base["setup_wns"] >= 0 > m["setup_wns"]):
        return None

    def repair(x, y):
        return max(-1, round((x - y) / x, 4)) if x else 0

    return round(.55 * repair(-base["setup_tns"], -m["setup_tns"])
                 + (1 - .55) * repair(base["drc_violations"], m["drc_violations"]), 6)


def regressions(before, after):
    return [k for k in ("drc_violations", "setup_tns", "hold_tns")
            if (after[k] > before[k] if k == "drc_violations" else after[k] < before[k])]


@dataclass(frozen=True)
class Arm:
    run: str
    action: str
    score: float | None
    seconds: float
    m: dict
    physical: dict


def _folders(files):
    return {d.casefold() for path in files for d in Path(path.replace("\\", "/")).parts[:-1]}


@dataclass(frozen=True)
class Origin:
    """Optional source fingerprints. No path, RTL or top name leaves the run."""
    files: frozenset[str] = frozenset()
    folders: frozenset[str] = frozenset()
    top: str = ""

    @classmethod
    def from_case(cls, case):
        files, top = case.get("source_sha256", {}), case.get("top", "")
        check(isinstance(files, dict) and isinstance(top, str), "invalid source metadata")
        return cls.read(dict(files=list(files.values()), top=digest(top.casefold()) if top else "",
                             folders=[sha256(d.encode()).hexdigest() for d in _folders(files)]))

    @classmethod
    def read(cls, row):
        check(isinstance(row, dict) and set(row) == {"files", "folders", "top"}
              and isinstance(row["files"], list) and isinstance(row["folders"], list)
              and all(HEX.fullmatch(x) for x in row["files"] + row["folders"])
              and (row["top"] == "" or HEX.fullmatch(row["top"])), "invalid source fingerprints")
        return cls(frozenset(row["files"]), frozenset(row["folders"]), row["top"])

    def as_record(self):
        return dict(files=sorted(self.files), folders=sorted(self.folders), top=self.top)


def reserved_source(case, reserved):
    names = {sha256(name.encode()).hexdigest() for name in (case["unit"], case["unit"].casefold())}
    return not names.isdisjoint(reserved) or not Origin.from_case(case).folders.isdisjoint(reserved)


def related(a, b):
    return (a.family == b.family or a.case == b.case or a.family in b.origin.folders
            or b.family in a.origin.folders or not a.origin.files.isdisjoint(b.origin.files)
            or bool(a.origin.top and a.origin.top == b.origin.top))


@dataclass(frozen=True)
class Prefix:
    case: str
    family: str
    layout: str
    scope: str
    context: str
    first: str
    m: dict
    features: dict
    first_s: float
    remaining_s: float
    offers: tuple[str, ...]
    default: str
    origin: Origin = Origin()


@dataclass(frozen=True)
class Sample:
    prefix: Prefix
    arms: dict[str, Arm]
    receipt: str
    identities: frozenset[str]

    def best(self, extra=""):
        ids = ["", self.prefix.first] + ([extra] if extra else [])
        return max((self.arms[a] for a in ids if self.arms[a].score is not None),
                   key=lambda a: a.score)


def make_prefix(*, case, family, layout, environment, build, cores, baseline, first,
                offers, default, remaining_s, period=None, geometry=None, parent=None, cells=None,
                origin=Origin()):
    from .rsi_acquisition import measured_context
    metrics(baseline)
    metrics(first.m)
    check(all(isinstance(h, str) and HEX.fullmatch(h) for h in (family, layout, environment))
          and isinstance(case, str) and re.fullmatch("[A-Za-z0-9_.-]{1,96}", case)
          and isinstance(build, str) and build.strip()
          and type(cores) is int and cores > 0, "unbound decision")
    check(number(first.seconds) and first.seconds > 0 and number(remaining_s)
          and remaining_s >= 0, "invalid budget")
    check(isinstance(offers, (list, tuple))
          and all(isinstance(i, str) and action(i.split("+")) == i for i in (first.action, *offers))
          and first.action not in offers and len(offers) == len(set(offers))
          and (default in offers if default else not offers), "ambiguous menu")
    context = measured_context(baseline)
    check(context, "missing baseline context")
    m = first.m
    features = {"endpoints": m["setup_violating_endpoints"], "hold_endpoints": m["hold_violating_endpoints"],
                "drc_before": baseline["drc_violations"], "drc_after": m["drc_violations"]}
    if baseline["setup_tns"] < 0:
        features["setup_remaining"] = m["setup_tns"] / baseline["setup_tns"]
    if period is not None:
        check(number(period) and period > 0, "bad period")
        features["wns_period"] = -baseline["setup_wns"] / period
    if cells is not None:
        check(type(cells) is int and cells > 0, "bad cell count")
        features["cells"] = cells
    if parent and first.physical:
        check(all(number(x) and x > 0 for x in (first.physical["area"], parent["area"], first.physical["core"])),
              "invalid area")
        features["area_ratio"] = first.physical["area"] / parent["area"]
        features["utilization"] = first.physical["area"] / first.physical["core"]
    geometry = geometry or {}
    for k in ("overlap", "cell_delay_share", "endpoint_fraction", "path_sharing", "congestion"):
        if k in geometry and geometry[k] is not None:
            check(number(geometry[k]) and 0 <= geometry[k] <= 1, "bad physical feature")
            features[k] = geometry[k]
    check(all(number(x) for x in features.values()), "nonfinite feature")
    scope = digest(["asap7", environment, build, cores, .55])
    # Restrict controller context to the measurements used above. Arbitrary
    # log metadata and post-decision labels must not become model features.
    observed = {k: m[k] for k in ("lvs", "drc_violations", "setup_tns", "setup_wns",
                                   "setup_violating_endpoints", "hold_tns", "hold_wns",
                                   "hold_violating_endpoints")}
    observed["drc_rules"] = dict(m["drc_rules"])
    return Prefix(case, family, layout, scope, context, first.action, observed, features,
                  first.seconds, remaining_s, tuple(offers), default, origin)


def _branch_seconds(branch):
    values = [branch[k] for k in ("flow_seconds", "signoff_seconds")]
    check(all(number(x) and x > 0 for x in values), "missing action cost")
    return math.fsum(values)


def _reported_seconds(d):
    if "agent_eda_seconds" not in d and "verification_eda_seconds" not in d:
        return None
    agent, verify = d.get("agent_eda_seconds"), d.get("verification_eda_seconds", 0)
    check(number(agent) and agent > 0 and number(verify) and verify >= 0, "invalid reported cost")
    return math.fsum([agent, verify])


def _plan_label(plan):
    ids = plan["recipes"]
    label = action(ids)
    timing = {"asap7_vt_swap_lvt", "backend_aware_synth_retune", "drop_adder_map"}
    route = ("drc_first" if timing.isdisjoint(ids) else
             "timing_first" if timing.issuperset(ids) else "joint")
    check(plan["route"] == route
          and ("candidate" not in plan or type(plan["candidate"]) is bool)
          and ("priority" not in plan or number(plan["priority"]))
          and ("targeted_drc" not in plan or type(plan["targeted_drc"]) is int and plan["targeted_drc"] >= 0),
          "invalid plan metadata")
    return label


def _check_proofs(ledger, physical, rechecks):
    """One signed report binds one layout. An identical STA file may recur.

    Route edits can leave all timing values unchanged. In that case a reused
    STA digest must also agree on the extracted timing and physical readings.
    """
    reports = [row["report"] for row in ledger.values()]
    reports.extend(r["original"] for r in rechecks.values())
    check(len(set(reports)) == len(reports), "reused signoff report")
    layouts, timing = {}, {}
    for rid, row in ledger.items():
        m = row["metrics"]
        rules = {k: v for k, v in m["drc_rules"].items() if v}
        check(layouts.setdefault(row["gds"], rules) == rules, "contradictory DRC on the same layout")
        sta = tuple(m[phase + field] for phase in ("setup", "hold")
                    for field in ("_tns", "_wns", "_violating_endpoints"))
        if physical:
            sta += tuple(physical[rid][k] for k in ("area", "power", "leakage"))
        check(timing.setdefault(row["sta"], sta) == sta, "contradictory measurements in one STA report")


def parse(d, cells=None):
    """ASAP7 readings.json from a verified dev export. No log text or source files."""
    check(d.get("platform", "asap7") == "asap7" and d.get("timing_weight", .55) == .55
          and type(d["model_calls"]) is int and d["model_calls"] == 0
          and all(d.get(k, True) is True for k in ("platform_unchanged", "sdc_unchanged", "bound_to_layout"))
          and not any(d.get(k) for k in ("signoff_incident", "rtl_changed", "rtl_added", "skipped_signoffs"))
          and re.fullmatch("[A-Za-z0-9_.-]{1,96}", d["case"]) and HEX.fullmatch(d["receipt"]),
          "unsupported run")
    br, ledger, phy = d["branches"], d["ledger"], d.get("physical", {})
    ids = sorted(br)
    check(ids and ids == ["RUN_%03d" % i for i in range(2, len(ids)+2)]
          and set(ledger) == {ROOT, *ids} and (not phy or set(phy) == set(ledger)), "incomplete lineage")
    caps = d["caps"]
    check(all(type(caps[k]) is int and caps[k] >= len(ids) for k in ("run_flow", "run_signoff"))
          and number(caps["wall_seconds"]) and caps["wall_seconds"] > 0, "invalid caps")
    base = ledger[ROOT]
    arms, keys, configs, identities = {}, set(), set(), set()
    for rid, checkup in d.get("rechecks", {}).items():
        check(rid in br and HEX.fullmatch(checkup["original"])
              and checkup["original"] != checkup["new"] == ledger[rid]["report"]
              and number(checkup["seconds"]) and checkup["seconds"] > 0,
              "unmatched supplemental signoff")
        identities.add(checkup["original"])
    offers, offered_keys = {}, set()
    for item in d.get("offers", []):
        label = _plan_label(item)
        check(item["parent"] == ROOT and label not in offers and HEX.fullmatch(item["key"])
              and item["key"] not in offered_keys, "invalid offer")
        offers[label] = item
        offered_keys.add(item["key"])
    for rid in [ROOT, *ids]:
        row = ledger[rid]
        check(row["b_complete"] is True and row["flow_verified"] is True and not row.get("missing_signoff")
              and all(HEX.fullmatch(row[k]) for k in ("sdc", "environment", "gds", "sta", "report"))
              and all(row[k] == base[k] for k in ("sdc", "environment")), "unmatched signoff")
        identities.update((row["gds"], row["report"]))
        metrics(row["metrics"])
        p = phy.get(rid, {})
        if phy:
            check(all(number(p[k]) and p[k] > 0 for k in ("die", "core", "area", "leakage", "power"))
                  and all(p[k] == phy[ROOT][k] for k in ("die", "core")), "changed geometry or PPA missing")
        name, seconds = "", 0.
        if rid != ROOT:
            b = br[rid]
            name = _plan_label(b)
            if phy:
                expected = "speed" if "backend_aware_synth_retune" in b["recipes"] else "area"
                check(p.get("abc") == expected, "unverified synthesis mapping")
            check(name not in arms and b["parent"] == ROOT and HEX.fullmatch(b["key"])
                  and HEX.fullmatch(b["config_hash"]) and b["key"] not in keys
                  and b["config_hash"] not in configs, "duplicate action or mismatched parent")
            if "offers" in d:
                check(name in offers and all(b.get(k) == offers[name].get(k)
                      for k in ("key", "route", "priority", "candidate", "targeted_drc")),
                      "action not offered")
            keys.add(b["key"])
            configs.add(b["config_hash"])
            seconds = _branch_seconds(b)
        arms[name] = Arm(rid, name, grade(base["metrics"], row["metrics"]), seconds, row["metrics"], p)
    _check_proofs(ledger, phy, d.get("rechecks", {}))
    actual = math.fsum(a.seconds for a in arms.values())
    reported = _reported_seconds(d)
    baseline_s = d.get("baseline_signoff_s", 0)
    check(number(baseline_s) and baseline_s >= 0 and actual <= caps["wall_seconds"] + 1
          and (reported is None or abs(actual - reported) < 1),
          "unreconciled execution cost")
    scores = {a.run: a.score for a in arms.values() if a.score is not None}
    supplied = d.get("scores", scores)
    check(scores == supplied and all(map(number, supplied.values()))
          and max(scores, key=scores.get) == d["delivered_run"],
          "score/delivery mismatch")
    first = list(arms.values())[1]
    # Without a frozen pre-execution menu, only factual contrasts are possible.
    options = [name for name in offers if name != first.action]
    if offers:
        check(next(iter(offers)) == first.action, "first action differs from root menu")
    default = next((name for name, plan in offers.items() if plan["route"] != br[FIRST]["route"]), None)
    if d.get("default_action"):
        check(d["default_action"] == default, "original plan differs from root menu")
    # DevelopmentController is invoked only if the first branch became the
    # incumbent. A tie stays with the root even if a later sibling won.
    if not default or first.score is None or first.score <= 0 or closed(first.m):
        options, default = [], ""
    else:
        check(len(ids) >= 2 and action(br[ids[1]]["recipes"]) == default,
              "unmeasured or mismatched original second slot")
    period, = d.get("applied_period", [None])
    check(period is None or isinstance(period, str) or number(period), "bad period")
    if "synth_cells" in d:
        check(type(d["synth_cells"]) is int and d["synth_cells"] > 0
              and (cells is None or cells == d["synth_cells"]), "inconsistent synthesis count")
        cells = d["synth_cells"]
    origin = Origin.read(d["origin"]) if "origin" in d else Origin()
    prefix = make_prefix(case=d["case"], family=d["family"], layout=base["gds"],
                         environment=base["environment"], build=d["harness_build"], cores=d["cores"],
                         baseline=base["metrics"], first=first, offers=options, default=default or "",
                         remaining_s=max(0, caps["wall_seconds"] - first.seconds),
                         period=float(period) if period is not None else None,
                         parent=phy.get(ROOT), cells=cells, geometry=d.get("prefix_features"), origin=origin)
    return Sample(prefix, arms, d["receipt"], frozenset(identities))


def _charge(d):
    """Keep all known components, even on a failed or partially timed run."""
    errors = (KeyError, TypeError, ValueError, AttributeError, OverflowError)
    if not isinstance(d, dict):
        return 0., False
    branches = d.get("branches")
    measured = []
    if isinstance(branches, dict):
        for b in branches.values():
            if isinstance(b, dict):
                for k in ("flow_seconds", "signoff_seconds"):
                    if number(b.get(k)) and b[k] > 0:
                        measured.append(b[k])
    complete = bool(measured) and len(measured) == 2 * len(branches)
    subtotal = math.fsum(measured)
    try:
        reported = _reported_seconds(d)
    except errors:
        partial = math.fsum(d[k] for k in ("agent_eda_seconds", "verification_eda_seconds")
                            if number(d.get(k)) and d[k] >= 0)
        return max(subtotal, partial), False
    if reported is not None and (not complete or abs(reported - subtotal) >= 1):
        return max(subtotal, reported), False
    return subtotal, complete


def _identities(d):
    """Extract before validation so a conflicting malformed copy also quarantines its peers."""
    if not isinstance(d, dict):
        return
    case, receipt = d.get("case"), d.get("receipt")
    if isinstance(case, str) and case:
        yield "case", case
    if isinstance(receipt, str) and HEX.fullmatch(receipt):
        yield "receipt", receipt
    if isinstance(d.get("rechecks"), dict):
        for checkup in d["rechecks"].values():
            old = checkup.get("original") if isinstance(checkup, dict) else None
            if isinstance(old, str) and HEX.fullmatch(old):
                yield "report", old
    ledger = d.get("ledger")
    if isinstance(ledger, dict):
        for row in ledger.values():
            if isinstance(row, dict):
                for k in ("gds", "report"):
                    value = row.get(k)
                    if isinstance(value, str) and HEX.fullmatch(value):
                        yield k, value


def source_flags(old, fresh):
    """Detect likely cross-family RTL reuse in a pair of source manifests."""
    from .rsi_acquisition import _slug

    for row in old + fresh:
        check(row["top"] and row["files"] and all(HEX.fullmatch(x) for x in row["files"].values()),
              "missing RTL provenance")
    dirs = {r["case"]: _folders(r["files"]) for r in old + fresh}
    families = {r["case"]: _slug(r["family"]) for r in old + fresh}
    result = {}
    for a in fresh:
        reasons = []
        for b in old + fresh:
            if b["case"] == a["case"]:
                continue
            if set(a["files"].values()).intersection(b["files"].values()):
                reasons.append("shared_file/" + b["case"])
            if a["top"].casefold() == b["top"].casefold():
                reasons.append("shared_top/" + b["case"])
            if families[a["case"]] == families[b["case"]]:
                reasons.append("shared_family/" + b["case"])
            if families[b["case"]] in dirs[a["case"]] or families[a["case"]] in dirs[b["case"]]:
                reasons.append("shared_folder/" + b["case"])
        if reasons:
            result[a["case"]] = sorted(reasons)
    return result


def load_archives(paths, *, enrollment=False, veto_training=None):
    """Ignore exact copies. Quarantine both sides of inconsistent provenance."""
    samples, excluded, manifests, seen = {}, [], [], {}
    owners, bad, charges, baseline = {}, set(), [], []
    probes, incomplete_probes, rechecks = [], 0, []
    older, quarantine = None, set()
    unknown = 0
    for path in paths:
        root = Path(path)
        # A supplied manifest pins paths and contents, not authorship.
        manifest = (root / "SHA256SUMS").read_bytes()
        entries = {}
        for line in manifest.decode().splitlines():
            h, name = line.split(None, 1)
            name = name.removeprefix("./")
            check(name not in entries and HEX.fullmatch(h), "invalid manifest")
            entries[name] = h

        def read(name):
            data = (root / name).read_bytes()
            check(sha256(data).hexdigest() == entries[name], "manifest mismatch " + name)
            return json.loads(data)

        seal = sha256(manifest).hexdigest()
        manifests.append({"digest": seal, "frozen": seal in FROZEN})
        cases, declared = {}, set()
        for name in ("data/fresh.json", "probes/fresh.json"):
            if name in entries:
                for row in read(name):
                    info = (row[0], sha256(row[2].encode()).hexdigest())
                    check(row[1] not in cases or cases[row[1]] == info, "conflicting family metadata")
                    cases[row[1]] = info
                    if name == "data/fresh.json":
                        declared.add(row[1])
        origins = {}
        if "origins.json" in entries:
            # Digest every provenance file, including in the full panel view.
            origin_data = read("origins.json")
        # Preserve the primary comparison's full enrollment. Its separate
        # origin sensitivity check does not license future training reuse.
        if not enrollment and ((root/"origins.json").exists() or "origins.json" in entries):
            check("origins.json" in entries, "unpinned origin sidecar")
            for row in origin_data["fresh"]:
                tag = row["case"]
                check(tag in cases and tag not in origins and
                      cases[tag][1] == sha256(row["family"].encode()).hexdigest(),
                      "unmatched RTL origin")
                origins[tag] = Origin.from_case(dict(top=row["top"], source_sha256=row["files"]))
            if veto_training is not None and "old" in origin_data:
                # R21/R22 readings predate inline fingerprints. The pinned
                # sidecar may only increase exclusions, never authorize a fit.
                old = origin_data["old"]
                history = {s.prefix.case: s.prefix for s in veto_training}
                check(len(old) == len(history) and
                      {r["case"]: sha256(r["family"].encode()).hexdigest() for r in old}
                      == {tag: p.family for tag, p in history.items()}, "mismatched source history")
                fingerprints = {}
                for r in old:
                    source = Origin.from_case(dict(top=r["top"], source_sha256=r["files"]))
                    check(history[r["case"]].origin in (Origin(), source), "conflicting source history")
                    fingerprints[r["case"]] = source
                check(older is None or older == fingerprints, "inconsistent source histories")
                older = fingerprints
                quarantine.update(source_flags(old, origin_data["fresh"]))
        names = sorted(k for k in entries if re.fullmatch(r"artifacts/[A-Za-z0-9_.-]+/readings.json", k))
        check(names and set(names) == {p.relative_to(root).as_posix()
              for p in (root/"artifacts").glob("*/readings.json")}, "archive membership changed")
        for name in names:
            d = read(name)
            key = entries[name]
            case = name.split("/")[1]
            source = (case, cases.get(case), origins.get(case))
            if not enrollment and "origins.json" in entries:
                check(case in origins and ("origin" not in d or Origin.read(d["origin"]) == origins[case]),
                      "missing or conflicting source")
                d["origin"] = origins[case].as_record()
            if key in seen:
                if seen[key] != source:
                    bad.add(key)
                continue
            seen[key] = source
            charged, known = _charge(d)
            if isinstance(d, dict) and "rechecks" in d:
                corrections = d["rechecks"]
                if not isinstance(corrections, dict):
                    known = False
                else:
                    for checkup in corrections.values():
                        seconds = checkup.get("seconds") if isinstance(checkup, dict) else None
                        if number(seconds) and seconds > 0:
                            rechecks.append(seconds)
                        else:
                            known = False
            charges.append(charged)
            unknown += int(not known)
            branches = d.get("branches") if isinstance(d, dict) else None
            if isinstance(branches, dict):
                for rid, branch in branches.items():
                    if re.fullmatch(r"RUN_\d{3}", rid) and rid > "RUN_003":
                        cost, ok = _charge({"branches": {rid: branch}})
                        probes.append(cost)
                        incomplete_probes += int(not ok)
            base_s = d.get("baseline_signoff_s") if isinstance(d, dict) else None
            if number(base_s) and base_s >= 0:
                baseline.append(base_s)
            for signal in set(_identities(d)):
                if signal in owners:
                    bad.update((owners[signal], key))
                owners[signal] = key
            try:
                check(d["case"] == case, "wrong case")
                # The older probes/fresh.json covers only the fresh subset
                # of a mixed archive. data/fresh.json is an enrollment list.
                check("data/fresh.json" not in entries or case in declared, "case outside declared enrollment")
                cells, family = cases.get(case, (None, d["family"]))
                check(family == d["family"], "family mismatch")
                samples[key] = parse(d, cells)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError) as exc:
                excluded.append({"file": name, "reason": str(exc)})
    # A vendored core can have two repository names. Do not let those names
    # cast independent votes or appear on opposite sides of an inner fold.
    aliases = set()
    by_signal = {}
    by_family = {}
    for s in samples.values():
        p = s.prefix
        by_family.setdefault(p.family, set()).update(p.origin.folders)
        for signal in p.origin.files | ({p.origin.top} if p.origin.top else set()):
            other = by_signal.setdefault(signal, p.family)
            if other != p.family:
                aliases.update((other, p.family))
    for family, folders in by_family.items():
        for other in folders.intersection(by_family) - {family}:
            aliases.update((other, family))
    for key, s in samples.items():
        if key in bad:
            excluded.append({"file": s.prefix.case, "reason": "overlapping evidence"})
        elif s.prefix.family in aliases:
            bad.add(key)
            excluded.append({"file": s.prefix.case, "reason": "possible shared RTL across families"})
    return [s for key, s in samples.items() if key not in bad], dict(
        manifests=manifests, excluded=excluded, measured_branch_seconds=round(math.fsum(charges), 6),
        supplemental_signoff_seconds=round(math.fsum(rechecks), 6),
        beyond_second_seconds=round(math.fsum(probes), 6), incomplete_extra_branches=incomplete_probes,
        baseline_signoff_seconds=round(math.fsum(baseline), 6), baseline_unreported_runs=len(charges)-len(baseline),
        unknown_cost_runs=unknown, promotion_authorized=False,
        **({"source_quarantine": sorted(quarantine)} if veto_training is not None else {}))


def load_veto_archive(paths, training, reserved=(), *, target=None):
    """Separate post-trial regression observations from the fitting corpus."""
    if not paths:
        return [], None
    rows, ledger = load_archives(paths, veto_training=training)
    check(rows and not ledger["excluded"] and not ledger["unknown_cost_runs"],
          "invalid veto archive")
    suspect = set()
    for r in rows:
        p = r.prefix
        # The live target and an earlier counterexample can have different
        # project names but the same IP. Check even quarantined rows before
        # comparable() filters related designs from the veto replay.
        if target is not None:
            check(not related(target, p) and target.layout not in r.identities,
                  "target found in veto evidence")
        check(p.family not in reserved and p.origin.folders.isdisjoint(reserved),
              "reserved veto family")
        check(all(p.case != t.prefix.case and p.family != t.prefix.family and r.receipt != t.receipt
                  and r.identities.isdisjoint(t.identities) for t in training),
              "veto evidence overlaps training")
        if p.case in ledger["source_quarantine"] or any(related(p, t.prefix) for t in training):
            suspect.add(p.family)
    ledger["source_quarantine"] = sorted(s.prefix.case for s in rows if s.prefix.family in suspect)
    return [s for s in rows if s.prefix.family not in suspect], dict(
                      ledger, families=sorted({s.prefix.family for s in rows}),
                      cases=sorted(s.prefix.case for s in rows), receipts=sorted(s.receipt for s in rows),
                      identities=sorted({item for s in rows for item in s.identities}), votes=0)


def effects(sample):
    """Raw contrasts, not clipped best-of results. Positive oriented deltas are better."""
    out = []
    for a, b in combinations(sample.arms.values(), 2):
        dims = {k: round((b.m[k] - a.m[k]) * (-1 if k == "drc_violations" else 1), 7)
                for k in ("drc_violations", "setup_tns", "hold_tns")}
        out.append(dict(before=a.action, after=b.action, oriented_delta=dims,
                        regressions=regressions(a.m, b.m), extra_seconds=round(b.seconds-a.seconds, 6),
                        ratios={k: b.physical[k] / a.physical[k] for k in ("area", "power", "leakage")
                                if k in a.physical and k in b.physical}))
    return out


def interactions(sample):
    """Identify measured four-arm contrasts and the controls still needed.

    For an ordered base B we need B, B+x, B+y and B+x+y on the same layout.
    The observed joint arm must reduce to each single arm by deletion only.
    Missing or ambiguous arms are acquisition questions, never zero effects.
    """
    labels = {tuple(a.split("+")) if a else (): v for a, v in sample.arms.items()}
    rows = []
    for base in labels:
        by_extra = {}
        for arm in labels:
            if len(arm) - len(base) not in (1, 2) or tuple(i for i in arm if i in base) != base:
                continue
            extra = tuple(sorted(i for i in arm if i not in base))
            by_extra.setdefault(extra, []).append(arm)
        singles = sorted(k[0] for k in by_extra if len(k) == 1)
        pairs = set(combinations(singles, 2)) | {k for k in by_extra if len(k) == 2}
        for x, y in sorted(pairs):
            groups = [by_extra.get(k, []) for k in ((x,), (y,), (x, y))]
            controls = {name: ("missing" if not g else "observed" if len(g) == 1 else "ambiguous")
                        for name, g in zip(("left", "right", "joint"), groups)}
            row = dict(base="+".join(base), pair=[x, y], status="missing_control",
                       controls=controls, delta={})
            rows.append(row)
            if not all(len(g) == 1 for g in groups):
                continue
            left, right, joint = (g[0] for g in groups)
            if tuple(i for i in joint if i != y) != left or tuple(i for i in joint if i != x) != right:
                controls["joint"] = "incompatible_order"
                continue
            row["joint_action"] = "+".join(joint)
            losses = {side: regressions(labels[arm].m, labels[joint].m)
                      for side, arm in (("left", left), ("right", right))}
            row["losses_against_single"] = losses
            row["joint_losses"] = sorted(set(losses["left"]) & set(losses["right"]))
            delta = row["delta"]
            for key in ("drc_violations", "setup_tns", "hold_tns"):
                values = [labels[t].m[key] for t in (joint, left, right, base)]
                delta[key] = round((values[0] - values[1] - values[2] + values[3])
                                   * (-1 if key == "drc_violations" else 1), 7)
            # Two edits can remove the same marker. Less than the sum of
            # their gains need not be worse than either edit in isolation.
            row["status"] = ("overlap" if min(delta.values()) < 0 and not any(losses.values()) else
                             "mixed" if min(delta.values()) < 0 < max(delta.values()) else
                             "conflict" if min(delta.values()) < 0 else
                             "synergy" if max(delta.values()) > 0 else "neutral")
    return rows
