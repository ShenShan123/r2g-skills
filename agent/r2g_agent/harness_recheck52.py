"""Recompute post-route setup/hold slack in a fresh OpenROAD process.

This checks that the archived RCX, final ODB and constraints reproduce ORFS
timing. It is the same STA engine and corner. Agreement is neither timing
closure nor authorization to replace a physical signoff result.
"""
from __future__ import annotations

from pathlib import Path
import re
import time
import uuid

from . import (harness_physical as ph, harness_pipeline33 as native,
               harness_probe36 as probe, harness_reuse33 as cache,
               rsi_evidence as ev)
from .rsi_evidence import check


# ORFS exports six significant figures. Keep small absolute rounding noise
# near zero separate from a change of violation status, which always fails.
ABS_PS = .001
REL = 1e-5
FIELDS = ("setup_tns", "setup_wns", "hold_tns", "hold_wns")
_LABELS = ("tns max", "worst slack max", "tns min", "worst slack min")
_LOG_LIMIT = 8 * 1024**2


def _inputs(path, top, snap):
    check(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", top)
          and re.fullmatch(r"RUN_[A-Za-z0-9_.-]+", snap["run"]), "invalid top or run")
    check(native.observe(path) == snap, "stale signoff snapshot")
    ev.metrics(snap["metrics"])
    check(snap["metrics"]["time_unit"] == "ps", "wrong STA unit")
    run = path / "backend" / snap["run"]
    probe.verify_corner(path, run)
    meta = ph._json(ph._read(run / "run-meta.json"))
    rows = [ph._json(line) for line in ph._read(run / "stage_artifact_manifest.jsonl").splitlines()
            if line.strip()]
    finish, = [row for row in rows if row["stage"] == "finish"]
    check(meta["run_tag"] == finish["run_tag"] == run.name
          and meta["platform"] == finish["platform"] == "asap7"
          and meta["design_name"] == finish["design"] == top
          and meta["flow_variant"] == finish["flow_variant"]
          and type(meta["make_status"]) is type(finish["status"]) is int
          and meta["make_status"] == finish["status"] == 0 and meta["finish_completed"] is True
          and finish["artifact"] == "6_final.odb", "wrong finish manifest")
    # Use the exact signoff extraction seen by native.observe. The ORFS
    # results SPEF is a different export and can carry a different timestamp.
    files = dict(odb=run/"results/6_final.odb", sdc=run/"results/6_final.sdc",
                 spef=run/"rcx/6_final.spef")
    check(all(p.resolve(strict=True) == p for p in files.values()), "linked timing input")
    hashes = {key: cache.file_digest(p) for key, p in files.items()}
    check(hashes == dict(odb=finish["sha256"], sdc=snap["applied"], spef=snap["spef"]),
          "wrong ODB, applied SDC or signoff SPEF")
    with files["spef"].open("rb") as stream:
        header = stream.read(4096)
    check(re.findall(rb'^\*DESIGN\s+"([^"]+)"\s*$', header, re.M) == [top.encode()],
          "wrong SPEF design")
    return files, hashes


def _script(files, kit, prefix, nonce):
    begin, end = "STA52_BEGIN_" + nonce, "STA52_END_" + nonce
    return "\n".join([
        "cd [file dirname [file normalize [info script]]]", *prefix,
        f"read_db {{{files['odb']}}}", f"read_sdc {{{files['sdc']}}}",
        f"source {{{kit/'setRC.tcl'}}}",
        'if {[llength [all_clocks]] == 0} { error "no clocks" }',
        "set_propagated_clock [all_clocks]", f"read_spef {{{files['spef']}}}",
        f"puts {begin}", *probe.QUERY, f"puts {end}", "exit", ""])


