"""Narrow mapped-netlist guard for isolated ASAP7 CTS no-NDR reruns.

An owner with an exclusive job lock supplies Context from the *authenticated*
failed and completed flow receipts and its own tool configuration. Never build
it from a proposal, a proof, or a candidate's path list. It must already have
verified one eligible CTS abort, configuration ownership, the fresh RUN and
remaining budget. Exact raw hashes stay on the existing path.

witness checks bytes only. inspect additionally checks the live inputs before
a proof. The owner pays for one harness_structural55.prove and reconciles its
unique meter charge, seals receipt(), then calls bind with fresh inputs. Reject
on every exception, including missing station files. All results are evidence
only. No tool is started, layout accepted, signoff skipped or retry authorized.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import sys

from . import (harness_checkpoint52 as clock, harness_equivalence56 as lec,
               harness_physical as ph, harness_probe36 as probe, harness_relocation90 as src,
               harness_reuse33 as cache, harness_stage83 as guard)
from .rsi_evidence import HEX, check, digest, number

PLATFORM = "flow/platforms/asap7"
CELL = PLATFORM+"/yoSys/cells_adders_R.v"
SOURCE = "978525beea03dc73d4a9d4a31012b41ef3f70eb729cf6e2babfb79ac7260f545"
MODULE = "c59764af826fb3e0d0d0aab1f2dce453a84f236b2fc263ea80293cd993afd09b"
SYNTH = "786bd2222d9468eb4d696cb0a81236098a2c718a585de43fe6f7b169331d41dd"
ABORT = "[CRITICAL ODB-0445] No undo_updateField support for type dbTechNonDefaultRule"
ARGS = "-sink_clustering_enable -repair_clock_nets"
FIX = ARGS+" -apply_ndr none"
LIBRARIES = {PLATFORM+"/"+name:value for value,name in
             (line.split("  ") for line in probe.KIT.splitlines()) if name.startswith("lib/")}
STAGES = ["synth","floorplan","place","cts","route","finish"]
SIGNOFF_FILES = {"original","config","odb","sdc","gds","def","v","report","sta"}


@dataclass(frozen=True)
class Context:
    """All pairs are ordered (failed, recovered). Times are meter Unix seconds.

    roots are the isolated ORFS_ROOT paths, runs are absolute backend/RUN_*
    directories (the first can be in pristine). files and rtl are ev.digest
    of the staged layout file table and the frozen rtl/<file> hash table.
    All other digest fields are byte SHA256, including the two raw flow logs.
    """
    roots: tuple[Path,Path]
    runs: tuple[Path,Path]
    mapped: tuple[str,str]
    logs: tuple[str,str]
    top: str
    period_ps: float
    config: str
    original_sdc: str
    synth_sdc: str
    files: str
    rtl: str
    abc_script: str
    cwd: Path
    begin: float
    deadline: float


def _pair(xs):
    check(type(xs) is tuple and len(xs)==2,"expected an ordered pair")
    return xs


def _path(p):
    return isinstance(p,Path) and re.fullmatch(r"/[a-zA-Z0-9_./+-]+",str(p)) and ".." not in p.parts


def witness(old,new,*,roots,mapped):
    """Replay only the attributed source change. No source bytes are inferred."""
    a,b = _pair(roots)
    check(_path(a) and _path(b) and a!=b and type(old) is type(new) is bytes
          and 0<min(len(old),len(new))<=max(len(old),len(new))<=128*2**20,"invalid netlists or roots")
    left,right = str(a/CELL),str(b/CELL)
    for data in (old,new):
        lec.preflight(data)
    result = src.witness(old,new,[(left,right)])
    check((result["old"],result["new"])==_pair(mapped) and left.encode() not in new
          and right.encode() not in old and old.count(left.encode())==new.count(right.encode())
          ==result["counts"][0],"wrong hash, mixed or partial source change")
    return result


def _flows(ctx,logs):
    variant = ctx.runs[1].parents[1].name
    for i,data in enumerate(_pair(logs)):
        root,tag = ctx.roots[i],ctx.runs[i].name
        check(type(data) is bytes and sha256(data).hexdigest()==ctx.logs[i],"wrong flow transcript")
        lines = data.decode().splitlines()
        def matching(prefix):
            return [s for s in lines if s.lstrip().startswith(prefix)]
        libs = "".join(" -liberty "+str(root/k) for k in LIBRARIES)
        abc = (f"abc -script {root}/flow/scripts/abc_area.script"+libs+
               " -dont_use *x1p*_ASAP7* -dont_use *xp*_ASAP7* -dont_use SDF* -dont_use ICG*"
               f" -constr ./objects/asap7/{ctx.top}/{variant}/abc.constr -D {ctx.period_ps}")
        cts = "clock_tree_synthesis "+(FIX if i else ARGS)
        stages = STAGES if i else STAGES[:4]
        final = ("ORFS run completed successfully: " if i else "ORFS run FAILED (exit code 2): ")+tag
        check(matching("Starting ORFS run:")==["Starting ORFS run: "+tag]
              and matching("Platform:")==["Platform: asap7"] and "Design: "+ctx.top in lines
              and matching("Flow variant:")==["Flow variant: "+variant]
              and matching("ORFS run ")==[final] and not matching("Reusing stage:")
              and matching("=== Running ORFS stage:")==[f"=== Running ORFS stage: {s} ===" for s in stages]
              and matching("abc ")==[abc] and not matching("R2G_STRUCTURAL")
              and matching("clock_tree_synthesis ")==[cts] and not matching("[ERROR ")
              and matching("[CRITICAL ")==([] if i else [ABORT]),"wrong flow, ABC or CTS invocation")
        outcomes = [re.fullmatch(r"Stage '(\w+)' completed in \d+s",s) for s in matching("Stage '")]
        check(all(outcomes) and [m[1] for m in outcomes]==(stages if i else stages[:-1]) and
              lines.index(abc)<lines.index("=== Running ORFS stage: cts ===")<lines.index(cts)
              <lines.index(final),"stage order or completion changed")
        errors = matching("ERROR: Stage ")
        check(not errors if i else len(errors)==1 and
              re.fullmatch(r"ERROR: Stage 'cts' failed \(exit code 2\) after \d+s",errors[0])
              and lines.index(cts)<lines.index(ABORT)<lines.index(errors[0])<lines.index(final),
              "different failure")


def _verify_file(path,expected):
    check(path.resolve(strict=True)==path and path.is_file() and cache.file_digest(path)==expected,
          "missing, linked or changed "+path.name)


def _station(ctx,files,rtl):
    """Only fixed tool subpaths may cross the isolated station's shared links."""
    for p in (*ctx.roots,*ctx.runs):
        check(p.is_dir() and p.resolve(strict=True)==p,"linked trial directory")
    for rel,expected in {CELL:SOURCE,"flow/scripts/abc_area.script":ctx.abc_script,
                         "flow/scripts/synth.tcl":SYNTH,**LIBRARIES}.items():
        a,b = ((root/rel).resolve(strict=True) for root in ctx.roots)
        check(a==b,"different platform files")
        _verify_file(a,expected)
    _verify_file(Path(lec.__file__).resolve(),MODULE)
    for i,run in enumerate(ctx.runs):
        project = run.parents[1]
        _verify_file(run/"results/1_2_yosys.v",ctx.mapped[i])
        _verify_file(run/"results/1_synth.sdc",ctx.synth_sdc)
        _verify_file(project/"constraints/config.mk",files["config"] if i else ctx.config)
        _verify_file(project/"constraints/constraint.sdc",ctx.original_sdc)
        for name,value in rtl.items():
            _verify_file(project/name,value)
    run = ctx.runs[1]
    for key in ("odb","sdc","gds","def","v"):
        _verify_file(run/"results"/("6_final."+key),files[key])
    _verify_file(run/"reports_orfs/6_finish.rpt",files["report"])
    _verify_file(run/"logs/6_report.json",files["sta"])


