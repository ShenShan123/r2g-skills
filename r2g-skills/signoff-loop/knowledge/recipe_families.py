#!/usr/bin/env python3
"""Recipe families: group distilled recipe candidates that are the same repair written differently,
and plan the cheapest runs that could validate one of them (2026-12-03).

Why
---
``learned_recipes`` admits a candidate only when the IDENTICAL fix (content-addressed recipe_id) was
verified on ADMIT_UNITS independent designs. An LLM that finds the same repair on twenty designs
writes twenty different hook files, so nothing is ever identical and nothing is admitted. Measured on
the ASAP7 round of 2026-11-28: 49 candidates, 45 of them for one symptom (GATE.S.3), 18 of those the
same idea ("keep tie cells off the core boundary") under eleven file names -- and one validated recipe.

What this module does, and what it does not
-------------------------------------------
It forms HYPOTHESES, never evidence. A family is a set of candidates for one platform and check whose
repairs are similar (below). Its *representative* is the member closest to all the others, smallest
first. The claim "the representative also repairs the other members' designs" is then a testable
prediction: ``validation_plan`` lists those designs, and each real outcome goes into the knowledge DB
through ``learned_recipes.record_use`` -- the existing rule (independent units + reuse successes >=
ADMIT_UNITS, withdrawn when failures outweigh support) decides admission exactly as before.
Nothing here changes a recipe_id, a recipe's content, or what ``retrieve`` offers.

Similarity (deterministic, no model call)
  * both candidates carry Tcl hooks: Jaccard overlap of the hooks' command vocabulary -- the words
    of the code with comments, numbers, strings' punctuation and the script's own variable names
    removed, so two scripts that call the same OpenDB / OpenROAD commands on the same kinds of
    objects are close whatever they named their variables;
  * neither carries a hook: Jaccard overlap of their (knob, value) edits, list-valued knobs compared
    as sets (``FILL_CELLS = "A B"`` equals ``"B A"``);
  * otherwise 0 (a knob change and a script are different repairs).
  Families are the connected components of "similarity >= threshold" (single linkage).

CLI:  recipe_families.py CANDIDATES.json | KNOWLEDGE.sqlite [--threshold 0.5] [--targets 3] [--out families.json]
      CANDIDATES.json = [{recipe: <learned_recipes.distill()["recipe"]>, design, unit}, ...]; a .sqlite is read
      (read-only) from its learned_recipes tables
"""
from __future__ import annotations

import argparse
import json
import re
import sys

try:  # package or script import
    from . import learned_recipes as _lr
except ImportError:  # pragma: no cover
    import learned_recipes as _lr  # type: ignore

THRESHOLD = 0.5
# knobs whose value is an unordered list of cell / layer names
LIST_VALUED = re.compile(r"^(FILL_CELLS|DONT_USE_CELLS|TIE\w*_CELL\w*|CTS_BUF_LIST|\w+_CELLS)$")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_:]*")
_VAR_DEF = re.compile(r"(?:^|[\s\[;{])(?:set|foreach|lappend|incr|append|variable|global|upvar)\s+\{?([A-Za-z_]\w*)")
_PROC_DEF = re.compile(r"(?:^|[\s;{])proc\s+([A-Za-z_][\w:]*)\s+\{([^}]*)\}")
_VAR_USE = re.compile(r"\$\{?([A-Za-z_]\w*)")


def hook_vocabulary(text: str) -> frozenset:
    """Command vocabulary of a Tcl hook: its words minus comments and the names it invented."""
    code = _lr.code_only(text)
    own = set(_VAR_DEF.findall(code)) | set(_VAR_USE.findall(code))
    for name, args in _PROC_DEF.findall(code):
        own.add(name)
        own |= set(_WORD.findall(args))
    words = {w for w in _WORD.findall(code) if len(w) >= 3}
    return frozenset(w for w in words if w not in own)


def _canon(key: str, value) -> str:
    v = " ".join(str(value).split())
    return " ".join(sorted(v.split())) if LIST_VALUED.match(key) else v


