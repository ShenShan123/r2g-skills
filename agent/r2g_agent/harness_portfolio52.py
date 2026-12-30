"""Opt-in ASAP7 research. The initial layout is never a repair workspace.

One implementation for compatible physical edits. Its CTS can feed a new
timing branch even if the physical result itself cannot be accepted.
Every alternative must beat the best valid sibling and protect the original.
"""
from __future__ import annotations
import os
from math import ceil
from pathlib import Path
import re
import time

from . import (harness_branch50 as branch, harness_joint as joint,
               harness_physical as ph, harness_pipeline33 as native,
               harness_recheck52 as sta, harness_reuse33 as cache,
               rsi_evidence as ev)
from .paths import signoff_scripts, tools_dir
from .rsi_evidence import check

# Router inputs only. Official decks are pinned separately by branch._signed.
UM = "asap7_tech_um_skip.lef"
OBS = "asap7sc7p5t_R_side_safe_obsbloat10.lef"
XOR = "asap7sc7p5t_R_side_safe_obsbloat10_xorpw.lef"
GAP = "gap_close.tcl"
PIN = {UM: ph.UM_LEF, OBS: "8db4e11f17064503f51750eb9de307a93258dfe2811dbeeb0ad029a085283fac",
       XOR: "841c51f6ab6047f8f83d5ad403ec70f071c949d0afe312743bc7baf11934fbcd",
       GAP: "7f5b2f54ec90796209c258531965beb6dcf2dc0a94e29ce6b340847831f17ca7"}


def targets(metrics):
    """At most one write to each resource. No simultaneous padding + gap hook."""
    ev.metrics(metrics)
    rules = {k for k, n in metrics["drc_rules"].items() if n}
    risk = {k for k in rules if not re.match(r"^(M[567]|GATE|V1)\.", k) and k != "M1.S.2"}
    edits = {}
    gap = any(k.startswith("GATE.") for k in rules)
    if gap or any(re.match(r"^M[567]\.", k) for k in rules):
        edits["TECH_LEF"] = UM
    if "M1.S.2" in rules:
        edits["SC_LEF"] = XOR
    elif any(k.startswith("V1.") for k in rules):
        edits["SC_LEF"] = OBS
    if gap:
        edits["POST_GLOBAL_ROUTE_TCL"] = GAP
    return dict(edits=edits, uncovered=sorted(risk), from_stage="synth" if edits else None)


def materialize(config, metrics):
    check(not os.getenv("R2G_REPAIR_ACTION_POLICY_FILE"), "external action policy present")
    for name in ("TECH_LEF", "SC_LEF", "ASAP7_USE_VT", "ADDITIONAL_LEFS", "PRE_GLOBAL_ROUTE_TCL",
                 "POST_GLOBAL_ROUTE_TCL", "R2G_GAP_MODE", "CELL_PAD_IN_SITES_DETAIL_PLACEMENT"):
        check(not os.getenv(name), "inherited override "+name)
        if name not in ("TECH_LEF", "SC_LEF"):
            check(not re.search(r"\b"+name+r"\b", config), "existing edit "+name)
    assets = signoff_scripts().parent/"assets/platforms/asap7"
    expected = {"TECH_LEF": "asap7_tech_asym.lef", "SC_LEF": "asap7sc7p5t_R_side_safe_pin_window.lef"}
    for key, base in expected.items():
        rows = re.findall(r"(?m)^(?:override\s+)?export\s+"+key+r"\s*=\s*(\S+)[ \t]*$", config)
        check(rows == [str(assets/base)] and len(re.findall(r"\b"+key+r"\b",config)) == 1,
              "unrecognized baseline "+key)
    plan = targets(metrics)
    check(plan["edits"], "no known physical repair")
    lines = []
    for key, asset in plan["edits"].items():
        p = signoff_scripts()/"flow/orfs_hooks"/asset if asset == GAP else assets/"recipes"/asset
        check(re.fullmatch("/[A-Za-z0-9_/.-]+", str(p)) and p.resolve() == p and
              cache.file_digest(p) == PIN[asset], "untrusted routing input")
        lines.append(("override " if key == "TECH_LEF" else "") + f"export {key} = {p}")
        if asset == GAP:
            lines.append("export R2G_GAP_MODE = even")
    return config + "\n" + "\n".join(lines) + "\n"


