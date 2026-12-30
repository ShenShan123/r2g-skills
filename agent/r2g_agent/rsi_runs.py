"""Read sealed serial development traces, including child actions and early stops.

The baseline is a sunk cost. Only slots are available to a dispatcher. A
separately purchased third measurement is never a main-policy observation.
No branch, even a negative or incomplete one, may disappear from the bill.
"""
from __future__ import annotations

from hashlib import sha256
import json
from math import fsum
from pathlib import Path
import re

from .rsi_evidence import (HEX, ROOT, Origin, _check_proofs, _plan_label, check, closed,
                           digest, grade, metrics, number, regressions, source_flags)

UM = "asap7_upper_metal_skip"
LVT = "asap7_vt_swap_lvt"
MAP = "backend_aware_synth_retune"
CONTROL = [UM, LVT, MAP]
_PLAN = ("key", "parent", "route", "recipes", "targeted_drc", "priority", "candidate")


def _hash(text):
    return sha256(text.encode()).hexdigest()


def _tag(m):
    labels = {k.split(".")[0] for k, n in m["drc_rules"].items() if n}
    return "+".join(sorted({"UM" if k in ("M5", "M6", "M7") else k for k in labels})) or "timing"


def _physical(row, base, effective):
    check(row["flow_verified"] is row["a_complete"] is row["b_complete"] is True
          and row["gds"] == row["signed_gds"]
          and all(HEX.fullmatch(row[k]) for k in ("key", "config_hash", "sta", "gds", "report",
                                                  "environment", "sdc"))
          and all(row[k] == base[k] for k in ("environment", "sdc")),
          "unmatched physical evidence")
    metrics(row["metrics"])
    check(row["metrics"]["time_unit"] == "ps", "unbound timing")
    p = row["ppa"]
    check(all(number(p[k]) and p[k] > 0 for k in ("area", "core", "die", "leakage", "power"))
          and all(p[k] == base["ppa"][k] for k in ("die", "core"))
          and p["abc"] == ("speed" if MAP in effective else "area"), "invalid PPA or ABC mapping")
    check(number(row["signoff_wall_s"]) and row["signoff_wall_s"] > 0, "invalid physical cost")


def _control(slots, b, tag):
    first, second = slots
    check(tag == "UM" and b["parent"] == first["parent"] == second["parent"] == ROOT
          and b["recipes"] == CONTROL and first["recipes"] == [UM, LVT]
          and second["recipes"] == [LVT] and first["valid"] and not first["closed"]
          and first["metrics"]["drc_violations"] == 0 and second["passed"] and not second["closed"],
          "ineligible third probe")


