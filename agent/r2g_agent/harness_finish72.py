"""One local data-arc ECO for an audited, nearly closed structural result.

The controller owns source identity, per-design locking, deadline and charging.
Only the strongest retained candidate is eligible. The signed SPEF is useful
for *ranking* substitutions on a disposable in-memory copy. Neither those
slacks nor the old routing authorize publication. The actual child starts at
the same CTS checkpoint and is routed, extracted and signed independently.
"""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import re
import time
import uuid

from . import (harness_audit52 as audit, harness_clock62 as clock,
               harness_diagnosis33 as diag, harness_physical as ph,
               harness_portfolio52 as port, harness_probe36 as probe,
               harness_recheck52 as sta, harness_structural55 as h,
               harness_timing36 as timing, pipeline, rsi_evidence as ev)
from .rsi_evidence import check

HOOK = "finish72.tcl"
MAX_PROBES = 4
_SUFFIX = "_ASAP7_75t_R"
# Only RVT, pin-compatible, single-output combinational pairs. The actual
# Liberty input names and output function are also checked at physical use.
_PAIRS = {cell + "x1" + _SUFFIX: cell + "x2" + _SUFFIX for cell in
          ("OR3", "OR4", "OR5", "AND3", "AND4", "AND5", "NAND2", "NAND3",
           "NOR2", "NOR3", "AO21", "AO22", "AO32", "AO221")}
_PAIRS["BUFx6f" + _SUFFIX] = "BUFx12f" + _SUFFIX
_FRESH = ("backend", ".rsi33", "constraints", "agent_logs")
_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError,
           OverflowError, RuntimeError)


def eligible(m):
    ev.metrics(m)
    return (m.get("time_unit") == "ps" and m["drc_violations"] == 0
            and m["hold_wns"] > 0 and m["hold_tns"] == 0
            and -10 <= m["setup_wns"] < 0
            and 1 <= m["setup_violating_endpoints"] <= 2)


def _legal(leaf, master):
    if master not in _PAIRS:
        return False
    pattern = r"(?:place|rebuffer)[0-9]{1,16}" if master.startswith("BUF") else r"_[0-9]{1,16}_"
    return bool(re.fullmatch(pattern, leaf))


def _edit(item):
    leaf, master = item["leaf"], item["master"]
    check(_legal(leaf, master) and item["target"] == _PAIRS[master], "unapproved data arc")
    return leaf, master, _PAIRS[master]


def candidates(current, report):
    """Read the failing launch-to-data path, excluding both clock networks."""
    m = current["metrics"]
    if not eligible(m):
        return []
    check(ph._sha(report) == current["path_report"], "changed final path report")
    text = report.decode("ascii")
    paths, invalid = diag._paths(text)
    worst = paths["max"]
    diagnosis = diag.diagnose(text)
    check(not invalid and diagnosis == current["diagnosis"]
          and not diagnosis["evidence"]["invalid"] and worst and worst["violated"]
          and worst["clock_group"] == "core_clk" and paths["min"]
          and abs(worst["slack"] - m["setup_wns"]) <= .011
          and abs(paths["min"]["slack"] - m["hold_wns"]) <= .011, "unbound timing path")
    rows = diag._pins(worst["text"].partition("data arrival time")[0])
    start = next((i for i, p in enumerate(rows)
                  if p.owner == worst["startpoint"] and p.fanout and p.cell.startswith("DFF")), None)
    if start is None or not rows or rows[-1].owner != worst["endpoint"]:
        return []
    arcs = []
    for i in range(start + 2, len(rows) - 1):
        load, pin = rows[i-1], rows[i]
        if (not pin.fanout or not pin.name.endswith("/Y") or pin.delay <= 0
                or pin.owner in (worst["startpoint"], worst["endpoint"])
                or load.fanout is not None or (load.owner, load.cell) != (pin.owner, pin.cell)
                or not _legal(pin.owner, pin.cell)):
            continue
        if pin.cell.startswith("BUF") and pin.fanout < 12:
            continue
        arcs.append(dict(leaf=pin.owner, master=pin.cell, target=_PAIRS[pin.cell],
                         slew=pin.slew, delay=pin.delay, fanout=pin.fanout))
    check(len({a["leaf"] for a in arcs}) == len(arcs), "ambiguous data path")
    # A high-transition distribution buffer can delay several endpoints.
    # Otherwise prioritize a slow stage, retaining diversity in the probes.
    arcs.sort(key=lambda a: (-max(a["slew"], a["delay"]), -a["fanout"], a["leaf"]))
    return arcs[:MAX_PROBES]


