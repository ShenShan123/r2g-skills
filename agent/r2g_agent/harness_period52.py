"""Design-specific ASAP7 research constraints. No candidate can relax them."""
from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
import re
import time
from pathlib import Path

from . import (harness_physical as ph, harness_pipeline33 as native,
               harness_probe36 as probe, harness_reuse33 as cache,
               pipeline, process_memory, project, rsi_evidence as ev)
from .paths import signoff_scripts
from .rsi_evidence import check


def _q(p):
    """Centips is the precision of the edge report checked after signoff."""
    return float(Decimal(str(p)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def target(p0):
    check(ev.number(p0) and 0 < p0 <= 1e6, "invalid measured period")
    p = _q(Decimal(str(p0)) * Decimal('0.65'))
    check(50 <= p <= 100000 and float('%g' % p) == p, "period outside profile or SDC precision")
    return p


def estimate(measure, reference, points):
    """Secant on measured setup WS, checked against the reference ORFS floorplan.

    Return a *measured* root, never an extrapolation or the fastest successful
    trial. Cases with missing paths or an out-of-range period are kept as failures.
    """
    check(ev.number(reference) and abs(reference) < 1e7 and not points, "no reference WS")
    p = 2000.
    for step in range(13):
        check(0 < p <= 1e6 and p not in [x[0] for x in points], "period failed to converge")
        w = measure(p)
        check(ev.number(w) and abs(w) < 1e7, "no constrained setup path")
        if not step:
            check(abs(w-reference) <= .5, "floorplan WS reproduction failed")
        for q, v in points:
            check((v-w)/(q-p) > 0, "non-increasing slack")
        points.append([p, w])
        if abs(w) < .1:
            return p
        if not step:
            p = 1000. if w > 0 else 4000.
            continue
        q, v = points[-2]
        slope = min(1., max(.05, (w-v)/(p-q)))
        p = _q(max(1., p-w/slope))
    raise ValueError("setup WS root not reached")


def calibrate(pipe, jid, top, src, path, deadline, row):
    native.site()
    native.check_environment()
    check(not path.exists() and path.resolve() == path and
          re.fullmatch(r"/[A-Za-z0-9_/.-]+", str(path)), "unsafe calibration path")
    meta = project.create(src, path, "asap7", top=top, name=top, params={"period_ns": 2.})
    check(not meta.get("macros"), "calibration excludes macros")
    def run(stage, cmd, env=None):
        left=deadline-time.monotonic()
        check(left>1,"calibration expired")
        rc=pipe._sh(jid, top, stage, cmd, path, timeout=left, env=env or {})
        check(rc==0 and time.monotonic()<=deadline,"failed or late calibration "+stage)

    cmd=["bash", str(signoff_scripts()/"flow/run_orfs.sh"), str(path), "asap7"]
    run("synth", cmd, {"ORFS_STAGES":"synth"})
    first = pipeline.latest_run(path)
    row["loop_warnings"]=process_memory.loop_warnings(first)
    check(row["loop_warnings"] == 0,
          "missing mapped synthesis log or combinational loop warning, review before floorplanning")
    row["sizing"]=project.apply_sizing(path, first/"reports_orfs/synth_stat.txt",
                                        first/"results/1_2_yosys.v")
    run("floorplan", cmd, {"ORFS_STAGES":"synth floorplan"})
    work=pipeline.latest_run(path)
    check(first!=work, "missing calibration run")
    odb=work/"results/2_floorplan.odb"
    stats=ph._read(work/"logs/2_1_floorplan.json")
    ref=ph._json(stats)["floorplan__timing__setup__ws"]
    base=ph._read(path/"constraints/constraint.sdc")
    sdc=base.decode()
    check(re.findall(r"(?m)^set _per (\S+)$", sdc)==["2000"],"wrong calibration clock")
    _, binary, prefix=probe.toolchain()
    row.update(odb=cache.file_digest(odb), ref=ref, source=ph._sha(base), stats=ph._sha(stats),
               kit=ph._sha(probe.KIT.encode()), binary=ph.TOOLS["binary"], points=[], probes=[])
    folder=path/"agent_logs"/"p0"
    folder.mkdir(mode=0o700)
    def measure(p):
        i=len(row["points"])
        trial=folder/f"clock{i}.sdc"
        trial.write_text(re.sub(r"(?m)^set _per \S+$", f"set _per {p:.2f}", sdc))
        script=folder/f"trial{i}.tcl"
        script.write_text("\n".join([*prefix, f"read_db {{{odb}}}", f"read_sdc {{{trial}}}",
            'if {[llength [all_clocks]] != 1} {error "missing or ambiguous clock"}',
            'puts "PERIOD52 [sta::worst_slack_cmd max]"', "exit",""]))
        stage=f"period52_{i}"
        run(stage,[str(binary),"-no_init","-no_splash","-threads","1","-exit",str(script)])
        output=ph._read(path/f"agent_logs/{stage}.log")
        check(b"[ERROR" not in output and b"[WARNING STA-" not in output,"STA calibration warning")
        val,=re.findall(rb"(?m)^PERIOD52 ([-+0-9.eE]+)$", output)
        row["probes"].append(dict(script=cache.file_digest(script),sdc=cache.file_digest(trial),
                                   log=ph._sha(output),ws_seconds=val.decode()))
        return float(val)*1e12
    row["p0_ps"]=estimate(measure,ref,row["points"])
    row["period_ps"]=target(row["p0_ps"])
    check(time.monotonic()<=deadline, "late P0")
    return row["period_ps"]