def _parse(text, nonce):
    """Require a complete, uniquely framed query from this invocation."""
    lines = text.splitlines()
    begin, end = "STA52_BEGIN_" + nonce, "STA52_END_" + nonce
    check("[ERROR" not in text and "[WARNING STA-" not in text,
          "OpenROAD error or STA warning")
    check(lines.count(begin) == lines.count(end) == 1, "missing or duplicate STA markers")
    block = lines[lines.index(begin)+1:lines.index(end)]
    check(len(block) == 4, "incomplete or ambiguous STA output")
    values = {}
    for line, key, label in zip(block, FIELDS, _LABELS):
        matched = re.fullmatch(label + r"\s+([-+0-9.eE]+)", line)
        check(matched, "wrong STA field " + key)
        value = float(matched[1])
        check(ev.number(value) and abs(value) < 1e30 and (not key.endswith("tns") or value <= 0),
              "invalid STA value " + key)
        values[key] = value
    return values


def compare(expected, observed):
    """Return signed errors (recomputed minus ORFS, ps) and failing fields."""
    delta, risks = {}, []
    for key in FIELDS:
        old, new = expected[key], observed[key]
        check(all(ev.number(x) and abs(x) < 1e30 for x in (old, new)), "invalid STA value")
        delta[key] = new - old
        if ((old < 0) != (new < 0) or abs(delta[key]) > max(ABS_PS, REL * abs(old))):
            risks.append(key)
    return delta, risks


def recheck(pipe, jid, top, path, snap, *, timeout=180):
    """Run on a worker holding the project exclusively. Keep the script and
    its exact output under agent_logs, without changing the signed reports.
    Pipeline cancellation, design expiry and unconfirmed stop propagate.
    """
    start = time.monotonic()
    row = dict(ok=False, observed={}, expected={}, delta={}, risks=[], error=None, rc=None,
               abs_ps=ABS_PS, rel=REL)
    try:
        native.site()
        native.check_environment()
        check(ev.number(timeout) and timeout > 0, "invalid recheck time budget")
        path = Path(path)
        check(path.resolve(strict=True) == path
              and re.fullmatch(r"/[A-Za-z0-9_/.-]+", str(path)), "unsafe project path")
        files, hashes = _inputs(path, top, snap)
        kit, binary, prefix = probe.toolchain()
        logs = path / "agent_logs"
        log = logs / "recheck52.log"
        check(not logs.is_symlink() and not log.is_symlink()
              and (not log.exists() or log.is_file() and log.stat().st_nlink == 1),
              "unsafe log path")
        nonce = uuid.uuid4().hex
        folder = logs / ("recheck52-" + nonce)
        folder.mkdir(parents=True, mode=0o700)
        script = folder / "check.tcl"
        text = _script(files, kit, prefix, nonce)
        script.write_text(text)
        row.update(run=snap["run"], source=ev.digest(snap), inputs=hashes,
                   expected={k: snap["metrics"][k] for k in FIELDS},
                   folder=str(folder.relative_to(path)), script=ph._sha(text.encode()),
                   binary=ph.TOOLS["binary"], kit=ph._sha(probe.KIT.encode()))
        offset = log.stat().st_size if log.exists() else 0
        left = timeout - (time.monotonic() - start)
        check(left > 0, "expired before STA")
        row["rc"] = pipe._sh(jid, top, "recheck52", [str(binary), "-threads", "1",
                             "-no_init", "-no_splash", "-exit", str(script)], path, timeout=left)
        check(type(row["rc"]) is int and row["rc"] == 0, "STA execution failed")
        with log.open("rb") as stream:
            stream.seek(offset)
            raw = stream.read(_LOG_LIMIT + 1)
        check(len(raw) <= _LOG_LIMIT, "oversized STA output")
        (folder / "check.log").write_bytes(raw)
        row["log"] = ph._sha(raw)
        row["observed"] = _parse(raw.decode(errors="replace"), nonce)
        row["delta"], row["risks"] = compare(row["expected"], row["observed"])
        check(ph._read(script, row["script"]) and _inputs(path, top, snap)[1] == hashes,
              "changed STA inputs")
        check(time.monotonic() - start <= timeout, "late STA result")
        row["ok"] = not row["risks"]
    except (ValueError, TypeError, KeyError, OSError, IndexError, AttributeError, OverflowError) as exc:
        row["error"] = repr(exc)[:300]
    return dict(row, seconds=time.monotonic() - start)