def _swap(item):
    leaf, master, target = _edit(item)
    return f"""apply {{{{}} {{
set cell [[ord::get_db_block] findInst {leaf}]
set repl [[ord::get_db] findMaster {target}]
if {{$cell eq "NULL" || [$cell isDoNotTouch] || [$cell isFixed] || [[$cell getMaster] getName] ne "{master}"}} {{error "unavailable data instance"}}
if {{$repl eq "NULL" || ![$cell swapMaster $repl] || [[$cell getMaster] getName] ne "{target}"}} {{error "unverified resize"}}
puts {{R2G72_EDIT {leaf} {master} {target}}}
}}}}
"""


def program(item):
    return ('puts "R2G_ECO_BEGIN"\n'
            'global_route -start_incremental\n' + _swap(item) +
            'detailed_placement\ncheck_placement -verbose\n'
            'global_route -end_incremental\n'
            'puts "R2G_ECO_END"\n')


def _verify_logic(kit, item):
    """Check one output, an unchanged function and identical named inputs."""
    _, old, new = _edit(item)
    lib = "INVBUF" if old.startswith("BUF") else "AO" if old.startswith("AO") else "SIMPLE"
    entry, = (line for line in probe.KIT.splitlines() if "_"+lib+"_RVT_" in line)
    sha, name = entry.split("  ")
    body = gzip.decompress(ph._read(kit / name, sha)).decode("ascii")

    def logic(master):
        block, = [v for v in re.split(r"(?m)^  cell \(", body)
                  if v.startswith(master + ") {")]
        fields = re.split(r"(?m)^[ \t]+pin \(", block)
        pins = {}
        for pin in fields[1:]:
            name = pin.partition(")")[0]
            direction, = re.findall(r"(?m)^\s*direction\s*:\s*(\w+)\s*;", pin)
            check(name not in pins and direction in ("input", "output"), "ambiguous pin")
            pins[name] = direction
        fun, = re.findall(r'(?m)^\s*function\s*:\s*"([^"]+)"\s*;', block)
        check(pins.get("Y") == "output" and list(pins.values()).count("output") == 1
              and len(pins) > 1 and fun.strip(), "wrong drive ports")
        return dict(function=fun, pins=pins)
    record = logic(old)
    check(record == logic(new), "logic-changing resize")
    return dict(record, library_sha256=sha)


def _expected_netlist(data, item):
    """Require an exact one-master delta in the two final ORFS netlists."""
    leaf, old, new = _edit(item)
    pattern = rb"(?m)^([ \t]+)" + old.encode() + rb"(?=[ \t]+" + leaf.encode() + rb"[ \t]+\()"
    expected, count = re.subn(pattern, lambda m: m[1] + new.encode(), data)
    check(count == 1 and data != expected, "instance missing or ambiguous")
    return ph._sha(expected)


def _estimate(pipe, jid, name, path, files, kit, binary, prefix, item, end, row):
    """Probe a single substitution in a fresh process, before reading SPEF."""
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
    text = raw.replace(anchor, anchor + _swap(item))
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


def _verify_edit(text, item):
    marker = "R2G72_EDIT " + " ".join(_edit(item))
    check([s for s in text.splitlines() if s.startswith("R2G72_EDIT ")] == [marker],
          "missing or repeated resize")


def select(observed, rows):
    """A hypothesis only. A negative result never issues a signoff label."""
    check(len(rows) <= MAX_PROBES, "too many estimates")
    usable = []
    for i, row in enumerate(rows):
        m = row["observed"]
        if row.get("rc") != 0 or m is None or row.get("error"):
            continue
        check(all(ev.number(m[k]) and abs(m[k]) < 1e30 for k in sta.FIELDS)
              and all(m[k + "_tns"] <= min(0, m[k + "_wns"])
                      and (m[k + "_tns"] == 0) == (m[k + "_wns"] >= 0)
                      for k in ("setup", "hold")), "invalid estimate")
        if (m["hold_wns"] > 0 and m["setup_tns"] > observed["setup_tns"]
                and m["setup_wns"] >= observed["setup_wns"]):
            usable.append((m["setup_tns"], m["setup_wns"], m["hold_wns"], -i))
    return -max(usable)[-1] if usable else None