def features(recipe: dict) -> dict:
    """What similarity compares: the hook vocabulary, the non-Tcl assets by content, the plain edits."""
    edits = recipe["strategy"]["config_edits"]
    assets = recipe.get("assets") or {}
    vocab, other, plain = set(), set(), set()
    for k, v in edits.items():
        if isinstance(v, str) and v.startswith("@asset:"):
            name = v[len("@asset:"):]
            text = assets.get(name, "")
            if name.endswith(".tcl"):
                vocab |= hook_vocabulary(text)
            else:
                other.add(_lr._sha(text)[:16])
        else:
            plain.add((k, _canon(k, v)))
    return {"vocab": frozenset(vocab), "other_assets": frozenset(other), "plain": frozenset(plain),
            "has_hook": bool(vocab)}


def _jaccard(a, b) -> float:
    return len(a & b) / len(a | b) if (a or b) else 0.0


def similarity(fa: dict, fb: dict) -> float:
    if fa["has_hook"] and fb["has_hook"]:
        return _jaccard(fa["vocab"], fb["vocab"])
    if not fa["has_hook"] and not fb["has_hook"]:
        return _jaccard(fa["plain"], fb["plain"])
    return 0.0


def _size(recipe: dict) -> tuple:
    return (len(recipe["strategy"]["config_edits"]), sum(len(t) for t in (recipe.get("assets") or {}).values()))


def families(candidates: list[dict], threshold: float = THRESHOLD) -> list[dict]:
    """candidates: [{recipe, design, unit}] (a recipe distilled on several designs appears once per
    design). Returns families, strongest first: {family_id, platform, check, classes, members:
    [{recipe_id, designs, units}], units, representative: recipe_id, cohesion}."""
    by_id: dict[str, dict] = {}
    for c in candidates:
        r = c["recipe"]
        e = by_id.setdefault(r["recipe_id"], {"recipe": r, "designs": [], "units": set(), "du": {}, "f": features(r)})
        if c["design"] not in e["designs"]:
            e["designs"].append(c["design"])
        e["du"][c["design"]] = c.get("unit") or c["design"]
        e["units"].add(c.get("unit") or c["design"])
    groups: dict[tuple, list[str]] = {}
    for rid, e in by_id.items():
        groups.setdefault((e["recipe"]["platform"], e["recipe"]["signature"].get("check")), []).append(rid)
    out = []
    for (platform, check), ids in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        ids = sorted(ids)
        sim = {(a, b): similarity(by_id[a]["f"], by_id[b]["f"]) for i, a in enumerate(ids) for b in ids[i + 1:]}
        parent = {i: i for i in ids}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for (a, b), s in sim.items():
            if s >= threshold:
                parent[find(a)] = find(b)
        comps: dict[str, list[str]] = {}
        for i in ids:
            comps.setdefault(find(i), []).append(i)
        for members in comps.values():
            def mean_sim(x):
                rest = [m for m in members if m != x]
                return sum(sim.get((min(x, m), max(x, m)), 0.0) for m in rest) / len(rest) if rest else 1.0
            # Script families: the member closest to the rest; among equals the smallest fix (fewest edits, least
            # code). Knob families: the CONSENSUS edit set -- the member whose (knob, value) edits are all present in
            # the most other members, smallest first. Measured on gf180 pin_pdn_short (2026-12-04): IO_PLACER_V=Metal2
            # is in 4 of 5 members, but the closest-to-the-rest rule picked a member that adds an unrelated
            # GPL_TIMING_DRIVEN=0, a riskier hypothesis than the shared core.
            if not any(by_id[m]["f"]["has_hook"] for m in members):
                def support(x):
                    core = by_id[x]["f"]["plain"]
                    return sum(1 for m in members if core <= by_id[m]["f"]["plain"])
                rep = max(members, key=lambda x: (support(x), [-n for n in _size(by_id[x]["recipe"])], x))
            else:
                rep = max(members, key=lambda x: (round(mean_sim(x), 6), [-n for n in _size(by_id[x]["recipe"])], x))
            units = set().union(*(by_id[m]["units"] for m in members))
            classes = sorted({str(by_id[m]["recipe"]["signature"].get("class")) for m in members})
            out.append({"family_id": "fam_" + _lr._sha("|".join(members))[:12], "platform": platform, "check": check,
                        "classes": classes,
                        "members": [{"recipe_id": m, "designs": by_id[m]["designs"], "units": sorted(by_id[m]["units"]),
                                     "design_units": by_id[m]["du"],
                                     "edits": by_id[m]["recipe"]["strategy"]["config_edits"]} for m in members],
                        "units": len(units), "representative": rep,
                        "cohesion": round(sum(mean_sim(m) for m in members) / len(members), 3)})
    out.sort(key=lambda f: (-f["units"], -len(f["members"]), f["family_id"]))
    return out