def clone(src, target, original):
    check(src.resolve() == src and target.resolve() == target and
          all(re.fullmatch(r"/[A-Za-z0-9_/.-]+", str(p)) for p in (src,target))
          and not target.exists() and src not in target.parents, "unsafe workspace")
    config = ph._read(src/"constraints/config.mk").decode()
    text = materialize(config.replace(str(src),str(target)), original["metrics"])
    metadata = ph._read(src/"metadata.json").decode().replace(str(src),str(target))
    check(str(src) not in text and not ph._json(metadata.encode()).get("macros"), "wrong variant")
    target.mkdir(parents=True, mode=0o700)
    (target/"metadata.json").write_text(metadata)
    (target/"constraints").mkdir()
    (target/"constraints/config.mk").write_text(text)
    (target/"constraints/constraint.sdc").write_bytes(ph._read(src/"constraints/constraint.sdc",original["sdc"]))
    for name,digest in original["rtl"].items():
        f=src/name
        check(f.resolve() == f and f.is_relative_to(src/"rtl") and ".." not in Path(name).parts,
              "foreign source")
        (target/name).parent.mkdir(parents=True, exist_ok=True)
        (target/name).write_bytes(ph._read(f,digest))
    return text


def compare(original, best, actual):
    check(all(original[k] == actual[k] == best[k] for k in ("sdc","applied","geometry","rtl")),
          "changed source, constraints or floorplan")
    check(actual["run"] not in (original["run"],best["run"]), "stale result")
    return joint.compare(original["metrics"], best["metrics"], actual["metrics"])


def invoke(pipe, jid, top, path, deadline, stage, env=None):
    command = (tools_dir()/"run_signoff.sh" if stage=="signoff"
               else signoff_scripts()/"flow/run_orfs.sh")
    left = deadline-time.monotonic()
    check(left > 1, "budget expired before "+stage)
    if stage=="signoff":
        # run_signoff.sh otherwise installs an implicit 3600s cap. The
        # enclosing _sh still owns the full remaining wall-clock deadline.
        env=dict(env or {})
        if not env.get("DRC_TIMEOUT") and not os.getenv("DRC_TIMEOUT"):
            env["DRC_TIMEOUT"]=str(ceil(left))
    rc=pipe._sh(jid, top, stage, ["bash", str(command), str(path), "asap7"], path,
                env=env or {}, timeout=left)
    check(rc==0 and time.monotonic()<=deadline, f"{stage} failed or late (exit {rc})")


def primary(pipe, jid, top, src, target, original, deadline, result, *, period_ps=125, gate=None):
    """Shared physical repair for both controllers. Do not publish the child."""
    native.site()
    native.check_environment()
    before = branch._signed(src,original,period_ps)
    result.update(before=before, plan=targets(original["metrics"]))
    if not original["metrics"]["drc_violations"]:
        result.update(reuse=True, path=str(src), checkpoint=original, verified=True)
        return
    result.update(reuse=False, path=str(target))
    text=clone(src,target,original)
    result["config"]=text
    invoke(pipe, jid, top, target, deadline, "flow")
    folder, = (target/"backend").glob("RUN_*")
    result["screen"]=native._screen_timing(folder,original,original)
    if gate is not None:
        from . import harness_gate52
        d = harness_gate52.screen(original, result["screen"], **gate)
        result["gate"] = d
        if d["stop"]:
            check(time.monotonic() <= deadline and native.observe(src) == original
                  and (target/"constraints/config.mk").read_text() == text, "unsafe exit")
            # This is a terminal rejection. No label or layout is available for a follow-up.
            result.update(verified=False, screened=True)
            return
    # A non-rejected candidate always needs signoff.
    invoke(pipe, jid, top, target, deadline, "signoff")
    snap=native.observe(target)
    check(snap["run"]==folder.name and (target/"constraints/config.mk").read_text()==text,
          "stale flow or unexpected config edit")
    receipt=branch._signed(target,snap,period_ps)
    check(receipt["edges_ps"] == before["edges_ps"] and
          all(snap["metrics"][k]==v for k,v in result["screen"]["observed"].items()),
          "timing changed during signoff")
    decision=compare(original,original,snap)
    check(time.monotonic()<=deadline and native.observe(src)==original, "expired or changed source")
    result.update(verified=True, checkpoint=snap, signed=receipt, decision=decision)


def crosscheck(pipe, jid, name, path, snap, deadline):
    """An extra consistency audit. Never substitutes for original STA."""
    return sta.recheck(pipe,jid,name,path,snap,timeout=min(180.,deadline-time.monotonic()))