def _probe(pipe, jid, name, path, current, source, options, deadline, receipt):
    files, hashes = sta._inputs(path, name, current)
    check(hashes == source["audit"]["inputs"], "unbound probe inputs")
    kit, binary, prefix = probe.toolchain()
    rows = []
    receipt.update(inputs=hashes, probes=rows)
    for item in options:
        if deadline - time.monotonic() <= 2:
            break
        row = {}
        rows.append(row)
        _estimate(pipe, jid, name, path, files, kit, binary, prefix, item, deadline, row)
        # No need to search the remaining alternatives when a single swap
        # already predicts clean setup with at least 1 ps of routing margin.
        m = row["observed"]
        if m["setup_wns"] >= 1 and m["hold_wns"] > 0:
            break
    check(sta._inputs(path, name, current)[1] == hashes, "changed timing inputs")
    chosen = select(source["audit"]["observed"], rows)
    receipt["selected"] = chosen
    if chosen is not None:
        item = options[chosen]
        receipt["logic"] = _verify_logic(kit, item)
        return item


def _mapped(path, name, original, source):
    """Re-use only the proof for these exact upstream netlists."""
    old = path / "backend" / original["run"]
    current = path / "backend" / source["candidate"]["run"]
    ps = source["period"]
    mapped = [h.abc(old, ps), h.abc(current, ps, source["key"])]
    receipt = ph._json(ph._read(current / "rsi56-proof.json"))
    check(receipt == source["equivalence"] and receipt["top"] == name
          and receipt["mapped"] == mapped == source["mapped"]
          and receipt["method"] == "yosys-dff-cut-sat56" and receipt["status"] == "equivalent"
          and receipt["kit"] == timing.digest(probe.KIT) and receipt["yosys"] == h.lec.YOSYS,
          "different mapping or missing proof")
    return receipt


def _source(path, name, original, source):
    """Check a live candidate from the controller's authenticated structural trial."""
    current = source["candidate"]
    ps = source["period"]
    check(source["status"] == "eligible" and source["key"] in h.ACTIONS
          and source["pins"] == "both" and not source.get("lab65")
          and source["source"] == ev.digest(original)
          and source["decision"] == port.compare(original, original, current)
          and source["decision"]["accepted"] and source["verdict"]["dual_clean"]
          and set(source["files"]) == {"config.mk", "rsi55.lef", "rsi55.tcl"}
          and all(re.fullmatch(r"RUN_[A-Za-z0-9_-]+", s["run"]) for s in (original, current)),
          "missing accepted structural source")
    for key, digest in source["files"].items():
        ph._read(path / "constraints" / key, digest)
    run = path / "backend" / current["run"]
    proof = port.branch._signed(path, current, ps)
    check(proof == source["signed"] and source["candidate_clock"] ==
          clock.validate(run, current, proof, ps, name)
          and proof["edges_ps"] == source["before"]["edges_ps"]
          and port.native._screen_timing(run, original, original) == source["screen"]
          and not source["screen"]["risks"], "unbound signed incumbent")
    audit.signed(current, proof, source["audit"], period_ps=ps)
    _mapped(path, name, original, source)
    return run


def _install(path, name, current, text):
    cfg = path / "constraints/config.mk"
    hook = cfg.parent / HOOK
    old = ph._read(cfg)
    check(not os.path.lexists(hook) and cfg.stat().st_nlink == 1
          and re.fullmatch(r"[A-Za-z0-9_-]+", path.name)
          and not any(os.environ.get(k) or k.encode() in old for k in
                      ("PRE_GLOBAL_ROUTE_TCL", "POST_GLOBAL_ROUTE_TCL",
                       "PRE_DETAIL_ROUTE_TCL", "POST_DETAIL_ROUTE_TCL",
                       "R2G_REPAIR_ACTION_POLICY_FILE")), "conflicting physical action")
    env = port.native._resume(path, current, "light")
    check(env == {"FROM_STAGE":"route"}, "no verified CTS for the selected candidate")
    folder = path / "backend" / current["run"] / "results"
    anchor = path / ".rsi33" / ("make72-" + uuid.uuid4().hex)
    with anchor.open("x") as f:
        f.write(port.branch._ANCHOR)
    anchor.chmod(0o700)
    env.update(R2G_ORFS_REAL_MAKE=str(anchor), RSI50_TOP=name, RSI50_VARIANT=path.name,
               R2G_ORFS_AUDIT_FILE=str(path / "agent_logs/finish72-orfs.jsonl"),
               RSI50_ODB=port.cache.file_digest(folder / "4_cts.odb"),
               RSI50_SDC=port.cache.file_digest(folder / "4_cts.sdc"))
    with hook.open("x") as f:
        f.write(text)
    installed = old + f"\nexport POST_GLOBAL_ROUTE_TCL = {hook}\n".encode()
    cfg.write_bytes(installed)
    return env, installed


