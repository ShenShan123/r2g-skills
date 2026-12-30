"""R72 bounded revision. Size a buffer shared by two signed setup paths.

All estimates start independently on the structural source's signoff ODB
and SPEF. A signed single edit supplies a reference timing error and a second
critical path, never a checkpoint or a substitute for new signoff. Shadow
only. Source authentication, per-design locking and charging belong to the
calling controller.
"""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import re
import time
import uuid

from . import (harness_audit52 as audit, harness_clock62 as clock,
               harness_diagnosis33 as diag, harness_finish72 as base,
               harness_physical as ph, harness_portfolio52 as port,
               harness_probe36 as probe, harness_recheck52 as sta,
               harness_structural55 as h, harness_timing36 as timing,
               pipeline, rsi_evidence as ev)
from .rsi_evidence import check

# Pin A capacitance (fF) of the exact RVT FF Liberty in probe.KIT.
_CAP = {"BUFx3": .693513, "BUFx4f": 1.08995, "BUFx6f": 1.33316, "BUFx12f": 2.60175}
_CAP = {k + base._SUFFIX: v for k, v in _CAP.items()}
_SMALL = "BUFx3" + base._SUFFIX
_FAST = "BUFx6f" + base._SUFFIX
_LIGHT = "BUFx4f" + base._SUFFIX
_LARGE = "BUFx12f" + base._SUFFIX
MAX_PROBES = 4


def _buffers(snap, report):
    """Bind a full max/min report and extract only in-path data buffers."""
    base.candidates(snap, report)
    paths, _ = diag._paths(report.decode("ascii"))
    worst = paths["max"]
    check(diag._data(worst), "incomplete data path")
    data = worst["text"].partition("data arrival time")[0]
    rows = diag._pins(data)
    caps = [m[2] for line in data.splitlines() if (m := diag._PIN.fullmatch(line))]
    i = next((j for j, p in enumerate(rows) if p.owner == worst["startpoint"]
              and p.fanout and p.cell.startswith("DFF")), None)
    if i is None or rows[-1].owner != worst["endpoint"]:
        return {}
    result = {}
    for j in range(i + 2, len(rows) - 1):
        load, pin = rows[j-1:j+1]
        if (not pin.fanout or not pin.name.endswith("/Y") or pin.cell not in (_SMALL, _FAST)
                or pin.owner in (worst["startpoint"], worst["endpoint"])
                or not re.fullmatch(r"(?:place|rebuffer)[0-9]{1,16}", pin.owner)
                or load.name != pin.owner + "/A" or load.fanout is not None or pin.cell != load.cell):
            continue
        cap = float(caps[j])
        check(ev.number(cap) and cap > 0 and pin.owner not in result, "ambiguous load")
        result[pin.owner] = dict(master=pin.cell, fanout=pin.fanout, load_ff=cap,
                                 slew=pin.slew, delay=pin.delay)
    return result


def _targets(item):
    # Above the light-load range, address output slew. For small loads on
    # a fast buffer also try relieving the upstream driver's input load.
    if item["master"] == _SMALL:
        return (_FAST,)
    if item["master"] == _FAST:
        return (_SMALL, _LIGHT) if item["load_ff"] <= 5 else (_LARGE,)
    return ()


def candidates(current, report, prior, prior_report):
    """One option per shared buffer before a second size at the same site."""
    if not (base.eligible(current["metrics"]) and base.eligible(prior["candidate"]["metrics"])):
        return []
    anchor = prior["plan"]
    check(anchor in base.candidates(current, report), "unbound anchor")
    old = _buffers(current, report)
    new = _buffers(prior["candidate"], prior_report)
    choices = []
    for leaf in sorted(old.keys() & new.keys()):
        a, b = old[leaf], new[leaf]
        if leaf == anchor["leaf"] or (a["master"], a["fanout"]) != (b["master"], b["fanout"]):
            continue
        for rank, target in enumerate(_targets(b)):
            buf = dict(b, leaf=leaf, target=target, original_load_ff=a["load_ff"],
                       input_ff=_CAP[b["master"]], new_input_ff=_CAP[target])
            choices.append((rank, -max(b["slew"], b["delay"]), leaf, dict(anchor=anchor, buffer=buf)))
    return [c[-1] for c in sorted(choices)[:MAX_PROBES]]