def _subject(ctx,*,old,new,logs,configs,synth_sdc,files,rtl):
    check(type(ctx) is Context and all(_path(p) for p in (*_pair(ctx.roots),*_pair(ctx.runs),ctx.cwd))
          and ctx.runs[0].name!=ctx.runs[1].name and
          all(p.parent.name=="backend" and re.fullmatch(r"RUN_[\w-]+",p.name) for p in ctx.runs)
          and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*",ctx.top) and number(ctx.period_ps)
          and number(ctx.begin) and number(ctx.deadline) and 2<ctx.deadline-ctx.begin<=7200,
          "invalid station, run, top or proof window")
    check(set(files)==SIGNOFF_FILES and digest(files)==ctx.files and files["original"]==ctx.original_sdc
          and type(rtl) is dict and rtl and digest(rtl)==ctx.rtl and
          all(re.fullmatch(r"rtl/[a-zA-Z0-9_./+-]+",n) and ".." not in Path(n).parts for n in rtl) and
          all(type(h) is str and HEX.fullmatch(h) for h in
              (*_pair(ctx.mapped),*_pair(ctx.logs),ctx.config,ctx.synth_sdc,ctx.abc_script,
               *files.values(),*rtl.values())),"changed layout or inputs")
    before,after = _pair(configs)
    check(sha256(before).hexdigest()==ctx.config and before.endswith(b"\n")
          and not re.search(rb"\bCTS_(ARGS|BUF_\w+|CLUSTER_\w+|LIB_NAME)\b",before)
          and after==before+("export CTS_ARGS = "+FIX+"\n").encode()
          and sha256(after).hexdigest()==files["config"],"different CTS configuration")
    for sdc in _pair(synth_sdc):
        check(sha256(sdc).hexdigest()==ctx.synth_sdc,"changed synthesized SDC")
        clock.applied_period(sdc,ctx.period_ps)
    proof = witness(old,new,roots=ctx.roots,mapped=ctx.mapped)
    _flows(ctx,logs)
    _station(ctx,files,rtl)
    pins = dict(asdict(ctx),runs=list(map(str,ctx.runs)),roots=list(map(str,ctx.roots)),
                cwd=str(ctx.cwd))
    return guard.seal(version="asap7-cts-relocation-123",subject=digest(pins),witness=proof,
                      source=SOURCE,verified=False,authorizes_delivery=False)