def _route(pipe, jid, name, path, original, source, item, end, retries, receipt):
    current = source["candidate"]
    before = set((path / "backend").glob("RUN_*"))
    folder = _source(path, name, original, source)
    old_netlist = folder / "results/6_final.v"
    data = ph._read(old_netlist)
    expected = _expected_netlist(data, item)
    hook = program(item)
    env, config = _install(path, name, current, hook)
    receipt.update(config=ph._sha(config), hook=timing.digest(hook),
                   reference_netlist=ph._sha(data), expected_netlist=expected)
    port.native.isolate_signoff(path)
    port.invoke(pipe, jid, name, path, end, "repair", env)
    run, = set((path / "backend").glob("RUN_*")) - before
    check(run.resolve() == run, "linked child")
    timing.verify_route(path, run, current, HOOK, hook)
    _verify_edit(ph._read(run / "flow.log").decode(errors="replace"), item)
    screen = port.native._screen_timing(run, original, current)
    receipt.update(screen=screen)
    risks = screen["risks"] or timing.routed_risks(
        original["metrics"], current["metrics"], screen["observed"], min_gain=0.)
    if risks:
        receipt.update(status="screened", reasons=risks)
        return
    # Exact final Verilog, barring the one function-equivalent change. The
    # prior SAT proof remains bound to the unchanged mapped pair only.
    ph._read(run / "results/6_final.v", expected)
    mapped = _mapped(path, name, original, source)
    receipt["equivalence"] = dict(mapped_proof=ev.digest(mapped), mapped=mapped["mapped"],
                                  method="one_rvt_master_identical_function_and_wiring",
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
          and _mapped(path, name, original, source) == mapped and port.native.observe(path) == snap,
          "input or output changed")
    timing.verify_route(path, run, current, HOOK, hook)
    decision = port.compare(original, current, snap)
    verdict = pipeline.signoff_verdict(path)
    check(not decision["accepted"] or verdict["dual_clean"], "failed physical verdict")
    check(time.monotonic() <= end, "expired before final decision")
    receipt.update(candidate=snap, signed=signed, audit=recheck, candidate_clock=binding,
                   decision=decision, verdict=verdict,
                   status="eligible" if decision["accepted"] else "rejected")


def finish(pipe, jid, name, path, *, original, source, deadline, retries=0, apply=False, record=None):
    """Call inside an exclusive controller lease while the selected child is live.

    The caller owns recovery to the structural parent. This function owns
    recovery to the accepted structural candidate. A failed restoration is
    fatal. Never swallow cancellation or restore under an unsettled command.
    """
    start = time.monotonic()
    path = Path(path)
    port.native.site()
    port.native.check_environment()
    check(path.resolve(strict=True) == path and re.fullmatch(r"/[a-zA-Z0-9_/.-]+", str(path))
          and not any((path/k).is_symlink() for k in _FRESH)
          and type(apply) is bool and type(retries) is int and 0 <= retries <= 2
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
    if not eligible(current["metrics"]):
        r["reason"] = "outside_local_finish_scope"
    elif deadline - start <= 2:
        r["reason"] = "budget"
    else:
        try:
            folder = _source(path, name, original, source)
            options = candidates(current, ph._read(folder / "reports_orfs/6_finish.rpt"))
            r.update(options=options)
            action = _probe(pipe, jid, name, path, current, source,
                            options, deadline, r) if options else None
        except h.FATAL:
            raise
        except _ERRORS as exc:
            r.update(status="failed", error=repr(exc)[:400])
        else:
            if action is None:
                r.update(reason="no_safe_estimated_gain" if options else "no_eligible_arc")
            else:
                r.update(status="running", plan=action)
                with port.native.reversible(path) as keep:
                    try:
                        _route(pipe, jid, name, path, original, source, action,
                               deadline, retries, r)
                        check(time.monotonic() <= deadline, "expired local ECO")
                        if apply and r["status"] == "eligible":
                            if hasattr(pipe, "_check_cancel"):
                                pipe._check_cancel(jid)
                                pipe._check_design_budget(jid, name)
                            check(time.monotonic() <= deadline, "late ECO release")
                            keep.append(True)
                            r["applied"] = True
                    except h.FATAL:
                        raise
                    except _ERRORS as exc:
                        r.update(status="failed", error=repr(exc)[:400])
    if not r["applied"]:
        check(port.native.observe(path) == current, "incumbent restoration failed")
        r["restored"] = True
    r.update(seconds=time.monotonic() - start)
    r["proof"] = ev.digest(r)
    return r