def validation_plan(fams: list[dict], targets: int = 3, min_units: int = _lr.ADMIT_UNITS) -> list[dict]:
    """For every family supported by >= min_units independent units: run its representative on up to
    `targets` designs of OTHER units of the family (the designs most likely to confirm or refute it).
    Each row is a prediction to test, not a result."""
    plan = []
    for f in fams:
        if f["units"] < min_units or len(f["members"]) < 2:
            continue
        rep = next(m for m in f["members"] if m["recipe_id"] == f["representative"])
        seen_units, picks = set(rep["units"]), []
        for m in f["members"]:
            if m["recipe_id"] == rep["recipe_id"]:
                continue
            for d in m["designs"]:
                u = m["design_units"].get(d) or d
                if u in seen_units or len(picks) >= targets:
                    continue
                seen_units.add(u)
                picks.append({"design": d, "unit": u, "its_own_recipe": m["recipe_id"]})
        if picks:
            plan.append({"family_id": f["family_id"], "platform": f["platform"], "check": f["check"],
                         "classes": f["classes"], "representative": rep["recipe_id"], "edits": rep["edits"],
                         "family_units": f["units"], "family_members": len(f["members"]), "cohesion": f["cohesion"],
                         "run_on": picks,
                         "admitted_if": "record_use(success=True) on >= %d of these (with the representative's own "
                                        "unit: %d independent units)" % (min_units - 1, min_units)})
    return plan


def from_db(conn) -> list[dict]:
    """Candidates as the knowledge DB holds them: one per (recipe, design it was distilled on)."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='learned_recipes'").fetchone() is None:
        return []
    out = []
    for rid, sid, sig, platform, strat, assets in conn.execute(
            "SELECT recipe_id, symptom_id, signature_json, platform, strategy_json, assets_json FROM learned_recipes"):
        recipe = {"recipe_id": rid, "symptom_id": sid, "signature": json.loads(sig), "platform": platform,
                  "strategy": json.loads(strat), "assets": json.loads(assets)}
        for design, unit in conn.execute("SELECT design, unit FROM learned_recipe_evidence WHERE recipe_id=? "
                                         "AND kind='distilled' ORDER BY design", (rid,)):
            out.append({"recipe": recipe, "design": design, "unit": unit})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("candidates", help="CANDIDATES.json, or a knowledge .sqlite to read learned_recipes from")
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--targets", type=int, default=3)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.candidates.endswith((".sqlite", ".db")):
        import sqlite3
        conn = sqlite3.connect("file:%s?mode=ro" % a.candidates, uri=True)
        try:
            cands = from_db(conn)
        finally:
            conn.close()
    else:
        cands = json.load(open(a.candidates))
    fams = families(cands, a.threshold)
    plan = validation_plan(fams, a.targets)
    res = {"candidates": len(cands), "distinct_recipes": len({c["recipe"]["recipe_id"] for c in cands}),
           "families": fams, "validation_plan": plan}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    for f in fams:
        print("%-16s %-9s %-4s units=%-3d members=%-3d cohesion=%.2f classes=%s rep=%s %s" % (
            f["family_id"], f["platform"], f["check"], f["units"], len(f["members"]), f["cohesion"],
            ",".join(f["classes"]), f["representative"],
            json.dumps(next(m["edits"] for m in f["members"] if m["recipe_id"] == f["representative"]))[:90]))
    print("%d candidates, %d distinct recipes -> %d families; %d worth a validation run" % (
        res["candidates"], res["distinct_recipes"], len(fams), len(plan)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