def validate_run(d):
    """Validate the graph and return one trajectory. Recompute the score from root.

    'passed' means complete, physically bound reports, even for adverse results.
    'valid' requires score eligibility as well. 'closed' also requires zero DRC,
    setup and hold violations. Never treat an unverified arm as zero gain.
    """
    # Global extraction errors (e.g. a changed RTL manifest or protocol)
    # invalidate the run. Local failures stay as paid, unscored observations.
    check(d["abnormal"] == [], "unverified source, protocol or delivery")
    tag, ids = d["tag"], sorted(d["branches"])
    # Ordinary-only experiments have no supplemental control or third slot.
    # The legacy UM protocol still requires the full three-slot cap.
    ordinary = "measurement_protocol" in d
    check(not ordinary or (d["measurement_protocol"] == "ordinary-um-26" and tag == "UM"),
          "unknown measurement protocol")
    cap = 3 if tag == "UM" and not ordinary else 2
    check(tag in ("timing", "UM", "GATE+UM") and type(d["cells"]) is int and d["cells"] > 0
          and d["platform"] == "asap7" and d["timing_weight"] == .55
          and type(d["cores"]) is int and d["cores"] == 4
          and type(d["model_calls"]) is int and d["model_calls"] == 0
          and isinstance(d["harness_build"], str) and d["harness_build"].strip()
          and all(d[k] is True for k in ("platform_unchanged", "sdc_unchanged", "bound_to_layout"))
          and not (d["rtl_changed"] or d["rtl_added"])
          and all(HEX.fullmatch(d[k]) for k in ("receipt", "transcript")), "invalid run profile")
    caps = d["caps"]
    check(caps["run_flow"] == caps["run_signoff"] == cap and caps["wall_seconds"] == 1200
          and caps["model_calls"] == 0 and len(ids) <= cap
          and ids == ["RUN_%03d" % i for i in range(2, len(ids)+2)]
          and set(d["ledger"]) == {ROOT, *ids} and d["tool_counts"].get("run_flow", 0) == len(ids),
          "missing or extra run")
    source = d["source"]
    check(source["family"] == d["family"] and source["case"] == d["case"]
          and source["top"] and source["files"], "unbound source")
    origin = Origin.from_case(dict(top=source["top"], source_sha256=source["files"]))
    period, = d["applied_period"]
    period = float(period)
    check(number(period) and period > 0, "invalid period")
    base = d["ledger"][ROOT]
    bm = base["metrics"]
    check(not base["abnormal"] and number(d["baseline_signoff_s"])
          and d["baseline_signoff_s"] == base["signoff_wall_s"]
          and bm["setup_tns"] < 0 and bm["hold_tns"] == 0 and tag == _tag(bm),
          "invalid baseline or stratum")
    offers = {}
    for p in d["offers"]:
        _plan_label(p)
        check(p["parent"] == ROOT and HEX.fullmatch(p["key"]) and p["key"] not in offers
              and p["recipes"] != CONTROL, "invalid root menu")
        offers[p["key"]] = p

    observed, verified = {}, {}
    abnormal = []
    if d["worker_status"] != "done" or d["signoff_incident"]:
        abnormal.append("worker or signoff failure")
    slots, control = [], None
    keys, configs, identities = set(), set(), set()
    for index, rid in enumerate([ROOT, *ids]):
        row = d["ledger"][rid]
        flags = list(row["abnormal"])
        b = d["branches"].get(rid, {})
        flow = sign = 0.
        effective = []
        if index:
            _plan_label(b)
            prior = observed.get(b["parent"])
            check(prior and prior["passed"] and not any(a["closed"] for a in slots)
                  and HEX.fullmatch(b["key"]) and HEX.fullmatch(b["config_hash"])
                  and b["key"] not in keys and b["config_hash"] not in configs,
                  "duplicate configuration, invalid parent or continuation after closure")
            if index == 3:
                _control(slots, b, tag)
            else:
                check(b["recipes"] != CONTROL, "probe in ordinary slots")
                if b["parent"] == ROOT:
                    offered = offers.get(b["key"])
                    check(offered and all(b[k] == offered[k] for k in _PLAN)
                          and (index > 1 or offered == d["offers"][0]), "not a matching root plan")
            effective = prior["effective_recipes"] + b["recipes"]
            flow, sign = b["flow_seconds"], b.get("signoff_seconds", 0.)
            check(number(flow) and flow > 0 and number(sign) and sign >= 0 and (sign or flags),
                  "missing measurement cost")
        if flags:
            abnormal.extend(f"{rid}: {flag}" for flag in flags)
        else:
            _physical(row, base, effective)
            if index:
                check(b["config_hash"] == row["config_hash"] and b["key"] == row["key"]
                      and row["parent_gds"] == prior["gds"]
                      and row["parent_config"] == prior["config_hash"], "inconsistent child lineage")
            verified[rid] = row
            identities.update((row["report"], row["gds"]))
        keys.add(b.get("key", row.get("key")))
        configs.add(b.get("config_hash", row.get("config_hash")))
        m = row.get("metrics", {})
        score = None if flags else grade(bm, m)
        ns = {k: m[k] / 1000 for k in ("setup_tns", "setup_wns", "hold_tns", "hold_wns")
              if number(m.get(k))}
        obs = dict(run=rid, parent=b.get("parent"), key=b.get("key", row.get("key")),
                   recipes=b.get("recipes", []), effective_recipes=effective,
                   action="+".join(b.get("recipes", [])), route=b.get("route"), control=index == 3,
                   seconds=fsum((flow, sign)), flow_seconds=flow, signoff_seconds=sign, metrics=m,
                   ns=ns, ppa=row.get("ppa", {}), passed=not flags, valid=score is not None,
                   score=score, closed=not flags and closed(m), abnormal=flags,
                   regressions=[] if flags else regressions(bm, m),
                   **{k: row.get(k) for k in ("gds", "report", "sta", "sdc", "config_hash")})
        observed[rid] = obs
        if index == 3:
            control = obs
        elif index:
            slots.append(obs)
    _check_proofs(verified, {rid:r["ppa"] for rid,r in verified.items()}, {})
    total = fsum(a["seconds"] for a in observed.values())
    charged = d["agent_eda_seconds"]
    if total > caps["wall_seconds"] + 1:
        abnormal.append("wall cap exceeded")
    check(number(d["verification_eda_seconds"]) and d["verification_eda_seconds"] == 0
          and number(charged) and charged >= 0
          and abs(total - charged) < 1 and d["tool_counts"].get("run_signoff", 0)
          == sum(a["signoff_seconds"] > 0 for a in observed.values()), "unreconciled cost")
    scores = {rid:a["score"] for rid,a in observed.items() if a["valid"]}
    delivered = max(scores, key=scores.get)
    check(scores == d["scores"] and all(number(v) for v in d["scores"].values())
          and d["delivered_run"] == delivered and d["delivered_gds"] == observed[delivered]["gds"],
          "inconsistent score or delivered layout")
    build, env = d["harness_build"], base["environment"]
    # arch34.choose(branched) takes the first unused route in the root
    # menu. No claims about the child menu until it has been announced.
    intent = next(("root/" + "+".join(p["recipes"]) for p in d["offers"]
                   if p["route"] != d["offers"][0]["route"]), None)
    return dict(case=d["case"], family=d["family"], family_hash=_hash(d["family"]), intent=intent,
                cells=d["cells"], tag=tag, aliases=[], origin=origin.as_record(),
                scope=digest(["asap7", env, build, d["cores"], .55]), build=build, environment=env,
                cores=d["cores"], receipt=d["receipt"], identities=sorted(identities),
                period_ns=period/1000, baseline=observed[ROOT], baseline_signoff_s=d["baseline_signoff_s"],
                slots=slots, control=control, total_s=total, delivered_run=delivered,
                stop=d["stop_reason"], abnormal=abnormal, promotion_authorized=False)