def _edits(plan):
    a = base._edit(plan["anchor"])
    b = plan["buffer"]
    check(set(plan) == {"anchor", "buffer"} and b["leaf"] != a[0]
          and re.fullmatch(r"(?:place|rebuffer)[0-9]{1,16}", b["leaf"])
          and ev.number(b["load_ff"]) and b["load_ff"] > 0
          and b["target"] in _targets(b) and b["input_ff"] == _CAP[b["master"]]
          and b["new_input_ff"] == _CAP[b["target"]], "unapproved buffer pair")
    return a, (b["leaf"], b["master"], b["target"])


def _swaps(plan):
    _, (leaf, master, target) = _edits(plan)
    return base._swap(plan["anchor"]) + f"""apply {{{{}} {{
set cell [[ord::get_db_block] findInst {leaf}]
set repl [[ord::get_db] findMaster {target}]
if {{$cell eq "NULL" || [$cell isDoNotTouch] || [$cell isFixed] || [[$cell getMaster] getName] ne "{master}"}} {{error "unavailable buffer"}}
if {{$repl eq "NULL" || ![$cell swapMaster $repl] || [[$cell getMaster] getName] ne "{target}"}} {{error "unverified buffer"}}
puts {{R2G72_EDIT {leaf} {master} {target}}}
}}}}
"""


def program(plan):
    return ('puts "R2G_ECO_BEGIN"\n'
            'global_route -start_incremental\n' + _swaps(plan) +
            'detailed_placement\ncheck_placement -verbose\n'
            'global_route -end_incremental\n'
            'puts "R2G_ECO_END"\n')


def _verify_edit(text, plan):
    markers = ["R2G72_EDIT " + " ".join(edit) for edit in _edits(plan)]
    check([s for s in text.splitlines() if s.startswith("R2G72_EDIT ")] == markers,
          "missing, reordered or repeated resize")


def _verify_logic(kit, plan):
    """Verify the old and replacement buffer's exact ports, logic and pin load."""
    _, (_, old, new) = _edits(plan)
    entry, = (line for line in probe.KIT.splitlines() if "_INVBUF_RVT_" in line)
    sha, name = entry.split("  ")
    body = gzip.decompress(ph._read(kit / name, sha)).decode("ascii")
    for cell in (old, new):
        block, = [v for v in re.split(r"(?m)^  cell \(", body) if v.startswith(cell + ") {")]
        parts = re.split(r"(?m)^[ \t]+pin \(", block)[1:]
        fields = {v.partition(")")[0]: v for v in parts}
        check(len(parts) == 2 and set(fields) == {"A", "Y"}
              and re.findall(r"(?m)^\s*direction\s*:\s*(\w+)\s*;", fields["A"]) == ["input"]
              and re.findall(r"(?m)^\s*direction\s*:\s*(\w+)\s*;", fields["Y"]) == ["output"]
              and re.findall(r'(?m)^\s*function\s*:\s*"([^"]+)"\s*;', block) == ["A"],
              "buffer function or ports changed")
        cap, = re.findall(r"(?m)^\s*capacitance\s*:\s*([.0-9]+)\s*;", fields["A"])
        check(float(cap) == _CAP[cell], "buffer capacitance mismatch")
    return dict(anchor=base._verify_logic(kit, plan["anchor"]),
                buffer=dict(function="A", pins={"A": "input", "Y": "output"},
                            input_ff=[_CAP[old], _CAP[new]], library_sha256=sha))


def _expected_netlist(data, plan, prior):
    """Require precisely two cell-type changes, the first reproducing v1."""
    for i, (leaf, old, new) in enumerate(_edits(plan)):
        pattern = rb"(?m)^([ \t]+)" + old.encode() + rb"(?=[ \t]+" + leaf.encode() + rb"[ \t]+\()"
        data, count = re.subn(pattern, lambda m: m[1] + new.encode(), data)
        check(count == 1, "instance missing or ambiguous")
        if i == 0:
            check(ph._sha(data) == prior["expected_netlist"], "wrong first substitution")
    return ph._sha(data)