def inspect(ctx,*,old,new,logs,configs,synth_sdc,files,rtl):
    """Check live inputs under lock. The proof destination must still be empty."""
    result = _subject(ctx,old=old,new=new,logs=logs,configs=configs,
                      synth_sdc=synth_sdc,files=files,rtl=rtl)
    check(not os.path.lexists(ctx.runs[1]/"rsi56-proof.json"),"stale equivalence proof")
    return result


def _proof(ctx,call,log,certificate,python,module):
    before,after = ctx.runs
    project = after.parents[1]
    dest = after/"rsi56-proof.json"
    argv = [str(python),"-B",str(module),str(before/"results/1_2_yosys.v"),
            str(after/"results/1_2_yosys.v"),ctx.top,str(dest)]
    check(guard.command(call)=="completed"
          and call["stage"]=="equivalence56" and call["cwd"]==str(ctx.cwd)
          and call["log"]==str(project/"agent_logs/equivalence56.log")
          and type(call["argv"]) is list and call["argv"][:-1]==argv
          and type(call["argv"][-1]) is str
          and ctx.begin<=call["begin"] and call["begin"]+call["limit_s"]<=ctx.deadline+.05
          and call["end"]<=ctx.deadline and call["cpu"]>0
          and log==b"R2G mapped equivalence check\n" and sha256(log).hexdigest()==call["sha256"],
          "unbound or late equivalence command")
    seconds = float(call["argv"][-1])
    check(call["argv"][-1]==str(seconds) and 1<seconds<=179
          and abs(seconds+1-call["limit_s"])<.05
          and abs(seconds+1-min(180.,ctx.deadline-call["begin"]))<.05,
          "different equivalence timeout")
    check(type(certificate["state"]) is int and certificate["state"]>0 and certificate==dict(
          method="yosys-dff-cut-sat56",top=ctx.top,yosys=lec.YOSYS,mapped=list(ctx.mapped),
          state=certificate["state"],status="equivalent",kit=probe.timing.digest(probe.KIT)),
          "incorrect equivalence certificate")


def receipt(proposal,call,certificate):
    """Owner records this commitment *at proof completion*, before any handoff."""
    return digest([proposal["proof"],call,certificate])


def bind(ctx,proposal,*,expected,call,log,certificate,**inputs):
    """Require the paid, fresh SAT receipt plus unchanged inputs.

    expected must come from the owner's protected receipt, never the candidate.
    A positive result concerns the mapped pair only, not the routed layout.
    """
    fresh = _subject(ctx,**inputs)
    check(digest(fresh)==digest(proposal),"different proof request")
    check(expected==receipt(fresh,call,certificate),"different paid proof")
    _proof(ctx,call,log,certificate,sys.executable,Path(lec.__file__).resolve())
    path = ctx.runs[1]/"rsi56-proof.json"
    check(path.is_file() and not path.is_symlink() and path.stat().st_size<=65536
          and digest(ph._json(ph._read(path)))==digest(certificate),"detached proof")
    return guard.seal(proposal=fresh["proof"],call=digest(call),certificate=digest(certificate),
                      command_id=call["command_id"],mapped=list(ctx.mapped),mapped_equivalent=True,
                      verified=False,authorizes_delivery=False)