def load_runs(root, *, allow_partial=False):
    """Read in enrollment order. Partial reads require an explicit interim opt-in."""
    root = Path(root)
    entries = {}
    for line in (root/"artifacts/SHA256SUMS").read_text().splitlines():
        h, name = line.split("  ", 1)
        check(name not in entries and HEX.fullmatch(h), "invalid measurement index")
        entries[name] = h

    def read(name):
        data = (root/name).read_bytes()
        check(sha256(data).hexdigest() == entries.get(name), "changed "+name)
        return json.loads(data)

    manifest = read("data/fresh.json")
    sources = read("inputs/origins.json")
    files = {p.parent.name for p in (root/"artifacts").glob("*/readings.json")}
    cases = [r[1] for r in manifest]
    check(len(cases) == len(set(cases)) and all(re.fullmatch(r"C[0-9]{5}", c) for c in cases)
          and files <= set(cases) and set(entries) == {"inputs/origins.json", "data/fresh.json",
          *(f"artifacts/{c}/readings.json" for c in files)}, "invalid archive membership")
    missing = [c for c in cases if c not in files]
    check(allow_partial or not missing, "incomplete enrollment: "+", ".join(missing))
    old, fresh = sources["old"], sources["fresh"]
    check([r["case"] for r in fresh] == [c for c in cases if c in files]
          and len({r["case"] for r in old+fresh}) == len(old)+len(fresh), "missing or repeated source")
    flags = source_flags(old, fresh)
    by_case = {r["case"]:r for r in fresh}
    records, seen, scopes, protocols = [], set(), set(), set()
    for cells, case, family, (tag,), _design in manifest:
        if case not in files:
            continue
        data = read(f"artifacts/{case}/readings.json")
        check((data["case"], data["cells"], data["family"], data["tag"]) == (case, cells, family, tag)
              and data["source"] == by_case[case], "wrong project")
        row = validate_run(data)
        protocols.add(data.get("measurement_protocol"))
        signatures = {row["receipt"], *row["identities"]}
        check(seen.isdisjoint(signatures), "overlapping physical evidence")
        seen.update(signatures)
        scopes.add(row["scope"])
        row["aliases"] = flags.get(case, [])
        records.append(row)
    check(len(scopes) <= 1, "mixed builds or signoff environments")
    check(len(protocols) <= 1, "mixed collection protocols")
    if protocols == {"ordinary-um-26"}:
        # The signed source manifest may expose a protected directory only
        # after mounting. Carry that case on the cost ledger, never vote on it.
        from .rsi_evidence import reserved_families
        from .rsi_acquisition import _identities
        reserved = reserved_families(root/"inputs/split.json", include_train=True)
        for row in records:
            if not reserved.isdisjoint(_identities(row["family"]) | Origin.read(row["origin"]).folders):
                row["aliases"].append("reserved_family_or_directory")
    return records
