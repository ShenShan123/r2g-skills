"""Development-only joint ECO proposal for a signed ASAP7 CTS checkpoint.

Inputs are full signed parent snapshots and *earlier*, independently audited
DRC attempts. The host authenticates their source, time order and payments.
No script supplied by the archive, model or requester is executable here.
The candidate does not relax spacing, change LEFs, modify SDC, or confer
acceptance. The caller must route and sign off in a reversible branch.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
from statistics import median

from . import (harness_forge as forge, harness_physical as physical,
               harness_pipeline33 as native, harness_policy35 as policy,
               harness_probe36 as probe, harness_promotion as promotion,
               harness_timing36 as timing, rsi_evidence as ev)

VERSION = "r2g-joint-eco-49.1"
RECIPE = "cts_setup_and_layer_adjustment"
HOOK = "rsi49.tcl"
RULE = re.compile(r"(M[567])[.]S[.][45]")
MIN_LOSSES = 2


def _snapshot(snap):
    m = snap["metrics"]
    promotion._proof(m)
    ev.check(m.get("time_unit") == "ps" and re.fullmatch(r"RUN_[a-zA-Z0-9_-]+", snap["run"])
             and snap["rtl"] and all(ev.HEX.fullmatch(x) for x in snap["rtl"].values())
             and all(ev.HEX.fullmatch(snap[k]) for k in ("sdc", "applied", "sta")),
             "invalid ASAP7 source or timing units")
    return m


def _layers(m):
    """Stay off mixed via, cell-pin, GATE and hold repairs."""
    if (not m["drc_violations"] or m["hold_tns"] < 0 or m["setup_tns"] >= 0
            or m["setup_wns"] >= 0):
        return {}
    layers = {}
    for rule, count in m["drc_rules"].items():
        if not count:
            continue
        match = RULE.fullmatch(rule)
        if not match:
            return {}
        name = match.group(1)
        layers[name] = layers.get(name, 0) + count
    return dict(sorted(layers.items()))


def _key(family):
    ev.check(isinstance(family, str) and family.strip(), "missing family")
    key = re.sub("[^a-z0-9]", "", family.casefold())
    ev.check(key, "empty family")
    return key


def _observations(parent, history, family):
    seen = set()
    receipts = set()
    families = set() if family is None else {_key(family)}
    sources = set(parent["rtl"].values())
    for item in history:
        name = item["case"]
        key = _key(item["family"])
        proof = item["result"]
        old, new = item["original"], item["physical"]
        a, b = _snapshot(old), _snapshot(new)
        files = set(old["rtl"].values())
        ev.check(isinstance(name, str) and name and name not in seen
                 and key not in families and files.isdisjoint(sources)
                 and ev.HEX.fullmatch(proof) and proof not in receipts
                 and ev.number(item["seconds"]) and item["seconds"] > 0
                 and a["drc_violations"] > 0
                 and a["gds"] != b["gds"] and a["report"] != b["report"],
                 "duplicate, overlapping or unpriced DRC history")
        seen.add(name)
        receipts.add(proof)
        families.add(key)
        sources.update(files)
        result = native.decide(old, old, new)
        layers = _layers(a)
        if not layers or b["drc_violations"]:
            continue
        # A missing or failed signoff is never a measured setup regression.
        risks = result["risks"]
        loss = any(x.startswith("setup_") for x in risks)
        if result["accepted"] or loss:
            yield dict(case=name, layers=layers, seconds=item["seconds"], loss=loss,
                       tns="setup_tns" in risks, wns="setup_wns" in risks,
                       setback=max(0., a["setup_wns"] - b["setup_wns"]))


def _parameters(m, layers, rows):
    # This platform reserves 25% of each layer for global routing by default.
    # Increase that reservation only where the initial DRC has spacing markers.
    # The input is an integer percentage and cannot change a design rule.
    reserve = {}
    for layer, count in layers.items():
        related = [r for r in rows if layer in r["layers"]]
        p = (1 + sum(r["loss"] for r in related)) / (2 + len(related))
        reserve[layer] = min(60, 25 + math.ceil(25 * p) + 3 * min(3, count))

    # Choose how broadly to repair setup before global routing. More historical
    # TNS losses favor a wider target set. Concentrated slack or little hold
    # headroom limits edits. Historical WNS losses cap the extra setup margin.
    loss_tns = sum(r["tns"] for r in rows)
    loss_wns = sum(r["wns"] for r in rows)
    density = min(1., m["setup_tns"] / m["setup_wns"] / m["setup_violating_endpoints"])
    span = math.ceil(100 * density * (1 + loss_tns) / (2 + loss_tns + loss_wns))
    coverage = min(10 if m["hold_wns"] < 1 else 80, max(1, span))
    margin = min(4, max(1, math.ceil(median(r["setback"] for r in rows if r["loss"]))))
    return dict(reserve_pct=reserve, setup_margin_ps=margin, repair_tns_pct=coverage)


def _compile(params):
    action = ["setup", params["setup_margin_ps"], params["repair_tns_pct"]]
    lines = forge.tcl(forge.build([action])).splitlines()
    out = ['puts "R2G49_BEGIN"', *lines[:-1]]
    for layer, pct in sorted(params["reserve_pct"].items()):
        ev.check(layer in ("M5", "M6", "M7") and type(pct) is int and 25 < pct <= 60,
                 "invalid global routing capacity")
        out.append(f"set_global_routing_layer_adjustment {layer} 0.{pct:02d}")
    out.extend([lines[-1], 'puts "R2G49_END"', ''])
    return "\n".join(out)


def propose(parent, history, *, family=None):
    """Return a deterministic script receipt or abstain; no side effects."""
    ev.check(isinstance(history, (list, tuple)), "expected ordered evidence")
    m = _snapshot(parent)
    layers = _layers(m)
    if not layers:
        return None
    rows = [x for x in _observations(parent, history, family) if layers.keys() & x["layers"].keys()]
    if sum(x["loss"] for x in rows) < MIN_LOSSES:
        return None
    parameters = _parameters(m, layers, rows)
    program = _compile(parameters)
    card = dict(version=VERSION, recipe=RECIPE, parameters=parameters, history=ev.digest(history),
                parent=ev.digest(parent), family=family, parents=[r["case"] for r in rows],
                losses=[r["case"] for r in rows if r["loss"]],
                reference_s=median(r["seconds"] for r in rows), program=program,
                sha256=timing.digest(program), production_authorized=False)
    return dict(card, proof=ev.digest(card))


def _rebuild(path, parent, history, proposal, family):
    rule = propose(parent, history, family=family)
    ev.check(rule and proposal == rule and ev.digest(proposal) == ev.digest(rule),
             "unbound or altered ECO proposal")
    folder = Path(path) / "constraints"
    hook = folder / HOOK
    ev.check(folder.is_dir() and not folder.is_symlink() and not hook.is_symlink()
             and hook.is_absolute() and re.fullmatch(r"/[A-Za-z0-9_./-]+", str(hook))
             and ".." not in hook.parts, "invalid hook path")
    cfg = folder / "config.mk"
    text = physical._read(cfg).decode()
    return rule, cfg, text, hook, f"\nexport PRE_GLOBAL_ROUTE_TCL = {hook}\n"


def install(path, parent, history, proposal, *, family=None):
    """Install the exact regenerated Tcl on an isolated development copy."""
    path = Path(path)
    rule, cfg, text, hook, assignment = _rebuild(path, parent, history, proposal, family)
    ev.check(not hook.exists() and "PRE_GLOBAL_ROUTE_TCL" not in text
             and "POST_GLOBAL_ROUTE_TCL" not in text, "existing route intervention")
    policy.require_timing_edit("PRE_GLOBAL_ROUTE_TCL", HOOK, hook=rule["program"])
    native.site()
    native.check_environment()
    probe.verify_corner(path, path/"backend"/parent["run"])
    ev.check(native._resume(path, parent, "light") == {"FROM_STAGE": "route"},
             "wrong original CTS checkpoint")
    with hook.open("x") as f:
        f.write(rule["program"])
    cfg.write_text(text + assignment)
    return rule["sha256"]


def verify(path, run, parent, history, proposal, *, family=None):
    """Check execution and CTS identity. STA, physical signoff and voting remain external."""
    path, run = Path(path), Path(run)
    rule, _, text, _, assignment = _rebuild(path, parent, history, proposal, family)
    ev.check(text.endswith(assignment) and text.count("PRE_GLOBAL_ROUTE_TCL") == 1
             and run.parent == path/"backend" and not run.is_symlink()
             and run.name != parent["run"], "unexpected joint route")
    timing.verify_route(path, run, parent, HOOK, rule["program"])
    probe.verify_corner(path, run)
    log = physical._read(run / "flow.log").splitlines()
    marks = [b"R2G49_BEGIN", b"R2G_ECO_BEGIN", b"R2G_ECO_END", b"R2G49_END"]
    ev.check([x for x in log if x in marks] == marks, "missing or repeated joint ECO")
    return rule["sha256"]
