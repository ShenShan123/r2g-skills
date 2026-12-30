"""Descriptive factorial audit of the frozen ASAP7 history18 export.

This archive binds arm names to their configurations, tools and design panels.
All costs come from the original runs, charged once in the ledger. Contrasts
share observations and their costs must not be summed. This is never a source
of promotion votes, budget forecasts or independent test cases.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median


HISTORY_SHA256 = "f2ac2b3d66420a8bb79039a17cb26f68d0595f21c06482dbe5713a7b150758a7"
_HEX = re.compile("[0-9a-f]{64}")
_REF = "screen1"
_PAD, _GAP, _UM = "d_gate_pad1", "d_gap_even", "d_um_skip"
_PUM, _GUM = "d_gate_pad1_um", "d_gap_even_um"

# Start with the cases assigned to the named panel arm. Never silently change
# the denominator to the intersection of the designs with successful outcomes.
# Pairs are end - start. Four arms are (11 - 10) - (01 - 00).
_CONTRASTS = {
    "um_with_pad1": (_PAD, (_PAD, _PUM)),
    "um_with_gap_even": (_GAP, (_GAP, _GUM)),
    "gap_vs_pad1": (_PAD, (_PAD, _GAP)),
    "gap_vs_pad1_with_um": (_PAD, (_PUM, _GUM)),
    "gap_vs_pad1_by_um": (_PAD, (_PAD, _PUM, _GAP, _GUM)),
    # Distinct estimands. An absent UM-only control cannot be reconstructed
    # from the method comparison above or borrowed from a different design.
    "pad1_x_um": (_PAD, ("ctl_UM", _UM, _PAD, _PUM)),
    "gap_even_x_um": (_GAP, ("ctl_UM", _UM, _GAP, _GUM)),
    "lvt_x_no_adder": ("t_lvt", ("ctl_T", "t_no_adder_map", "t_lvt", "t_noadder_lvt")),
    "hold_margin_x_buffer": ("h_neg20_maxbuf50", (_REF, "h_maxbuf50", "h_margin_neg20", "h_neg20_maxbuf50")),
}
_METRICS = {"drc_reduction": ("n", -1), "setup_tns_ps": ("setup_tns", 1),
            "hold_tns_ps": ("hold_tns", 1)}


def _hash(value):
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _finite(x):
    return type(x) in (float, int) and math.isfinite(x)


def _problems(row):
    """Classify physical evidence independently of whether timing closed."""
    if row["status"] != "pass" or row["stage"] != "final":
        return ["flow_failed"]
    issues = []
    if row.get("A") is not True:
        issues.append("drc_a_incomplete")
    if row.get("B") is not True or row.get("B_stopped") is not False:
        issues.append("drc_b_incomplete")
    n, rules = row.get("n"), row.get("rules")
    if (type(n) is not int or not isinstance(rules, dict)
            or any(type(x) is not int or x < 0 for x in rules.values())
            or sum(rules.values()) != n or row.get("drc") != ("violations" if n else "clean")):
        issues.append("invalid_histogram")
    if row.get("lvs") != "CORRECT":
        issues.append("lvs_not_clean")
    for phase in ("setup", "hold"):
        t, w = row.get(phase + "_tns"), row.get(phase + "_wns")
        if not _finite(t) or not _finite(w) or t > 0 or (t == 0) != (w >= 0):
            issues.append("invalid_" + phase)
    if not all(_hash(row.get(k)) for k in ("sdc", "result", "report", "gds", "sta")):
        issues.append("missing_provenance")
    env = row.get("env")
    if not isinstance(env, list) or len(env) != 3 or not all(map(_hash, env)):
        issues.append("missing_environment")
    return issues


def _summary(family_deltas):
    """One median per source family. Positive means a larger reduction."""
    result = {}
    for name in _METRICS:
        series = [median(r[name] for r in grouped) for grouped in family_deltas.values()]
        if series:
            result[name] = dict(positive=sum(v > 0 for v in series), zero=series.count(0),
                                negative=sum(v < 0 for v in series), median=round(median(series), 8))
    return result


def _contrast(data, anchor, arms):
    rows, runs, configs = [], data["rows"], data["arms"]
    groups, rejected = defaultdict(list), Counter()
    complete = 0
    for case, design in sorted(data["designs"].items()):
        if anchor + "/" + case not in runs:
            continue
        family = design["family"]
        required = dict.fromkeys((*arms, _REF))
        present = {a: runs[a + "/" + case] for a in required if a + "/" + case in runs}
        faults = {a: _problems(r) for a, r in present.items()}
        issues = {"missing:" + a for a in required if a not in present}
        issues.update(a + ":" + reason for a in faults for reason in faults[a])
        # screen1 verifies the parent design, SDC and signoff environment. Its
        # launcher used different workers and is not an elapsed-time baseline.
        complete += all(a in faults and not faults[a] for a in arms)
        if not _hash(family):
            issues.add("missing_family")
        if len({row.get("sdc") for row in present.values()}) > 1:
            issues.add("changed_sdc")
        if len({tuple(row["env"]) for row in present.values() if row.get("env")}) > 1:
            issues.add("changed_environment")
        if (not all(_hash(configs[a].get("tools")) for a in required)
                or len({configs[a]["tools"] for a in required}) != 1):
            issues.add("changed_tools")
        if len({configs[a]["cores"] for a in required}) != 1:
            issues.add("changed_cores")
        if len({configs[a]["workers"] for a in arms}) != 1:
            issues.add("changed_workers")
        for key in ("result", "report", "gds"):
            artifacts = [r[key] for r in present.values() if r.get(key)]
            if len(set(artifacts)) < len(artifacts):
                issues.add("repeated_artifact")
        # Exclude the reference charge here unless it is actually a factor.
        seconds = math.fsum(present[a][k] for a in arms if a in present for k in ("flow_s", "sign_s"))
        entry = dict(case=case, family=family, recorded_arm_s=round(seconds, 6), reasons=sorted(issues))
        rows.append(entry)
        if issues:
            rejected.update(issues)
            continue
        raw, delta = {}, {}
        for name, (key, direction) in _METRICS.items():
            values = [present[a][key] for a in arms]
            raw[key] = values
            change = values[-1] - values[-2]
            if len(arms) == 4:
                change -= values[1] - values[0]
            delta[name] = round(direction * change, 8)
        entry.update(raw=raw, delta=delta)
        groups[family].append(delta)
    return dict(arms=list(arms), status="measured" if groups else "unknown",
                cases=len(rows), arms_complete=complete, matched=sum(map(len, groups.values())),
                families=len(groups), effects=_summary(groups), reasons=dict(sorted(rejected.items())),
                rows=rows)


def audit_history(path):
    """Audit only the pinned export. The caller supplies history18.json, not a directory."""
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != HISTORY_SHA256:
        raise ValueError("unrecognized history18 archive")
    data = json.loads(raw)
    runs = data["rows"]
    failures = {k: _problems(row) for k, row in runs.items()}
    failures = {k: reasons for k, reasons in failures.items() if reasons}
    flow = math.fsum(r["flow_s"] for r in runs.values())
    sign = math.fsum(r["sign_s"] for r in runs.values())
    excluded_s = math.fsum(runs[k][p] for k in failures for p in ("flow_s", "sign_s"))
    reasons = Counter(r for issues in failures.values() for r in issues)
    ledger = dict(rows=len(runs), families=len({d["family"] for d in data["designs"].values()}),
                  flow_s=round(flow, 6), sign_s=round(sign, 6), total_s=round(flow + sign, 6),
                  complete=len(runs)-len(failures), excluded=len(failures),
                  excluded_s=round(excluded_s, 6), reasons=dict(sorted(reasons.items())))
    contrasts = {name: _contrast(data, *spec) for name, spec in _CONTRASTS.items()}
    return dict(sha256=HISTORY_SHA256, development_only=True, votes=0,
                known_families=sorted({d["family"] for d in data["designs"].values()}),
                ledger=ledger, contrasts=contrasts)