def validate_prior(original, source, prior, report):
    """Require a sealed, signed, measurable first improvement on this exact B."""
    audit.sealed(prior)
    candidate = prior["candidate"]
    current = source["candidate"]
    options = base.candidates(current, report)
    probes = prior["probes"]
    selected = base.select(source["audit"]["observed"], probes)
    check(prior["status"] == "eligible" and prior["restored"] is True and prior["applied"] is False
          and prior["source"] == ev.digest(source) and prior["original"] == ev.digest(original)
          and prior["incumbent"] == ev.digest(current) and prior["period"] == source["period"]
          and prior["inputs"] == source["audit"]["inputs"] and prior["options"] == options
          and len(probes) <= len(options) and [r["edit"] for r in probes] == options[:len(probes)]
          and type(prior["selected"]) is int and selected == prior["selected"]
          and prior["plan"] == options[selected] and prior["verdict"]["dual_clean"]
          and prior["hook"] == timing.digest(base.program(prior["plan"]))
          and prior["decision"] == port.compare(original, current, candidate)
          and prior["decision"]["accepted"] and not prior["screen"]["risks"]
          and prior["screen"]["sta"] == candidate["sta"]
          and prior["screen"]["run"] == candidate["run"]
          and all(candidate["metrics"][k] == v for k, v in prior["screen"]["observed"].items())
          and prior["signed"]["edges_ps"] == source["signed"]["edges_ps"]
          and prior["candidate_clock"]["clock_port"] == source["candidate_clock"]["clock_port"],
          "unverified prior ECO")
    check(prior["equivalence"] == dict(mapped_proof=ev.digest(source["equivalence"]),
          mapped=source["mapped"], method="one_rvt_master_identical_function_and_wiring",
          edit=prior["plan"], final_sha256=prior["expected_netlist"]), "invalid prior proof")
    audit.signed(candidate, prior["signed"], prior["audit"], period_ps=source["period"])


def required_slack(prior):
    """Use only a previously observed optimistic bias, never assume upside."""
    estimate = prior["probes"][prior["selected"]]["observed"]["setup_wns"]
    actual = prior["candidate"]["metrics"]["setup_wns"]
    check(ev.number(estimate) and ev.number(actual) and actual < 0, "missing prior slacks")
    return max(0., estimate - actual)


def select(source, prior, rows):
    """Only route a projected full repair after accounting for v1's optimism."""
    chosen = base.select(source["audit"]["observed"], rows)
    if chosen is not None and rows[chosen]["observed"]["setup_wns"] > required_slack(prior):
        return chosen


def _estimate(pipe, jid, name, path, files, kit, binary, prefix, item, end, row):
    """Probe a paired substitution in a fresh process, before reading SPEF."""
    nonce = uuid.uuid4().hex
    stage = "probe72_" + nonce
    logs = path / "agent_logs"
    dst = logs / stage
    dst.mkdir(mode=0o700, parents=True)
    log = logs / (stage + ".log")
    check(not os.path.lexists(log), "occupied timing log")
    script = dst / "probe.tcl"
    raw = sta._script(files, kit, prefix, nonce)
    anchor = f"read_db {{{files['odb']}}}\n"
    check(raw.count(anchor) == 1, "unrecognized timing script")
    text = raw.replace(anchor, anchor + _swaps(item))
    with script.open("x") as f:
        f.write(text)
    row.update(script=ph._sha(text.encode()), stage=stage, edit=item, observed=None)
    left = min(90., end - time.monotonic())
    check(left > 1, "probe budget exhausted")
    rc = pipe._sh(jid, name, stage,
                  [str(binary), "-threads", "1", "-no_init", "-no_splash", "-exit", str(script)],
                  path, timeout=left)
    row.update(rc=rc)
    check(type(rc) is int and rc == 0 and time.monotonic() <= end, "probe failed or late")
    check(log.stat().st_size <= sta._LOG_LIMIT and ph._read(script, row["script"]),
          "oversized log or changed probe")
    out = ph._read(log)
    row.update(log=ph._sha(out))
    data = out.decode(errors="replace")
    _verify_edit(data, item)
    row["observed"] = sta._parse(data, nonce)


def _probe(pipe, jid, name, path, current, source, prior, options, deadline, receipt):
    check(0 < len(options) <= MAX_PROBES
          and len({_edits(item) for item in options}) == len(options)
          and all(item["anchor"] == prior["plan"] for item in options), "invalid probe set")
    files, hashes = sta._inputs(path, name, current)
    check(hashes == source["audit"]["inputs"], "unbound probe inputs")
    kit, binary, prefix = probe.toolchain()
    rows = []
    receipt["required_slack_ps"] = required_slack(prior)
    receipt.update(inputs=hashes, probes=rows)
    for item in options:
        if deadline - time.monotonic() <= 2:
            break
        row = {}
        rows.append(row)
        _estimate(pipe, jid, name, path, files, kit, binary, prefix, item, deadline, row)
    check(sta._inputs(path, name, current)[1] == hashes, "changed timing inputs")
    chosen = select(source, prior, rows)
    receipt["selected"] = chosen
    if chosen is not None:
        item = options[chosen]
        receipt["logic"] = _verify_logic(kit, item)
        return item


def guard_risks(original, prior, observed):
    before = prior["candidate"]["metrics"]
    return (port.joint.timing_risks(before, observed)
            or timing.routed_risks(original["metrics"], before, observed, min_gain=0.)
            or (["setup_still_open"] if observed["setup_wns"] < 0 else []))


def _route(pipe, jid, name, path, original, source, prior, item, end, retries, receipt):
    current = source["candidate"]
    before = set((path / "backend").glob("RUN_*"))
    folder = base._source(path, name, original, source)
    old_netlist = folder / "results/6_final.v"
    data = ph._read(old_netlist)
    expected = _expected_netlist(data, item, prior)
    hook = program(item)
    env, config = base._install(path, name, current, hook)
    receipt.update(config=ph._sha(config), hook=timing.digest(hook),
                   reference_netlist=ph._sha(data), expected_netlist=expected)
    port.native.isolate_signoff(path)
    port.invoke(pipe, jid, name, path, end, "repair", env)
    run, = set((path / "backend").glob("RUN_*")) - before
    check(run.resolve() == run, "linked child")
    timing.verify_route(path, run, current, base.HOOK, hook)
    _verify_edit(ph._read(run / "flow.log").decode(errors="replace"), item)
    screen = port.native._screen_timing(run, original, current)
    receipt.update(screen=screen)
    risks = screen["risks"] or timing.routed_risks(
        original["metrics"], current["metrics"], screen["observed"], min_gain=0.)
    risks = risks or guard_risks(original, prior, screen["observed"])
    if risks:
        receipt.update(status="screened", reasons=risks)
        return
    # Exact final Verilog, barring the two equivalent changes. The
    # prior SAT proof remains bound to the unchanged mapped pair only.
    ph._read(run / "results/6_final.v", expected)
    mapped = base._mapped(path, name, original, source)
    receipt["equivalence"] = dict(mapped_proof=ev.digest(mapped), mapped=mapped["mapped"],
                                  method="two_rvt_masters_identical_function_and_wiring",
                                  edit=item, final_sha256=expected)
    h.checked_signoff(pipe, jid, name, path, end, retries)
    snap = port.native.observe(path)
    ps = source["period"]
    signed = port.branch._signed(path, snap, ps)
    binding = clock.validate(run, snap, signed, ps, name)
    recheck = port.crosscheck(pipe, jid, name, path, snap, end)
    audit.signed(snap, signed, recheck, period_ps=ps)
    check(signed["edges_ps"] == source["signed"]["edges_ps"]
          and binding["clock_port"] == source["candidate_clock"]["clock_port"]
          and screen["run"] == run.name == snap["run"]
          and screen["sta"] == snap["sta"] and
          all(snap["metrics"][k] == v for k, v in screen["observed"].items()),
          "signed snapshot mismatch")
    check(ph._read(path / "constraints/config.mk") == config
          and all(ph._read(path / "constraints" / k, v) for k, v in source["files"].items()
                  if k != "config.mk")
          and ph._read(old_netlist, receipt["reference_netlist"])
          and ph._read(run / "results/6_final.v", expected)
          and base._mapped(path, name, original, source) == mapped and port.native.observe(path) == snap,
          "input or output changed")
    timing.verify_route(path, run, current, base.HOOK, hook)
    baseline = port.compare(original, current, snap)
    decision = port.compare(original, prior["candidate"], snap)
    verdict = pipeline.signoff_verdict(path)
    keep = decision["accepted"] and baseline["accepted"] and decision["closed"]
    check(not keep or verdict["dual_clean"], "failed physical verdict")
    check(time.monotonic() <= end, "expired before final decision")
    receipt.update(candidate=snap, signed=signed, audit=recheck, candidate_clock=binding,
                   decision=decision, baseline_decision=baseline, verdict=verdict,
                   status="eligible" if keep else "rejected")


def finish(pipe, jid, name, path, *, original, source, prior, prior_report,
           deadline, retries=0, apply=False, record=None):
    """Run one disposable revision on B, retaining signed v1 outside this tree.

    The caller owns recovery to the structural parent. This function owns
    recovery to the accepted structural candidate. A failed restoration is
    fatal. Never swallow cancellation or restore under an unsettled command.
    """
    start = time.monotonic()
    path = Path(path)
    port.native.site()
    port.native.check_environment()
    check(path.resolve(strict=True) == path and re.fullmatch(r"/[a-zA-Z0-9_/.-]+", str(path))
          and not any((path/k).is_symlink() for k in base._FRESH)
          and apply is False and type(retries) is int and 0 <= retries <= 2
          and ev.number(deadline) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
          and (record is None or type(record) is dict and not record), "invalid ECO invocation")
    meta = ph._json(ph._read(path / "metadata.json"))
    check(meta["top"] == name and meta["platform"] == "asap7" and not meta.get("macros"),
          "unsupported top or platform")
    current = source["candidate"]
    check(port.native.observe(path) == current, "missing active candidate")
    r = record if record is not None else {}
    r.update(status="skipped", applied=False, restored=False, source=ev.digest(source),
             original=ev.digest(original), incumbent=ev.digest(current), period=source["period"])
    if not base.eligible(current["metrics"]):
        r["reason"] = "outside_local_finish_scope"
    elif deadline - start <= 2:
        r["reason"] = "budget"
    else:
        try:
            folder = base._source(path, name, original, source)
            report = ph._read(folder / "reports_orfs/6_finish.rpt")
            validate_prior(original, source, prior, report)
            netlist = ph._read(folder / "results/6_final.v", prior["reference_netlist"])
            check(base._expected_netlist(netlist, prior["plan"]) == prior["expected_netlist"]
                  and ph._sha(prior_report) == prior["candidate"]["path_report"],
                  "unbound prior netlist or path")
            options = candidates(current, report, prior, prior_report)
            r.update(options=options, prior=prior["proof"], protected=ev.digest(prior["candidate"]),
                     prior_report=ph._sha(prior_report))
            action = _probe(pipe, jid, name, path, current, source, prior,
                            options, deadline, r) if options else None
        except h.FATAL:
            raise
        except base._ERRORS as exc:
            r.update(status="failed", error=repr(exc)[:400])
        else:
            if action is None:
                r.update(reason="no_projected_closure" if options else "no_shared_buffer")
            else:
                r.update(status="running", plan=action)
                with port.native.reversible(path):
                    try:
                        _route(pipe, jid, name, path, original, source, prior, action,
                               deadline, retries, r)
                        check(time.monotonic() <= deadline, "expired local ECO")
                    except h.FATAL:
                        raise
                    except base._ERRORS as exc:
                        r.update(status="failed", error=repr(exc)[:400])
    check(port.native.observe(path) == current, "incumbent restoration failed")
    r["restored"] = True
    r.update(seconds=time.monotonic() - start)
    r["proof"] = ev.digest(r)
    return r

